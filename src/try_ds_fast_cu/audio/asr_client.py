"""In-memory PCM16 WAV encoder and DeepSeek ASR HTTP/2 client.

Calls DeepSeek's native `POST /v1/tools/asr` (`multipart/form-data`, `file` field)
reusing a shared persistent `httpx.AsyncClient(http2=True)` when provided.
Encodes 16kHz 16-bit mono PCM into WAV strictly in memory via stdlib `wave` (<0.02ms,
zero ffmpeg dependency).
"""

from __future__ import annotations

import io
import logging
import time
import wave
from typing import Any

import httpx

from try_ds_fast_cu.core.config import AppConfig, ModelConfig, get_api_key
from try_ds_fast_cu.core.models import AsrResult

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.deepseek.com"
ASR_ENDPOINT_PATH = "/v1/tools/asr"
MAX_ASR_BYTES = 8 * 1024 * 1024  # 8 MiB DeepSeek ASR hard limit
MAX_ASR_DURATION_MS = 120_000.0  # 120 s DeepSeek ASR hard limit


def _format_exc(exc: BaseException) -> str:
    """Format exceptions cleanly as `TypeName: detail` (never blank)."""
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else f"{type(exc).__name__}: {exc!r}"


def pcm16_to_wav_bytes(pcm16_bytes: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw 16-bit signed mono PCM bytes into an in-memory RIFF WAV payload."""
    if sample_rate <= 0:
        raise ValueError(f"sample_rate must be positive, got {sample_rate}")
    # Ensure exact 16-bit (2-byte) frame alignment
    usable = len(pcm16_bytes) & ~1
    payload = pcm16_bytes[:usable] if usable != len(pcm16_bytes) else pcm16_bytes

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(payload)
    return buf.getvalue()


def _extract_http_error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("type") or err.get("code")
                if msg:
                    return str(msg)
            if isinstance(err, str) and err:
                return err
            msg = body.get("message") or body.get("detail")
            if msg:
                return str(msg)
    except Exception:
        pass
    text = resp.text.strip()
    return text[:300] if text else resp.reason_phrase or "Request failed"


class DeepSeekAsrClient:
    """Async DeepSeek ASR client implementing `AsrClientProtocol`."""

    def __init__(
        self,
        http_client: httpx.AsyncClient | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_s: float | None = None,
        config: ModelConfig | AppConfig | None = None,
        min_audio_ms: float = 100.0,
    ) -> None:
        # Allow passing ModelConfig/AppConfig positionally without breaking callers
        if isinstance(http_client, (ModelConfig, AppConfig)):
            config = http_client
            http_client = None

        model_cfg: ModelConfig | None = None
        if isinstance(config, AppConfig):
            model_cfg = config.model
        elif isinstance(config, ModelConfig):
            model_cfg = config

        resolved_base_url = (
            base_url
            if base_url is not None
            else (model_cfg.base_url if model_cfg is not None else DEFAULT_BASE_URL)
        )
        resolved_timeout = (
            timeout_s
            if timeout_s is not None
            else (min(model_cfg.request_timeout_s, 60.0) if model_cfg is not None else 30.0)
        )

        self._http_client: httpx.AsyncClient | None = http_client
        self._owns_client: bool = http_client is None
        self._api_key_override: str | None = api_key
        self._base_url: str = resolved_base_url.rstrip("/")
        self._timeout_s: float = float(resolved_timeout)
        self._min_audio_ms: float = max(0.0, float(min_audio_ms))

    @property
    def http_client(self) -> httpx.AsyncClient | None:
        return self._http_client

    async def __aenter__(self) -> DeepSeekAsrClient:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying HTTP/2 client if owned by this ASR client."""
        if self._owns_client and self._http_client is not None:
            client = self._http_client
            self._http_client = None
            await client.aclose()

    async def transcribe_pcm16(
        self,
        pcm16_bytes: bytes,
        *,
        sample_rate: int = 16000,
        is_final: bool = True,
    ) -> AsrResult:
        """Encode raw 16-bit mono PCM to WAV in memory and call `POST /v1/tools/asr`."""
        if sample_rate <= 0:
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=0.0,
                rtt_ms=0.0,
                request_id="",
                error=f"Invalid sample_rate: {sample_rate}",
            )

        usable_bytes = len(pcm16_bytes) & ~1
        audio_duration_ms = (usable_bytes / (2.0 * float(sample_rate))) * 1000.0

        if usable_bytes == 0 or audio_duration_ms < self._min_audio_ms:
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=round(audio_duration_ms, 2),
                rtt_ms=0.0,
                request_id="",
                error="",
            )

        if audio_duration_ms > MAX_ASR_DURATION_MS:
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=round(audio_duration_ms, 2),
                rtt_ms=0.0,
                request_id="",
                error="Audio exceeds DeepSeek ASR 120s duration limit",
            )

        wav_bytes = pcm16_to_wav_bytes(pcm16_bytes[:usable_bytes], sample_rate=sample_rate)
        return await self.transcribe_wav_bytes(
            wav_bytes,
            is_final=is_final,
            audio_duration_ms=audio_duration_ms,
        )

    async def transcribe_wav_bytes(
        self,
        wav_bytes: bytes,
        *,
        is_final: bool = True,
        audio_duration_ms: float | None = None,
    ) -> AsrResult:
        """Send an already-encoded WAV payload to `POST /v1/tools/asr`."""
        dur_ms = round(audio_duration_ms, 2) if audio_duration_ms is not None else 0.0

        if not wav_bytes:
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=0.0,
                request_id="",
                error="",
            )

        if len(wav_bytes) > MAX_ASR_BYTES:
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=0.0,
                request_id="",
                error="Audio exceeds DeepSeek ASR 8 MiB payload limit",
            )

        client, req_headers, err = self._prepare_client_and_headers()
        if client is None:
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=0.0,
                request_id="",
                error=err,
            )

        url = ASR_ENDPOINT_PATH if str(client.base_url) else f"{self._base_url}{ASR_ENDPOINT_PATH}"
        files = {"file": ("clip.wav", wav_bytes, "audio/wav")}

        t0 = time.perf_counter()
        try:
            resp = await client.post(url, files=files, headers=req_headers)
        except httpx.HTTPError as exc:
            rtt_ms = (time.perf_counter() - t0) * 1000.0
            err_msg = _format_exc(exc)
            logger.warning("DeepSeek ASR HTTP error after %.1fms: %s", rtt_ms, err_msg)
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=round(rtt_ms, 2),
                request_id="",
                error=err_msg,
            )
        except OSError as exc:
            rtt_ms = (time.perf_counter() - t0) * 1000.0
            err_msg = _format_exc(exc)
            logger.warning("DeepSeek ASR OS/network error after %.1fms: %s", rtt_ms, err_msg)
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=round(rtt_ms, 2),
                request_id="",
                error=err_msg,
            )

        rtt_ms = (time.perf_counter() - t0) * 1000.0
        header_req_id = str(resp.headers.get("x-request-id") or "")

        if resp.status_code < 200 or resp.status_code >= 300:
            detail = _extract_http_error_detail(resp)
            logger.warning(
                "DeepSeek ASR returned HTTP %d in %.1fms: %s",
                resp.status_code,
                rtt_ms,
                detail,
            )
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=round(rtt_ms, 2),
                request_id=header_req_id,
                error=f"HTTP {resp.status_code}: {detail}",
            )

        try:
            data = resp.json()
        except Exception as exc:
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=round(rtt_ms, 2),
                request_id=header_req_id,
                error=f"Invalid JSON response ({_format_exc(exc)})",
            )

        if not isinstance(data, dict):
            return AsrResult(
                text="",
                is_final=is_final,
                audio_duration_ms=dur_ms,
                rtt_ms=round(rtt_ms, 2),
                request_id=header_req_id,
                error=f"Unexpected ASR response payload type: {type(data).__name__}",
            )

        text = str(data.get("text") or "").strip()
        request_id = str(data.get("request_id") or header_req_id)
        server_dur = data.get("duration_ms")
        final_dur_ms = dur_ms
        if isinstance(server_dur, (int, float)) and server_dur > 0:
            final_dur_ms = round(float(server_dur), 2)

        return AsrResult(
            text=text,
            is_final=is_final,
            audio_duration_ms=final_dur_ms,
            rtt_ms=round(rtt_ms, 2),
            request_id=request_id,
            error="",
        )

    def update_config(
        self,
        config: ModelConfig | AppConfig | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_s: float | None = None,
    ) -> None:
        """Update base_url, timeout, or API key override live."""
        model_cfg: ModelConfig | None = None
        if isinstance(config, AppConfig):
            model_cfg = config.model
        elif isinstance(config, ModelConfig):
            model_cfg = config

        if base_url is not None:
            self._base_url = base_url.rstrip("/")
        elif model_cfg is not None:
            self._base_url = model_cfg.base_url.rstrip("/")

        if timeout_s is not None:
            self._timeout_s = float(timeout_s)
        elif model_cfg is not None:
            self._timeout_s = float(min(model_cfg.request_timeout_s, 60.0))

        if api_key is not None:
            self.set_api_key(api_key)

        if self._owns_client and self._http_client is not None:
            self._http_client.base_url = httpx.URL(self._base_url)

    def set_api_key(self, api_key: str) -> None:
        """Update DeepSeek API key live for zero-restart standalone onboarding."""
        cleaned = api_key.strip()
        self._api_key_override = cleaned
        client = self._http_client
        if client is not None:
            if cleaned:
                client.headers["Authorization"] = f"Bearer {cleaned}"
            else:
                client.headers.pop("Authorization", None)
                client.headers.pop("authorization", None)

    def _resolve_api_key(self) -> str:
        if self._api_key_override is not None:
            return self._api_key_override.strip()
        return get_api_key()

    def _prepare_client_and_headers(
        self,
    ) -> tuple[httpx.AsyncClient | None, dict[str, str] | None, str]:
        if self._http_client is not None:
            auth_val = next(
                (v for k, v in self._http_client.headers.items() if k.lower() == "authorization"),
                "",
            ).strip()
            has_valid_auth = bool(auth_val) and auth_val.lower() != "bearer"
            if not has_valid_auth:
                key = self._resolve_api_key()
                if key:
                    return (
                        self._http_client,
                        {"Authorization": f"Bearer {key}"},
                        "",
                    )
            return self._http_client, None, ""

        key = self._resolve_api_key()
        if not key:
            return None, None, "Missing DEEPSEEK_API_KEY"

        self._http_client = httpx.AsyncClient(
            base_url=self._base_url,
            http2=True,
            headers={"Authorization": f"Bearer {key}"},
            timeout=httpx.Timeout(
                connect=5.0,
                read=self._timeout_s,
                write=15.0,
                pool=5.0,
            ),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
        self._owns_client = True
        return self._http_client, None, ""
