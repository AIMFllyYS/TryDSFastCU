"""Modular KV-cache-preserving context engine with surgical poison-turn pruning.

v0.5.0 Context Engineering Architecture:
- Happy path: strictly append-only across `1..max_turns` preserving 70-93% DeepSeek 128-token
  multimodal KV cache hit rates.
- Precision/Recovery path: when clicks miss or No-Think Fast-Track self-anchors on repeated bad
  coordinates, `prune_failed_turns()` intentionally breaks the KV cache to surgically remove
  poisoned failed click turns from the active epoch while preserving the byte-constant system
  prompt, goal ledger, and verified milestones — and records a compact `[AVOID_FAILED_COORDS]`
  blacklist so the next turn starts cleanly with zero stale coordinate inertia.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from ..core.models import CollageMode, EncodedImage, VisualTurnBundle
from .prompts import FAST_TRACK_SYSTEM_PROMPT, VERIFIER_SYSTEM_PROMPT


def estimate_image_tokens(width: int, height: int) -> int:
    """Empirical DeepSeek-V4.1-Flash vision token estimate (~40x40 px/token + 2, cap 968)."""
    if width <= 0 or height <= 0:
        return 578
    raw = round((width / 40.0) * (height / 40.0)) + 2
    return max(64, min(968, raw))


def estimate_text_tokens(text: str) -> int:
    """Fast heuristic token estimate for mixed Chinese/English JSON prompts."""
    if not text:
        return 0
    return max(1, (len(text) + 2) // 3)


def _extract_turn_snippet(msg: dict[str, Any], max_chars: int = 36) -> str:
    content = msg.get("content")
    text = ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = [
            str(b.get("text") or "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        text = " ".join(parts)
    first_line = " ".join(text.strip().splitlines()).strip()
    if len(first_line) > max_chars:
        return first_line[: max_chars - 1] + "…"
    return first_line or "步骤"


@dataclass
class _ContextTurn:
    """Modular tagged turn unit supporting both append-only KV caching and surgical pruning."""

    messages: list[dict[str, Any]]
    tokens: int
    snippet: str
    epoch_id: int = 0
    step_id: int = 0
    failed: bool = False
    clicked_xy: tuple[int, int] | None = None
    has_calibration: bool = False


class ContextManager:
    """Modular append-only KV-cache context engine with selective precision pruning."""

    def __init__(
        self,
        track: Literal["fast", "verifier"] = "fast",
        *,
        system_prompt: str | None = None,
        collage_mode: CollageMode = CollageMode.HYBRID_DELTA_BURST,
        max_turns: int = 6,
        keep_recent_turns: int = 2,
    ) -> None:
        if track not in ("fast", "verifier"):
            raise ValueError(f"Unsupported track {track!r}; expected 'fast' or 'verifier'.")
        self._track: Literal["fast", "verifier"] = track
        if system_prompt is not None:
            resolved_prompt = system_prompt
        elif track == "fast":
            resolved_prompt = FAST_TRACK_SYSTEM_PROMPT
        else:
            resolved_prompt = VERIFIER_SYSTEM_PROMPT

        self._system_message: dict[str, Any] = {"role": "system", "content": resolved_prompt}
        self._system_tokens: int = estimate_text_tokens(resolved_prompt)
        self._collage_mode: CollageMode = collage_mode
        self._max_turns: int = max(2, int(max_turns))
        self._keep_recent_turns: int = max(1, min(int(keep_recent_turns), self._max_turns - 1))

        self._summary_messages: list[dict[str, Any]] = []
        self._summary_tokens: int = 0
        self._turns: list[_ContextTurn] = []
        self._rolled_turns_total: int = 0
        self._rolled_snippets: list[str] = []
        self._compaction_count: int = 0
        self._goal_summary: str = ""
        self._prune_count: int = 0
        self._pruned_coords: list[tuple[int, int]] = []

    @property
    def track(self) -> str:
        return self._track

    @property
    def turn_count(self) -> int:
        return len(self._turns)

    @property
    def compaction_count(self) -> int:
        return self._compaction_count

    @property
    def prune_count(self) -> int:
        return self._prune_count

    @property
    def collage_mode(self) -> CollageMode:
        return self._collage_mode

    @property
    def token_estimate(self) -> int:
        return self._system_tokens + self._summary_tokens + sum(t.tokens for t in self._turns)

    @property
    def needs_compaction(self) -> bool:
        return len(self._turns) >= self._max_turns

    @property
    def failed_coords_summary(self) -> str:
        """Compact blacklist string of pruned failed coordinates to prevent re-clicking."""
        if not self._pruned_coords:
            return ""
        counts: dict[tuple[int, int], int] = {}
        for xy in self._pruned_coords:
            counts[xy] = counts.get(xy, 0) + 1
        items = [
            f"({x},{y})" + (f"x{n}" if n > 1 else "")
            for (x, y), n in list(counts.items())[-6:]
        ]
        return "[AVOID_FAILED_COORDS: " + ", ".join(items) + " 均已验证无效，严禁重复点击！]"

    def set_collage_mode(self, mode: CollageMode) -> None:
        """Update collage attachment mode for future turns (never mutates existing turns)."""
        self._collage_mode = mode

    def set_max_turns(self, max_turns: int) -> None:
        """Update rolling visual-turn capacity without mutating already-built KV prefix."""
        self._max_turns = max(2, int(max_turns))
        self._keep_recent_turns = max(1, min(self._keep_recent_turns, self._max_turns - 1))

    def set_goal_summary(self, summary: str) -> None:
        """Persist a compact goal ledger string preserved verbatim across rollover compactions."""
        self._goal_summary = " ".join(str(summary or "").strip().splitlines())[:240]

    def clear_failed_coords(self) -> None:
        """Clear epoch-local failed coordinate blacklist when starting a new epoch."""
        self._pruned_coords.clear()

    def mark_last_turn_failed(
        self,
        *,
        clicked_xy: tuple[int, int] | None = None,
    ) -> None:
        """Tag the latest turn as a missed/failed attempt eligible for surgical pruning."""
        if not self._turns:
            return
        last = self._turns[-1]
        last.failed = True
        if clicked_xy is not None:
            last.clicked_xy = (int(clicked_xy[0]), int(clicked_xy[1]))

    def prune_failed_turns(
        self,
        *,
        epoch_id: int | None = None,
        keep_latest: int = 0,
    ) -> int:
        """Surgically drop poisoned failed turns (breaking KV cache intentionally for precision).

        Removes turns flagged `failed=True` (optionally scoped to `epoch_id`), keeping the
        byte-constant system prompt, goal summary, and valid milestone turns intact so a
        No-Think model breaks free from self-anchoring on bad coordinates.
        """
        if not self._turns:
            return 0
        kept: list[_ContextTurn] = []
        candidate_indices = [
            idx
            for idx, turn in enumerate(self._turns)
            if turn.failed and (epoch_id is None or turn.epoch_id == epoch_id)
        ]
        if keep_latest > 0 and len(candidate_indices) > keep_latest:
            drop_set = set(candidate_indices[:-keep_latest])
        elif keep_latest > 0:
            drop_set = set()
        else:
            drop_set = set(candidate_indices)

        if not drop_set:
            return 0

        removed = 0
        for idx, turn in enumerate(self._turns):
            if idx in drop_set:
                removed += 1
                if turn.clicked_xy is not None:
                    self._pruned_coords.append(turn.clicked_xy)
            else:
                kept.append(turn)

        if len(self._pruned_coords) > 12:
            self._pruned_coords = self._pruned_coords[-12:]
        self._turns = kept
        self._prune_count += removed
        return removed

    def prune_turns_by_predicate(
        self,
        predicate: Callable[[dict[str, Any]], bool],
    ) -> int:
        """Drop turns matching a custom metadata predicate (`epoch_id`, `step_id`, `failed`, `snippet`)."""
        if not self._turns:
            return 0
        kept: list[_ContextTurn] = []
        removed = 0
        for turn in self._turns:
            meta = {
                "epoch_id": turn.epoch_id,
                "step_id": turn.step_id,
                "failed": turn.failed,
                "clicked_xy": turn.clicked_xy,
                "snippet": turn.snippet,
                "has_calibration": turn.has_calibration,
            }
            if predicate(meta):
                removed += 1
                if turn.clicked_xy is not None:
                    self._pruned_coords.append(turn.clicked_xy)
            else:
                kept.append(turn)
        if removed:
            self._turns = kept
            self._prune_count += removed
        return removed

    def _compact_rollover(self) -> None:
        """Roll older turns into a 1-line text summary, keeping most recent visual turns."""
        keep = min(self._keep_recent_turns, len(self._turns))
        dropped = self._turns[:-keep] if keep > 0 else list(self._turns)
        kept = self._turns[-keep:] if keep > 0 else []
        if not dropped:
            return

        self._rolled_turns_total += len(dropped)
        for turn in dropped:
            if turn.snippet and not turn.failed:
                self._rolled_snippets.append(turn.snippet)
        self._rolled_snippets = self._rolled_snippets[-4:]
        recap = " → ".join(self._rolled_snippets) if self._rolled_snippets else "前序操作已完成"
        goal_clause = f"当前目标账本：{self._goal_summary}；" if self._goal_summary else ""

        summary_user = {
            "role": "user",
            "content": (
                f"[PRIOR_CONTEXT_SUMMARY] {goal_clause}已完成前 {self._rolled_turns_total} 轮操作"
                f"（概要：{recap}）；以下保留最近 {len(kept)} 轮视觉上下文。"
            ),
        }
        summary_asst = {
            "role": "assistant",
            "content": (
                '{"actions":[],"say":"已承接上下文","done":false}'
                if self._track == "fast"
                else '{"status":"approve","plan_summary":"已承接前序上下文"}'
            ),
        }
        self._summary_messages = [summary_user, summary_asst]
        self._summary_tokens = estimate_text_tokens(summary_user["content"]) + estimate_text_tokens(
            summary_asst["content"]
        )
        self._turns = kept
        self._compaction_count += 1

    def _select_images(
        self,
        bundle: VisualTurnBundle | None,
        primary_image: EncodedImage | None,
        calibration_image: EncodedImage | None = None,
    ) -> list[tuple[str, EncodedImage]]:
        """Choose images for this turn according to `CollageMode` + optional calibration crop."""
        selected: list[tuple[str, EncodedImage]] = []
        if bundle is not None:
            if self._collage_mode is CollageMode.SINGLE_DELTA_ONLY:
                selected.append(("primary", bundle.primary_frame))
            elif self._collage_mode is CollageMode.HYBRID_DELTA_BURST:
                if bundle.burst_collage is not None:
                    selected.append(("burst_collage", bundle.burst_collage))
                selected.append(("primary", bundle.primary_frame))
            elif self._collage_mode is CollageMode.CUMULATIVE_1_TO_9_APPEND:
                if bundle.burst_collage is not None:
                    selected.append(("cumulative_collage", bundle.burst_collage))
                    if bundle.primary_frame.jpeg_bytes != bundle.burst_collage.jpeg_bytes:
                        selected.append(("primary", bundle.primary_frame))
                else:
                    selected.append(("primary", bundle.primary_frame))
            cal = calibration_image or bundle.calibration_crop
            if cal is not None:
                selected.append(("calibration_zoom", cal))
        else:
            if primary_image is not None:
                selected.append(("primary", primary_image))
            if calibration_image is not None:
                selected.append(("calibration_zoom", calibration_image))
        return selected

    def append_user_turn(
        self,
        text: str,
        *,
        bundle: VisualTurnBundle | None = None,
        primary_image: EncodedImage | None = None,
        supervisor_note: str | None = None,
        spoken_to_user: str | None = None,
        calibration_image: EncodedImage | None = None,
        epoch_id: int = 0,
        step_id: int = 0,
        extra_blocks: list[str] | None = None,
    ) -> None:
        """Append a modular user turn (append-only within window; rolls over past `max_turns`)."""
        if len(self._turns) >= self._max_turns:
            self._compact_rollover()

        images = self._select_images(bundle, primary_image, calibration_image=calibration_image)
        text_parts: list[str] = []
        cleaned_text = text.strip()
        if cleaned_text:
            text_parts.append(cleaned_text)

        image_roles = [role for role, _ in images]
        has_cal = "calibration_zoom" in image_roles
        if len(images) == 2 and not has_cal:
            kind0 = images[0][0]
            label0 = (
                "step-burst timed collage (temporal overview only)"
                if kind0 == "burst_collage"
                else "cumulative 1..9 timed collage (timeline overview only)"
            )
            text_parts.append(
                f"[Images attached: (1) {label0}; "
                "(2) latest crisp standalone screen (ALWAYS compute 0..1000 click/annotation coords from image 2).]"
            )
        elif has_cal:
            cal_idx = image_roles.index("calibration_zoom") + 1
            text_parts.append(
                f"[Images attached: full screen with [0..1000] edge rulers + "
                f"image {cal_idx} is a HD Zoom Calibration Grid around REAL cursor with exact [0..1000] grid numbers — "
                "read the target center directly from the numbered grid!]"
            )

        if extra_blocks:
            for blk in extra_blocks:
                blk_clean = str(blk or "").strip()
                if blk_clean:
                    text_parts.append(blk_clean)

        if supervisor_note and supervisor_note.strip():
            note = supervisor_note.strip()
            if not note.startswith("[SUPERVISOR_") and not note.startswith("[JUDGE_") and not note.startswith("[STUCK_"):
                note = f"[SUPERVISOR_HINT] {note}"
            text_parts.append(note)

        if spoken_to_user and spoken_to_user.strip():
            spoken = " ".join(spoken_to_user.strip().splitlines())
            if spoken.startswith("[SPOKEN_TO_USER"):
                text_parts.append(spoken)
            else:
                safe_spoken = spoken.replace('"', "'")
                text_parts.append(f'[SPOKEN_TO_USER: "{safe_spoken}"]')

        combined_text = "\n".join(text_parts)
        turn_tokens = estimate_text_tokens(combined_text)

        if not images:
            msg: dict[str, Any] = {"role": "user", "content": combined_text}
        else:
            content_blocks: list[dict[str, Any]] = []
            for _role, img in images:
                content_blocks.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": img.to_data_url()},
                    }
                )
                turn_tokens += estimate_image_tokens(img.width, img.height)
            if combined_text:
                content_blocks.append({"type": "text", "text": combined_text})
            msg = {"role": "user", "content": content_blocks}

        snippet = _extract_turn_snippet({"content": cleaned_text or combined_text})
        self._turns.append(
            _ContextTurn(
                messages=[msg],
                tokens=turn_tokens,
                snippet=snippet,
                epoch_id=epoch_id,
                step_id=step_id,
                has_calibration=has_cal,
            )
        )

    def append_assistant_turn(self, raw_text: str) -> None:
        """Append raw assistant output strictly to the latest turn."""
        asst_msg: dict[str, Any] = {"role": "assistant", "content": raw_text}
        asst_tokens = estimate_text_tokens(raw_text)
        if self._turns:
            turn = self._turns[-1]
            turn.messages.append(asst_msg)
            turn.tokens += asst_tokens
        else:
            self._turns.append(_ContextTurn(messages=[asst_msg], tokens=asst_tokens, snippet=""))

    def build_messages(self) -> list[dict[str, Any]]:
        """Return a shallow list `[system, *summary, *turns]` safe to send to DeepSeek."""
        out: list[dict[str, Any]] = [self._system_message]
        if self._summary_messages:
            out.extend(self._summary_messages)
        for turn in self._turns:
            out.extend(turn.messages)
        return out

    def reset(self) -> None:
        """Clear conversation turns (e.g. on user Reset) keeping byte-constant system prompt."""
        self._summary_messages.clear()
        self._summary_tokens = 0
        self._turns.clear()
        self._rolled_turns_total = 0
        self._rolled_snippets.clear()
        self._compaction_count = 0
        self._goal_summary = ""
        self._prune_count = 0
        self._pruned_coords.clear()


__all__ = [
    "ContextManager",
    "estimate_image_tokens",
    "estimate_text_tokens",
]

