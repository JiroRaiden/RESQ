"""Each provider's format, checked against its documentation. No real provider is called."""

import json

import httpx
import pytest

from app.config import Settings
from app.llm import SCHEMA, Proposal
from app.llm_providers import PROVIDERS, UnusableAnswer, ask
from app.nlu import understand
from tests.conftest import TODAY

ANSWER = '{"intent": "reschedule", "language": "en", "delivery_date": "2026-12-24", "slot": "evening"}'
GOOD = {
    "openai-compatible": {"choices": [{"message": {"content": ANSWER}}], "usage": {"prompt_tokens": 900, "completion_tokens": 60}},
    "gemini": {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "hm", "thought": True}, {"text": ANSWER}]}}],
               "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 40, "thoughtsTokenCount": 20}},
    "anthropic": {"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": ANSWER}],
                  "usage": {"input_tokens": 900, "output_tokens": 60}},
}
UNUSABLE = {
    "openai-compatible": [{"choices": []}, {"choices": [{"message": {"content": None}}]}, {}],
    "gemini": [{"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": ANSWER}]}}]},
               {"promptFeedback": {"blockReason": "SAFETY"}}, {"candidates": [{"finishReason": "STOP"}]}, []],
    "anthropic": [{"stop_reason": reason, "content": [{"type": "text", "text": ANSWER}]}
                  for reason in ("max_tokens", "refusal", "schema_enforcement_failed")] + [{"stop_reason": "end_turn"}],
}
KEY_HEADER = {"openai-compatible": ("authorization", "Bearer secret-key"), "gemini": ("x-goog-api-key", "secret-key"),
              "anthropic": ("x-api-key", "secret-key")}


@pytest.fixture
def seen():
    return []


def connect(seen, body, status=200):
    def handle(request):
        seen.append(request)
        return httpx.Response(status, json=body)
    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


def call(http, provider, **options):
    return ask(http, provider, model="the-model", key="secret-key", system="rules", content="message", schema=SCHEMA,
               base_url="http://llm/v1" if provider == "openai-compatible" else "", **options)


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_same_question_and_same_answer_for_every_provider(seen, provider):
    answer = await call(connect(seen, GOOD[provider]), provider)
    assert Proposal.read(answer.text).slot == "evening" and (answer.tokens_in, answer.tokens_out) == (900, 60)
    header, value = KEY_HEADER[provider]
    assert seen[0].headers[header] == value
    assert "secret-key" not in str(seen[0].url) and "secret-key" not in seen[0].content.decode()


async def test_gemini_request(seen):
    await call(connect(seen, GOOD["gemini"]), "gemini")
    assert str(seen[0].url) == "https://generativelanguage.googleapis.com/v1beta/models/the-model:generateContent"
    config = json.loads(seen[0].content)["generationConfig"]
    assert config == {"thinkingConfig": {"thinkingLevel": "low"},
                      "responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": SCHEMA}}}


async def test_anthropic_request(seen):
    await call(connect(seen, GOOD["anthropic"]), "anthropic", effort="medium")
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.anthropic.com/v1/messages" and seen[0].headers["anthropic-version"] == "2026-10-21"
    assert body["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}}
    assert not {"temperature", "top_p", "top_k"} & set(body)  # refused by this API version


@pytest.mark.parametrize("provider,body", [(p, b) for p, bodies in UNUSABLE.items() for b in bodies])
async def test_incomplete_answers_are_not_used(seen, provider, body):
    with pytest.raises(UnusableAnswer):
        await call(connect(seen, body), provider)


@pytest.mark.parametrize("settings,enabled", [
    ({}, False), ({"llm_provider": "gemini", "llm_model": "m"}, False), ({"llm_provider": "gemini", "llm_model": "m", "llm_api_key": "k"}, True),
    ({"llm_model": "m", "llm_api_key": "k"}, False), ({"llm_model": "m", "llm_api_key": "k", "llm_base_url": "http://x"}, True)])
def test_when_the_llm_is_on(settings, enabled):
    assert Settings(_env_file=None, **settings).llm_enabled is enabled


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("status", [200, 429, 500])
async def test_changing_the_provider_changes_settings_only(rig, tms, seen, provider, status):
    """The same conversation, state machine and rules, whichever provider answers or fails."""
    rig.settings = rig.settings.model_copy(update={"llm_provider": provider, "llm_model": "m", "llm_api_key": "secret-key",
                                                   "llm_base_url": "http://llm/v1"})
    rig.llm_transport = httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(status, json=GOOD[provider]))[1])
    rig.start()
    awb, _ = await rig.open()
    text = "once it gets dark, one sleep from now"
    assert "unclear" in understand(text, TODAY).intents
    reply = await rig.say(text)
    assert len(seen) == 1 and tms.writes() == 0
    if status == 200:
        assert "Thursday, 24 December, evening" in reply
        await rig.say("yes")
        assert tms.bookings(awb) == 1
