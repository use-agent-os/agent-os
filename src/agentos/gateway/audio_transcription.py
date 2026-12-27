"""HTTP routes for microphone transcription.

Two providers can serve it. The AgentOS speech service is used whenever
``AGENTOS_API_KEY`` is set; otherwise the configured audio provider is, when
``audio.enabled`` is on.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from typing import Any, cast

import structlog
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from agentos.gateway.auth import resolve_http_auth
from agentos.gateway.config import GatewayConfig
from agentos.gateway.uploads import (
    _MULTIPART_FRAMING_ALLOWANCE,
    RequestBodyTooLargeError,
    bounded_request,
    declared_content_length,
)
from agentos.provider.agentos_speech import (
    AGENTOS_SPEECH_PROVIDER_ID,
    AgentOSSpeechError,
    AgentOSSpeechProvider,
    agentos_api_key,
)
from agentos.provider.audio import (
    ElevenLabsAudioProductionProvider,
    ElevenLabsSpeechToTextRequest,
    ElevenLabsSpeechToTextResult,
)

log = structlog.get_logger(__name__)

MAX_TRANSCRIPTION_BYTES = 30 * 1024 * 1024
_MAX_TRANSCRIPTION_BYTES = MAX_TRANSCRIPTION_BYTES


def _default_provider_factory(config: GatewayConfig) -> ElevenLabsAudioProductionProvider:
    provider_cfg = config.audio.providers.elevenlabs
    return ElevenLabsAudioProductionProvider(
        api_key=getattr(provider_cfg, "api_key", ""),
        api_key_env=getattr(provider_cfg, "api_key_env", "ELEVENLABS_API_KEY"),
        base_url=getattr(provider_cfg, "base_url", "https://api.elevenlabs.io"),
    )


def _default_agentos_provider_factory(api_key: str) -> AgentOSSpeechProvider:
    return AgentOSSpeechProvider(api_key=api_key)


def transcription_provider_id(config: GatewayConfig) -> str | None:
    """Which provider a transcription would use right now, or None for neither."""
    if agentos_api_key():
        return AGENTOS_SPEECH_PROVIDER_ID
    if getattr(config.audio, "enabled", False):
        return ElevenLabsAudioProductionProvider.provider_id
    return None


async def transcribe_audio_bytes(
    config: GatewayConfig,
    payload: bytes,
    *,
    filename: str = "voice.webm",
    mime_type: str = "audio/webm",
    model_id: str | None = None,
    language_code: str | None = None,
    provider_factory: Callable[[GatewayConfig], Any] = _default_provider_factory,
) -> ElevenLabsSpeechToTextResult:
    """Helper to call speech-to-text using the configured provider."""
    if not getattr(config.audio, "enabled", False):
        raise RuntimeError("Audio transcription is disabled")

    provider_cfg = config.audio.providers.elevenlabs
    actual_model_id = (
        model_id or getattr(provider_cfg, "speech_to_text_model", "scribe_v2") or "scribe_v2"
    )

    provider = cast(ElevenLabsAudioProductionProvider, provider_factory(config))
    return await provider.transcribe_audio(
        ElevenLabsSpeechToTextRequest(
            audio_bytes=payload,
            filename=filename,
            mime_type=mime_type,
            model_id=actual_model_id,
            language_code=language_code or None,
        )
    )


def _transcription_too_large() -> JSONResponse:
    """Build the shared 413 body used by every transcription size guard."""

    return JSONResponse(
        {
            "error": "audio upload exceeds transcription size limit",
            "code": "TOO_LARGE",
        },
        status_code=413,
    )


def register_audio_transcription_routes(
    app: Starlette,
    *,
    config: GatewayConfig,
    provider_factory: Callable[[GatewayConfig], Any] = _default_provider_factory,
    agentos_provider_factory: Callable[[str], Any] = _default_agentos_provider_factory,
) -> None:
    """Register /api/audio/transcribe: GET says who would transcribe, POST does it."""

    def _unauthorized() -> JSONResponse:
        return JSONResponse(
            {
                "error": "Authorization header (Bearer ...) required for /api/audio/transcribe",
                "code": "UNAUTHORIZED",
            },
            status_code=401,
        )

    async def status_handler(request: Request) -> JSONResponse:
        if resolve_http_auth(config, request) is None:
            return _unauthorized()
        provider = transcription_provider_id(config)
        return JSONResponse({"available": provider is not None, "provider": provider})

    async def transcribe_handler(request: Request) -> JSONResponse:
        # Shared admission in every auth mode (see uploads.upload_handler).
        if resolve_http_auth(config, request) is None:
            return _unauthorized()

        started = time.monotonic()
        # Read once: the key decides the provider for the whole request.
        agentos_key = agentos_api_key()
        if not agentos_key and not getattr(config.audio, "enabled", False):
            return JSONResponse(
                {"error": "audio transcription is disabled", "code": "UNAVAILABLE"},
                status_code=503,
            )

        # Bound the body before it is parsed: Starlette spools file parts to
        # disk unbounded, so the size check has to run while the bytes are
        # still arriving rather than after they are all resident.
        stream_budget = _MAX_TRANSCRIPTION_BYTES + _MULTIPART_FRAMING_ALLOWANCE
        declared = declared_content_length(request)
        if declared is not None and declared > stream_budget:
            return _transcription_too_large()

        try:
            form = await bounded_request(request, stream_budget).form()
        except RequestBodyTooLargeError:
            return _transcription_too_large()
        except Exception as exc:
            if config.debug:
                from agentos.redact import redact_sensitive_text

                return JSONResponse(
                    {"error": f"multipart/form-data required: {redact_sensitive_text(str(exc))}"},
                    status_code=400,
                )
            return JSONResponse({"error": "multipart/form-data required"}, status_code=400)

        # Starlette spools the uploaded audio to a SpooledTemporaryFile and
        # nothing closes it for us. Every exit below -- a rejected mime, an
        # empty or oversize upload, a provider failure -- has to release it,
        # or a descriptor and a temp file outlive each transcription request.
        try:
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                return JSONResponse({"error": "missing 'file' multipart field"}, status_code=400)

            filename = getattr(upload, "filename", None) or "voice.webm"
            mime_type = getattr(upload, "content_type", None) or form.get("mime") or "audio/webm"
            if not isinstance(mime_type, str) or not mime_type.startswith(("audio/", "video/")):
                return JSONResponse(
                    {"error": "audio or video upload required", "code": "UNSUPPORTED_MEDIA_TYPE"},
                    status_code=415,
                )

            # One byte past the cap is enough to detect an oversize upload without
            # ever buffering it whole.
            payload = await upload.read(_MAX_TRANSCRIPTION_BYTES + 1)
            if not isinstance(payload, bytes) or len(payload) == 0:
                return JSONResponse({"error": "empty upload"}, status_code=400)
            if len(payload) > _MAX_TRANSCRIPTION_BYTES:
                return _transcription_too_large()

            provider_cfg = config.audio.providers.elevenlabs
            model_id = str(
                form.get("model_id")
                or getattr(provider_cfg, "speech_to_text_model", "scribe_v2")
                or "scribe_v2"
            )
            language_code_value = form.get("language_code")
            language_code = language_code_value if isinstance(language_code_value, str) else None

            provider_started = time.monotonic()
            try:
                if agentos_key:
                    result = await agentos_provider_factory(agentos_key).transcribe_audio(
                        ElevenLabsSpeechToTextRequest(
                            audio_bytes=payload,
                            filename=str(filename),
                            mime_type=mime_type,
                            language_code=language_code or None,
                        )
                    )
                else:
                    result = await transcribe_audio_bytes(
                        config=config,
                        payload=payload,
                        filename=str(filename),
                        mime_type=mime_type,
                        model_id=model_id,
                        language_code=language_code,
                        provider_factory=provider_factory,
                    )
            except AgentOSSpeechError as exc:
                # The key or the balance is the caller's to fix, so say which.
                # The message is one of ours and carries nothing from the key.
                log.warning("audio.transcription_refused", code=exc.code, status=exc.status_code)
                refused = exc.status_code in (401, 402, 403, 413)
                return JSONResponse(
                    {"error": str(exc), "code": (exc.code or "PROVIDER_ERROR").upper()},
                    status_code=exc.status_code if refused else 502,
                )
            except Exception as exc:
                error_id = secrets.token_hex(6)
                log.error(
                    "audio.transcription_failed",
                    error_id=error_id,
                    error=str(exc),
                    exc_info=True,
                )
                from agentos.redact import redact_sensitive_text

                if config.debug:
                    return JSONResponse(
                        {
                            "error": redact_sensitive_text(str(exc)),
                            "code": "PROVIDER_ERROR",
                            "error_id": error_id,
                        },
                        status_code=502,
                    )
                return JSONResponse(
                    {
                        "error": "Audio transcription failed",
                        "code": "PROVIDER_ERROR",
                        "error_id": error_id,
                    },
                    status_code=502,
                )

            # Sizes and durations only: where a slow transcription spent its
            # time, the upload to this gateway or the provider.
            finished = time.monotonic()
            log.info(
                "audio.transcribed",
                provider=result.provider,
                bytes=len(payload),
                upload_ms=round((provider_started - started) * 1000),
                provider_ms=round((finished - provider_started) * 1000),
                total_ms=round((finished - started) * 1000),
            )
            response: dict[str, Any] = {
                "text": result.text,
                "provider": result.provider,
                "model": result.model,
            }
            if result.language_code is not None:
                response["language_code"] = result.language_code
            if result.language_probability is not None:
                response["language_probability"] = result.language_probability
            return JSONResponse(response)
        finally:
            await form.close()

    app.router.routes.append(Route("/api/audio/transcribe", status_handler, methods=["GET"]))
    app.router.routes.append(Route("/api/audio/transcribe", transcribe_handler, methods=["POST"]))
