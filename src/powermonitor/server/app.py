import asyncio
import fcntl
import json
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from powermonitor.recording.store import FIELDS, Store

from .owner import Owner


def create_app(directory, serial=None, token=None, owner=None):
    store = owner.store if owner else Store(directory)
    owner = owner or Owner(store, serial)
    lock = None

    @asynccontextmanager
    async def lifespan(app):
        nonlocal lock
        lock = open(store.directory / ".hvpm.lock", "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            owner.start()
            try:
                yield
            finally:
                await asyncio.to_thread(owner.close)
        finally:
            lock.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.owner = owner
    slots = asyncio.Semaphore(2)

    def same_origin(headers, scheme):
        if not headers.get("origin"):
            return True
        try:
            p = urlsplit(headers["origin"])
        except ValueError:
            return False
        return p.netloc == headers.get("host") and p.scheme == {
            "ws": "http",
            "wss": "https",
        }.get(scheme, scheme)

    def authenticated(headers, cookies):
        if token is None:
            return True
        value = headers.get("authorization", "")
        value = value[7:] if value.startswith("Bearer ") else cookies.get("hvpm_session", "")
        return secrets.compare_digest(value.encode(), token.encode())

    @app.middleware("http")
    async def protect(request, call_next):
        if request.url.path.startswith("/api/"):
            if not same_origin(request.headers, request.url.scheme):
                return JSONResponse({"detail": "cross-origin request rejected"}, 403)
            if request.url.path != "/api/login" and not authenticated(
                request.headers, request.cookies
            ):
                return JSONResponse({"detail": "authentication required"}, 401)
        response = await call_next(request)
        response.headers["Cache-Control"] = (
            "no-store" if request.url.path.startswith("/api/") else "no-cache"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'"
        )
        return response

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(RuntimeError)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(FileNotFoundError)
    async def missing(request, exc):
        return JSONResponse({"detail": "recording not found"}, 404)

    async def body(request):
        data = bytearray()
        async for piece in request.stream():
            data.extend(piece)
            if len(data) > 8192:
                raise HTTPException(413, "request too large")
        try:
            value = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            raise ValueError("invalid JSON") from None
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return value

    async def query(fn, *args, **kwargs):
        async with slots:
            return await asyncio.to_thread(fn, *args, **kwargs)

    @app.post("/api/login")
    async def login(request: Request):
        b = await body(request)
        candidate = b.get("token")
        if token and (
            not isinstance(candidate, str)
            or not secrets.compare_digest(candidate.encode(), token.encode())
        ):
            raise HTTPException(401, "invalid key")
        response = JSONResponse({"ok": True})
        if token:
            response.set_cookie(
                "hvpm_session",
                token,
                httponly=True,
                samesite="strict",
                secure=request.url.scheme == "https",
            )
        return response

    @app.get("/api/state")
    def state():
        return owner.state()

    @app.post("/api/control")
    async def control(request: Request):
        data = await body(request)
        return owner.claim(
            data.get("client_id"),
            release=data.get("release", False),
            takeover=data.get("takeover", False),
        )

    @app.post("/api/actions")
    async def actions(request: Request):
        return owner.submit(await body(request), request.headers.get("x-hvpm-client"))

    @app.get("/api/records")
    async def records():
        return await query(store.list)

    @app.get("/api/records/{rid}")
    async def meta(rid: str):
        return await query(store.metadata, rid)

    @app.post("/api/records/{rid}/view")
    async def view(rid: str, request: Request):
        return await snapshot(rid, await body(request))

    async def snapshot(rid, b):
        if type(b.get("rolling", False)) is not bool:
            raise ValueError("rolling must be boolean")
        window = b.get("window_s", 10)
        start, end = store.validate_range(b.get("start", 0), b.get("end", 10))
        if b.get("rolling"):
            _, window = store.validate_range(0, window)
            start, end = 0, window
        return await query(
            store.query,
            rid,
            start,
            end,
            pixels=b.get("pixels", 1000),
            fields=b.get("fields", list(FIELDS)),
            rolling=bool(b.get("rolling")),
        )

    @app.get("/api/records/{rid}/csv")
    def csv(rid: str):
        store.path(rid)
        return StreamingResponse(
            store.csv(rid),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename={rid}.csv"},
        )

    @app.get("/api/records/{rid}/download")
    async def backup(rid: str):
        import sqlite3
        from contextlib import closing

        def save():
            handle = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
            path = Path(handle.name)
            handle.close()
            try:
                with (
                    closing(store.db(rid)) as source,
                    closing(sqlite3.connect(path)) as target,
                ):
                    source.backup(target)
                return path
            except Exception:
                path.unlink()
                raise

        path = await query(save)
        return FileResponse(path, filename=rid + ".sqlite", background=BackgroundTask(path.unlink))

    @app.websocket("/api/live")
    async def live(ws: WebSocket):
        if not same_origin(ws.headers, ws.url.scheme) or not authenticated(ws.headers, ws.cookies):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                text = message.get("text")
                if text is None:
                    await ws.close(code=1003)
                    return
                if len(text.encode()) > 8192:
                    await ws.close(code=1009)
                    return
                try:
                    b = json.loads(text)
                    if not isinstance(b, dict) or not isinstance(b.get("record_id"), str):
                        raise ValueError("record_id required")
                    response = await snapshot(b["record_id"], b)
                except (ValueError, RuntimeError, FileNotFoundError) as exc:
                    response = {"error": str(exc)}
                await asyncio.wait_for(ws.send_json(response), 5)
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass

    assets = Path(__file__).with_name("static")
    if not assets.is_dir():
        assets = Path(__file__).resolve().parents[3] / "frontends/dist"
    if assets.is_dir():
        app.mount("/", StaticFiles(directory=assets, html=True), name="ui")
    else:

        @app.get("/")
        def build_required():
            return JSONResponse({"detail": "Build frontend: npm --prefix frontends run build"}, 503)

    return app
