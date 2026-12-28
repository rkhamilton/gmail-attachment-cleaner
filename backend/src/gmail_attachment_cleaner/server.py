"""The local web server: the interface's files and a small API over Core.

Only this computer can reach it, and only the app's own pages can use it: every request must name this
server as its host, every API request needs the session cookie, and every change must come from the app's
own page (its Origin).
"""

import asyncio
import imaplib
import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, TypeAdapter

from . import APP_NAME
from .browse import (
    EmailList,
    Facets,
    FacetsRequest,
    Filters,
    ListRequest,
    NamedView,
    Place,
    Row,
    RowsRequest,
)
from .content import BROWSER_PICTURES, Uncertain
from .copies import Failure
from .core import Account, AppState, Busy, Core, NotSignedIn, UnknownAccount
from .files import NotFound
from .google import Intercepted, KeyProblem, KeyProblemCode, NetworkError, SignInExpired
from .history import PastEmails, PastRun, emails, runs
from .imap import AllMailHidden, Throttled
from .marks import CantUndo, Choice, Estimate, Marked, Reason
from .options import DownsizeSettings, Percent
from .previews import Preview, Window
from .problem_report import problem_report
from .reader import OpenFailed, Paused, ReaderClosed
from .runner import CantRun
from .saving import DiskProblem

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


class _Listener:
    def __init__(self):
        self.wake = asyncio.Event()
        self.state_changed = True
        self.previews: dict[str, Preview] = {}


class Broadcaster:
    """Tells every open event stream what changed. notify() and publish() are safe from any thread."""

    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._listeners: set[_Listener] = set()

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def notify(self) -> None:
        """The app's state changed."""
        self._call(self._state_changed)

    def publish(self, previews: list[Preview]) -> None:
        """Rows gained text or thumbnails."""
        if previews:
            self._call(self._add_previews, previews)

    def _call(self, function, *args) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(function, *args)

    def _state_changed(self) -> None:
        for listener in self._listeners:
            listener.state_changed = True
            listener.wake.set()

    def _add_previews(self, previews: list[Preview]) -> None:
        for listener in self._listeners:
            listener.previews.update((preview.id, preview) for preview in previews)
            listener.wake.set()

    async def changes(self) -> AsyncIterator[tuple[bool, list[Preview]]]:
        """Whether the state changed and the rows that gained previews, at the start and after each change.

        (False, []) when it's time for a keep-alive.
        """
        listener = _Listener()
        self._listeners.add(listener)
        try:
            while True:
                if listener.state_changed or listener.previews:
                    changed, previews = listener.state_changed, list(listener.previews.values())
                    listener.state_changed, listener.previews = False, {}
                    yield changed, previews
                    continue
                listener.wake.clear()
                try:
                    await asyncio.wait_for(listener.wake.wait(), KEEP_ALIVE)
                except TimeoutError:
                    yield False, []
        finally:
            self._listeners.discard(listener)


class KeyResult(BaseModel):
    problem: KeyProblemCode | None = None


class ChosenAccount(BaseModel):
    address: str


class Health(BaseModel):
    app: str
    pid: int


class Problem(BaseModel):
    detail: str
    retry_at: datetime | None = None  # when the app will read Gmail again, if paused


