"""Per-session telemetry log store.

logs/
  active/<session-id>/{hooks.jsonl,otel.jsonl}      sessions still running
  completed/<session-id>/{hooks.jsonl,otel.jsonl}   moved here on sessionEnd
  otel-spool/*.jsonl                                raw CLI OTEL export (split by session on sync)

A session is identified by its root session id. Sub-agents log under their own agent/session ids, so
parent links (parentAgentId) are recorded in logs/.lineage.jsonl and every event is routed to its root.
A completed session that receives new events (resumed) is moved back to active/.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

try:
  import fcntl
except ImportError:  # Windows: sync is best-effort without the lock
  fcntl = None

ACTIVE, COMPLETED = "active", "completed"
UNASSIGNED = "_unassigned"
HOOKS_FILE, OTEL_FILE = "hooks.jsonl", "otel.jsonl"
SPOOL_DIR = "otel-spool"
LEGACY_OTEL = "copilot-otel.jsonl"
LEGACY_HOOKS = "copilot-hooks.jsonl"


def safe_name(session_id: str) -> str:
  return re.sub(r"[^A-Za-z0-9._-]", "_", str(session_id))[:120] or UNASSIGNED


def _lineage_path(logs: Path) -> Path:
  return logs / ".lineage.jsonl"


def load_lineage(logs: Path) -> dict[str, str]:
  links: dict[str, str] = {}
  try:
    lines = _lineage_path(logs).read_text(encoding="utf-8").splitlines()
  except OSError:
    return links
  for line in lines:
    try:
      item = json.loads(line)
    except json.JSONDecodeError:
      continue
    if isinstance(item, dict) and item.get("id") and item.get("parent"):
      links[item["id"]] = item["parent"]
  return links


def resolve_root(links: dict[str, str], *ids) -> str | None:
  current = next((i for i in ids if i), None)
  seen: set[str] = set()
  while current in links and current not in seen:
    seen.add(current)
    current = links[current]
  return current


def event_links(entry: dict) -> list[tuple[str, str]]:
  payload = entry.get("raw_payload") if isinstance(entry.get("raw_payload"), dict) else {}
  parent = payload.get("parentAgentId") or payload.get("parent_agent_id")
  if not parent:
    return []
  return [(i, parent) for i in {entry.get("agent_id"), entry.get("session_id")} if i and i != parent]


def record_links(logs: Path, links: dict[str, str], pairs: list[tuple[str, str]]) -> None:
  new = [(i, p) for i, p in pairs if links.get(i) != p]
  if not new:
    return
  logs.mkdir(parents=True, exist_ok=True)
  with _lineage_path(logs).open("a", encoding="utf-8") as handle:
    for child, parent in new:
      handle.write(json.dumps({"id": child, "parent": parent}) + "\n")
      links[child] = parent


def session_dir(logs: Path, root: str, create: bool = True) -> Path:
  """Where a session's files live: completed/ if it was closed, otherwise active/."""
  name = safe_name(root)
  completed = logs / COMPLETED / name
  if completed.exists() and not (logs / ACTIVE / name).exists():
    return completed
  active = logs / ACTIVE / name
  if create:
    active.mkdir(parents=True, exist_ok=True)
  return active


def reopen_if_completed(logs: Path, root: str) -> None:
  name = safe_name(root)
  completed, active = logs / COMPLETED / name, logs / ACTIVE / name
  if completed.exists() and not active.exists():
    active.parent.mkdir(parents=True, exist_ok=True)
    completed.rename(active)


def append_event(logs: Path, entry: dict) -> str:
  """Append one hook event to its root session's active log; returns the root session id."""
  links = load_lineage(logs)
  record_links(logs, links, event_links(entry))
  root = resolve_root(links, entry.get("session_id"), entry.get("agent_id")) or UNASSIGNED
  if root != UNASSIGNED:
    reopen_if_completed(logs, root)
  target = session_dir(logs, root) / HOOKS_FILE
  with target.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(entry) + "\n")
  return root


def _merge_dirs(src: Path, dst: Path) -> None:
  dst.mkdir(parents=True, exist_ok=True)
  for item in src.iterdir():
    target = dst / item.name
    if item.is_file() and target.exists():
      with target.open("a", encoding="utf-8") as out:
        out.write(item.read_text(encoding="utf-8"))
    else:
      shutil.move(str(item), str(target))
  shutil.rmtree(src, ignore_errors=True)


