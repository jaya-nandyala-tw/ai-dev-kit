"""Telemetry ingest API: receives one masked, completed-session payload and upserts it into Postgres."""
from __future__ import annotations

import hmac
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException

from .models import SessionIn
from .store import PgStore


def get_store() -> PgStore:
    return app.state.store


def require_api_key(x_api_key: str = Header(default="")) -> None:
    expected = os.environ.get("TELEMETRY_API_KEY", "")
    if not expected or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid api key")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not os.environ.get("TELEMETRY_API_KEY"):
        raise RuntimeError("TELEMETRY_API_KEY must be set")
    store = PgStore(os.environ["DATABASE_URL"])
    store.open()
    app.state.store = store
    yield
    store.close()


app = FastAPI(title="Telemetry ingest", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
def healthz(store=Depends(get_store)) -> dict:
    try:
        store.ping()
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="database unavailable") from error
    return {"status": "ok"}


@app.post("/v1/sessions", dependencies=[Depends(require_api_key)])
def ingest_session(session: SessionIn, store=Depends(get_store)) -> dict:
    """Idempotent: re-sending a session (for example after it was resumed and completed again) replaces it."""
    store.save(session)
    return {"session_id": session.session_id, "stored": True}