class NewView(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    filters: Filters


class ViewName(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class NewMark(BaseModel):
    ids: list[str]
    status: Choice
    downsize: DownsizeSettings | None = None  # for Downsize; the latest ones if left out
    repeated: bool = False  # for Remove files: chosen from Repeated files


class ToDownsize(BaseModel):
    ids: list[str]
    settings: DownsizeSettings


class NewOptions(BaseModel):
    save: bool


class NewLimits(BaseModel):
    percent: Percent


class SavedFile(BaseModel):
    name: str
    folder: str  # the sender's, in the folder for saved files


class MessageText(BaseModel):
    text: str


class Result(BaseModel):
    """What an email will say once cleaned, or why it can't be."""

    text: str | None = None
    problem: Reason | None = None


_state_json = TypeAdapter(AppState)
_previews_json = TypeAdapter(list[Preview])
_YEAR = "public, max-age=31536000, immutable"


def _shown_in_browser(media_type: str) -> bool:
    """Attachments the browser may show inside the app. Anything else could run code in the app's page
    (an HTML or SVG file, say), so it is only ever opened in the computer's own app."""
    return media_type in BROWSER_PICTURES or media_type.startswith(("video/", "audio/"))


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

    def opened(
        request: Request,
        x_account_session: Annotated[str | None, Header(include_in_schema=False)] = None,
        session: Annotated[str | None, Query(include_in_schema=False)] = None,
    ) -> Account:
        """The open account, if this is its session.

        Every request has the session its page shows, so one from a page that hasn't caught up with a switch
        can't read or change the other account. In a picture's address, it also keeps the browser from
        showing one account's saved picture in the other: attachments are numbered from 1 in each.
        """
        if not (named := session or x_account_session):
            raise NotSignedIn()
        request.state.account = core.account(named)
        return request.state.account

    Open = Annotated[Account, Depends(opened)]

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
            async for changed, previews in broadcaster.changes():
                if changed:
                    current = await run_in_threadpool(core.state)
                    yield b"data: " + _state_json.dump_json(current) + b"\n\n"
                if previews:
                    yield b"event: previews\ndata: " + _previews_json.dump_json(previews) + b"\n\n"
                if not changed and not previews:
                    yield b": keep-alive\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/api/problem-report", include_in_schema=False)
    def save_problem_report() -> PlainTextResponse:
        """For any page: what went wrong may have kept an account from opening."""
        name = f"gmail-attachment-cleaner-report-{datetime.now():%Y-%m-%d-%H%M}.txt"
        return PlainTextResponse(
            problem_report(core.storage, core.state()),
            headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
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
        google = core.begin_sign_in(config.redirect_uri)
        return RedirectResponse(google or config.app_url, status_code=303)

    @app.get("/oauth/callback", include_in_schema=False)
    def oauth_callback(state: str | None = None, code: str | None = None, error: str | None = None):
        # Google's redirect can't carry the session cookie, so the OAuth state value is the check here. One
        # the app didn't issue, or has dropped since, changes nothing.
        core.finish_sign_in(state, code, error)
        return RedirectResponse(config.app_url, status_code=303)

    @app.post("/api/sign-in/retry", status_code=204)
    def retry_sign_in() -> None:
        core.retry_sign_in()

    @app.post("/api/sign-out", status_code=204)
    def sign_out(account: Open) -> None:
        core.sign_out(account.session)

    # Changing accounts

    @app.put("/api/account", status_code=204, responses={404: {"model": Problem}, 409: {"model": Problem}})
    def switch(chosen: ChosenAccount) -> None:
        core.switch(chosen.address)

    @app.post("/api/accounts/new", status_code=204, responses={409: {"model": Problem}})
    def add_account() -> None:
        """Start adding another account. Signing in finishes it."""
        core.add_account()

    @app.delete("/api/accounts/new", status_code=204)
    def cancel_adding() -> None:
        core.cancel_adding()

    @app.post("/api/scan", status_code=204)
    def scan(account: Open) -> None:
        account.scanner.start()

    # Browsing: answered from the index

    @app.post("/api/list")
    def list_emails(account: Open, request: ListRequest) -> EmailList:
        """Every email in the list, in order, by ID."""
        return account.index.list(request)

    @app.post("/api/rows")
    def rows(account: Open, request: RowsRequest) -> list[Row]:
        """What the list shows for some emails."""
        return account.index.rows(request.ids)

    @app.get("/api/conversations/{thread_id}")
    def conversation(account: Open, thread_id: str) -> EmailList:
        return account.index.conversation(thread_id)

    @app.post("/api/facets")
    def facets(account: Open, request: FacetsRequest) -> Facets:
        return account.index.facets(request)

    @app.post("/api/window", status_code=204)
    def window(account: Open, window: Window) -> None:
        """What the person is looking at, so the app fetches its text and thumbnails first."""
        account.previews.show(window)

    @app.get("/api/views")
    def views(account: Open) -> list[NamedView]:
        return account.index.views()

    @app.post("/api/views")
    def save_view(account: Open, view: NewView) -> NamedView:
        return account.index.save_view(view.name, view.filters)

    @app.patch("/api/views/{view_id}", status_code=204)
    def rename_view(account: Open, view_id: int, view: ViewName) -> None:
        account.index.rename_view(view_id, view.name)

    @app.delete("/api/views/{view_id}", status_code=204)
    def delete_view(account: Open, view_id: int) -> None:
        account.index.delete_view(view_id)

    @app.get("/api/place")
    def place(account: Open) -> Place:
        return account.index.place()

    @app.put("/api/place", status_code=204)
    def save_place(account: Open, place: Place) -> None:
        account.index.save_place(place)

    # Marking: recorded on this computer only

    @app.post("/api/marks")
    def mark(account: Open, mark: NewMark) -> Marked:
        return account.marks.mark(mark.ids, mark.status, mark.downsize, mark.repeated)

    @app.post("/api/marks/estimate")
    def estimate(account: Open, wanted: ToDownsize) -> Estimate:
        """What marking these emails Downsize would do, without marking them."""
        return account.marks.estimate(wanted.ids, wanted.settings)

    @app.post("/api/marks/{mark_id}/undo", status_code=204)
    def undo(account: Open, mark_id: int) -> None:
        account.marks.undo(mark_id)

    # Running the queue: the only part that changes anything in Gmail

    @app.get("/api/messages/{message_id}/result")
    def result(account: Open, message_id: str) -> Result:
        try:
            return Result(text=account.runner.result(message_id))
        except Failure as failure:
            return Result(problem=failure.reason)

    @app.patch("/api/options", status_code=204)
    def choose_options(account: Open, options: NewOptions) -> None:
        """Whether files are saved to the computer first, from the next run on."""
        account.choose_options(save=options.save)

    @app.put("/api/limits", status_code=204)
    def choose_limits(account: Open, chosen: NewLimits) -> None:
        """How much of Google's daily limits cleaning may use, from now on."""
        account.choose_limits(chosen.percent)

    @app.post("/api/options/folder", status_code=204)
    def choose_folder(account: Open) -> None:
        """Open the computer's own window for choosing the folder to save files in, and wait for it."""
        account.choose_folder()

    @app.post("/api/options/folder/open", status_code=204, responses={507: {"model": Problem}})
    def open_folder(account: Open) -> None:
        account.open_folder()

    @app.post("/api/runs", status_code=204, responses={409: {"model": Problem}, 507: {"model": Problem}})
    def run_queue(account: Open) -> None:
        account.runner.run()

    @app.post(
        "/api/runs/carry-on", status_code=204, responses={409: {"model": Problem}, 507: {"model": Problem}}
    )
    def carry_on(account: Open) -> None:
        """Clean what an earlier run left when it had downloaded or uploaded enough for a day."""
        account.runner.carry_on_now()

    @app.delete("/api/runs/carry-on", status_code=204)
    def dont_carry_on(account: Open) -> None:
        account.runner.dont_carry_on()

    @app.post("/api/runs/stop", status_code=204)
    def stop_run(account: Open) -> None:
        account.runner.stop_run()

    @app.post("/api/runs/seen", status_code=204)
    def run_seen(account: Open) -> None:
        """The person has read how the latest run ended."""
        account.runner.seen()

    @app.get("/api/runs")
    def past_runs(account: Open) -> list[PastRun]:
        return runs(account.engine)

    @app.get("/api/runs/{run_id}/emails")
    def past_emails(account: Open, run_id: int, offset: int = 0) -> PastEmails:
        return emails(account.engine, run_id, offset)

    @app.post("/api/runs/{run_id}/undo", status_code=204, responses={409: {"model": Problem}})
    def undo_run(account: Open, run_id: int) -> None:
        account.runner.undo(run_id=run_id)

    @app.post("/api/cleaned/{cleaned_id}/undo", status_code=204, responses={409: {"model": Problem}})
    def undo_email(account: Open, cleaned_id: int) -> None:
        account.runner.undo(cleaned_id=cleaned_id)

    # Thumbnails, files and whole messages

    @app.get("/api/thumbnails/{attachment_id}", responses={404: {"model": Problem}})
    def thumbnail(account: Open, attachment_id: int) -> FileResponse:
        path = account.files.thumbnail(attachment_id)
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": _YEAR})

    @app.post(
        "/api/attachments/{attachment_id}/thumbnail", status_code=204, responses={404: {"model": Problem}}
    )
    def load_thumbnail(account: Open, attachment_id: int) -> None:
        """For a picture the person clicked: returns once its row has been sent the thumbnail."""
        account.files.load_thumbnail(attachment_id)

    @app.get("/api/attachments/{attachment_id}", responses={403: {"model": Problem}, 404: {"model": Problem}})
    def attachment(account: Open, attachment_id: int):
        """The whole file, for the preview. Downloaded from Gmail the first time."""
        download = account.files.attachment(attachment_id)
        if not _shown_in_browser(download.media_type):
            return JSONResponse({"detail": "Open this file in the computer's app"}, status_code=403)
        return FileResponse(
            download.path,
            media_type=download.media_type,
            content_disposition_type="inline",
            filename=download.name,
            headers={
                "Cache-Control": "private, max-age=86400",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
            },
        )

    @app.post("/api/attachments/{attachment_id}/open", status_code=204)
    def open_attachment(account: Open, attachment_id: int) -> None:
        account.files.open_in_app(attachment_id)

    @app.post(
        "/api/attachments/{attachment_id}/save",
        responses={404: {"model": Problem}, 507: {"model": Problem}},
    )
    def save_attachment(account: Open, attachment_id: int) -> SavedFile:
        path = account.save_file(attachment_id)
        return SavedFile(name=path.name, folder=path.parent.name)

    @app.get("/api/messages/{message_id}/text")
    def message_text(account: Open, message_id: str) -> MessageText:
        return MessageText(text=account.files.message_text(message_id))

    @app.exception_handler(NotSignedIn)
    def not_signed_in(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "Not signed in"}, status_code=409)

    @app.exception_handler(Busy)
    def busy(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "Cleaning or undoing"}, status_code=409)

    @app.exception_handler(UnknownAccount)
    @app.exception_handler(NotFound)
    def not_found(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(CantRun)
    def cant_run(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "Nothing to do, or something is running already"}, status_code=409)

    @app.exception_handler(DiskProblem)
    def disk_problem(_request, error: DiskProblem) -> JSONResponse:
        return JSONResponse({"detail": error.why}, status_code=507)

    @app.exception_handler(CantUndo)
    def cant_undo(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "This can't be undone any more"}, status_code=410)

    @app.exception_handler(Paused)
    def paused(_request, error: Paused) -> JSONResponse:
        return JSONResponse(
            Problem(detail="Paused", retry_at=error.until).model_dump(mode="json"), status_code=503
        )

    @app.exception_handler(Throttled)
    def throttled(request: Request, _error) -> JSONResponse:
        until = request.state.account.reader.paused_until
        return JSONResponse(Problem(detail="Paused", retry_at=until).model_dump(mode="json"), status_code=503)

    @app.exception_handler(SignInExpired)
    @app.exception_handler(ReaderClosed)
    def signed_out(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "Not signed in"}, status_code=409)

    @app.exception_handler(Uncertain)
    def uncertain(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "This file is damaged or stored in an unusual way"}, status_code=422)

    @app.exception_handler(OSError)
    @app.exception_handler(NetworkError)
    @app.exception_handler(imaplib.IMAP4.error)  # includes a dropped connection (abort)
    @app.exception_handler(OpenFailed)
    @app.exception_handler(AllMailHidden)
    def offline(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "Gmail can't be reached"}, status_code=502)

    @app.exception_handler(Intercepted)
    def intercepted(_request, _error) -> JSONResponse:
        return JSONResponse({"detail": "intercepted"}, status_code=502)

    if config.static_dir and config.static_dir.is_dir():
        app.mount("/", StaticFiles(directory=config.static_dir, html=True), name="interface")

    describe = app.openapi

    def openapi() -> dict:
        """The API description, with the event stream's previews too, for the interface's types."""
        schema = describe()
        schema["components"]["schemas"]["Preview"] = Preview.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )
        return schema

    app.openapi = openapi
    return app