def complete_session(logs: Path, root: str) -> Path | None:
  """Flush OTEL for the session, then move active/<id> to completed/<id>."""
  if not root or root == UNASSIGNED:
    return None
  sync_otel(logs)
  src = logs / ACTIVE / safe_name(root)
  if not src.exists():
    return None
  dst = logs / COMPLETED / safe_name(root)
  dst.parent.mkdir(parents=True, exist_ok=True)
  if dst.exists():
    _merge_dirs(src, dst)
  else:
    src.rename(dst)
  return dst


def _spool_files(logs: Path) -> list[Path]:
  files = sorted((logs / SPOOL_DIR).glob("*.jsonl")) if (logs / SPOOL_DIR).is_dir() else []
  legacy = logs / LEGACY_OTEL
  return ([legacy] if legacy.exists() else []) + files


def sync_otel(logs: Path) -> int:
  """Split raw CLI OTEL spans into per-session otel.jsonl files. Returns the number of spans routed."""
  spool = _spool_files(logs)
  if not spool:
    return 0
  logs.mkdir(parents=True, exist_ok=True)
  with (logs / ".otel-sync.lock").open("a") as lock:
    if fcntl:
      fcntl.flock(lock, fcntl.LOCK_EX)
    offsets_path = logs / ".otel-offsets.json"
    try:
      offsets = json.loads(offsets_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
      offsets = {}
    links = load_lineage(logs)
    routed = 0
    for path in spool:
      key = str(path.relative_to(logs))
      start = offsets.get(key, 0)
      if path.stat().st_size < start:
        start = 0
      with path.open("rb") as handle:
        handle.seek(start)
        data = handle.read()
      end = data.rfind(b"\n") + 1  # leave a partially written trailing line for the next sync
      grouped: dict[str, list[str]] = {}
      for raw in data[:end].decode("utf-8", errors="replace").splitlines():
        try:
          span = json.loads(raw)
        except json.JSONDecodeError:
          continue
        if not isinstance(span, dict) or span.get("type") != "span":
          continue
        cid = (span.get("attributes") or {}).get("gen_ai.conversation.id")
        if cid:
          grouped.setdefault(resolve_root(links, cid) or cid, []).append(raw)
      for root, lines in grouped.items():
        with (session_dir(logs, root) / OTEL_FILE).open("a", encoding="utf-8") as out:
          out.write("\n".join(lines) + "\n")
        routed += len(lines)
      offsets[key] = start + end
    offsets_path.write_text(json.dumps(offsets), encoding="utf-8")
  return routed


def session_files(logs: Path, name: str) -> list[Path]:
  return [
    path for state in (ACTIVE, COMPLETED) if (logs / state).is_dir()
    for path in sorted((logs / state).glob(f"*/{name}")) if path.parent.name != UNASSIGNED
  ]


def session_state(logs: Path, root: str) -> str | None:
  name = safe_name(root)
  if (logs / ACTIVE / name).exists():
    return ACTIVE
  return COMPLETED if (logs / COMPLETED / name).exists() else None


def migrate_legacy(logs: Path) -> dict[str, int]:
  """One-off: split the old single logs/copilot-hooks.jsonl into per-session logs."""
  legacy = logs / LEGACY_HOOKS
  if not legacy.exists():
    return {"events": 0, "sessions": 0}
  entries = []
  for line in legacy.read_text(encoding="utf-8").splitlines():
    try:
      item = json.loads(line)
    except json.JSONDecodeError:
      continue
    if isinstance(item, dict):
      entries.append(item)
  links = load_lineage(logs)
  record_links(logs, links, [pair for e in entries for pair in event_links(e)])
  last_root_event: dict[str, str] = {}
  for entry in entries:
    root = resolve_root(links, entry.get("session_id"), entry.get("agent_id")) or UNASSIGNED
    if root != UNASSIGNED:
      reopen_if_completed(logs, root)
    with (session_dir(logs, root) / HOOKS_FILE).open("a", encoding="utf-8") as handle:
      handle.write(json.dumps(entry) + "\n")
    if root != UNASSIGNED and entry.get("session_id") == root:
      last_root_event[root] = entry.get("event")
  sync_otel(logs)
  for root, last in last_root_event.items():
    if last == "sessionEnd":
      complete_session(logs, root)
  legacy.rename(legacy.with_suffix(".jsonl.migrated"))
  return {"events": len(entries), "sessions": len(last_root_event)}


if __name__ == "__main__":
  import sys

  logs_dir = Path(__file__).resolve().parents[2] / "logs"
  command = sys.argv[1] if len(sys.argv) > 1 else ""
  if command == "migrate":
    print(json.dumps(migrate_legacy(logs_dir)))
  elif command == "sync":
    print(json.dumps({"spans": sync_otel(logs_dir)}))
  else:
    print("usage: session_store.py migrate|sync")
    sys.exit(2)
