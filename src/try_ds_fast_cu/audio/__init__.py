"""Public API for microphone capture, dual-gate VAD, DeepSeek ASR, and concurrent TTS."""

from .asr_client import DeepSeekAsrClient, pcm16_to_wav_bytes
from .capture import AudioCaptureService, downsample_48k_to_16k, resample_pcm16
from .tts_service import TtsService, parse_rate_to_multiplier, sanitize_tts_text
from .vad import VadSegmenter, compute_rms, normalize_rms

__all__ = [
    "AudioCaptureService",
    "DeepSeekAsrClient",
    "TtsService",
    "VadSegmenter",
    "compute_rms",
    "downsample_48k_to_16k",
    "normalize_rms",
    "parse_rate_to_multiplier",
    "pcm16_to_wav_bytes",
    "resample_pcm16",
    "sanitize_tts_text",
]
