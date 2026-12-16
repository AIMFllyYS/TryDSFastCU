"""Zero-latency streaming distiller turning Fast-Track & Verifier streams into clean HUD snapshots.

Designed to keep the on-screen iOS Thinking Glass HUD scannable and distraction-free:
- Strips markdown formatting, JSON syntax, and repetitive Chinese/English filler.
- Caps headlines and bullets (`<= 3` items, `<= 42` chars each).
- Throttles live Verifier reasoning emissions (~120 ms) so Qt repaint cost stays negligible.
"""

from __future__ import annotations

import re
import time
from typing import Any

from try_ds_fast_cu.core.models import (
    ActionSpec,
    FastTrackResponse,
    ThinkingPhase,
    ThinkingSnapshot,
    VerifierVerdict,
)

_MARKDOWN_NOISE_RE = re.compile(r"[`*_#>]+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_CLAUSE_SPLIT_RE = re.compile(r"[。！？；;\n]+|(?<=[a-zA-Z0-9])\.\s+")
_JSON_LIKE_RE = re.compile(r'^\s*[\{\}\[\]"]|"[a-zA-Z_]+"\s*:')
_FILLER_PREFIX_RE = re.compile(
    r"^(?:好的[，,、\s]*|让我(?:先)?看(?:看|一下)[，,、\s]*|首先[，,、\s]*|嗯[，,、\s]*|"
    r"okay[,\s]*|let me (?:check|see|look)[,\s]*|first[,\s]*)",
    re.IGNORECASE,
)

_VERDICT_HEADLINES: dict[str, tuple[ThinkingPhase, str]] = {
    "approve": ("verifying", "后台核实通过"),
    "guide": ("verifying", "后台补充执行策略"),
    "correct": ("correcting", "后台触发实时纠偏"),
    "abort": ("paused", "后台安全校验已拦截"),
    "need_confirm": ("confirming", "高危操作等待确认"),
}


def _truncate(text: str, max_len: int) -> str:
    cleaned = _MULTI_SPACE_RE.sub(" ", text).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(1, max_len - 1)].rstrip() + "…"


def _clean_clause(raw: str, max_len: int = 42) -> str:
    text = _MARKDOWN_NOISE_RE.sub("", raw).strip()
    text = text.lstrip("-•·0123456789.)）:： ").strip()
    text = _MULTI_SPACE_RE.sub(" ", text)
    if not text or _JSON_LIKE_RE.match(text):
        return ""
    text = _FILLER_PREFIX_RE.sub("", text).strip()
    if len(text) < 4:
        return ""
    return _truncate(text, max_len)


def _describe_action(action: ActionSpec) -> str:
    if action.label:
        return _truncate(action.label, 42)
    p: dict[str, Any] = action.params
    op = action.op
    if op in ("click", "double_click", "move"):
        verb = {"click": "点击", "double_click": "双击", "move": "悬停"}[op]
        return f"{verb} ({p.get('x', '?')}, {p.get('y', '?')})"
    if op == "drag":
        return f"拖拽 ({p.get('x', '?')},{p.get('y', '?')}) → ({p.get('to_x', '?')},{p.get('to_y', '?')})"
    if op == "scroll":
        direction = "向上" if int(p.get("dy", 0)) > 0 else "向下"
        return f"{direction}滚动页面"
    if op == "type_text":
        txt = _truncate(str(p.get("text", "")), 18)
        return f"输入「{txt}」"
    if op == "hotkey":
        keys = "+".join(str(k) for k in (p.get("keys") or []))
        return f"快捷键 {keys}"
    if op == "key_press":
        return f"按键 {p.get('key', '')}"
    if op == "focus_window":
        return f"切换窗口「{_truncate(str(p.get('title', '')), 18)}」"
    if op == "wait":
        return f"等待界面稳定 ({p.get('ms', 500)}ms)"
    if op == "ask_user":
        return f"询问用户：{_truncate(str(p.get('question', '')), 26)}"
    if op == "done":
        return _truncate(str(p.get("summary", "任务完成")), 42)
    if op.startswith("annotate_"):
        if op == "annotate_clear":
            return "清除屏幕批注"
        return f"屏幕标注：{_truncate(str(p.get('text', op)), 26)}"
    return _truncate(op, 42)


