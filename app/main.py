"""HTTP application. Run: uvicorn app.main:app"""

import asyncio
import logging
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

try:
    import fcntl
except ImportError:
    fcntl = None

from app.agent import Agent, Conflict, NotFound
from app.board import Board
from app.config import BrandDirectory, Settings, get_settings
from app.console import console, public, simulator
from app.crypto import Cipher
from app.db import Database
from app.ingest import Ingestor
from app.llm import LanguageModel
from app.operations import OperationService
from app.safety import install_log_scrubbing
from app.tenants import TMSGateway
from app.tms_client import TMSError, TMSRejected
from app.telegram import Telegram
from app.voice_fallback import VoiceFallback
from app.whatsapp import WhatsApp

log = logging.getLogger("resq")
RECOVERY_INTERVAL_S = 30
FOLLOW_UP_INTERVAL_S = 15
PHONE_INTERVAL_S = 2  # for messages that no incoming one triggers, such as a team reply
INDEX = Path(__file__).parent / "static" / "index.html"
FONTS = Path(__file__).parent / "static" / "fonts"
PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src 'self';"
                               " connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
    "Cache-Control": "no-cache", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
}


class Services:
    """Everything the application needs, built once per process."""

    def __init__(self, settings: Settings, *, tms_transport: httpx.AsyncBaseTransport | None = None,
                 llm_transport: httpx.AsyncBaseTransport | None = None,
                 voice_transport: httpx.AsyncBaseTransport | None = None,
                 whatsapp_transport: httpx.AsyncBaseTransport | None = None,
                 telegram_transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.db = Database(settings.db_path)
        self.cipher = Cipher.load(settings.secret_key, settings.db_path)
        self.gateway = TMSGateway(self.db, self.cipher, settings, transport=tms_transport)
        self.operations = OperationService(self.db, self.cipher, self.gateway, settings)
        self.ingestor = Ingestor(self.db, self.cipher, self.gateway)
        self.llm = LanguageModel(settings, self.db, llm_transport)
        self.voice = VoiceFallback(settings, voice_transport)
        self.board = Board(self.db, self.cipher, settings)
        self._account_lock = asyncio.Lock()
        self.agent = Agent(self.db, self.cipher, self.gateway, self.operations, self.ingestor, settings,
                           BrandDirectory(settings.brands_file), self.llm, self.voice)
        shared = (self.db, self.cipher, self.gateway, self.agent, self.llm, self.desk)
        self.whatsapp = WhatsApp(settings, *shared, transport=whatsapp_transport)
        self.telegram = Telegram(settings, *shared, transport=telegram_transport)

    async def desk(self) -> str:
        """The TMS account of the console: the configured key, else a free sandbox account."""
        async with self._account_lock:
            if self.settings.tms_api_key:
                tenant = self.gateway.register(self.settings.tms_api_key)
            elif row := self.db.one("SELECT id FROM tms_tenants WHERE desk=1"):
                return row["id"]
            else:
                tenant = self.gateway.register(await self.gateway.sandbox_key())
            with self.db.transaction() as tx:
                tx.execute("UPDATE tms_tenants SET desk=(id=?)", (tenant,))
            return tenant

    def background(self) -> list:
        """Repeating work: (name, seconds between runs, function)."""
        jobs = [("recovery", RECOVERY_INTERVAL_S, self.operations.recover),
                ("follow-up", FOLLOW_UP_INTERVAL_S, self.agent.follow_up)]
        if self.settings.tms_api_key and self.settings.poll_interval_s:
            jobs.append(("polling", self.settings.poll_interval_s, self._poll))
        jobs += [(chat.name, PHONE_INTERVAL_S, chat.work) for chat in (self.whatsapp, self.telegram) if chat.enabled]
        if self.telegram.enabled:
            jobs.append(("telegram listener", PHONE_INTERVAL_S, self.telegram.listen))
        return jobs

    async def _poll(self) -> None:
        await self.ingestor.poll(await self.desk())

    async def aclose(self) -> None:
        await self.whatsapp.aclose()
        await self.telegram.aclose()
        await self.agent.drain()
        await self.operations.drain()
        await self.llm.aclose()
        await self.voice.aclose()
        await self.gateway.aclose()
        self.db.close()


@contextmanager
def only_process(db_path: str):
    """Refuse a second process on the same database. The TMS limiter and the conversation
    locks live in memory, so two processes would each use the whole request allowance."""
    if fcntl is None:  # Windows has no flock; run one process there
        yield
        return
    with open(f"{db_path}.lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another RESQ process is using this database. Run one process with one worker.") from None
        yield


async def _repeat(name: str, seconds: float, work) -> None:
    while True:
        try:
            await work()
        except Exception as exc:
            log.error("%s failed error=%s", name, type(exc).__name__)
        await asyncio.sleep(seconds)


class StartRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    tms_api_key: str = Field(min_length=1, max_length=200, repr=False)


class MessageRequest(BaseModel):
    text: str = Field(max_length=4000)


class Message(BaseModel):
    text: str


class StartResponse(BaseModel):
    conversation_id: str
    messages: list[Message]


class MessageResponse(BaseModel):
    messages: list[Message]


eval_hooks = APIRouter(prefix="/api/eval")


@eval_hooks.post("/conversations", response_model=StartResponse)
async def start_conversation(body: StartRequest, request: Request):
    services: Services = request.app.state.services
    tenant_id = services.gateway.register(body.tms_api_key)
    try:
        # The evaluator names one shipment on purpose. Sandbox test shipments share a phone
        # number, so an earlier opt-out on another shipment is not applied here.
        conversation_id, sent = await services.agent.start(tenant_id, body.awb, respect_customer_opt_out=False)
    except NotFound:
        raise HTTPException(404, "shipment not found") from None
    return StartResponse(conversation_id=conversation_id, messages=[Message(text=t) for t in sent])


@eval_hooks.post("/conversations/{conversation_id}/messages", response_model=MessageResponse)
async def send_message(conversation_id: str, body: MessageRequest, request: Request):
    services: Services = request.app.state.services
    try:
        sent = await services.agent.receive(conversation_id, body.text)
    except NotFound:
        raise HTTPException(404, "conversation not found") from None
    return MessageResponse(messages=[Message(text=t) for t in sent])


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        install_log_scrubbing()
        with only_process(settings.db_path):
            app.state.services = services or Services(settings)
            tasks = [asyncio.create_task(_repeat(*job)) for job in app.state.services.background()]
            yield
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await app.state.services.aclose()

    app = FastAPI(title="RESQ", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(TMSError)
    async def tms_error(_request, exc: TMSError):
        if isinstance(exc, TMSRejected) and exc.status in (401, 403):
            return JSONResponse({"detail": "the TMS rejected this API key"}, 401)
        return JSONResponse({"detail": "the TMS is not available", "code": exc.code}, 503)

    @app.exception_handler(Conflict)
    async def conflict(_request, exc: Conflict):
        return JSONResponse({"detail": exc.code}, 409)

    @app.exception_handler(NotFound)
    async def not_found(_request, _exc: NotFound):
        return JSONResponse({"detail": "NOT_FOUND"}, 404)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, exc: RequestValidationError):
        # The default handler repeats the input, which could hold a key or an address.
        return JSONResponse({"detail": [{"loc": e["loc"], "type": e["type"]} for e in exc.errors()]}, 422)

    @app.get("/healthz")
    async def health():
        app.state.services.db.one("SELECT 1")
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(INDEX, headers=PAGE_HEADERS)

    @app.get("/fonts/{name}", include_in_schema=False)
    async def font(name: Literal["inter.woff2", "inter-rupee.woff2", "jetbrains-mono.woff2"]):
        return FileResponse(FONTS / name, media_type="font/woff2", headers={"Cache-Control": "public, max-age=604800"})

    app.include_router(public)
    app.include_router(console)
    if settings.enable_simulator:
        app.include_router(simulator)
    if settings.enable_eval_hooks:
        app.include_router(eval_hooks)
    return app


app = create_app()
