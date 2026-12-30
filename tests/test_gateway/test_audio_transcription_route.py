from __future__ import annotations

from dataclasses import dataclass

import structlog
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agentos.gateway.audio_transcription import register_audio_transcription_routes
from agentos.gateway.config import GatewayConfig
from agentos.provider.audio import ElevenLabsSpeechToTextResult


@dataclass
class _CapturedRequest:
    audio_bytes: bytes
    filename: str
    mime_type: str
    model_id: str


class _FakeProvider:
    def __init__(self) -> None:
        self.requests: list[_CapturedRequest] = []

    async def transcribe_audio(self, request):
        self.requests.append(
            _CapturedRequest(
                audio_bytes=request.audio_bytes,
                filename=request.filename,
                mime_type=request.mime_type,
                model_id=request.model_id,
            )
        )
        return ElevenLabsSpeechToTextResult(
            text="请帮我生成语音",
            provider="elevenlabs",
            model=request.model_id,
            language_code="zh",
            language_probability=0.96,
        )


def _client(fake: _FakeProvider) -> TestClient:
    app = Starlette()
    config = GatewayConfig()
    config.auth.mode = "token"
    config.auth.token = "token-123"
    config.audio.enabled = True
    register_audio_transcription_routes(app, config=config, provider_factory=lambda _cfg: fake)
    return TestClient(app)


