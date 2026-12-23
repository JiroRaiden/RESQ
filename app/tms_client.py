"""The only module that talks to the TMS.

The rate limiter is LOCAL TO ONE PROCESS. It is shared by every client in the
process that uses the same API key, but it does not coordinate several processes
or servers. RESQ therefore runs as a single process.
"""

import asyncio
import heapq
import itertools
import logging
import random
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import IntEnum

import httpx

log = logging.getLogger("resq.tms")
# These libraries log full URLs, and a pincode lookup has the pincode in its URL.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

RETRYABLE = frozenset({429, 500, 502, 503, 504})
# The request was never handed to the server, so repeating it is safe.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
MAX_PAGE_SIZE = 50
MAX_PAGES = 10_000


class Priority(IntEnum):
    WRITE = 0
    CUSTOMER = 1
    POLL = 2


class TMSError(Exception):
    """Messages carry a code and route only, never customer data."""

    def __init__(self, code: str, status: int | None = None):
        super().__init__(f"{code} (HTTP {status})" if status else code)
        self.code = code
        self.status = status


class TMSUnavailable(TMSError):
    """Retries were used up. For a write this means it was NOT processed."""


class TMSRejected(TMSError):
    """The TMS refused the request with a 4xx."""


class TMSAmbiguousWrite(TMSError):
    """The write may or may not have been processed."""


class SlidingWindowLimiter:
    """At most `limit` calls in any `window` seconds. Lower priority value goes first."""

    def __init__(self, limit: int, window: float = 60.0,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable = asyncio.sleep):
        self.limit, self.window = limit, window
        self._clock, self._sleep = clock, sleep
        self._sent: deque[float] = deque()
        self._waiting: list[tuple[int, int, asyncio.Future]] = []
        self._order = itertools.count()
        self._paused_until = 0.0
        self._dispatcher: asyncio.Task | None = None

    async def acquire(self, priority: Priority = Priority.CUSTOMER) -> None:
        future = asyncio.get_running_loop().create_future()
        heapq.heappush(self._waiting, (priority, next(self._order), future))
        if self._dispatcher is None or self._dispatcher.done():
            self._dispatcher = asyncio.create_task(self._dispatch())
        await future

    def pause(self, seconds: float) -> None:
        """Hold every caller back after the TMS reports a 429."""
        self._paused_until = max(self._paused_until, self._clock() + seconds)

    def _delay(self) -> float:
        now = self._clock()
        while self._sent and now - self._sent[0] >= self.window:
            self._sent.popleft()
        wait = self._paused_until - now
        if len(self._sent) >= self.limit:
            wait = max(wait, self._sent[0] + self.window - now)
        return wait

    async def _dispatch(self) -> None:
        while self._waiting:
            wait = self._delay()
            if wait > 0:
                # Short steps let a new high-priority caller or pause take effect.
                await self._sleep(min(wait, 0.25))
                continue
            _, _, future = heapq.heappop(self._waiting)
            if not future.done():
                self._sent.append(self._clock())
                future.set_result(None)


@dataclass(frozen=True)
class WriteResponse:
    body: dict
    replayed: bool


@dataclass
class _Cache:
    ttl: float
    clock: Callable[[], float]
    values: dict[str, tuple[float, dict]] = field(default_factory=dict)
    generation: dict[str, int] = field(default_factory=dict)

    def get(self, awb: str) -> dict | None:
        entry = self.values.get(awb)
        if entry and entry[0] > self.clock():
            return entry[1]
        self.values.pop(awb, None)
        return None

    def put(self, awb: str, value: dict, generation: int) -> None:
        # A read that started before a write must not refill the cache after it.
        if generation == self.generation.get(awb, 0):
            self.values[awb] = (self.clock() + self.ttl, value)

    def invalidate(self, awb: str) -> None:
        self.generation[awb] = self.generation.get(awb, 0) + 1
        self.values.pop(awb, None)


def retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _segment(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise TMSRejected("INVALID_IDENTIFIER")
    return value


class TMSClient:
    def __init__(self, base_url: str, api_key: str, limiter: SlidingWindowLimiter, *,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 12.0,
                 max_attempts: int = 5, backoff_base: float = 0.5, backoff_cap: float = 8.0,
                 cache_ttl: float = 20.0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable = asyncio.sleep):
        self._http = httpx.AsyncClient(
            base_url=base_url, transport=transport, timeout=timeout, follow_redirects=False,
            headers={"Authorization": f"Bearer {api_key}"})
        self._limiter = limiter
        self._max_attempts = max_attempts
        self._base, self._cap = backoff_base, backoff_cap
        self._sleep = sleep
        self._cache = _Cache(cache_ttl, clock)

    async def aclose(self) -> None:
        await self._http.aclose()

    def _backoff(self, attempt: int) -> float:
        ceiling = min(self._cap, self._base * 2 ** (attempt - 1))
        return random.uniform(ceiling / 2, ceiling)

    @staticmethod
    def _error_code(response: httpx.Response) -> str:
        try:
            code = response.json()["error"]["code"]
        except (ValueError, KeyError, TypeError):
            return f"HTTP_{response.status_code}"
        return code if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,40}", code) \
            else f"HTTP_{response.status_code}"

    async def _wait_after(self, response: httpx.Response | None, attempt: int) -> None:
        delay = self._backoff(attempt)
        if response is not None:
            asked = retry_after_seconds(response.headers.get("retry-after"))
            if response.status_code == 429:
                self._limiter.pause(asked if asked is not None else delay)
                return
            if asked is not None:
                delay = max(delay, asked)
        await self._sleep(delay)

    async def _get(self, path: str, params: dict | None = None,
                   priority: Priority = Priority.CUSTOMER) -> dict:
        code, status = "TMS_UNREACHABLE", None
        for attempt in range(1, self._max_attempts + 1):
            await self._limiter.acquire(priority)
            response = None
            try:
                response = await self._http.get(path, params=params)
            except httpx.TransportError as exc:
                code, status = type(exc).__name__, None
            else:
                if response.status_code == 200:
                    try:
                        body = response.json()
                    except ValueError:
                        body = None
                    if isinstance(body, dict):
                        return body
                    code, status = "INVALID_RESPONSE", 200
                elif response.status_code in RETRYABLE:
                    code, status = self._error_code(response), response.status_code
                else:
                    raise TMSRejected(self._error_code(response), response.status_code)
            log.warning("tms read retry attempt=%d code=%s", attempt, code)
            if attempt < self._max_attempts:
                await self._wait_after(response, attempt)
        raise TMSUnavailable(code, status)

    # Reads

    async def list_ndrs(self, page: int, *, status: str = "open") -> dict:
        body = await self._get("/v1/ndr", {"status": status, "page": page,
                                           "per_page": MAX_PAGE_SIZE}, Priority.POLL)
        if not isinstance(body.get("data"), list):
            raise TMSUnavailable("INVALID_RESPONSE", 200)
        return body

    async def iter_ndrs(self, *, status: str = "open", start_page: int = 1) -> AsyncIterator[dict]:
        """Follow `next_page` until it is null or missing.

        An error on any page is raised, never treated as the end of the list. Closing
        an NDR moves later rows forward, so ingestion scans backwards instead.
        """
        page: int | None = start_page
        for _ in range(MAX_PAGES):
            body = await self.list_ndrs(page, status=status)
            for row in body["data"]:
                yield row
            following = body.get("next_page")
            if following is None:
                return
            if not isinstance(following, int) or following <= page:
                raise TMSUnavailable("INVALID_PAGINATION", 200)
            page = following
        raise TMSUnavailable("TOO_MANY_PAGES", 200)

    async def get_ndr(self, awb: str) -> dict | None:
        body = await self._get("/v1/ndr", {"awb": _segment(awb)})
        return next((row for row in body.get("data") or [] if row.get("awb") == awb), None)

    async def get_shipment(self, awb: str, *, fresh: bool = False,
                           priority: Priority = Priority.CUSTOMER) -> dict:
        if not fresh and (cached := self._cache.get(awb)) is not None:
            return cached
        generation = self._cache.generation.get(awb, 0)
        body = await self._get(f"/v1/shipments/{_segment(awb)}", priority=priority)
        if body.get("awb") != awb:
            raise TMSUnavailable("INVALID_RESPONSE", 200)
        self._cache.put(awb, body, generation)
        return body

    async def get_pincode(self, pincode: str) -> dict:
        return await self._get(f"/v1/pincodes/{_segment(pincode)}")

    # Writes

    async def write(self, awb: str, action: str, payload: dict, idempotency_key: str,
                    before_send: Callable[[], None] | None = None) -> WriteResponse:
        """Send one business write.

        Repeats itself only where the TMS certainly did not process the request: a
        429, or a connection that was never made. Every other unclear result raises
        TMSAmbiguousWrite, and the operation journal decides what happens next.
        `before_send` runs once a rate-limit slot is held, just before the request.
        """
        path = f"/v1/shipments/{_segment(awb)}/{_segment(action)}"
        code, status = "TMS_UNREACHABLE", None
        for attempt in range(1, self._max_attempts + 1):
            await self._limiter.acquire(Priority.WRITE)
            if before_send:
                before_send()
            response = None
            try:
                response = await self._http.post(
                    path, json=payload, headers={"Idempotency-Key": idempotency_key})
            except NOT_SENT as exc:
                code, status = type(exc).__name__, None
            except httpx.TransportError as exc:
                raise TMSAmbiguousWrite(type(exc).__name__) from None
            finally:
                self._cache.invalidate(awb)
            if response is not None:
                status = response.status_code
                if status == 200:
                    try:
                        body = response.json()
                    except ValueError:
                        body = None
                    if not isinstance(body, dict):
                        raise TMSAmbiguousWrite("INVALID_RESPONSE", status)
                    return WriteResponse(
                        body, response.headers.get("idempotent-replay", "").lower() == "true")
                code = self._error_code(response)
                if status != 429:
                    if 400 <= status < 500 and status not in (408, 425):
                        raise TMSRejected(code, status)
                    raise TMSAmbiguousWrite(code, status)
            log.warning("tms write not processed attempt=%d code=%s", attempt, code)
            if attempt < self._max_attempts:
                await self._wait_after(response, attempt)
        raise TMSUnavailable(code, status)

    # Sandbox helpers, used by live tests and demonstrations

    async def create_sandbox_ndr(self, reason_code: str, language: str, name: str) -> dict:
        await self._limiter.acquire(Priority.CUSTOMER)
        response = await self._http.post("/v1/sandbox/ndr", json={
            "reason_code": reason_code, "language": language, "customer_name": name})
        if response.status_code != 201:
            raise TMSUnavailable(self._error_code(response), response.status_code)
        return response.json()
