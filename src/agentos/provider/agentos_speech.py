"""AgentOS speech service: speech to text paid from an AgentOS Connect balance.

The service takes the audio as the request body and an AgentOS Connect API key
as a bearer token. It is selected by setting ``AGENTOS_API_KEY``; no other
configuration is needed.
"""

from __future__ import annotations

import os

import httpx

from agentos.env import trust_env as _trust_env
from agentos.provider.audio import ElevenLabsSpeechToTextRequest, ElevenLabsSpeechToTextResult

AGENTOS_API_KEY_ENV = "AGENTOS_API_KEY"
AGENTOS_SPEECH_BASE_URL = "https://speech.useagentos.dev"
AGENTOS_SPEECH_PROVIDER_ID = "agentos"
AGENTOS_SPEECH_MODEL = "whisper-large-v3-turbo"

# What the service's error codes mean to the person holding the microphone.
_ERROR_MESSAGES = {
    "invalid_api_key": "AGENTOS_API_KEY is unknown or revoked",
    "insufficient_balance": "AgentOS Connect balance is too low for speech to text",
    "service_disabled": "Speech is switched off for this AgentOS Connect API key",
    "audio_too_large": "Recording is too large for speech to text",
}


def agentos_api_key() -> str:
    """The configured AgentOS Connect API key, or an empty string."""
    return os.environ.get(AGENTOS_API_KEY_ENV, "").strip()


class AgentOSSpeechError(RuntimeError):
    """The speech service refused or failed a request."""

    def __init__(self, message: str, *, status_code: int, code: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class AgentOSSpeechProvider:
    """Speech to text through the AgentOS speech service."""

    provider_id = AGENTOS_SPEECH_PROVIDER_ID

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = AGENTOS_SPEECH_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    async def transcribe_audio(
        self, request: ElevenLabsSpeechToTextRequest
    ) -> ElevenLabsSpeechToTextResult:
        if not self._api_key:
            raise RuntimeError(f"{AGENTOS_API_KEY_ENV} is not set")

        params = {"language": request.language_code} if request.language_code else None
        async with httpx.AsyncClient(
            timeout=request.timeout_seconds,
            trust_env=_trust_env(),
            transport=self._transport,
        ) as client:
            response = await client.post(
                f"{self._base_url}/v1/transcribe",
                params=params,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": request.mime_type or "application/octet-stream",
                },
                content=request.audio_bytes,
            )

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if response.status_code >= 400:
            error = payload.get("error") if isinstance(payload, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            code = code if isinstance(code, str) else None
            message = _ERROR_MESSAGES.get(code or "") or (
                f"Speech to text failed with HTTP {response.status_code}"
            )
            raise AgentOSSpeechError(message, status_code=response.status_code, code=code)

        if not isinstance(payload, dict):
            raise RuntimeError("Speech to text provider returned invalid JSON")
        text = payload.get("text")
        if not isinstance(text, str):
            raise RuntimeError("Speech to text provider returned no text")
        language = payload.get("language")
        return ElevenLabsSpeechToTextResult(
            text=text,
            provider=self.provider_id,
            model=AGENTOS_SPEECH_MODEL,
            language_code=language if isinstance(language, str) else None,
            raw=payload,
        )
