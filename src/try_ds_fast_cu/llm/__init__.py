"""DeepSeek Dual-Track LLM subsystem (schemas, prompts, SSE action parser, KV context, HTTP/2 client)."""

from .client import DeepSeekApiError, DeepSeekClient, format_exception_detail
from .context_manager import ContextManager, estimate_image_tokens, estimate_text_tokens
from .prompts import (
    FAST_TRACK_SYSTEM_PROMPT,
    PRECISION_JUDGE_SYSTEM_PROMPT,
    VERIFIER_SYSTEM_PROMPT,
)
from .schemas import (
    ALL_ACTION_OPS,
    FAST_ACTION_JSON_SCHEMA,
    PRECISION_JUDGE_JSON_SCHEMA,
    extract_json_object,
    parse_fast_track_payload,
    parse_precision_judge_json,
    parse_verifier_verdict_json,
    strip_markdown_fences,
)
from .stream_parser import IncrementalActionStreamParser

__all__ = [
    "ALL_ACTION_OPS",
    "FAST_ACTION_JSON_SCHEMA",
    "FAST_TRACK_SYSTEM_PROMPT",
    "PRECISION_JUDGE_JSON_SCHEMA",
    "PRECISION_JUDGE_SYSTEM_PROMPT",
    "VERIFIER_SYSTEM_PROMPT",
    "IncrementalActionStreamParser",
    "ContextManager",
    "DeepSeekClient",
    "DeepSeekApiError",
    "format_exception_detail",
    "estimate_image_tokens",
    "estimate_text_tokens",
    "extract_json_object",
    "parse_fast_track_payload",
    "parse_precision_judge_json",
    "parse_verifier_verdict_json",
    "strip_markdown_fences",
]
