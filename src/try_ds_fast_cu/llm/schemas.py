"""Strict DeepSeek JSON schemas and resilient JSON parsing helpers for Fast-Track & Verifier."""

from __future__ import annotations

import json
import re
from typing import Any

from ..core.models import (
    ALL_ACTION_OPS,
    ActionSpec,
    PrecisionJudgeStatus,
    PrecisionJudgeVerdict,
    RiskLevel,
    TokenUsage,
    VerdictStatus,
    VerifierVerdict,
)

# DeepSeek-V4.1-Flash strict JSON schema for Fast-Track streaming execution.
# INVARIANT: Property order MUST remain:
#   1) "actions" -> IncrementalActionStreamParser dispatches Action #1 mid-SSE (~350ms win)
#   2) "say"     -> Mid-stream on_say_ready triggers concurrent TTS while actions execute
#   3) "thought" -> Concise distilled reasoning for on-screen ThinkingGlassHud
#   4) "done", "confidence", "wait_hint_ms"
FAST_ACTION_JSON_SCHEMA: dict[str, Any] = {
    "name": "desktop_action_plan",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": list(ALL_ACTION_OPS)},
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "to_x": {"type": "integer"},
                        "to_y": {"type": "integer"},
                        "w": {"type": "integer"},
                        "h": {"type": "integer"},
                        "rx": {"type": "integer"},
                        "ry": {"type": "integer"},
                        "button": {"type": "string", "enum": ["left", "right", "middle"]},
                        "dx": {"type": "integer"},
                        "dy": {"type": "integer"},
                        "duration_ms": {"type": "integer"},
                        "text": {"type": "string"},
                        "clear_first": {"type": "boolean"},
                        "press_enter": {"type": "boolean"},
                        "method": {"type": "string", "enum": ["auto", "unicode", "paste"]},
                        "keys": {"type": "array", "items": {"type": "string"}},
                        "key": {"type": "string"},
                        "repeat": {"type": "integer"},
                        "title": {"type": "string"},
                        "ms": {"type": "integer"},
                        "question": {"type": "string"},
                        "summary": {"type": "string"},
                        "id": {"type": "string"},
                        "color": {"type": "string"},
                        "ttl_ms": {"type": "integer"},
                        "risk": {"type": "string", "enum": ["safe", "caution", "destructive"]},
                        "label": {"type": "string"},
                    },
                    "required": ["op"],
                    "additionalProperties": False,
                },
            },
            "say": {"type": "string"},
            "thought": {"type": "string"},
            "done": {"type": "boolean"},
            "confidence": {"type": "number"},
            "wait_hint_ms": {"type": "integer"},
        },
        "required": ["actions", "say", "done"],
        "additionalProperties": False,
    },
}

_VALID_VERDICT_STATUSES: frozenset[str] = frozenset(
    {"approve", "guide", "correct", "abort", "need_confirm"}
)
_VALID_JUDGE_STATUSES: frozenset[str] = frozenset(
    {"on_track", "missed_click", "wrong_target", "goal_done", "need_user"}
)
_VALID_RISK_LEVELS: frozenset[str] = frozenset({"safe", "caution", "destructive"})

