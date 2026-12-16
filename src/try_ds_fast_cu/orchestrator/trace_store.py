"""Disk-backed JSONL trace persistence, frame storage, secret redaction, and live KPIs."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from try_ds_fast_cu.core.models import SessionKPIs, TraceEvent

_SECRET_KEY_SUBSTRINGS = ("api_key", "authorization", "deepseek_api_key", "secret", "token_key")
_API_KEY_PATTERN = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")
_BEARER_PATTERN = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}")


def redact_secrets(value: Any) -> Any:
    """Recursively scrub API keys / Bearer tokens before writing anything to disk."""
    if isinstance(value, str):
        scrubbed = _API_KEY_PATTERN.sub("sk-[REDACTED]", value)
        scrubbed = _BEARER_PATTERN.sub("Bearer [REDACTED]", scrubbed)
        return scrubbed
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            k_low = k_str.lower()
            if any(sub in k_low for sub in _SECRET_KEY_SUBSTRINGS):
                out[k_str] = "[REDACTED]"
            else:
                out[k_str] = redact_secrets(v)
        return out
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, tuple):
        return [redact_secrets(item) for item in value]
    return value


def list_sessions(data_dir: Path | str) -> list[dict[str, Any]]:
    """Discover recorded sessions under `<data_dir>/sessions/`, newest first."""
    sessions_root = Path(data_dir) / "sessions"
    if not sessions_root.is_dir():
        return []

    results: list[dict[str, Any]] = []
    for entry in sorted(sessions_root.iterdir(), key=lambda p: p.name, reverse=True):
        if not entry.is_dir():
            continue
        trace_file = entry / "trace.jsonl"
        events = load_session_events(entry) if trace_file.is_file() else []
        first_intent = ""
        kpis = SessionKPIs()
        created_ts = entry.stat().st_mtime
        if events:
            created_ts = events[0].timestamp_wall
            for ev in events:
                if not first_intent and ev.kind in ("user_text", "user_voice_final"):
                    first_intent = ev.summary
                if ev.kind == "fast_track_call":
                    kpis.total_turns += 1
                    kpis.total_fast_calls += 1
                    kpis.record_usage(ev.usage)
                elif ev.kind == "medium_verify_call":
                    kpis.total_verifier_calls += 1
                    kpis.record_usage(ev.usage)
                elif ev.kind == "action_exec":
                    kpis.total_actions += 1
                elif ev.kind == "asr_call":
                    kpis.total_asr_calls += 1
        results.append(
            {
                "session_id": entry.name,
                "session_dir": str(entry),
                "created_ts": created_ts,
                "event_count": len(events),
                "first_intent": first_intent,
                "total_turns": kpis.total_turns,
                "total_actions": kpis.total_actions,
                "cache_hit_ratio": round(kpis.cache_hit_ratio, 4),
            }
        )
    return results


def load_session_events(session_dir: Path | str) -> list[TraceEvent]:
    """Load all persisted `TraceEvent` entries from a session directory's `trace.jsonl`."""
    trace_file = Path(session_dir) / "trace.jsonl"
    if not trace_file.is_file():
        return []
    events: list[TraceEvent] = []
    for raw_line in trace_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
            events.append(TraceEvent.from_dict(data))
        except Exception:
            continue
    return events


