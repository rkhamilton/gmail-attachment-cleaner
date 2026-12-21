"""The local web server: the interface's files and a small API over Core.

Only this computer can reach it, and only the app's own pages can use it: every request must name this
server as its host, every API request needs the session cookie, and every change must come from the app's
own page (its Origin).
"""

import asyncio
import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, TypeAdapter

from . import APP_NAME
from .core import AppState, Core
from .google import KeyProblem, KeyProblemCode

COOKIE = "gac_session"
KEEP_ALIVE = 25  # seconds between keep-alive comments on the event stream
OPEN_PATHS = {"/api/health", "/api/session", "/oauth/callback"}  # usable without the session cookie


@dataclass
class ServerConfig:
    port: int
    token: str
    static_dir: Path | None = None  # the built interface, if any
    app_url: str = "/"  # where to send the person after signing in
    extra_origins: list[str] = field(default_factory=list)  # the Vite dev server, during development

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}/oauth/callback"


class Broadcaster:
    """Wakes every open event stream when the app's state changes. notify() is safe from any thread."""

    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queues: set[asyncio.Queue] = set()

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def notify(self) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake_all)

    def _wake_all(self) -> None:
        for queue in self._queues:
            if queue.empty():
                queue.put_nowait(None)

    async def changes(self) -> AsyncIterator[bool]:
        """True at the start and after each change; False when it's time for a keep-alive."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        self._queues.add(queue)
        try:
            yield True
            while True:
                try:
                    await asyncio.wait_for(queue.get(), KEEP_ALIVE)
                    yield True
                except TimeoutError:
                    yield False
        finally:
            self._queues.discard(queue)


class KeyResult(BaseModel):
    problem: KeyProblemCode | None = None


class Health(BaseModel):
    app: str
    pid: int


_state_json = TypeAdapter(AppState)


def create_app(core: Core, config: ServerConfig, broadcaster: Broadcaster) -> FastAPI:
    hosts = {f"127.0.0.1:{config.port}", f"localhost:{config.port}"}
    origins = {f"http://{host}" for host in hosts} | set(config.extra_origins)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        broadcaster.attach(asyncio.get_running_loop())
        await run_in_threadpool(core.startup)
        yield
        await run_in_threadpool(core.shutdown)

    app = FastAPI(title=APP_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # The Host check stops other websites reaching the server by pointing their own name at 127.0.0.1.
        if request.headers.get("host") not in hosts:
            return JSONResponse({"detail": "Unknown host"}, status_code=403)
        path = request.url.path
        if (path.startswith("/api/") or path.startswith("/oauth/")) and path not in OPEN_PATHS:
            cookie = request.cookies.get(COOKIE, "")
            if not secrets.compare_digest(cookie, config.token):
                return JSONResponse({"detail": "Open the app with the start command"}, status_code=401)
        if request.method not in ("GET", "HEAD") and request.headers.get("origin") not in origins:
            return JSONResponse({"detail": "Unknown origin"}, status_code=403)
        return await call_next(request)

    @app.get("/api/health")
    def health() -> Health:
        return Health(app=APP_NAME, pid=os.getpid())

    @app.get("/api/session", include_in_schema=False)
    def session(token: str = "") -> RedirectResponse:
        """The start command opens the app here. The one-time token becomes a cookie, out of the address."""
        if not secrets.compare_digest(token, config.token):
            return RedirectResponse("/", status_code=303)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(COOKIE, config.token, httponly=True, samesite="strict", path="/")
        return response

    @app.get("/api/state")
    def state() -> AppState:
        return core.state()

    @app.get("/api/events", include_in_schema=False)
    async def events() -> StreamingResponse:
        """Server-sent events: the whole state, each time it changes."""

        async def stream():
            async for changed in broadcaster.changes():
                if changed:
                    current = await run_in_threadpool(core.state)
                    yield b"data: " + _state_json.dump_json(current) + b"\n\n"
                else:
                    yield b": keep-alive\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.post("/api/key")
    async def add_key(file: UploadFile) -> KeyResult:
        data = await file.read(1_000_000)
        try:
            await run_in_threadpool(core.add_key, data)
        except KeyProblem as problem:
            return KeyResult(problem=problem.code)
        return KeyResult()

    @app.get("/api/sign-in", include_in_schema=False)
    def sign_in() -> RedirectResponse:
        return RedirectResponse(core.begin_sign_in(config.redirect_uri), status_code=303)

    @app.get("/oauth/callback", include_in_schema=False)
    def oauth_callback(state: str | None = None, code: str | None = None, error: str | None = None):
        # Google's redirect can't carry the session cookie, so the OAuth state value is the check here.
        if not core.finish_sign_in(state, code, error):
            return JSONResponse({"detail": "Unknown sign-in"}, status_code=400)
        return RedirectResponse(config.app_url, status_code=303)

    @app.post("/api/sign-in/retry", status_code=204)
    def retry_sign_in() -> None:
        core.retry_sign_in()

    @app.post("/api/sign-out", status_code=204)
    def sign_out() -> None:
        core.sign_out()

    @app.post("/api/scan", status_code=204)
    def scan() -> None:
        core.check_for_new_emails()

    if config.static_dir and config.static_dir.is_dir():
        app.mount("/", StaticFiles(directory=config.static_dir, html=True), name="interface")

    return app
