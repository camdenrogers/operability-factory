"""Fault injection for operability demos. Added by Operability Factory; standard library only.

The container starts the app through this module (e.g. `uvicorn opfactory_faults:app`). It imports the real
app named in OPFACTORY_APP and returns it. Outside the allowed environments (OPFACTORY_FAULTS_ENVIRONMENTS,
default "test", matched against OpenTelemetry's deployment.environment.name) the app is returned untouched.

Inside them, a hook can add latency and errors, switched by an authenticated request to OPFACTORY_FAULTS_PATH:
  POST   {"error_rate": 0.5, "latency_ms": 0, "minutes": 10}   start or change a fault (it ends by itself)
  DELETE                                                      stop now
  GET                                                         status
with `Authorization: Bearer <platform ingest key>`, the key this service already uses to send telemetry.
Injected failures happen inside the OpenTelemetry instrumentation, so they are measured like real ones.
"""
from __future__ import annotations

import asyncio
import hmac
import importlib
import json
import os
import random
import time
import urllib.parse

PATH = os.environ.get("OPFACTORY_FAULTS_PATH", "/__opfactory/faults")
ALLOWED = {e.strip() for e in os.environ.get("OPFACTORY_FAULTS_ENVIRONMENTS", "test").split(",") if e.strip()}
STATE = {"error_rate": 0.0, "latency_ms": 0, "until": 0.0}
MAX_MINUTES, MAX_LATENCY_MS = 120, 30_000


def _pairs(variable: str) -> dict[str, str]:
    """OpenTelemetry's `k=v,k=v` environment format (values URL-encoded)."""
    out = {}
    for pair in os.environ.get(variable, "").split(","):
        key, _, value = pair.partition("=")
        if key.strip():
            out[key.strip().lower()] = urllib.parse.unquote(value.strip())
    return out


def environment() -> str:
    return _pairs("OTEL_RESOURCE_ATTRIBUTES").get("deployment.environment.name", "")


def _key() -> str:
    auth = _pairs("OTEL_EXPORTER_OTLP_HEADERS").get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


ENABLED = environment() in ALLOWED


def status() -> dict:
    left = max(0.0, STATE["until"] - time.time())
    active = left > 0
    return {"environment": environment(), "active": active, "seconds_left": int(left),
            "error_rate": STATE["error_rate"] if active else 0.0, "latency_ms": STATE["latency_ms"] if active else 0}


def control(method: str, authorization: str | None, body: bytes) -> tuple[int, dict]:
    key = _key()
    if not key or not hmac.compare_digest((authorization or "").encode(), f"Bearer {key}".encode()):
        return 401, {"error": "unauthorized"}
    if method == "DELETE":
        STATE.update(error_rate=0.0, latency_ms=0, until=0.0)
    elif method == "POST":
        try:
            req = json.loads(body or b"{}")
            rate, latency, minutes = float(req.get("error_rate", 0)), int(req.get("latency_ms", 0)), float(req.get("minutes", 10))
        except (ValueError, TypeError, AttributeError):
            return 400, {"error": "expected JSON with error_rate (0-1), latency_ms and minutes"}
        if not (0 <= rate <= 1 and 0 <= latency <= MAX_LATENCY_MS and 0 < minutes <= MAX_MINUTES):
            return 400, {"error": f"error_rate 0-1, latency_ms 0-{MAX_LATENCY_MS}, minutes 1-{MAX_MINUTES}"}
        STATE.update(error_rate=rate, latency_ms=latency, until=time.time() + minutes * 60)
    elif method != "GET":
        return 405, {"error": "use GET, POST or DELETE"}
    return 200, status()


def decide() -> tuple[float, bool]:
    """(seconds to delay, whether to fail) for one request."""
    if time.time() >= STATE["until"]:
        return 0.0, False
    return STATE["latency_ms"] / 1000, random.random() < STATE["error_rate"]


class ASGIFaults:
    """For ASGI apps (FastAPI, Starlette). Added with app.add_middleware, which keeps it inside OpenTelemetry."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope["path"] == PATH:
            body = b""
            while True:
                message = await receive()
                body += message.get("body", b"")
                if not message.get("more_body"):
                    break
            auth = dict(scope["headers"]).get(b"authorization", b"").decode()
            return await _send_json(send, *control(scope["method"], auth, body))
        delay, fail = decide()
        if delay:
            await asyncio.sleep(delay)
        if fail:
            return await _send_json(send, 503, {"error": "injected fault (operability demo)"})
        await self.app(scope, receive, send)


async def _send_json(send, code: int, payload: dict) -> None:
    body = json.dumps(payload).encode()
    await send({"type": "http.response.start", "status": code,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def _install_flask(app) -> None:
    from flask import request

    @app.before_request  # runs after OpenTelemetry's own hook, so injected failures are measured
    def _opfactory_fault():
        if request.path == PATH:
            code, payload = control(request.method, request.headers.get("Authorization"), request.get_data())
            return payload, code
        delay, fail = decide()
        if delay:
            time.sleep(delay)
        if fail:
            return {"error": "injected fault (operability demo)"}, 503
        return None


def _load():
    target = os.environ.get("OPFACTORY_APP")
    if not target or ":" not in target:
        raise RuntimeError("OPFACTORY_APP must name the real app, e.g. app.main:app")
    module, _, attr = target.partition(":")
    real = getattr(importlib.import_module(module), attr)
    if not ENABLED:
        return real
    if hasattr(real, "add_middleware"):
        real.add_middleware(ASGIFaults)
    elif hasattr(real, "before_request"):
        _install_flask(real)
    return real


app = _load()
