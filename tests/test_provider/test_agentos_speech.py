"""The AgentOS speech provider, against a fake transport: no network."""

from __future__ import annotations

import httpx
import pytest

from agentos.provider.agentos_speech import (
    AgentOSSpeechError,
    AgentOSSpeechProvider,
    agentos_api_key,
)
from agentos.provider.audio import ElevenLabsSpeechToTextRequest

_KEY = "aos_" + "ab" * 24


def _request(**overrides) -> ElevenLabsSpeechToTextRequest:
    values = {"audio_bytes": b"spoken", "filename": "voice.webm", "mime_type": "audio/webm"}
    values.update(overrides)
    return ElevenLabsSpeechToTextRequest(**values)


def _provider(handler) -> AgentOSSpeechProvider:
    return AgentOSSpeechProvider(api_key=_KEY, transport=httpx.MockTransport(handler))


def test_agentos_api_key_reads_and_trims_the_environment(monkeypatch) -> None:
    monkeypatch.delenv("AGENTOS_API_KEY", raising=False)
    assert agentos_api_key() == ""
    monkeypatch.setenv("AGENTOS_API_KEY", f"  {_KEY}\n")
    assert agentos_api_key() == _KEY


async def test_transcribe_sends_the_audio_as_the_body_with_the_key_as_bearer() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "hello", "language": "en", "durationSeconds": 2})

    result = await _provider(handler).transcribe_audio(_request(language_code="en"))

    assert result.text == "hello"
    assert result.provider == "agentos"
    assert result.model == "whisper-large-v3-turbo"
    assert result.language_code == "en"
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://speech.useagentos.dev/v1/transcribe?language=en"
    assert request.headers["authorization"] == f"Bearer {_KEY}"
    assert request.headers["content-type"] == "audio/webm"
    assert request.content == b"spoken"


async def test_transcribe_without_a_language_sends_no_query() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": ""})

    result = await _provider(handler).transcribe_audio(_request())

    assert result.text == ""
    assert str(seen[0].url) == "https://speech.useagentos.dev/v1/transcribe"


@pytest.mark.parametrize(
    ("status", "code", "fragment"),
    [
        (401, "invalid_api_key", "unknown or revoked"),
        (402, "insufficient_balance", "balance is too low"),
        (403, "service_disabled", "switched off for this"),
        (413, "audio_too_large", "too large"),
    ],
)
async def test_transcribe_names_what_the_caller_can_fix(
    status: int, code: str, fragment: str
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": code, "message": "upstream words"}})

    with pytest.raises(AgentOSSpeechError) as raised:
        await _provider(handler).transcribe_audio(_request())

    assert raised.value.status_code == status
    assert raised.value.code == code
    assert fragment in str(raised.value)
    # Our own wording, never the upstream body and never the key.
    assert "upstream words" not in str(raised.value)
    assert _KEY not in str(raised.value)


async def test_transcribe_reports_an_unexplained_failure_by_status() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="<html>down</html>")

    with pytest.raises(AgentOSSpeechError) as raised:
        await _provider(handler).transcribe_audio(_request())

    assert raised.value.status_code == 503
    assert raised.value.code is None
    assert str(raised.value) == "Speech to text failed with HTTP 503"


async def test_transcribe_rejects_a_reply_without_text() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"language": "en"})

    with pytest.raises(RuntimeError, match="no text"):
        await _provider(handler).transcribe_audio(_request())


async def test_transcribe_without_a_key_never_dials() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("must not be called")

    provider = AgentOSSpeechProvider(api_key="", transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="AGENTOS_API_KEY is not set"):
        await provider.transcribe_audio(_request())
