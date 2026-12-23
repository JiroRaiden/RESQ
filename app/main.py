"""HTTP application. Run: uvicorn app.main:app"""

import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.agent import Agent, NotFound
from app.config import BrandDirectory, Settings, get_settings
from app.crypto import Cipher
from app.db import Database
from app.ingest import Ingestor
from app.llm import LanguageModel
from app.operations import OperationService
from app.safety import install_log_scrubbing
from app.tenants import TMSGateway
from app.tms_client import TMSError, TMSRejected

log = logging.getLogger("resq")
RECOVERY_INTERVAL_S = 30


class Services:
    """Everything the application needs, built once per process."""

    def __init__(self, settings: Settings, *, tms_transport: httpx.AsyncBaseTransport | None = None,
                 llm_transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.db = Database(settings.db_path)
        self.cipher = Cipher.load(settings.secret_key, settings.db_path)
        self.gateway = TMSGateway(self.db, self.cipher, settings, transport=tms_transport)
        self.operations = OperationService(self.db, self.cipher, self.gateway, settings)
        self.ingestor = Ingestor(self.db, self.cipher, self.gateway)
        self.llm = LanguageModel(settings, self.db, llm_transport)
        self.agent = Agent(self.db, self.cipher, self.gateway, self.operations, self.ingestor, settings,
                           BrandDirectory(settings.brands_file), self.llm)

    async def recover_forever(self) -> None:
        """Finish writes that a crash or a TMS outage interrupted."""
        while True:
            try:
                await self.operations.recover()
            except Exception as exc:
                log.error("recovery failed error=%s", type(exc).__name__)
            await asyncio.sleep(RECOVERY_INTERVAL_S)

    async def aclose(self) -> None:
        await self.agent.drain()
        await self.operations.drain()
        await self.llm.aclose()
        await self.gateway.aclose()
        self.db.close()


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
        app.state.services = services or Services(settings)
        recovery = asyncio.create_task(app.state.services.recover_forever())
        yield
        recovery.cancel()
        await asyncio.gather(recovery, return_exceptions=True)
        await app.state.services.aclose()

    app = FastAPI(title="RESQ", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(TMSError)
    async def tms_error(_request, exc: TMSError):
        if isinstance(exc, TMSRejected) and exc.status in (401, 403):
            return JSONResponse({"detail": "the TMS rejected this API key"}, 401)
        return JSONResponse({"detail": "the TMS is not available", "code": exc.code}, 503)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, exc: RequestValidationError):
        # The default handler repeats the input, which could hold a key or an address.
        return JSONResponse({"detail": [{"loc": e["loc"], "type": e["type"]} for e in exc.errors()]}, 422)

    @app.get("/healthz")
    async def health():
        app.state.services.db.one("SELECT 1")
        return {"status": "ok"}

    if settings.enable_eval_hooks:
        app.include_router(eval_hooks)
    return app


app = create_app()