def test_audio_transcription_route_requires_token_header() -> None:
    fake = _FakeProvider()
    client = _client(fake)

    response = client.post(
        "/api/audio/transcribe",
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 401
    assert fake.requests == []


def test_audio_transcription_route_rejects_wrong_token() -> None:
    fake = _FakeProvider()
    client = _client(fake)

    response = client.post(
        "/api/audio/transcribe",
        headers={"Authorization": "Bearer nope"},
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 401
    assert fake.requests == []


def test_audio_transcription_route_transcribes_multipart_audio() -> None:
    fake = _FakeProvider()
    client = _client(fake)

    response = client.post(
        "/api/audio/transcribe",
        headers={"Authorization": "Bearer token-123"},
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 200
    assert response.json() == {
        "text": "请帮我生成语音",
        "provider": "elevenlabs",
        "model": "scribe_v2",
        "language_code": "zh",
        "language_probability": 0.96,
    }
    assert fake.requests == [
        _CapturedRequest(
            audio_bytes=b"spoken",
            filename="voice.webm",
            mime_type="audio/webm",
            model_id="scribe_v2",
        )
    ]


# --- AgentOS speech service: selected by AGENTOS_API_KEY ---------------------


class _FakeAgentOSProvider:
    def __init__(self, error: Exception | None = None) -> None:
        self.keys: list[str] = []
        self.requests: list[_CapturedRequest] = []
        self._error = error

    def factory(self, api_key: str) -> _FakeAgentOSProvider:
        self.keys.append(api_key)
        return self

    async def transcribe_audio(self, request):
        self.requests.append(
            _CapturedRequest(
                audio_bytes=request.audio_bytes,
                filename=request.filename,
                mime_type=request.mime_type,
                model_id=request.model_id,
            )
        )
        if self._error is not None:
            raise self._error
        return ElevenLabsSpeechToTextResult(
            text="hello from the microphone",
            provider="agentos",
            model="whisper-large-v3-turbo",
            language_code="en",
        )


def _agentos_client(
    agentos: _FakeAgentOSProvider, fake: _FakeProvider, *, audio_enabled: bool = False
) -> TestClient:
    app = Starlette()
    config = GatewayConfig()
    config.auth.mode = "token"
    config.auth.token = "token-123"
    config.audio.enabled = audio_enabled
    register_audio_transcription_routes(
        app,
        config=config,
        provider_factory=lambda _cfg: fake,
        agentos_provider_factory=agentos.factory,
    )
    return TestClient(app)


_AUTH = {"Authorization": "Bearer token-123"}


def test_transcription_status_requires_auth() -> None:
    client = _agentos_client(_FakeAgentOSProvider(), _FakeProvider())

    assert client.get("/api/audio/transcribe").status_code == 401


def test_transcription_status_reports_no_provider_by_default() -> None:
    client = _agentos_client(_FakeAgentOSProvider(), _FakeProvider())

    response = client.get("/api/audio/transcribe", headers=_AUTH)

    assert response.status_code == 200
    assert response.json() == {"available": False, "provider": None}


def test_transcription_status_reports_the_configured_audio_provider() -> None:
    client = _agentos_client(_FakeAgentOSProvider(), _FakeProvider(), audio_enabled=True)

    response = client.get("/api/audio/transcribe", headers=_AUTH)

    assert response.json() == {"available": True, "provider": "elevenlabs"}


def test_transcription_status_reports_agentos_when_the_key_is_set(monkeypatch) -> None:
    monkeypatch.setenv("AGENTOS_API_KEY", "aos_test")
    client = _agentos_client(_FakeAgentOSProvider(), _FakeProvider(), audio_enabled=True)

    response = client.get("/api/audio/transcribe", headers=_AUTH)

    assert response.json() == {"available": True, "provider": "agentos"}
    assert "aos_test" not in response.text


def test_transcription_uses_agentos_when_the_key_is_set(monkeypatch) -> None:
    # The key alone is enough: audio.enabled stays off, and the configured
    # audio provider is never asked.
    monkeypatch.setenv("AGENTOS_API_KEY", "  aos_test  ")
    agentos = _FakeAgentOSProvider()
    fake = _FakeProvider()
    client = _agentos_client(agentos, fake)

    response = client.post(
        "/api/audio/transcribe",
        headers=_AUTH,
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 200
    assert response.json() == {
        "text": "hello from the microphone",
        "provider": "agentos",
        "model": "whisper-large-v3-turbo",
        "language_code": "en",
    }
    assert agentos.keys == ["aos_test"]
    assert agentos.requests[0].audio_bytes == b"spoken"
    assert agentos.requests[0].mime_type == "audio/webm"
    assert fake.requests == []


def test_transcription_logs_where_the_time_went_and_not_the_text(monkeypatch) -> None:
    monkeypatch.setenv("AGENTOS_API_KEY", "aos_test")
    client = _agentos_client(_FakeAgentOSProvider(), _FakeProvider())

    with structlog.testing.capture_logs() as captured:
        response = client.post(
            "/api/audio/transcribe",
            headers=_AUTH,
            files={"file": ("voice.webm", b"spoken", "audio/webm")},
        )

    assert response.status_code == 200
    [entry] = [e for e in captured if e["event"] == "audio.transcribed"]
    assert entry["provider"] == "agentos"
    assert entry["bytes"] == len(b"spoken")
    for field in ("upload_ms", "provider_ms", "total_ms"):
        assert isinstance(entry[field], int) and entry[field] >= 0
    assert "hello from the microphone" not in str(entry)
    assert "aos_test" not in str(entry)


def test_transcription_without_the_key_still_needs_audio_enabled() -> None:
    agentos = _FakeAgentOSProvider()
    client = _agentos_client(agentos, _FakeProvider())

    response = client.post(
        "/api/audio/transcribe",
        headers=_AUTH,
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 503
    assert agentos.requests == []


def test_transcription_passes_on_a_refusal_the_caller_can_fix(monkeypatch) -> None:
    from agentos.provider.agentos_speech import AgentOSSpeechError

    monkeypatch.setenv("AGENTOS_API_KEY", "aos_test")
    agentos = _FakeAgentOSProvider(
        AgentOSSpeechError(
            "AgentOS Connect balance is too low for speech to text",
            status_code=402,
            code="insufficient_balance",
        )
    )
    client = _agentos_client(agentos, _FakeProvider())

    response = client.post(
        "/api/audio/transcribe",
        headers=_AUTH,
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 402
    assert response.json() == {
        "error": "AgentOS Connect balance is too low for speech to text",
        "code": "INSUFFICIENT_BALANCE",
    }
    assert "aos_test" not in response.text


def test_transcription_hides_an_upstream_failure_behind_502(monkeypatch) -> None:
    from agentos.provider.agentos_speech import AgentOSSpeechError

    monkeypatch.setenv("AGENTOS_API_KEY", "aos_test")
    agentos = _FakeAgentOSProvider(
        AgentOSSpeechError("Speech to text failed with HTTP 503", status_code=503)
    )
    client = _agentos_client(agentos, _FakeProvider())

    response = client.post(
        "/api/audio/transcribe",
        headers=_AUTH,
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 502
    assert response.json()["code"] == "PROVIDER_ERROR"


def test_transcription_says_when_speech_is_switched_off_for_the_key(monkeypatch) -> None:
    # The owner of the key can fix this in Connect, so it must not turn into
    # an anonymous 502.
    from agentos.provider.agentos_speech import AgentOSSpeechError

    monkeypatch.setenv("AGENTOS_API_KEY", "aos_test")
    agentos = _FakeAgentOSProvider(
        AgentOSSpeechError(
            "Speech is switched off for this AgentOS Connect API key",
            status_code=403,
            code="service_disabled",
        )
    )
    client = _agentos_client(agentos, _FakeProvider())

    response = client.post(
        "/api/audio/transcribe",
        headers=_AUTH,
        files={"file": ("voice.webm", b"spoken", "audio/webm")},
    )

    assert response.status_code == 403
    assert response.json() == {
        "error": "Speech is switched off for this AgentOS Connect API key",
        "code": "SERVICE_DISABLED",
    }