class TraceStore:
    """Append-only session trace recorder (`trace.jsonl` + `frames/` + live KPIs)."""

    def __init__(self, data_dir: Path | str, session_id: str | None = None) -> None:
        self._lock = threading.RLock()
        self._data_dir = Path(data_dir)
        self._session_id = session_id or f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        self._session_dir = self._data_dir / "sessions" / self._session_id
        self._frames_dir = self._session_dir / "frames"
        self._trace_file = self._session_dir / "trace.jsonl"
        self._frames_dir.mkdir(parents=True, exist_ok=True)

        self._events: list[TraceEvent] = []
        self._kpis = SessionKPIs()
        self._fast_ttft_sum = 0.0
        self._fast_ttft_count = 0
        self._first_action_sum = 0.0
        self._first_action_count = 0
        self._asr_ms_sum = 0.0
        self._asr_ms_count = 0
        self._verifier_verdict_counts: dict[str, int] = {}
        self._total_tts_calls = 0
        self._last_tts_ms = 0.0
        self._total_thinking_updates = 0

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def session_dir(self) -> Path:
        return self._session_dir

    @property
    def frames_dir(self) -> Path:
        return self._frames_dir

    @property
    def kpis(self) -> SessionKPIs:
        with self._lock:
            return self._kpis.snapshot()

    @property
    def avg_fast_ttft_ms(self) -> float:
        with self._lock:
            return self._fast_ttft_sum / self._fast_ttft_count if self._fast_ttft_count else 0.0

    @property
    def avg_first_action_ms(self) -> float:
        with self._lock:
            return (
                self._first_action_sum / self._first_action_count
                if self._first_action_count
                else 0.0
            )

    @property
    def avg_asr_ms(self) -> float:
        with self._lock:
            return self._asr_ms_sum / self._asr_ms_count if self._asr_ms_count else 0.0

    @property
    def verifier_verdict_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._verifier_verdict_counts)

    def get_metrics_summary(self) -> dict[str, Any]:
        with self._lock:
            base = self._kpis.to_dict()
            base.update(
                {
                    "session_id": self._session_id,
                    "session_dir": str(self._session_dir),
                    "avg_fast_ttft_ms": round(self.avg_fast_ttft_ms, 2),
                    "avg_first_action_ms": round(self.avg_first_action_ms, 2),
                    "avg_asr_ms": round(self.avg_asr_ms, 2),
                    "verifier_verdict_counts": dict(self._verifier_verdict_counts),
                    "total_tts_calls": self._total_tts_calls,
                    "last_tts_ms": round(self._last_tts_ms, 2),
                    "total_thinking_updates": self._total_thinking_updates,
                }
            )
            return base

    def save_image_bytes(self, jpeg_bytes: bytes, filename: str) -> Path:
        safe_name = Path(filename).name
        target = self._frames_dir / safe_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(jpeg_bytes)
        return target

    def record_event(self, event: TraceEvent) -> TraceEvent:
        clean_summary = str(redact_secrets(event.summary))
        clean_payload = redact_secrets(event.payload)
        sanitized = TraceEvent(
            event_id=event.event_id,
            timestamp_wall=event.timestamp_wall,
            epoch_id=event.epoch_id,
            step_id=event.step_id,
            kind=event.kind,
            summary=clean_summary,
            latency_ms=event.latency_ms,
            ttft_ms=event.ttft_ms,
            usage=event.usage,
            image_path=event.image_path,
            burst_collage_path=event.burst_collage_path,
            filmstrip_path=event.filmstrip_path,
            payload=clean_payload if isinstance(clean_payload, dict) else {"value": clean_payload},
        )

        with self._lock:
            self._update_kpis_locked(sanitized)
            self._events.append(sanitized)
            line = json.dumps(sanitized.to_dict(), ensure_ascii=False)
            with self._trace_file.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

        return sanitized

    def _update_kpis_locked(self, event: TraceEvent) -> None:
        if event.kind == "asr_call":
            self._kpis.total_asr_calls += 1
            self._kpis.last_asr_ms = event.latency_ms
            if event.latency_ms > 0:
                self._asr_ms_sum += event.latency_ms
                self._asr_ms_count += 1
        elif event.kind == "capture_collage":
            self._kpis.last_capture_ms = event.latency_ms
        elif event.kind == "fast_track_call":
            self._kpis.total_fast_calls += 1
            self._kpis.total_turns += 1
            self._kpis.last_fast_ttft_ms = event.ttft_ms
            if event.ttft_ms > 0:
                self._fast_ttft_sum += event.ttft_ms
                self._fast_ttft_count += 1
            first_act = float(event.payload.get("first_action_ms") or 0.0)
            if first_act > 0:
                self._kpis.last_first_action_ms = first_act
                self._first_action_sum += first_act
                self._first_action_count += 1
            self._kpis.record_usage(event.usage)
        elif event.kind == "action_exec":
            self._kpis.total_actions += 1
        elif event.kind == "medium_verify_call":
            self._kpis.total_verifier_calls += 1
            self._kpis.last_verifier_ms = event.latency_ms
            self._kpis.record_usage(event.usage)
            status = str(event.payload.get("status") or "").strip()
            if status:
                self._verifier_verdict_counts[status] = (
                    self._verifier_verdict_counts.get(status, 0) + 1
                )
        elif event.kind == "tts_speak":
            self._total_tts_calls += 1
            self._last_tts_ms = event.latency_ms
        elif event.kind == "thinking_distilled":
            self._total_thinking_updates += 1

    def list_events(self) -> list[TraceEvent]:
        with self._lock:
            return list(self._events)

    @staticmethod
    def list_sessions(data_dir: Path | str) -> list[dict[str, Any]]:
        return list_sessions(data_dir)

    @staticmethod
    def load_session_events(session_dir: Path | str) -> list[TraceEvent]:
        return load_session_events(session_dir)