PRECISION_JUDGE_JSON_SCHEMA: dict[str, Any] = {
    "name": "precision_grounding_verdict",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "verdict": {
                "type": "string",
                "enum": ["on_track", "missed_click", "wrong_target", "goal_done", "need_user"],
            },
            "prune_failed_turns": {"type": "boolean"},
            "calibrated_x": {"type": "integer"},
            "calibrated_y": {"type": "integer"},
            "target_desc": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": [
            "verdict",
            "prune_failed_turns",
            "calibrated_x",
            "calibrated_y",
            "target_desc",
            "reason",
        ],
        "additionalProperties": False,
    },
}
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def strip_markdown_fences(text: str) -> str:
    """Remove surrounding ```json ... ``` markdown fences if present."""
    stripped = text.strip()
    if not stripped:
        return ""
    match = _FENCE_RE.search(stripped)
    if match:
        return match.group(1).strip()
    if stripped.startswith("```"):
        lines = [line for line in stripped.splitlines() if not line.strip().startswith("```")]
        return "\n".join(lines).strip()
    return stripped


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract and parse the first valid JSON object from raw model output."""
    cleaned = strip_markdown_fences(text)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: locate balanced top-level `{ ... }` inside surrounding prose
    start = cleaned.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for idx in range(start, len(cleaned)):
        ch = cleaned[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = cleaned[start : idx + 1]
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    return None
    return None


def parse_fast_track_payload(raw_text: str) -> dict[str, Any]:
    """Parse complete Fast-Track JSON payload with safe fallback defaults."""
    obj = extract_json_object(raw_text)
    if obj is None:
        return {}
    return obj


def parse_verifier_verdict_json(
    raw_text: str,
    *,
    epoch_id: int,
    step_id: int,
    ttft_reason_ms: float = 0.0,
    ttft_content_ms: float = 0.0,
    total_ms: float = 0.0,
    usage: TokenUsage | None = None,
    raw_reasoning: str = "",
) -> VerifierVerdict:
    """Resiliently parse Background Verifier JSON into a typed `VerifierVerdict`."""
    obj = extract_json_object(raw_text)
    usage_obj = usage if usage is not None else TokenUsage()

    if obj is None:
        return VerifierVerdict(
            epoch_id=epoch_id,
            step_id=step_id,
            status="approve",
            intent_understood="",
            safety_level="safe",
            risk_reason="",
            plan_summary="Verifier returned non-JSON or empty content; defaulted to approve.",
            correction_instruction="",
            suggest_annotation=None,
            ttft_reason_ms=ttft_reason_ms,
            ttft_content_ms=ttft_content_ms,
            total_ms=total_ms,
            usage=usage_obj,
            raw_reasoning=raw_reasoning,
            raw_text=raw_text,
        )

    raw_status = str(obj.get("status") or "approve").strip().lower()
    status: VerdictStatus = (
        raw_status if raw_status in _VALID_VERDICT_STATUSES else "approve"  # type: ignore[assignment]
    )
    raw_safety = str(obj.get("safety_level") or "safe").strip().lower()
    safety_level: RiskLevel = (
        raw_safety if raw_safety in _VALID_RISK_LEVELS else "safe"  # type: ignore[assignment]
    )

    suggest_annotation: ActionSpec | None = None
    raw_ann = obj.get("suggest_annotation")
    if isinstance(raw_ann, dict) and (raw_ann.get("op") or raw_ann.get("type")):
        parsed_ann = ActionSpec.from_raw_dict(raw_ann, index=0)
        if parsed_ann.is_annotation:
            suggest_annotation = parsed_ann

    return VerifierVerdict(
        epoch_id=epoch_id,
        step_id=step_id,
        status=status,
        intent_understood=str(obj.get("intent_understood") or "").strip(),
        safety_level=safety_level,
        risk_reason=str(obj.get("risk_reason") or "").strip(),
        plan_summary=str(obj.get("plan_summary") or "").strip(),
        correction_instruction=str(obj.get("correction_instruction") or "").strip(),
        suggest_annotation=suggest_annotation,
        ttft_reason_ms=ttft_reason_ms,
        ttft_content_ms=ttft_content_ms,
        total_ms=total_ms,
        usage=usage_obj,
        raw_reasoning=raw_reasoning,
        raw_text=raw_text,
    )


def parse_precision_judge_json(
    raw_text: str,
    *,
    epoch_id: int,
    step_id: int,
    total_ms: float = 0.0,
    usage: TokenUsage | None = None,
) -> PrecisionJudgeVerdict:
    """Resiliently parse Fast Precision Judge JSON into `PrecisionJudgeVerdict`."""
    obj = extract_json_object(raw_text)
    usage_obj = usage if usage is not None else TokenUsage()
    if obj is None:
        return PrecisionJudgeVerdict(
            epoch_id=epoch_id,
            step_id=step_id,
            verdict="on_track",
            total_ms=total_ms,
            usage=usage_obj,
            raw_text=raw_text,
        )
    raw_v = str(obj.get("verdict") or "on_track").strip().lower()
    verdict: PrecisionJudgeStatus = (
        raw_v if raw_v in _VALID_JUDGE_STATUSES else "on_track"  # type: ignore[assignment]
    )
    prune = bool(obj.get("prune_failed_turns", False))

    def _parse_coord(val: Any) -> int | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            iv = int(round(float(val)))
        except (TypeError, ValueError):
            return None
        return iv if 0 <= iv <= 1000 else None

    cx = _parse_coord(obj.get("calibrated_x"))
    cy = _parse_coord(obj.get("calibrated_y"))
    if cx is None or cy is None:
        cx, cy = None, None
    return PrecisionJudgeVerdict(
        epoch_id=epoch_id,
        step_id=step_id,
        verdict=verdict,
        prune_failed_turns=prune,
        calibrated_x=cx,
        calibrated_y=cy,
        target_desc=str(obj.get("target_desc") or "").strip(),
        reason=str(obj.get("reason") or "").strip(),
        total_ms=total_ms,
        usage=usage_obj,
        raw_text=raw_text,
    )


__all__ = [
    "ALL_ACTION_OPS",
    "FAST_ACTION_JSON_SCHEMA",
    "PRECISION_JUDGE_JSON_SCHEMA",
    "extract_json_object",
    "parse_fast_track_payload",
    "parse_precision_judge_json",
    "parse_verifier_verdict_json",
    "strip_markdown_fences",
]
