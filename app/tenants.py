"""One TMS client and one rate limiter per API key."""

import httpx

from app.config import Settings
from app.crypto import Cipher
from app.db import Database, utcnow
from app.tms_client import SlidingWindowLimiter, TMSClient, TMSUnavailable


class TMSGateway:
    def __init__(self, db: Database, cipher: Cipher, settings: Settings, *,
                 transport: httpx.AsyncBaseTransport | None = None, **client_options):
        self._db, self._cipher, self._settings = db, cipher, settings
        self._transport = transport
        self._options = client_options
        self._clients: dict[str, TMSClient] = {}

    def register(self, api_key: str) -> str:
        tenant_id = self._cipher.tag(api_key)
        with self._db.transaction() as tx:
            tx.execute("INSERT OR IGNORE INTO tms_tenants (id, api_key_enc, created_at)"
                       " VALUES (?,?,?)", (tenant_id, self._cipher.seal(api_key), utcnow()))
        return tenant_id

    async def sandbox_key(self) -> str:
        """Create a free sandbox account. Only the sandbox offers this route."""
        async with httpx.AsyncClient(transport=self._transport, timeout=self._settings.tms_timeout_s) as http:
            response = await http.post(f"{self._settings.tms_base_url}/v1/sandbox/tenants", json={"name": "resq-console"})
        if response.status_code not in (200, 201):
            raise TMSUnavailable("SANDBOX_SIGN_UP_FAILED", response.status_code)
        return response.json()["api_key"]

    def client(self, tenant_id: str) -> TMSClient:
        if tenant_id not in self._clients:
            row = self._db.one("SELECT api_key_enc FROM tms_tenants WHERE id=?", (tenant_id,))
            if row is None:
                raise KeyError("unknown tenant")
            s = self._settings
            self._clients[tenant_id] = TMSClient(
                s.tms_base_url, self._cipher.open(row["api_key_enc"]),
                SlidingWindowLimiter(s.tms_rate_limit, s.tms_rate_window_s),
                transport=self._transport, timeout=s.tms_timeout_s,
                max_attempts=s.tms_max_attempts, backoff_base=s.tms_backoff_base_s,
                backoff_cap=s.tms_backoff_cap_s, cache_ttl=s.tms_cache_ttl_s, **self._options)
        return self._clients[tenant_id]

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
