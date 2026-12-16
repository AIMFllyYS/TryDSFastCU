"""Persistent HTTP/2 DeepSeek dual-track client (Fast-Track No-Think + Background Verifier)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx

from ..core.config import DISALLOWED_VISION_MODELS, AppConfig, get_api_key
from ..core.models import (
    ActionSpec,
    FastTrackResponse,
    PrecisionJudgeVerdict,
    TokenUsage,
    VerifierVerdict,
)
from .schemas import (
    FAST_ACTION_JSON_SCHEMA,
    PRECISION_JUDGE_JSON_SCHEMA,
    parse_fast_track_payload,
    parse_precision_judge_json,
    parse_verifier_verdict_json,
)
from .stream_parser import IncrementalActionStreamParser

logger = logging.getLogger(__name__)


class DeepSeekApiError(RuntimeError):
    """Structured non-200 DeepSeek API error (strictly redacting credentials)."""

    def __init__(self, status_code: int, message: str, request_id: str = "") -> None:
        self.status_code = status_code
        self.message = message
        self.request_id = request_id
        suffix = f" (request_id={request_id})" if request_id else ""
        super().__init__(f"DeepSeek API HTTP {status_code}: {message}{suffix}")


def format_exception_detail(exc: BaseException) -> str:
    """Format any exception with its class name so empty-message transport errors stay readable."""
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _contains_image_content(messages: Sequence[dict[str, Any]]) -> bool:
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") in ("image_url", "input_image"):
                    return True
    return False


def _assert_vision_model_allowed(model_id: str, messages: Sequence[dict[str, Any]]) -> None:
    """Hard runtime guard blocking `deepseek-v4-pro` on vision requests.

    Empirically verified: `deepseek-v4-pro` returns HTTP 200 on `image_url` while silently
    dropping the image instead of raising HTTP 400.
    """
    cleaned = model_id.strip().lower()
    if cleaned in DISALLOWED_VISION_MODELS:
        has_img = _contains_image_content(messages)
        detail = "with image payload" if has_img else "on a vision track"
        raise ValueError(
            f"Refusing to route request {detail} to text-only model '{model_id}'. "
            "Use 'deepseek-flash' for all multimodal computer-use tracks."
        )


def _extract_error_detail(raw_body: bytes) -> tuple[str, str]:
    text = raw_body.decode("utf-8", errors="replace").strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or text[:300]), str(err.get("request_id") or "")
            return str(obj.get("message") or text[:300]), str(obj.get("request_id") or "")
    except json.JSONDecodeError:
        pass
    return text[:300], ""


def _parse_sse_data(line: str) -> str | None:
    """Extract SSE `data:` payload, returning None for comments/blank/non-data lines."""
    if not line or line.startswith(":"):
        return None
    if line.startswith("data:"):
        return line[5:].strip()
    return None


class DeepSeekClient:
    """Shared persistent HTTP/2 DeepSeek client for Fast-Track, Verifier, and ASR reuse.

    Exposes `.http_client` so `DeepSeekAsrClient` shares the exact same warmed HTTP/2 pool
    (saving 256-284ms vs cold TLS handshakes and avoiding HTTP/1.1 head-of-line queuing).
    """

    def __init__(
        self,
        config: AppConfig,
        *,
        api_key: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        audio_http_client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._api_key = (api_key if api_key is not None else get_api_key()).strip()
        self._owns_client = http_client is None
        self._owns_audio_client = audio_http_client is None and http_client is None

        headers: dict[str, str] = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        if http_client is not None:
            self._http_client = http_client
        else:
            self._http_client = httpx.AsyncClient(
                base_url=config.model.base_url.rstrip("/"),
                http2=transport is None,
                headers=dict(headers),
                timeout=httpx.Timeout(
                    connect=5.0,
                    read=config.model.request_timeout_s,
                    write=15.0,
                    pool=5.0,
                ),
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
                transport=transport,
            )

        # Dedicated HTTP/2 pool for ASR/TTS so large audio uploads/streams never cause
        # WriteError / WriteTimeout head-of-line interference on the LLM streaming socket.
        if audio_http_client is not None:
            self._audio_http_client = audio_http_client
        elif http_client is not None:
            self._audio_http_client = http_client
        else:
            self._audio_http_client = httpx.AsyncClient(
                base_url=config.model.base_url.rstrip("/"),
                http2=transport is None,
                headers=dict(headers),
                timeout=httpx.Timeout(
                    connect=5.0,
                    read=30.0,
                    write=15.0,
                    pool=5.0,
                ),
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
                transport=transport,
            )

    def __repr__(self) -> str:
        key_state = "set" if bool(self._api_key) else "unset"
        return (
            f"DeepSeekClient(base_url={self._config.model.base_url!r}, "
            f"fast_model={self._config.model.fast_model!r}, "
            f"verifier_effort={self._config.model.verifier_effort!r}, api_key={key_state})"
        )

    @property
    def http_client(self) -> httpx.AsyncClient:
        """Persistent HTTP/2 `httpx.AsyncClient` dedicated to Fast-Track & Verifier LLM streams."""
        return self._http_client

    @property
    def audio_http_client(self) -> httpx.AsyncClient:
        """Dedicated persistent HTTP/2 `httpx.AsyncClient` for DeepSeek ASR & TTS calls."""
        return self._audio_http_client

    def set_api_key(self, api_key: str) -> None:
        """Update Bearer token on both LLM and Audio HTTP/2 pools without recreating them."""
        self._api_key = api_key.strip()
        clients = [self._http_client]
        if self._audio_http_client is not self._http_client:
            clients.append(self._audio_http_client)
        for c in clients:
            if self._api_key:
                c.headers["Authorization"] = f"Bearer {self._api_key}"
            else:
                c.headers.pop("Authorization", None)

    def update_config(self, config: AppConfig) -> None:
        """Apply updated runtime `AppConfig` live to both LLM and Audio HTTP/2 pools."""
        old_base = self._config.model.base_url.rstrip("/")
        new_base = config.model.base_url.rstrip("/")
        self._config = config
        if new_base != old_base:
            new_url = httpx.URL(new_base)
            self._http_client.base_url = new_url
            if self._audio_http_client is not self._http_client:
                self._audio_http_client.base_url = new_url
        self._http_client.timeout = httpx.Timeout(
            connect=5.0,
            read=config.model.request_timeout_s,
            write=15.0,
            pool=5.0,
        )

    def _ensure_auth_header(self) -> None:
        if "Authorization" in self._http_client.headers and self._http_client.headers["Authorization"].strip() != "Bearer":
            return
        if not self._api_key:
            resolved = get_api_key()
            if resolved:
                self.set_api_key(resolved)
                return
        else:
            self.set_api_key(self._api_key)
            return
        if self._owns_client:
            raise ValueError(
                "DEEPSEEK_API_KEY is not configured. Set it in environment or local .env."
            )

    async def __aenter__(self) -> DeepSeekClient:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def warmup(self) -> float:
        """Warm TLS/HTTP2 pool via `GET /v1/models`, validate key & `deepseek-flash`, return RTT ms."""
        self._ensure_auth_header()
        t0 = time.perf_counter()
        try:
            resp = await self._http_client.get("/v1/models")
        except httpx.HTTPError as exc:
            raise DeepSeekApiError(0, format_exception_detail(exc)) from exc
        rtt_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code != 200:
            msg, req_id = _extract_error_detail(resp.content)
            raise DeepSeekApiError(resp.status_code, msg, req_id)

        try:
            body = resp.json()
        except json.JSONDecodeError as exc:
            raise DeepSeekApiError(resp.status_code, f"Invalid JSON from /v1/models: {exc}") from exc

        model_ids = {
            str(item.get("id", "")).strip()
            for item in (body.get("data") or [])
            if isinstance(item, dict)
        }
        if model_ids and "deepseek-flash" not in model_ids:
            logger.warning("Expected vision model 'deepseek-flash' missing from /v1/models: %s", sorted(model_ids))
        return round(rtt_ms, 2)

    async def stream_fast_track(
        self,
        messages: list[dict[str, Any]],
        *,
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None = None,
        on_say_ready: Callable[[str], Any] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> FastTrackResponse:
        """Stream Fast-Track No-Think JSON actions, invoking `on_action_ready` & `on_say_ready` mid-SSE."""
        model_id = self._config.model.fast_model
        _assert_vision_model_allowed(model_id, messages)
        self._ensure_auth_header()

        t0 = time.perf_counter()
        if cancel_event is not None and cancel_event.is_set():
            return FastTrackResponse(epoch_id=epoch_id, step_id=step_id)

        payload: dict[str, Any] = {
            "model": model_id,
            "thinking": {"type": "disabled"},
            "temperature": 0.0,
            "max_tokens": self._config.model.fast_max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            "response_format": {
                "type": "json_schema",
                "json_schema": FAST_ACTION_JSON_SCHEMA,
            },
            "messages": messages,
        }

        parser = IncrementalActionStreamParser()
        ttft_ms = 0.0
        first_action_ms = 0.0
        usage_raw: dict[str, Any] | None = None
        cancelled = False

        try:
            async with self._http_client.stream("POST", "/v1/chat/completions", json=payload) as resp:
                if resp.status_code != 200:
                    err_bytes = await resp.aread()
                    msg, req_id = _extract_error_detail(err_bytes)
                    raise DeepSeekApiError(resp.status_code, msg, req_id)

                async for line in resp.aiter_lines():
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break

                    data_str = _parse_sse_data(line)
                    if data_str is None:
                        continue
                    if data_str == "[DONE]":
                        break

                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        logger.debug("Ignoring malformed SSE chunk in fast-track: %r", data_str[:120])
                        continue

                    if isinstance(chunk, dict) and chunk.get("usage"):
                        usage_raw = chunk["usage"]

                    choices = chunk.get("choices") if isinstance(chunk, dict) else None
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    content_delta = delta.get("content")
                    if not content_delta:
                        continue

                    now_ms = (time.perf_counter() - t0) * 1000.0
                    if ttft_ms == 0.0:
                        ttft_ms = now_ms

                    ready_actions, ready_say, _ready_thought = parser.feed_with_fields(content_delta)
                    for action in ready_actions:
                        if first_action_ms == 0.0:
                            first_action_ms = (time.perf_counter() - t0) * 1000.0
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
                        if on_action_ready is not None:
                            await on_action_ready(action)
                            if cancel_event is not None and cancel_event.is_set():
                                cancelled = True
                                break
                    if cancelled:
                        break

                    if ready_say and ready_say.strip() and on_say_ready is not None:
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
                        maybe_coro = on_say_ready(ready_say)
                        if inspect.isawaitable(maybe_coro):
                            await maybe_coro
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
        except httpx.HTTPError as exc:
            raise DeepSeekApiError(0, format_exception_detail(exc)) from exc

        total_ms = (time.perf_counter() - t0) * 1000.0
        raw_text = parser.full_text
        actions = parser.actions

        parsed_full = parse_fast_track_payload(raw_text) if not cancelled else {}
        if not actions and isinstance(parsed_full.get("actions"), list):
            for idx, raw_act in enumerate(parsed_full["actions"]):
                if isinstance(raw_act, dict):
                    act = ActionSpec.from_raw_dict(raw_act, index=idx)
                    if act.op:
                        actions.append(act)

        say = str(parsed_full.get("say") or parser.say or "")
        thought = str(parsed_full.get("thought") or parser.thought or "")
        done = bool(parsed_full.get("done", False))
        try:
            confidence = float(parsed_full.get("confidence", 1.0))
        except (TypeError, ValueError):
            confidence = 1.0
        try:
            wait_hint_ms = int(parsed_full.get("wait_hint_ms", 500))
        except (TypeError, ValueError):
            wait_hint_ms = 500

        return FastTrackResponse(
            epoch_id=epoch_id,
            step_id=step_id,
            actions=actions,
            say=say,
            thought=thought,
            done=done,
            confidence=confidence,
            wait_hint_ms=wait_hint_ms,
            ttft_ms=round(ttft_ms, 2),
            first_action_ms=round(first_action_ms, 2),
            total_ms=round(total_ms, 2),
            usage=TokenUsage.from_api_usage(usage_raw),
            raw_text=raw_text,
        )

    async def call_verifier(
        self,
        messages: list[dict[str, Any]],
        *,
        epoch_id: int,
        step_id: int,
        on_reasoning_chunk: Callable[[str], Awaitable[None]] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> VerifierVerdict:
        """Stream Background Verifier (`thinking=enabled`, `effort=low|medium`, `max_tokens>=4096`)."""
        model_id = self._config.model.verifier_model
        _assert_vision_model_allowed(model_id, messages)
        self._ensure_auth_header()

        t0 = time.perf_counter()
        if cancel_event is not None and cancel_event.is_set():
            return VerifierVerdict(
                epoch_id=epoch_id,
                step_id=step_id,
                status="approve",
                plan_summary="Cancelled before request dispatch.",
            )

        # CRITICAL: Do NOT pass `temperature` on thinking calls; enforce `max_tokens >= 4096`
        # because DeepSeek counts `reasoning_tokens` inside `max_tokens`.
        payload: dict[str, Any] = {
            "model": model_id,
            "thinking": {"type": "enabled"},
            "reasoning_effort": self._config.model.verifier_effort,
            "max_tokens": max(4096, self._config.model.verifier_max_tokens),
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": messages,
        }

        ttft_reason_ms = 0.0
        ttft_content_ms = 0.0
        reasoning_parts: list[str] = []
        content_parts: list[str] = []
        usage_raw: dict[str, Any] | None = None
        cancelled = False

        try:
            async with self._http_client.stream("POST", "/v1/chat/completions", json=payload) as resp:
                if resp.status_code != 200:
                    err_bytes = await resp.aread()
                    msg, req_id = _extract_error_detail(err_bytes)
                    raise DeepSeekApiError(resp.status_code, msg, req_id)

                async for line in resp.aiter_lines():
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break

                    data_str = _parse_sse_data(line)
                    if data_str is None:
                        continue
                    if data_str == "[DONE]":
                        break

                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        logger.debug("Ignoring malformed SSE chunk in verifier: %r", data_str[:120])
                        continue

                    if isinstance(chunk, dict) and chunk.get("usage"):
                        usage_raw = chunk["usage"]

                    choices = chunk.get("choices") if isinstance(chunk, dict) else None
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    now_ms = (time.perf_counter() - t0) * 1000.0

                    reason_delta = delta.get("reasoning_content")
                    if reason_delta:
                        if ttft_reason_ms == 0.0:
                            ttft_reason_ms = now_ms
                        reasoning_parts.append(reason_delta)
                        if on_reasoning_chunk is not None:
                            await on_reasoning_chunk(reason_delta)
                            if cancel_event is not None and cancel_event.is_set():
                                cancelled = True
                                break

                    content_delta = delta.get("content")
                    if content_delta:
                        if ttft_content_ms == 0.0:
                            ttft_content_ms = now_ms
                        content_parts.append(content_delta)
        except httpx.HTTPError as exc:
            raise DeepSeekApiError(0, format_exception_detail(exc)) from exc

        total_ms = (time.perf_counter() - t0) * 1000.0
        raw_reasoning = "".join(reasoning_parts)
        raw_text = "".join(content_parts)
        usage = TokenUsage.from_api_usage(usage_raw)

        if cancelled and not raw_text.strip():
            return VerifierVerdict(
                epoch_id=epoch_id,
                step_id=step_id,
                status="approve",
                plan_summary="Verifier cancelled mid-stream.",
                ttft_reason_ms=round(ttft_reason_ms, 2),
                ttft_content_ms=round(ttft_content_ms, 2),
                total_ms=round(total_ms, 2),
                usage=usage,
                raw_reasoning=raw_reasoning,
                raw_text=raw_text,
            )

        return parse_verifier_verdict_json(
            raw_text,
            epoch_id=epoch_id,
            step_id=step_id,
            ttft_reason_ms=round(ttft_reason_ms, 2),
            ttft_content_ms=round(ttft_content_ms, 2),
            total_ms=round(total_ms, 2),
            usage=usage,
            raw_reasoning=raw_reasoning,
        )

    async def call_precision_judge(
        self,
        messages: list[dict[str, Any]],
        *,
        epoch_id: int,
        step_id: int,
        cancel_event: asyncio.Event | None = None,
    ) -> PrecisionJudgeVerdict:
        """Fast stateless No-Think Precision Judge returning strict calibrated JSON (~400-800ms)."""
        model_id = self._config.model.fast_model
        _assert_vision_model_allowed(model_id, messages)
        self._ensure_auth_header()

        t0 = time.perf_counter()
        if cancel_event is not None and cancel_event.is_set():
            return PrecisionJudgeVerdict(epoch_id=epoch_id, step_id=step_id, verdict="on_track")

        payload: dict[str, Any] = {
            "model": model_id,
            "thinking": {"type": "disabled"},
            "temperature": 0.0,
            "max_tokens": 256,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": PRECISION_JUDGE_JSON_SCHEMA,
            },
            "messages": messages,
        }

        try:
            resp = await self._http_client.post("/v1/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise DeepSeekApiError(0, format_exception_detail(exc)) from exc

        if resp.status_code != 200:
            msg, req_id = _extract_error_detail(resp.content)
            raise DeepSeekApiError(resp.status_code, msg, req_id)

        total_ms = (time.perf_counter() - t0) * 1000.0
        if cancel_event is not None and cancel_event.is_set():
            return PrecisionJudgeVerdict(
                epoch_id=epoch_id,
                step_id=step_id,
                verdict="on_track",
                total_ms=round(total_ms, 2),
            )

        data = resp.json()
        choices = data.get("choices") or []
        raw_text = ""
        if choices and isinstance(choices[0], dict):
            message = choices[0].get("message") or {}
            raw_text = str(message.get("content") or "")
        usage = TokenUsage.from_api_usage(data.get("usage"))
        return parse_precision_judge_json(
            raw_text,
            epoch_id=epoch_id,
            step_id=step_id,
            total_ms=round(total_ms, 2),
            usage=usage,
        )

    async def aclose(self) -> None:
        """Close the owned persistent LLM and Audio HTTP/2 client pools."""
        if self._owns_client and not self._http_client.is_closed:
            await self._http_client.aclose()
        if (
            self._owns_audio_client
            and self._audio_http_client is not self._http_client
            and not self._audio_http_client.is_closed
        ):
            await self._audio_http_client.aclose()


__all__ = [
    "DeepSeekApiError",
    "DeepSeekClient",
    "format_exception_detail",
]