class ThinkingDistiller:
    """Implements `ThinkingDistillerProtocol` with streaming clause extraction & throttling."""

    def __init__(self, *, throttle_ms: float = 120.0, max_bullets: int = 3, max_bullet_chars: int = 42) -> None:
        self._throttle_s = max(0.0, throttle_ms / 1000.0)
        self._max_bullets = max(1, max_bullets)
        self._max_bullet_chars = max(12, max_bullet_chars)
        self._reasoning_buffers: dict[tuple[int, int], str] = {}
        self._extracted_bullets: dict[tuple[int, int], list[str]] = {}
        self._last_emit_mono: dict[tuple[int, int], float] = {}

    def on_fast_start(
        self,
        *,
        epoch_id: int,
        step_id: int,
        intent: str,
    ) -> ThinkingSnapshot:
        key = (epoch_id, step_id)
        self._reasoning_buffers.pop(key, None)
        self._extracted_bullets.pop(key, None)
        self._last_emit_mono.pop(key, None)
        clean_intent = _truncate(intent, self._max_bullet_chars - 3)
        bullets = [f"目标：{clean_intent}"] if clean_intent else []
        return ThinkingSnapshot(
            epoch_id=epoch_id,
            step_id=step_id,
            track="fast",
            phase="planning",
            headline="正在分析屏幕与意图…",
            bullets=bullets,
            status="planning",
            is_streaming=True,
        )

    def on_fast_response(self, response: FastTrackResponse) -> ThinkingSnapshot:
        headline_src = response.thought.strip() or response.say.strip()
        if not headline_src:
            headline_src = "已完成当前任务" if response.done else f"执行 {len(response.actions)} 个桌面动作"
        headline = _truncate(headline_src, self._max_bullet_chars)

        bullets: list[str] = []
        for action in response.actions:
            desc = _describe_action(action)
            if desc and desc != headline and desc not in bullets:
                bullets.append(_truncate(desc, self._max_bullet_chars))
            if len(bullets) >= self._max_bullets:
                break

        if not bullets and response.say.strip() and response.say.strip() != headline_src:
            bullets.append(_truncate(response.say.strip(), self._max_bullet_chars))

        phase: ThinkingPhase = "done" if response.done else "acting"
        return ThinkingSnapshot(
            epoch_id=response.epoch_id,
            step_id=response.step_id,
            track="fast",
            phase=phase,
            headline=headline,
            bullets=bullets[: self._max_bullets],
            status=phase,
            is_streaming=not response.done,
        )

    def on_verifier_reasoning_chunk(
        self,
        *,
        epoch_id: int,
        step_id: int,
        chunk: str,
    ) -> ThinkingSnapshot | None:
        if not chunk:
            return None
        key = (epoch_id, step_id)
        buf = self._reasoning_buffers.get(key, "") + chunk
        bullets = self._extracted_bullets.setdefault(key, [])

        # Split complete clauses while retaining the incomplete trailing fragment
        parts = _CLAUSE_SPLIT_RE.split(buf)
        if len(parts) > 1:
            complete_parts = parts[:-1]
            self._reasoning_buffers[key] = parts[-1]
        else:
            complete_parts = []
            self._reasoning_buffers[key] = buf

        added = False
        for raw_part in complete_parts:
            cleaned = _clean_clause(raw_part, self._max_bullet_chars)
            if cleaned and cleaned not in bullets:
                bullets.append(cleaned)
                added = True

        # Keep bounded rolling history of latest bullets
        if len(bullets) > self._max_bullets:
            del bullets[: len(bullets) - self._max_bullets]

        now = time.perf_counter()
        last_emit = self._last_emit_mono.get(key, 0.0)
        if self._throttle_s > 0 and (now - last_emit) < self._throttle_s:
            return None

        # Emit only when we have at least one meaningful extracted clause or substantial tail
        if not added and not bullets:
            preview = _clean_clause(self._reasoning_buffers[key], self._max_bullet_chars)
            if len(preview) < 10:
                return None
            display_bullets = [preview]
        else:
            if not added and last_emit > 0:
                return None
            display_bullets = list(bullets[-self._max_bullets :])

        self._last_emit_mono[key] = now
        return ThinkingSnapshot(
            epoch_id=epoch_id,
            step_id=step_id,
            track="verifier",
            phase="verifying",
            headline="深度校验与策略核查中…",
            bullets=display_bullets,
            status="verifying",
            is_streaming=True,
            timestamp_mono=now,
        )

    def on_verifier_verdict(self, verdict: VerifierVerdict) -> ThinkingSnapshot:
        key = (verdict.epoch_id, verdict.step_id)
        self._reasoning_buffers.pop(key, None)
        self._extracted_bullets.pop(key, None)
        self._last_emit_mono.pop(key, None)

        phase, default_headline = _VERDICT_HEADLINES.get(verdict.status, ("verifying", "后台校验完成"))
        bullets: list[str] = []
        candidates = [
            verdict.risk_reason,
            verdict.correction_instruction,
            verdict.plan_summary,
            verdict.intent_understood,
        ]
        for raw in candidates:
            if not raw:
                continue
            for seg in _CLAUSE_SPLIT_RE.split(raw):
                cleaned = _clean_clause(seg, self._max_bullet_chars)
                if cleaned and cleaned not in bullets:
                    bullets.append(cleaned)
                if len(bullets) >= self._max_bullets:
                    break
            if len(bullets) >= self._max_bullets:
                break

        headline = default_headline
        if verdict.status == "approve" and verdict.intent_understood:
            headline = f"已核实：{_truncate(verdict.intent_understood, self._max_bullet_chars - 4)}"
        elif verdict.status == "correct" and verdict.correction_instruction:
            headline = f"实时纠偏：{_truncate(verdict.correction_instruction, self._max_bullet_chars - 5)}"
        elif verdict.status == "abort" and verdict.risk_reason:
            headline = f"安全拦截：{_truncate(verdict.risk_reason, self._max_bullet_chars - 5)}"

        return ThinkingSnapshot(
            epoch_id=verdict.epoch_id,
            step_id=verdict.step_id,
            track="verifier",
            phase=phase,
            headline=_truncate(headline, self._max_bullet_chars),
            bullets=bullets[: self._max_bullets],
            status=verdict.status,
            is_streaming=False,
        )

    def on_system_event(
        self,
        *,
        epoch_id: int,
        step_id: int,
        phase: ThinkingPhase,
        headline: str,
        bullets: list[str] | None = None,
        status: str = "",
        is_streaming: bool = False,
    ) -> ThinkingSnapshot:
        clean_bullets = [
            _truncate(b, self._max_bullet_chars) for b in (bullets or []) if b.strip()
        ][: self._max_bullets]
        return ThinkingSnapshot(
            epoch_id=epoch_id,
            step_id=step_id,
            track="system",
            phase=phase,
            headline=_truncate(headline, self._max_bullet_chars),
            bullets=clean_bullets,
            status=status or phase,
            is_streaming=is_streaming,
        )

    def clear(self) -> None:
        self._reasoning_buffers.clear()
        self._extracted_bullets.clear()
        self._last_emit_mono.clear()
