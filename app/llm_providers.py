"""One adapter for each LLM provider. Nothing outside this file knows their formats.

An adapter turns (instructions, content, JSON schema) into a request, and the response into
text and token counts. It knows nothing about parcels, states or rules. To add a provider,
write an adapter, add it to PROVIDERS and to RESQ_LLM_PROVIDER in app/config.py.
"""

import base64
from dataclasses import dataclass
from typing import Protocol

import httpx


class UnusableAnswer(ValueError):
    """The provider answered, but stopped early, declined, or sent no text."""


@dataclass(frozen=True)
class Answer:
    text: str
    tokens_in: int
    tokens_out: int  # includes thinking, which providers bill as output


@dataclass(frozen=True)
class Audio:
    mime_type: str
    data: bytes


class Provider(Protocol):
    default_url: str
    hears: bool  # accepts a recording

    def request(self, base: str, model: str, key: str, effort: str, system: str, content: str,
                schema: dict | None, audio: Audio | None = None) -> tuple[str, dict, dict]:
        """URL, headers and JSON body."""

    def read(self, body: dict) -> Answer: ...


class OpenAICompatible:
    """Chat completions, as offered by many hosts. JSON is asked for in the instructions only,
    because these hosts differ in how they enforce a schema."""

    default_url = ""
    hears = False

    def request(self, base, model, key, effort, system, content, schema, audio=None):
        return f"{base}/chat/completions", {"Authorization": f"Bearer {key}"}, {
            "model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}

    def read(self, body):
        usage = body.get("usage") or {}
        return _answer(body["choices"][0]["message"]["content"], usage.get("prompt_tokens"), usage.get("completion_tokens"))


class Gemini:
    default_url = "https://generativelanguage.googleapis.com/v1beta"
    hears = True

    def request(self, base, model, key, effort, system, content, schema, audio=None):
        config: dict = {"thinkingConfig": {"thinkingLevel": effort}}
        if schema:
            config["responseFormat"] = {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}
        parts = [{"text": content}]
        if audio:
            parts.insert(0, {"inlineData": {"mimeType": audio.mime_type, "data": base64.b64encode(audio.data).decode()}})
        # The key goes in a header, so that it never appears in a URL or an error message.
        return f"{base}/models/{model}:generateContent", {"x-goog-api-key": key}, {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}], "generationConfig": config}

    def read(self, body):
        candidate = (body.get("candidates") or [{}])[0]
        if candidate.get("finishReason") != "STOP":
            raise UnusableAnswer(str(candidate.get("finishReason") or "BLOCKED"))
        text = "".join(p.get("text", "") for p in candidate["content"]["parts"] if not p.get("thought"))
        usage = body.get("usageMetadata") or {}
        return _answer(text, usage.get("promptTokenCount"),
                       (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0))


class Anthropic:
    default_url = "https://api.anthropic.com/v1"
    hears = False
    max_tokens = 2048  # thinking counts towards this, so leave room

    def request(self, base, model, key, effort, system, content, schema, audio=None):
        output: dict = {"effort": effort}
        if schema:
            output["format"] = {"type": "json_schema", "schema": schema}
        return f"{base}/messages", {"x-api-key": key, "anthropic-version": "2026-10-21"}, {
            "model": model, "max_tokens": self.max_tokens, "system": system,
            "messages": [{"role": "user", "content": content}], "output_config": output}

    def read(self, body):
        if body.get("stop_reason") != "end_turn":
            raise UnusableAnswer(str(body.get("stop_reason")))
        text = "".join(block["text"] for block in body["content"] if block["type"] == "text")
        usage = body.get("usage") or {}
        return _answer(text, usage.get("input_tokens"), usage.get("output_tokens"))


def _answer(text, tokens_in, tokens_out) -> Answer:
    if not isinstance(text, str) or not text.strip():
        raise UnusableAnswer("EMPTY")
    return Answer(text, int(tokens_in or 0), int(tokens_out or 0))


PROVIDERS: dict[str, Provider] = {"openai-compatible": OpenAICompatible(), "gemini": Gemini(), "anthropic": Anthropic()}


async def ask(http: httpx.AsyncClient, provider: str, *, model: str, key: str, system: str, content: str,
              schema: dict | None = None, base_url: str = "", effort: str = "low",
              audio: Audio | None = None, timeout: float | None = None) -> Answer:
    """One request. Raises httpx.HTTPError, or ValueError and its kin for an unusable answer."""
    adapter = PROVIDERS[provider]
    if audio and not adapter.hears:
        raise UnusableAnswer("NO_AUDIO")
    url, headers, body = adapter.request((base_url or adapter.default_url).rstrip("/"), model, key, effort, system,
                                         content, schema, audio)
    limit = {"timeout": timeout} if timeout else {}  # otherwise the client's own
    response = await http.post(url, headers=headers, json=body, **limit)
    response.raise_for_status()
    try:
        return adapter.read(response.json())
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise UnusableAnswer(type(exc).__name__) from None
