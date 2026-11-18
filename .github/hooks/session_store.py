"""Per-session telemetry log store.

logs/
  active/<session-id>/{hooks.jsonl,otel.jsonl}      sessions still running
  completed/<session-id>/{hooks.jsonl,otel.jsonl}   moved here on sessionEnd
  otel-spool/*.jsonl                                raw CLI/VS Code OTEL export (split by session)

A session is identified by its root session id. Sub-agents log under their own agent/session ids, so
parent links (parentAgentId) are recorded in logs/.lineage.jsonl and every event is routed to its root.
A completed session that receives new events (resumed) is moved back to active/.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

try:
  import fcntl
except ImportError:  # Windows: sync is best-effort without the lock
  fcntl = None

ACTIVE, COMPLETED = "active", "completed"
ARCHIVE = "archive"
ARCHIVE_AFTER_DAYS = 7
UNASSIGNED = "_unassigned"
HOOKS_FILE, OTEL_FILE = "hooks.jsonl", "otel.jsonl"
SPOOL_DIR = "otel-spool"
LEGACY_OTEL = "copilot-otel.jsonl"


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


def append_event(logs: Path, entry: dict) -> str | None:
  """Append one hook event to its root session's active log; returns the root session id.
  Events that cannot be tied to a session are not logged (returns None)."""
  links = load_lineage(logs)
  record_links(logs, links, event_links(entry))
  root = resolve_root(links, entry.get("session_id"), entry.get("agent_id"))
  if not root:
    return None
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


SPOOL_RETENTION_SECONDS = 3600


def _spool_expired(path: Path, offset: int) -> bool:
  """A raw spool file is a duplicate once split; delete it when fully consumed and idle, since a live
  CLI process may still be appending to it."""
  if path.parent.name != SPOOL_DIR:
    return False
  stat = path.stat()
  return stat.st_size == offset and time.time() - stat.st_mtime > SPOOL_RETENTION_SECONDS


def is_span_record(record: object) -> bool:
  if not isinstance(record, dict):
    return False
  if record.get("type") == "span":
    return True
  return (
    record.get("type") is None
    and isinstance(record.get("spanId"), str)
    and isinstance(record.get("traceId"), str)
    and isinstance(record.get("attributes"), dict)
  )


def sync_otel(logs: Path) -> int:
  """Split raw CLI/VS Code spans into per-session otel.jsonl files; return the number routed."""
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
        if not is_span_record(span):
          continue
        cid = (span.get("attributes") or {}).get("gen_ai.conversation.id")
        if cid:
          grouped.setdefault(resolve_root(links, cid) or cid, []).append(raw)
      for root, lines in grouped.items():
        with (session_dir(logs, root) / OTEL_FILE).open("a", encoding="utf-8") as out:
          out.write("\n".join(lines) + "\n")
        routed += len(lines)
      offsets[key] = start + end
      if _spool_expired(path, offsets[key]):
        path.unlink(missing_ok=True)
        offsets.pop(key, None)
    offsets_path.write_text(json.dumps(offsets), encoding="utf-8")
  return routed


def session_files(logs: Path, name: str, only_session: str | None = None) -> list[Path]:
  """Per-session files in active/ and completed/; `only_session` limits it to that one session folder."""
  folder = safe_name(only_session) if only_session else "*"
  return [
    path for state in (ACTIVE, COMPLETED) if (logs / state).is_dir()
    for path in sorted((logs / state).glob(f"{folder}/{name}")) if path.parent.name != UNASSIGNED
  ]


def archive_completed(logs: Path, older_than_days: float = ARCHIVE_AFTER_DAYS, now: float | None = None) -> list[str]:
  """Compress completed/<id> folders untouched for `older_than_days` into archive/<id>.tar.gz and remove them.
  Exported payloads live in logs/outbox/ (or the DB), so nothing the export needs is lost."""
  base = logs / COMPLETED
  if not base.is_dir():
    return []
  cutoff = (now if now is not None else time.time()) - older_than_days * 86400
  archived = []
  for folder in sorted(base.iterdir()):
    if not folder.is_dir():
      continue
    newest = max((p.stat().st_mtime for p in folder.rglob("*") if p.is_file()), default=folder.stat().st_mtime)
    if newest > cutoff:
      continue
    target = logs / ARCHIVE
    target.mkdir(parents=True, exist_ok=True)
    shutil.make_archive(str(target / folder.name), "gztar", root_dir=base, base_dir=folder.name)
    shutil.rmtree(folder, ignore_errors=True)
    archived.append(folder.name)
  return archived


def session_state(logs: Path, root: str) -> str | None:
  name = safe_name(root)
  if (logs / ACTIVE / name).exists():
    return ACTIVE
  return COMPLETED if (logs / COMPLETED / name).exists() else None


if __name__ == "__main__":
  import sys

  logs_dir = Path(__file__).resolve().parents[2] / "logs"
  command = sys.argv[1] if len(sys.argv) > 1 else ""
  if command == "sync":
    print(json.dumps({"spans": sync_otel(logs_dir)}))
  elif command == "archive":
    print(json.dumps({"archived": archive_completed(logs_dir)}))
  else:
    print("usage: session_store.py sync | archive")
    sys.exit(2)
