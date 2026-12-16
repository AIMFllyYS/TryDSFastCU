"""Incremental O(n) streaming parser extracting actions, `say`, and `thought` mid-SSE."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from enum import Enum, auto

from ..core.models import ActionSpec

logger = logging.getLogger(__name__)


class _ParserState(Enum):
    SEEK_ROOT = auto()
    SEEK_KEY = auto()
    READ_KEY = auto()
    SEEK_COLON = auto()
    SEEK_VALUE = auto()
    CAPTURE_STR_VALUE = auto()
    SKIP_VALUE_STR = auto()
    SKIP_VALUE_PRIMITIVE = auto()
    SKIP_VALUE_COMPOSITE = auto()
    IN_ACTIONS_ARRAY = auto()
    READ_ACTION_OBJ = auto()
    DONE = auto()


class IncrementalActionStreamParser:
    """Single-pass O(n) JSON lexer emitting each `ActionSpec` plus `say` and `thought` mid-SSE.

    Guarantees:
    - O(n) character-by-character processing across arbitrary chunk boundaries (including 1-char SSE chunks).
    - Handles escaped quotes (`\\"`), escaped backslashes (`\\\\`), Unicode escapes (`\\uXXXX`),
      braces/brackets inside strings, nested arrays/objects (e.g. `keys: ["ctrl", "c"]`),
      empty `"actions": []`, and UTF-8 Chinese text.
    - Detects top-level `"say": "..."` and `"thought": "..."` strings the instant their closing
      quote arrives — BEFORE the remainder of the JSON object finishes streaming!
    - Correctly skips preceding top-level keys (including string decoys) if key order varies.
    """

    def __init__(
        self,
        *,
        on_say_ready: Callable[[str], None] | None = None,
    ) -> None:
        self._on_say_ready = on_say_ready
        self.reset()

    def reset(self) -> None:
        self._state: _ParserState = _ParserState.SEEK_ROOT
        self._raw_parts: list[str] = []
        self._actions: list[ActionSpec] = []
        self._action_index: int = 0
        self._actions_complete: bool = False

        # Top-level key & string/composite value scanning state
        self._key_chars: list[str] = []
        self._current_key: str = ""
        self._in_str: bool = False
        self._escaped: bool = False
        self._skip_depth: int = 0

        # Active action object capture inside `"actions": [ ... ]`
        self._obj_chars: list[str] = []
        self._obj_depth: int = 0

        # Mid-stream string field capture for `"say"` and `"thought"`
        self._capture_target_key: str = ""
        self._capture_str_chars: list[str] = []
        self._say: str | None = None
        self._thought: str | None = None
        self._say_emitted: bool = False
        self._thought_emitted: bool = False

    @property
    def full_text(self) -> str:
        return "".join(self._raw_parts)

    @property
    def actions(self) -> list[ActionSpec]:
        return list(self._actions)

    @property
    def actions_complete(self) -> bool:
        return self._actions_complete

    @property
    def say(self) -> str | None:
        return self._say

    @property
    def thought(self) -> str | None:
        return self._thought

    def extract_say(self) -> str | None:
        """Return the completed top-level `"say"` string if finished streaming, else `None`."""
        return self._say

    def extract_thought(self) -> str | None:
        """Return the completed top-level `"thought"` string if finished streaming, else `None`."""
        return self._thought

    def feed(self, chunk: str) -> list[ActionSpec]:
        """Feed an SSE content delta and return any newly completed `ActionSpec` items."""
        actions, _say, _thought = self.feed_with_fields(chunk)
        return actions

    def feed_with_fields(
        self,
        chunk: str,
    ) -> tuple[list[ActionSpec], str | None, str | None]:
        """Feed an SSE chunk and return `(new_actions, newly_ready_say, newly_ready_thought)`.

        `newly_ready_say` and `newly_ready_thought` are each returned at most once, on the exact
        chunk in which their closing JSON quote arrives.
        """
        if not chunk:
            return [], None, None
        self._raw_parts.append(chunk)
        if self._state is _ParserState.DONE:
            return [], None, None

        emitted_actions: list[ActionSpec] = []
        newly_ready_say: str | None = None
        newly_ready_thought: str | None = None

        for ch in chunk:
            action = self._step(ch)
            if action is not None:
                self._actions.append(action)
                emitted_actions.append(action)
            if self._say is not None and not self._say_emitted:
                self._say_emitted = True
                newly_ready_say = self._say
                if self._on_say_ready is not None:
                    self._on_say_ready(self._say)
            if self._thought is not None and not self._thought_emitted:
                self._thought_emitted = True
                newly_ready_thought = self._thought

        return emitted_actions, newly_ready_say, newly_ready_thought

    def _step(self, ch: str) -> ActionSpec | None:
        state = self._state

        if state is _ParserState.DONE:
            return None

        if state is _ParserState.SEEK_ROOT:
            if ch == "{":
                self._state = _ParserState.SEEK_KEY
            return None

        if state is _ParserState.SEEK_KEY:
            if ch == '"':
                self._key_chars = []
                self._escaped = False
                self._state = _ParserState.READ_KEY
            elif ch == "}":
                self._state = _ParserState.DONE
            return None

        if state is _ParserState.READ_KEY:
            if self._escaped:
                self._key_chars.append(ch)
                self._escaped = False
            elif ch == "\\":
                self._escaped = True
            elif ch == '"':
                self._current_key = "".join(self._key_chars)
                self._state = _ParserState.SEEK_COLON
            else:
                self._key_chars.append(ch)
            return None

        if state is _ParserState.SEEK_COLON:
            if ch == ":":
                self._state = _ParserState.SEEK_VALUE
            return None

        if state is _ParserState.SEEK_VALUE:
            if ch in " \t\r\n":
                return None
            if self._current_key == "actions" and ch == "[":
                self._state = _ParserState.IN_ACTIONS_ARRAY
                return None
            if self._current_key in ("say", "thought") and ch == '"':
                self._capture_target_key = self._current_key
                self._capture_str_chars = ['"']
                self._escaped = False
                self._state = _ParserState.CAPTURE_STR_VALUE
                return None
            # Skip any other top-level field cleanly
            if ch == '"':
                self._escaped = False
                self._state = _ParserState.SKIP_VALUE_STR
            elif ch in "{[":
                self._skip_depth = 1
                self._in_str = False
                self._escaped = False
                self._state = _ParserState.SKIP_VALUE_COMPOSITE
            else:
                self._state = _ParserState.SKIP_VALUE_PRIMITIVE
            return None

        if state is _ParserState.CAPTURE_STR_VALUE:
            self._capture_str_chars.append(ch)
            if self._escaped:
                self._escaped = False
            elif ch == "\\":
                self._escaped = True
            elif ch == '"':
                raw_literal = "".join(self._capture_str_chars)
                self._capture_str_chars = []
                self._finalize_captured_string(self._capture_target_key, raw_literal)
                self._state = _ParserState.SEEK_KEY
            return None

        if state is _ParserState.SKIP_VALUE_STR:
            if self._escaped:
                self._escaped = False
            elif ch == "\\":
                self._escaped = True
            elif ch == '"':
                self._state = _ParserState.SEEK_KEY
            return None

        if state is _ParserState.SKIP_VALUE_PRIMITIVE:
            if ch == ",":
                self._state = _ParserState.SEEK_KEY
            elif ch == "}":
                self._state = _ParserState.DONE
            return None

        if state is _ParserState.SKIP_VALUE_COMPOSITE:
            if self._in_str:
                if self._escaped:
                    self._escaped = False
                elif ch == "\\":
                    self._escaped = True
                elif ch == '"':
                    self._in_str = False
                return None
            if ch == '"':
                self._in_str = True
            elif ch in "{[":
                self._skip_depth += 1
            elif ch in "}]":
                self._skip_depth -= 1
                if self._skip_depth <= 0:
                    self._state = _ParserState.SEEK_KEY
            return None

        if state is _ParserState.IN_ACTIONS_ARRAY:
            if ch in " \t\r\n,":
                return None
            if ch == "{":
                self._obj_chars = ["{"]
                self._obj_depth = 1
                self._in_str = False
                self._escaped = False
                self._state = _ParserState.READ_ACTION_OBJ
            elif ch == "]":
                self._actions_complete = True
                # Continue scanning top-level keys (`say`, `thought`, etc.)!
                self._state = _ParserState.SEEK_KEY
            return None

        if state is _ParserState.READ_ACTION_OBJ:
            self._obj_chars.append(ch)
            if self._in_str:
                if self._escaped:
                    self._escaped = False
                elif ch == "\\":
                    self._escaped = True
                elif ch == '"':
                    self._in_str = False
                return None

            if ch == '"':
                self._in_str = True
            elif ch == "{":
                self._obj_depth += 1
            elif ch == "}":
                self._obj_depth -= 1
                if self._obj_depth == 0:
                    raw_obj_str = "".join(self._obj_chars)
                    self._obj_chars = []
                    self._state = _ParserState.IN_ACTIONS_ARRAY
                    return self._parse_action(raw_obj_str)
            return None

        return None

    def _finalize_captured_string(self, key: str, raw_literal: str) -> None:
        try:
            decoded = json.loads(raw_literal)
        except json.JSONDecodeError as exc:
            logger.warning("Failed to decode streamed string field %r: %s", key, exc)
            return
        if not isinstance(decoded, str):
            return
        if key == "say" and self._say is None:
            self._say = decoded
        elif key == "thought" and self._thought is None:
            self._thought = decoded

    def _parse_action(self, raw_obj_str: str) -> ActionSpec | None:
        try:
            raw = json.loads(raw_obj_str)
        except json.JSONDecodeError as exc:
            logger.warning("Failed to parse streamed action JSON: %s | raw=%r", exc, raw_obj_str[:200])
            return None
        if not isinstance(raw, dict):
            return None
        action = ActionSpec.from_raw_dict(raw, index=self._action_index)
        if not action.op:
            return None
        self._action_index += 1
        return action


__all__ = ["IncrementalActionStreamParser"]
