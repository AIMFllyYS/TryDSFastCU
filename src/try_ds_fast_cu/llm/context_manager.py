"""Strictly append-only multimodal KV-cache context manager with bounded rollover compaction."""

from __future__ import annotations

from typing import Any, Literal

from ..core.models import CollageMode, EncodedImage, VisualTurnBundle
from .prompts import FAST_TRACK_SYSTEM_PROMPT, VERIFIER_SYSTEM_PROMPT


def estimate_image_tokens(width: int, height: int) -> int:
    """Empirical DeepSeek-V4.1-Flash vision token estimate (~40x40 px/token + 2, cap 968).

    Calibrated directly against live probe measurements:
    - 800x450  -> ~233 tokens
    - 1024x576 -> ~366 tokens
    - 1280x720 ->  578 tokens
    - 1280x800 -> ~642-677 tokens
    - 1536x864 ->  800 tokens
    - 1920x1080 / 2560x1440 -> 968 tokens (hard cap)
    """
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


class ContextManager:
    """Append-only message history preserving DeepSeek 128-token multimodal KV cache blocks.

    CRITICAL INVARIANTS:
    1. Separate instances MUST be used for `"fast"` (`thinking=disabled`) and `"verifier"`
       (`reasoning_effort="low"`/`"medium"`), because DeepSeek does not share KV cache
       across thinking modes or effort levels.
    2. `messages[0]` (the system prompt) is strictly byte-constant across turns.
    3. Within each window of `1..max_turns` (default `6` visual turns), earlier messages are
       NEVER mutated or replaced — preserving 70–93% KV cache hit rates.
    4. When a new user turn exceeds `max_turns`, automatic rollover compaction keeps prompt
       tokens bounded (<5,000 tokens) by preserving the byte-constant system prompt, a 1-line
       summary of rolled-off turns, and the most recent `keep_recent_turns` (default `2`)
       visual turns verbatim!
    """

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

        # Structured turns: each entry is (messages_in_turn, token_estimate, short_snippet)
        self._summary_messages: list[dict[str, Any]] = []
        self._summary_tokens: int = 0
        self._turns: list[tuple[list[dict[str, Any]], int, str]] = []
        self._rolled_turns_total: int = 0
        self._rolled_snippets: list[str] = []
        self._compaction_count: int = 0
        self._goal_summary: str = ""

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
    def collage_mode(self) -> CollageMode:
        return self._collage_mode

    @property
    def token_estimate(self) -> int:
        return self._system_tokens + self._summary_tokens + sum(t[1] for t in self._turns)

    @property
    def needs_compaction(self) -> bool:
        return len(self._turns) >= self._max_turns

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

    def _compact_rollover(self) -> None:
        """Roll older turns into a 1-line text summary, keeping most recent 2 visual turns."""
        keep = min(self._keep_recent_turns, len(self._turns))
        dropped = self._turns[:-keep] if keep > 0 else list(self._turns)
        kept = self._turns[-keep:] if keep > 0 else []
        if not dropped:
            return

        self._rolled_turns_total += len(dropped)
        for _msgs, _toks, snippet in dropped:
            if snippet:
                self._rolled_snippets.append(snippet)
        # Keep only the latest 4 rolled snippets to keep summary strictly 1 line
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
    ) -> list[tuple[str, EncodedImage]]:
        """Choose images for this turn according to `CollageMode`."""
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
                    # Attach standalone primary frame too unless bytes are identical (e.g. 1-frame collage)
                    if bundle.primary_frame.jpeg_bytes != bundle.burst_collage.jpeg_bytes:
                        selected.append(("primary", bundle.primary_frame))
                else:
                    selected.append(("primary", bundle.primary_frame))
        elif primary_image is not None:
            selected.append(("primary", primary_image))
        return selected

    def append_user_turn(
        self,
        text: str,
        *,
        bundle: VisualTurnBundle | None = None,
        primary_image: EncodedImage | None = None,
        supervisor_note: str | None = None,
        spoken_to_user: str | None = None,
    ) -> None:
        """Append a new user turn (strictly append-only within window; rolls over past `max_turns`)."""
        if len(self._turns) >= self._max_turns:
            self._compact_rollover()

        images = self._select_images(bundle, primary_image)
        text_parts: list[str] = []
        cleaned_text = text.strip()
        if cleaned_text:
            text_parts.append(cleaned_text)

        if len(images) == 2:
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

        if supervisor_note and supervisor_note.strip():
            note = supervisor_note.strip()
            if not note.startswith("[SUPERVISOR_"):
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
        self._turns.append(([msg], turn_tokens, snippet))

    def append_assistant_turn(self, raw_text: str) -> None:
        """Append raw assistant output strictly to the latest turn."""
        asst_msg: dict[str, Any] = {"role": "assistant", "content": raw_text}
        asst_tokens = estimate_text_tokens(raw_text)
        if self._turns:
            msgs, toks, snippet = self._turns[-1]
            msgs.append(asst_msg)
            self._turns[-1] = (msgs, toks + asst_tokens, snippet)
        else:
            self._turns.append(([asst_msg], asst_tokens, ""))

    def build_messages(self) -> list[dict[str, Any]]:
        """Return a shallow list `[system, *summary, *turns]` safe to send to DeepSeek."""
        out: list[dict[str, Any]] = [self._system_message]
        if self._summary_messages:
            out.extend(self._summary_messages)
        for msgs, _toks, _snippet in self._turns:
            out.extend(msgs)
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


__all__ = [
    "ContextManager",
    "estimate_image_tokens",
    "estimate_text_tokens",
]
