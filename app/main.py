"""The HTTP layer: ``GET /health`` and ``POST /decide``."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .session import SessionRegistry
from .validate import validate_event

log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)

registry = SessionRegistry()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        event = json.loads(raw)
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})
    if not isinstance(event, dict):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    session_id = event.get("session_id")
    session = registry.get(session_id) if isinstance(session_id, str) else None

    try:
        err = validate_event(
            event,
            session_exists=session is not None,
            known_accounts=session.known_accounts if session is not None else set(),
        )
    except Exception:  # pragma: no cover - defensive
        log.exception("validation crashed")
        return JSONResponse(status_code=400, content={"error": "INVALID_FIELD"})

    if err is not None:
        return JSONResponse(status_code=400, content={"error": err})

    # A SESSION_START creates the session.
    if session is None:
        session = registry.get_or_create(session_id)

    try:
        status, body = await session.submit(event)
    except asyncio.TimeoutError:  # pragma: no cover - defensive
        return JSONResponse(status_code=500, content={"error": "TIMEOUT"})
    except Exception:  # pragma: no cover - defensive
        log.exception("submit failed")
        return JSONResponse(status_code=500, content={"error": "INTERNAL"})

    return JSONResponse(status_code=status, content=body)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(__import__("os").environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
