"""Voice call for customers who stay silent after the one reminder. Off by default.

The simulator never contacts a phone and says so in every record. Twilio and Exotel
place real calls and are used only when all their settings are present.
"""

import base64
import hashlib
import hmac
import logging
from dataclasses import dataclass
from xml.sax.saxutils import escape, quoteattr

import httpx

from app.config import Settings

log = logging.getLogger("resq.voice")

# Voices from Twilio's list for <Say>. Hinglish is read by the Hindi voice.
TWILIO_VOICES = {"en": ("en-IN", "Google.en-IN-Standard-A"), "hi": ("hi-IN", "Google.hi-IN-Standard-A"),
                 "hinglish": ("hi-IN", "Google.hi-IN-Standard-A"), "ta": ("ta-IN", "Google.ta-IN-Standard-C")}


@dataclass(frozen=True)
class CallResult:
    status: str  # PLACED, SIMULATED, FAILED (no call was made) or UNKNOWN (it may have been)
    reference: str | None = None


def _e164(phone: str) -> str:
    digits = "".join(c for c in phone if c.isdigit())
    return f"+91{digits}" if len(digits) == 10 else f"+{digits}"


class VoiceFallback:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._settings = settings
        self._http = httpx.AsyncClient(timeout=10, transport=transport)

    @property
    def enabled(self) -> bool:
        return self._settings.voice_enabled and (self.simulated or self._configured)

    @property
    def simulated(self) -> bool:
        return self._settings.voice_provider == "simulator"

    @property
    def provider(self) -> str:
        return self._settings.voice_provider

    @property
    def takes_keys(self) -> bool:
        """Exotel plays its own call flow, so it cannot use our spoken menu."""
        return self.simulated or (self.provider == "twilio" and self._settings.public_url.startswith("https://"))

    @property
    def _configured(self) -> bool:
        s = self._settings
        common = s.voice_from and s.voice_account and s.voice_token
        return bool(common and (self.provider == "twilio" or (s.voice_key and s.voice_exotel_app)))

    async def call(self, call_id: str, phone: str, script: str, language: str) -> CallResult:
        """Place one call. Never retried: a lost answer may mean the phone already rang."""
        if self.simulated:
            return CallResult("SIMULATED", f"simulated-{call_id[:8]}")
        url, auth, form = (self._twilio if self.provider == "twilio" else self._exotel)(call_id, phone, script, language)
        try:
            response = await self._http.post(url, data=form, auth=auth)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return CallResult("FAILED")
        except httpx.HTTPError as exc:
            log.error("voice call result unknown error=%s", type(exc).__name__)
            return CallResult("UNKNOWN")
        if response.status_code >= 500:
            return CallResult("UNKNOWN")
        if response.status_code >= 400:
            log.error("voice call refused status=%s", response.status_code)
            return CallResult("FAILED")
        try:
            body = response.json()
            reference = body["sid"] if self.provider == "twilio" else body["Call"]["Sid"]
        except (ValueError, KeyError, TypeError):
            return CallResult("UNKNOWN")
        return CallResult("PLACED", str(reference))

    def _twilio(self, call_id, phone, script, language):
        s = self._settings
        base = s.voice_api_base or "https://api.twilio.com"
        locale, voice = TWILIO_VOICES[language]
        say = f"<Say language={quoteattr(locale)} voice={quoteattr(voice)}>{escape(script)}</Say>"
        if self.takes_keys:
            say = f'<Gather numDigits="1" timeout="6" action={quoteattr(self.webhook_url(call_id))}>{say}</Gather>'
        return (f"{base}/2010-04-01/Accounts/{s.voice_account}/Calls.json", (s.voice_account, s.voice_token),
                {"To": _e164(phone), "From": s.voice_from, "Twiml": f"<Response>{say}</Response>"})

    def _exotel(self, call_id, phone, script, language):
        s = self._settings
        base = s.voice_api_base or "https://api.exotel.com"
        return (f"{base}/v1/Accounts/{s.voice_account}/Calls/connect.json", (s.voice_key, s.voice_token),
                {"From": _e164(phone), "CallerId": s.voice_from, "CallType": "trans", "CustomField": call_id,
                 "Url": f"http://my.exotel.com/{s.voice_account}/exoml/start_voice/{s.voice_exotel_app}"})

    def webhook_url(self, call_id: str) -> str:
        return f"{self._settings.public_url.rstrip('/')}/api/voice/twilio/{call_id}"

    def signature_ok(self, call_id: str, form: dict[str, str], signature: str) -> bool:
        """Twilio signs the URL followed by the sorted form fields."""
        if self.provider != "twilio" or not self._settings.voice_token:
            return False
        signed = self.webhook_url(call_id) + "".join(k + form[k] for k in sorted(form))
        expected = base64.b64encode(hmac.new(self._settings.voice_token.encode(), signed.encode(), hashlib.sha1).digest())
        return hmac.compare_digest(expected, signature.encode())

    async def aclose(self) -> None:
        await self._http.aclose()
