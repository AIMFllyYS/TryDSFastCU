"""Multi-tier concurrent real-time TTS service with instant barge-in & echo gating.

Zero new mandatory PyPI dependencies:
- Tier 1 (Primary Natural Voice): DeepSeek native HTTP/2 streaming PCM
  (`POST /v1/tools/tts`, `format="pcm"`, raw 24 kHz 16-bit mono PCM over the shared
  warm `DeepSeekClient.http_client` pool — NEVER `format="wav"` due to bogus RIFF nframes).
- Tier 2 (Urgent Safety / Instant Local / Offline Fallback): Persistent hidden
  (`CREATE_NO_WINDOW`) Windows 11 WinRT `Windows.Media.SpeechSynthesis` OneCore worker
  (preferring `Microsoft Yaoyao`/`Kangkang`/`Huihui`) with automatic SAPI fallback
  (~10-25 ms warm synthesis, zero network).
- Tier 3 (Optional Lazy-Import): `edge-tts` + `miniaudio` only if explicitly configured
  and installed; otherwise falls back cleanly to Tier 1/2.

All tiers stream into a single interruptible `sounddevice.OutputStream` player with
`<10 ms` barge-in cancellation (`stop_immediately()`), live volume scaling (including
bit-exact silent `volume == 0.0` mode for automated tests), and balanced
`on_speaking_change(True -> False)` echo-gate notifications.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import io
import json
import logging
import queue
import re
import subprocess
import sys
import threading
import time
import wave
import weakref
from collections import deque
from collections.abc import Callable
from typing import Any

import httpx
import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - defensive headless fallback
    sd = None  # type: ignore[assignment]

from try_ds_fast_cu.core.config import AppConfig, ModelConfig, TtsConfig, get_api_key
from try_ds_fast_cu.core.models import TtsPriority, TtsResult

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_TTS_PATH = "/v1/tools/tts"
DEEPSEEK_PCM_SAMPLE_RATE = 24000
DEEPSEEK_VOICES: tuple[str, ...] = ("stella", "tide")
AUTO_LOCAL_MAX_CHARS = 32
_CLAUSE_BOUNDARIES = ("。", "！", "？", "；", ".", "!", "?", ";", "，", ",")


def _format_exc(exc: BaseException) -> str:
    """Format exceptions cleanly as `TypeName: detail` (never blank)."""
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else f"{type(exc).__name__}: {exc!r}"

_MD_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_SYMBOLS_RE = re.compile(r"[`*_~#>|]+")
_EMOJI_RE = re.compile(
    "["
    "\U0001f300-\U0001faff"
    "\U00002600-\U000027bf"
    "\U0000fe0e-\U0000fe0f"
    "\U0000200d"
    "]+",
    flags=re.UNICODE,
)
_WHITESPACE_RE = re.compile(r"\s+")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Persistent hidden WinRT OneCore worker (base64 JSON line in -> OK:<b64 wav> or ERR:<msg> out).
_PS_WINRT_WORKER = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await-WinRT($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
$voices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices
$defaultVoice = $voices | Where-Object { $_.DisplayName -like '*Yaoyao*' } | Select-Object -First 1
if (-not $defaultVoice) { $defaultVoice = $voices | Where-Object { $_.DisplayName -like '*Kangkang*' } | Select-Object -First 1 }
if (-not $defaultVoice) { $defaultVoice = $voices | Where-Object { $_.Language -like 'zh-*' } | Select-Object -First 1 }
if ($defaultVoice) { $synth.Voice = $defaultVoice }
$currentVoiceName = if ($synth.Voice) { $synth.Voice.DisplayName } else { 'Default' }
[Console]::Out.WriteLine("READY:" + $currentVoiceName)
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq "__EXIT__") { break }
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $reqJson = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line))
        $req = $reqJson | ConvertFrom-Json
        $text = [string]$req.text
        $reqVoice = [string]$req.voice
        if ($reqVoice -and $reqVoice -ne $currentVoiceName) {
            $match = $voices | Where-Object { $_.DisplayName -like "*$reqVoice*" -or $_.Id -like "*$reqVoice*" } | Select-Object -First 1
            if ($match) {
                $synth.Voice = $match
                $currentVoiceName = $match.DisplayName
            }
        }
        if ($req.rate_mult) {
            try {
                $r = [Math]::Max(0.5, [Math]::Min(6.0, [double]$req.rate_mult))
                $synth.Options.SpeakingRate = $r
            } catch {}
        }
        $stream = Await-WinRT ($synth.SynthesizeTextToStreamAsync($text)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
        $size = [uint32]$stream.Size
        $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
        $null = Await-WinRT ($reader.LoadAsync($size)) ([uint32])
        $bytes = New-Object byte[] $size
        $reader.ReadBytes($bytes)
        $reader.Dispose()
        $stream.Dispose()
        [Console]::Out.WriteLine("OK:" + [Convert]::ToBase64String($bytes))
        [Console]::Out.Flush()
    } catch {
        $msg = $_.Exception.Message -replace "[\r\n]+", " "
        [Console]::Out.WriteLine("ERR:" + $msg)
        [Console]::Out.Flush()
    }
}
$synth.Dispose()
"""

# Persistent hidden SAPI Desktop fallback worker (raw 16kHz 16-bit mono PCM).
_PS_SAPI_WORKER = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$allVoices = $synth.GetInstalledVoices()
$zh = ($allVoices | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh-*' } | Select-Object -First 1).VoiceInfo.Name
if ($zh) { $synth.SelectVoice($zh) }
$currentVoiceName = if ($zh) { $zh } else { 'Default' }
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono
)
[Console]::Out.WriteLine("READY:" + $currentVoiceName)
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq "__EXIT__") { break }
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $reqJson = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line))
        $req = $reqJson | ConvertFrom-Json
        $text = [string]$req.text
        $reqVoice = [string]$req.voice
        if ($reqVoice -and $reqVoice -ne $currentVoiceName) {
            $match = ($allVoices | Where-Object { $_.VoiceInfo.Name -like "*$reqVoice*" } | Select-Object -First 1).VoiceInfo.Name
            if ($match) {
                $synth.SelectVoice($match)
                $currentVoiceName = $match
            }
        }
        if ($req.rate_mult) {
            $sapiRate = [int][Math]::Round(([double]$req.rate_mult - 1.0) * 10.0)
            $synth.Rate = [Math]::Max(-10, [Math]::Min(10, $sapiRate))
        }
        $ms = New-Object System.IO.MemoryStream
        $synth.SetOutputToAudioStream($ms, $fmt)
        $synth.Speak($text)
        $synth.SetOutputToNull()
        $b64 = [Convert]::ToBase64String($ms.ToArray())
        $ms.Dispose()
        [Console]::Out.WriteLine("OK:" + $b64)
        [Console]::Out.Flush()
    } catch {
        $msg = $_.Exception.Message -replace "[\r\n]+", " "
        [Console]::Out.WriteLine("ERR:" + $msg)
        [Console]::Out.Flush()
    }
}
$synth.Dispose()
"""

_LIVE_WORKERS: weakref.WeakSet[_WindowsLocalTtsWorker] = weakref.WeakSet()


def _cleanup_all_local_workers() -> None:
    for worker in list(_LIVE_WORKERS):
        try:
            worker.close()
        except Exception:
            pass


atexit.register(_cleanup_all_local_workers)


def sanitize_tts_text(text: str, max_chars: int = 80) -> str:
    """Strip markdown/emojis and truncate cleanly at sentence/clause boundaries."""
    if not text:
        return ""
    cleaned = _MD_CODE_FENCE_RE.sub(" ", text)
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _EMOJI_RE.sub("", cleaned)
    cleaned = _MD_SYMBOLS_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if not cleaned:
        return ""

    limit = max(1, int(max_chars))
    if len(cleaned) <= limit:
        return cleaned

    head = cleaned[:limit]
    min_cut = max(1, limit // 3)
    best_pos = -1
    for sep in _CLAUSE_BOUNDARIES:
        pos = head.rfind(sep)
        if pos >= min_cut and pos > best_pos:
            best_pos = pos
    if best_pos >= min_cut:
        return head[: best_pos + 1].strip()

    # For space-delimited English text, avoid cutting mid-word when feasible
    space_pos = head.rfind(" ")
    if space_pos >= min_cut and all(ord(c) < 128 for c in head[space_pos:]):
        return head[:space_pos].strip()

    return head.strip()


def parse_rate_to_multiplier(rate: str) -> float:
    """Convert `TtsConfig.rate` (e.g. `'+10%'`, `'-15%'`, `'1.2'`) into a float multiplier."""
    raw = (rate or "").strip()
    if not raw:
        return 1.0
    try:
        if raw.endswith("%"):
            pct = float(raw[:-1].strip())
            mult = 1.0 + (pct / 100.0)
        else:
            mult = float(raw)
        return max(0.5, min(2.5, mult))
    except ValueError:
        return 1.0


def _resolve_deepseek_voice(configured_voice: str) -> str:
    v = configured_voice.strip().lower()
    if v in DEEPSEEK_VOICES:
        return v
    return "stella"


def _resolve_windows_voice(configured_voice: str) -> str:
    v = configured_voice.strip()
    if not v or v.lower() in DEEPSEEK_VOICES or "neural" in v.lower():
        return ""  # Let worker keep default Yaoyao / zh-CN voice
    return v


def _resolve_edge_voice(configured_voice: str) -> str:
    v = configured_voice.strip()
    if v and "neural" in v.lower():
        return v
    return "zh-CN-XiaoxiaoNeural"


class _InterruptiblePcmPlayer:
    """Non-blocking chunked PortAudio player with `<10 ms` barge-in & silent `volume=0.0`."""

    def __init__(
        self,
        *,
        sample_rate: int,
        volume_getter: Callable[[], float],
        cancel_event: threading.Event,
    ) -> None:
        self._sample_rate = int(sample_rate)
        self._volume_getter = volume_getter
        self._cancel_event = cancel_event
        self._block_samples = max(1, self._sample_rate // 50)  # 20ms block
        self._block_bytes = self._block_samples * 2
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._stream_lock = threading.Lock()
        self._stream: Any = None
        self._thread: threading.Thread | None = None
        self._total_pcm_bytes: int = 0
        self._error: str = ""
        self._closed_input: bool = False

    @property
    def total_pcm_bytes(self) -> int:
        return self._total_pcm_bytes

    @property
    def audio_duration_ms(self) -> float:
        if self._sample_rate <= 0:
            return 0.0
        return (self._total_pcm_bytes / (2.0 * float(self._sample_rate))) * 1000.0

    @property
    def error(self) -> str:
        return self._error

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run,
            name="tts-pcm-player",
            daemon=True,
        )
        self._thread.start()

    def feed(self, pcm16_bytes: bytes) -> None:
        if not pcm16_bytes or self._cancel_event.is_set() or self._closed_input:
            return
        self._queue.put(pcm16_bytes)

    def finish_input(self) -> None:
        if not self._closed_input:
            self._closed_input = True
            self._queue.put(None)

    def abort(self) -> None:
        self._cancel_event.set()
        # Drain pending audio so playback stops immediately
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._closed_input = True
        self._queue.put(None)
        with self._stream_lock:
            stream = self._stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass

    def join(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def _scale_samples(self, raw_block: bytes) -> np.ndarray:
        n_samples = len(raw_block) // 2
        vol = max(0.0, min(1.0, float(self._volume_getter())))
        if vol <= 0.0:
            # Guaranteed bit-exact silence even when writing through real PortAudio hardware
            return np.zeros(n_samples, dtype=np.int16)
        samples = np.frombuffer(raw_block[: n_samples * 2], dtype=np.int16)
        if vol >= 0.999:
            return samples
        scaled = np.rint(samples.astype(np.float32) * vol)
        return np.clip(scaled, -32768, 32767).astype(np.int16)

    def _run(self) -> None:
        stream: Any = None
        try:
            if sd is not None:
                try:
                    stream = sd.OutputStream(
                        samplerate=self._sample_rate,
                        channels=1,
                        dtype="int16",
                        blocksize=self._block_samples,
                        latency="low",
                    )
                    stream.start()
                    with self._stream_lock:
                        self._stream = stream
                except Exception as exc:
                    stream = None
                    if self._volume_getter() > 0.0:
                        self._error = _format_exc(exc)
                    logger.warning("TTS OutputStream unavailable (%s); continuing silently", exc)

            pending = bytearray()
            while True:
                if self._cancel_event.is_set():
                    break
                try:
                    item = self._queue.get(timeout=0.05)
                except queue.Empty:
                    continue

                if item is None:
                    # Flush remaining aligned bytes before exiting
                    if not self._cancel_event.is_set() and len(pending) >= 2:
                        usable = len(pending) & ~1
                        self._write_block(stream, bytes(pending[:usable]))
                        pending.clear()
                    break

                pending.extend(item)
                while len(pending) >= self._block_bytes:
                    if self._cancel_event.is_set():
                        break
                    block = bytes(pending[: self._block_bytes])
                    del pending[: self._block_bytes]
                    self._write_block(stream, block)
        except Exception as exc:
            if not self._cancel_event.is_set():
                self._error = _format_exc(exc)
                logger.warning("TTS playback error: %s", exc)
        finally:
            with self._stream_lock:
                self._stream = None
            if stream is not None:
                try:
                    if self._cancel_event.is_set():
                        stream.abort()
                    else:
                        stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass

    def _write_block(self, stream: Any, block_bytes: bytes) -> None:
        if self._cancel_event.is_set():
            return
        usable = len(block_bytes) & ~1
        if usable <= 0:
            return
        samples = self._scale_samples(block_bytes[:usable])
        self._total_pcm_bytes += usable
        if stream is not None:
            try:
                stream.write(samples.reshape(-1, 1))
            except Exception as exc:
                if not self._cancel_event.is_set():
                    raise exc


class _WindowsLocalTtsWorker:
    """Persistent hidden PowerShell WinRT OneCore worker with SAPI fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._mode: str = ""  # "winrt" or "sapi"
        self._voice_name: str = ""
        self._closed: bool = False
        _LIVE_WORKERS.add(self)

    @property
    def is_supported(self) -> bool:
        return sys.platform == "win32"

    @property
    def active_voice(self) -> str:
        with self._lock:
            return self._voice_name

    @property
    def active_mode(self) -> str:
        with self._lock:
            return self._mode

    def synthesize(
        self,
        text: str,
        *,
        voice: str = "",
        rate_mult: float = 1.0,
    ) -> tuple[bytes, int, str]:
        """Return `(pcm16_bytes, sample_rate, voice_name)` synchronously (~10-25 ms warm)."""
        if not self.is_supported:
            raise RuntimeError("Windows local TTS is only supported on win32")

        with self._lock:
            if self._closed:
                raise RuntimeError("Local TTS worker is closed")

            last_err: Exception | None = None
            for attempt in range(2):
                try:
                    self._ensure_started_locked()
                    return self._request_locked(text, voice=voice, rate_mult=rate_mult)
                except Exception as exc:
                    last_err = exc
                    logger.debug("Local TTS worker attempt %d failed: %s", attempt + 1, exc)
                    self._terminate_locked()
            raise RuntimeError(f"Windows local TTS failed: {last_err}")

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._terminate_locked()

    def _ensure_started_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return

        self._terminate_locked()
        errors: list[str] = []
        for mode, script in (("winrt", _PS_WINRT_WORKER), ("sapi", _PS_SAPI_WORKER)):
            proc: subprocess.Popen[str] | None = None
            try:
                proc = subprocess.Popen(
                    [
                        "powershell",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-Command",
                        script,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    creationflags=_CREATE_NO_WINDOW,
                )
                assert proc.stdout is not None and proc.stdin is not None
                ready = proc.stdout.readline().strip()
                if ready.startswith("READY:"):
                    self._proc = proc
                    self._mode = mode
                    self._voice_name = ready.split(":", 1)[1].strip() or mode
                    logger.info(
                        "Windows local TTS worker ready (mode=%s, voice=%s)",
                        mode,
                        self._voice_name,
                    )
                    return
                err_out = ""
                if proc.stderr is not None:
                    try:
                        err_out = proc.stderr.read()[:300]
                    except Exception:
                        pass
                errors.append(f"{mode}: ready={ready!r} stderr={err_out!r}")
                proc.kill()
            except Exception as exc:
                errors.append(f"{mode}: {type(exc).__name__}: {exc}")
                if proc is not None:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        raise RuntimeError("Failed to start Windows local TTS worker: " + "; ".join(errors))

    def _request_locked(
        self,
        text: str,
        *,
        voice: str,
        rate_mult: float,
    ) -> tuple[bytes, int, str]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("Local TTS worker process unavailable")

        req_payload = json.dumps(
            {"text": text, "voice": voice, "rate_mult": round(float(rate_mult), 3)},
            ensure_ascii=False,
        )
        encoded = base64.b64encode(req_payload.encode("utf-8")).decode("ascii")
        proc.stdin.write(encoded + "\n")
        proc.stdin.flush()

        resp_line = proc.stdout.readline().strip()
        if not resp_line:
            raise RuntimeError("Local TTS worker closed stdout unexpectedly")
        if resp_line.startswith("ERR:"):
            raise RuntimeError(resp_line[4:].strip() or "Worker synthesis error")
        if not resp_line.startswith("OK:"):
            raise RuntimeError(f"Unexpected local TTS worker output: {resp_line[:120]!r}")

        raw = base64.b64decode(resp_line[3:])
        if not raw:
            return b"", 16000, self._voice_name

        if self._mode == "winrt" and raw.startswith(b"RIFF"):
            with wave.open(io.BytesIO(raw), "rb") as wf:
                sr = wf.getframerate()
                n_ch = wf.getnchannels()
                pcm = wf.readframes(wf.getnframes())
            if n_ch > 1:
                arr = np.frombuffer(pcm, dtype=np.int16).reshape(-1, n_ch)[:, 0]
                pcm = np.ascontiguousarray(arr, dtype=np.int16).tobytes()
            return pcm, int(sr), self._voice_name

        # SAPI mode emits raw 16kHz 16-bit mono PCM directly
        usable = len(raw) & ~1
        return raw[:usable], 16000, self._voice_name

    def _terminate_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._mode = ""
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write("__EXIT__\n")
                    proc.stdin.flush()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=1.0)
        except Exception:
            pass
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass


class TtsService:
    """Multi-tier concurrent TTS service implementing `TtsServiceProtocol`."""

    def __init__(
        self,
        config: AppConfig | TtsConfig | None = None,
        http_client: httpx.AsyncClient | None = None,
        on_speaking_change: Callable[[bool], None] | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        model_cfg: ModelConfig | None = None
        if isinstance(config, AppConfig):
            tts_cfg = config.tts
            model_cfg = config.model
        elif isinstance(config, TtsConfig):
            tts_cfg = config
        else:
            tts_cfg = TtsConfig()

        self._config: TtsConfig = tts_cfg
        self._http_client: httpx.AsyncClient | None = http_client
        self._owns_client: bool = http_client is None
        self._api_key_override: str | None = api_key
        self._base_url: str = (
            base_url
            if base_url is not None
            else (model_cfg.base_url if model_cfg is not None else DEFAULT_BASE_URL)
        ).rstrip("/")
        self._timeout_s: float = float(
            min(model_cfg.request_timeout_s, 30.0) if model_cfg is not None else 20.0
        )
        self._on_speaking_change: Callable[[bool], None] | None = on_speaking_change

        self._local_worker = _WindowsLocalTtsWorker()

        self._state_lock = threading.Lock()
        self._play_lock: asyncio.Lock | None = None
        self._play_lock_loop: asyncio.AbstractEventLoop | None = None
        self._gen: int = 0
        self._queued_gen: int = 0
        self._active_cancel: threading.Event | None = None
        self._active_player: _InterruptiblePcmPlayer | None = None
        self._active_stream_task: asyncio.Task[Any] | None = None
        self._active_loop: asyncio.AbstractEventLoop | None = None
        self._is_speaking: bool = False
        self._current_spoken_text: str = ""
        self._current_spoken_start_mono: float = 0.0
        self._last_spoken_end_mono: float = 0.0
        self._recent_spoken: deque[tuple[str, float, float]] = deque(maxlen=12)

    @property
    def config(self) -> TtsConfig:
        return self._config

    @property
    def is_speaking(self) -> bool:
        with self._state_lock:
            return self._is_speaking

    @property
    def current_spoken_text(self) -> str:
        with self._state_lock:
            return self._current_spoken_text

    @property
    def last_spoken_end_mono(self) -> float:
        with self._state_lock:
            return self._last_spoken_end_mono

    def get_recent_spoken_texts(self, window_s: float = 8.0) -> list[str]:
        """Return currently spoken and recently finished TTS texts within `window_s` for self-echo filtering."""
        now = time.monotonic()
        out: list[str] = []
        with self._state_lock:
            if self._is_speaking and self._current_spoken_text:
                out.append(self._current_spoken_text)
            for txt, _start_t, end_t in reversed(self._recent_spoken):
                if (now - end_t) <= window_s and txt and txt not in out:
                    out.append(txt)
        return out

    @property
    def is_available(self) -> bool:
        if not self._config.enabled:
            return False
        provider = self._config.provider
        if provider == "windows_local":
            return self._local_worker.is_supported
        if self._local_worker.is_supported:
            return True
        return self._http_client is not None or bool(self._resolve_api_key())

    def update_config(self, config: AppConfig | TtsConfig) -> None:
        """Apply updated TTS (or AppConfig) settings live without restarting pools."""
        if isinstance(config, AppConfig):
            new_tts = config.tts
            new_base_url = config.model.base_url.rstrip("/")
        else:
            new_tts = config
            new_base_url = None

        was_enabled = self._config.enabled
        self._config = new_tts
        if new_base_url is not None:
            self._base_url = new_base_url
            if self._owns_client and self._http_client is not None:
                self._http_client.base_url = httpx.URL(self._base_url)

        if was_enabled and not new_tts.enabled:
            self.stop_immediately()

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

    def stop_immediately(self) -> None:
        """Abort any active HTTP TTS stream and PortAudio playback in `<15 ms`."""
        with self._state_lock:
            self._gen += 1
            self._queued_gen += 1
            cancel_ev = self._active_cancel
            player = self._active_player
            stream_task = self._active_stream_task
            loop = self._active_loop

        if cancel_ev is not None:
            cancel_ev.set()
        if player is not None:
            player.abort()
        if stream_task is not None and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stream_task.cancel)
            except RuntimeError:
                pass

    async def aclose(self) -> None:
        """Stop active playback, terminate persistent local worker, and close owned HTTP client."""
        with self._state_lock:
            player = self._active_player
        self.stop_immediately()
        if player is not None:
            await asyncio.to_thread(player.join, 0.5)
        self._local_worker.close()
        if self._owns_client and self._http_client is not None:
            client = self._http_client
            self._http_client = None
            await client.aclose()

    async def __aenter__(self) -> TtsService:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def speak(
        self,
        text: str,
        *,
        epoch_id: int = 0,
        priority: TtsPriority | str = "normal",
        cancel_current: bool = False,
    ) -> TtsResult:
        """Synthesize and play `text` asynchronously using configured multi-tier providers."""
        del epoch_id  # Reserved for caller telemetry / protocol conformance
        cfg = self._config
        if not cfg.enabled:
            return TtsResult(ok=True, text="", provider="disabled")

        cleaned = sanitize_tts_text(text, max_chars=cfg.max_chars_per_utterance)
        if not cleaned:
            return TtsResult(ok=True, text="", provider="noop")

        preempt = cancel_current or priority == "urgent"
        if preempt:
            with self._state_lock:
                self._gen += 1
                self._queued_gen += 1
                my_gen = self._gen
                my_ticket = self._queued_gen
                prev_cancel = self._active_cancel
                prev_player = self._active_player
                prev_task = self._active_stream_task
                prev_loop = self._active_loop
            if prev_cancel is not None:
                prev_cancel.set()
            if prev_player is not None:
                prev_player.abort()
            if prev_task is not None and prev_loop is not None and not prev_loop.is_closed():
                try:
                    prev_loop.call_soon_threadsafe(prev_task.cancel)
                except RuntimeError:
                    pass
        else:
            with self._state_lock:
                self._queued_gen += 1
                my_gen = self._gen
                my_ticket = self._queued_gen

        play_lock = self._get_play_lock()
        async with play_lock:
            with self._state_lock:
                # Latest-wins queue: drop stale queued utterances superseded while waiting on play_lock
                if my_gen != self._gen or my_ticket != self._queued_gen or not self._config.enabled:
                    return TtsResult(ok=False, text=cleaned, interrupted=True)
                cancel_event = threading.Event()
                self._active_cancel = cancel_event
                self._active_loop = asyncio.get_running_loop()

            try:
                route = self._resolve_provider_chain(str(priority), len(cleaned))
                last_result: TtsResult | None = None

                for provider_name in route:
                    if cancel_event.is_set() or my_gen != self._gen:
                        return TtsResult(
                            ok=False,
                            text=cleaned,
                            provider=provider_name,
                            interrupted=True,
                        )
                    if provider_name == "deepseek":
                        res = await self._speak_deepseek(cleaned, cancel_event)
                    elif provider_name == "windows_local":
                        res = await self._speak_windows_local(cleaned, cancel_event)
                    elif provider_name == "edge":
                        res = await self._speak_edge(cleaned, cancel_event)
                    else:
                        continue

                    if res.ok or res.interrupted:
                        return res
                    last_result = res
                    logger.warning(
                        "TTS provider '%s' failed (%s); trying fallback if configured",
                        provider_name,
                        res.error,
                    )

                if last_result is not None:
                    return last_result
                return TtsResult(
                    ok=False,
                    text=cleaned,
                    provider=self._config.provider,
                    error="No TTS provider available",
                )
            finally:
                with self._state_lock:
                    if self._active_cancel is cancel_event:
                        self._active_cancel = None
                        self._active_player = None
                        self._active_stream_task = None

    def _get_play_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._play_lock is None or self._play_lock_loop is not loop:
            self._play_lock = asyncio.Lock()
            self._play_lock_loop = loop
        return self._play_lock

    def _resolve_provider_chain(self, priority: str, text_len: int = 0) -> list[str]:
        provider = self._config.provider
        if provider == "windows_local":
            return ["windows_local"]
        if provider == "deepseek":
            return ["deepseek", "windows_local"]
        if provider == "edge":
            return ["edge", "deepseek", "windows_local"]
        # provider == "auto": instant local ~10-16ms for fast/urgent or short updates;
        # cloud DeepSeek TTS reserved for longer normal/detailed summaries.
        if priority in ("fast", "urgent") or text_len <= AUTO_LOCAL_MAX_CHARS:
            return ["windows_local", "deepseek"]
        return ["deepseek", "windows_local"]

    def _notify_speaking(self, speaking: bool, *, text: str = "") -> None:
        now = time.monotonic()
        with self._state_lock:
            if speaking and text:
                self._current_spoken_text = text
                self._current_spoken_start_mono = now
            if self._is_speaking == speaking:
                return
            self._is_speaking = speaking
            if not speaking:
                if self._current_spoken_text:
                    self._recent_spoken.append(
                        (self._current_spoken_text, self._current_spoken_start_mono, now)
                    )
                self._current_spoken_text = ""
                self._last_spoken_end_mono = now
            cb = self._on_speaking_change
        if cb is not None:
            try:
                cb(speaking)
            except Exception:
                logger.exception("Unhandled error in TtsService on_speaking_change callback")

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
                    return self._http_client, {"Authorization": f"Bearer {key}"}, ""
            return self._http_client, None, ""

        key = self._resolve_api_key()
        if not key:
            return None, None, "Missing DEEPSEEK_API_KEY"

        self._http_client = httpx.AsyncClient(
            base_url=self._base_url,
            http2=True,
            headers={"Authorization": f"Bearer {key}"},
            timeout=httpx.Timeout(connect=5.0, read=self._timeout_s, write=10.0, pool=5.0),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
        self._owns_client = True
        return self._http_client, None, ""

    async def _speak_deepseek(
        self,
        text: str,
        cancel_event: threading.Event,
    ) -> TtsResult:
        voice_id = _resolve_deepseek_voice(self._config.voice)
        client, req_headers, err = self._prepare_client_and_headers()
        if client is None:
            return TtsResult(ok=False, text=text, provider="deepseek", voice=voice_id, error=err)

        url = DEEPSEEK_TTS_PATH if str(client.base_url) else f"{self._base_url}{DEEPSEEK_TTS_PATH}"
        payload = {
            "text": text,
            "voice_id": voice_id,
            "format": "pcm",
            "filter_markdown": True,
        }

        t0 = time.perf_counter()
        ttfa_ms = 0.0
        player: _InterruptiblePcmPlayer | None = None
        speaking_notified = False
        odd_tail = b""

        async def _stream_runner() -> tuple[bool, str]:
            nonlocal ttfa_ms, player, speaking_notified, odd_tail
            async with client.stream("POST", url, json=payload, headers=req_headers) as resp:
                if resp.status_code < 200 or resp.status_code >= 300:
                    body = (await resp.aread()).decode("utf-8", errors="replace")[:300]
                    return False, f"HTTP {resp.status_code}: {body or resp.reason_phrase}"

                async for raw_chunk in resp.aiter_bytes(chunk_size=4096):
                    if cancel_event.is_set():
                        return False, ""
                    if not raw_chunk:
                        continue
                    data = odd_tail + raw_chunk
                    usable = len(data) & ~1
                    odd_tail = data[usable:]
                    if usable <= 0:
                        continue
                    pcm_chunk = data[:usable]

                    if player is None:
                        ttfa_ms = (time.perf_counter() - t0) * 1000.0
                        player = _InterruptiblePcmPlayer(
                            sample_rate=DEEPSEEK_PCM_SAMPLE_RATE,
                            volume_getter=lambda: self._config.volume,
                            cancel_event=cancel_event,
                        )
                        with self._state_lock:
                            self._active_player = player
                        speaking_notified = True
                        self._notify_speaking(True, text=text)
                        player.start()

                    player.feed(pcm_chunk)
            return True, ""

        stream_task = asyncio.create_task(_stream_runner())
        with self._state_lock:
            self._active_stream_task = stream_task

        stream_ok = False
        stream_err = ""
        try:
            stream_ok, stream_err = await stream_task
        except asyncio.CancelledError:
            if not cancel_event.is_set():
                if player is not None:
                    player.abort()
                    await asyncio.to_thread(player.join, 0.5)
                if speaking_notified:
                    self._notify_speaking(False)
                raise
            stream_ok = False
        except (httpx.HTTPError, OSError) as exc:
            stream_ok = False
            stream_err = _format_exc(exc)
        finally:
            with self._state_lock:
                if self._active_stream_task is stream_task:
                    self._active_stream_task = None

        try:
            if player is not None:
                if cancel_event.is_set() or not stream_ok:
                    player.abort()
                else:
                    player.finish_input()
                await asyncio.to_thread(player.join)
        except asyncio.CancelledError:
            if player is not None:
                player.abort()
                await asyncio.to_thread(player.join, 0.5)
            raise
        finally:
            if speaking_notified:
                self._notify_speaking(False)

        total_ms = (time.perf_counter() - t0) * 1000.0
        audio_dur = player.audio_duration_ms if player is not None else 0.0

        if cancel_event.is_set():
            return TtsResult(
                ok=False,
                text=text,
                provider="deepseek",
                voice=voice_id,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(total_ms, 2),
                audio_duration_ms=round(audio_dur, 2),
                interrupted=True,
            )

        if not stream_ok:
            return TtsResult(
                ok=False,
                text=text,
                provider="deepseek",
                voice=voice_id,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(total_ms, 2),
                audio_duration_ms=round(audio_dur, 2),
                error=stream_err or "DeepSeek TTS stream failed",
            )

        if player is None or player.total_pcm_bytes == 0:
            return TtsResult(
                ok=False,
                text=text,
                provider="deepseek",
                voice=voice_id,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(total_ms, 2),
                error="DeepSeek TTS returned empty PCM audio",
            )

        if player.error:
            return TtsResult(
                ok=False,
                text=text,
                provider="deepseek",
                voice=voice_id,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(total_ms, 2),
                audio_duration_ms=round(audio_dur, 2),
                error=player.error,
            )

        return TtsResult(
            ok=True,
            text=text,
            provider="deepseek",
            voice=voice_id,
            ttfa_ms=round(ttfa_ms, 2),
            total_ms=round(total_ms, 2),
            audio_duration_ms=round(audio_dur, 2),
        )

    async def _speak_windows_local(
        self,
        text: str,
        cancel_event: threading.Event,
    ) -> TtsResult:
        if not self._local_worker.is_supported:
            return TtsResult(
                ok=False,
                text=text,
                provider="windows_local",
                error="Windows local TTS is unavailable on this platform",
            )

        voice_req = _resolve_windows_voice(self._config.voice)
        rate_mult = parse_rate_to_multiplier(self._config.rate)
        t0 = time.perf_counter()

        try:
            pcm_bytes, sample_rate, voice_used = await asyncio.to_thread(
                self._local_worker.synthesize,
                text,
                voice=voice_req,
                rate_mult=rate_mult,
            )
        except Exception as exc:
            total_ms = (time.perf_counter() - t0) * 1000.0
            return TtsResult(
                ok=False,
                text=text,
                provider="windows_local",
                voice=voice_req,
                total_ms=round(total_ms, 2),
                error=_format_exc(exc),
            )

        ttfa_ms = (time.perf_counter() - t0) * 1000.0
        if cancel_event.is_set():
            return TtsResult(
                ok=False,
                text=text,
                provider="windows_local",
                voice=voice_used,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(ttfa_ms, 2),
                interrupted=True,
            )

        if not pcm_bytes:
            return TtsResult(
                ok=False,
                text=text,
                provider="windows_local",
                voice=voice_used,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(ttfa_ms, 2),
                error="Windows local TTS synthesized empty audio",
            )

        return await self._play_pcm_buffer(
            text=text,
            provider="windows_local",
            voice=voice_used,
            pcm_bytes=pcm_bytes,
            sample_rate=sample_rate,
            t0=t0,
            ttfa_ms=ttfa_ms,
            cancel_event=cancel_event,
        )

    async def _speak_edge(
        self,
        text: str,
        cancel_event: threading.Event,
    ) -> TtsResult:
        try:
            import edge_tts  # type: ignore[import-not-found]
            import miniaudio  # type: ignore[import-not-found]
        except ImportError:
            return TtsResult(
                ok=False,
                text=text,
                provider="edge",
                error="Optional dependencies 'edge-tts' and 'miniaudio' are not installed",
            )

        voice = _resolve_edge_voice(self._config.voice)
        rate = self._config.rate.strip() or "+10%"
        t0 = time.perf_counter()
        mp3_chunks = bytearray()

        async def _fetch_edge() -> None:
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            async for chunk in comm.stream():
                if cancel_event.is_set():
                    break
                if chunk.get("type") == "audio":
                    data = chunk.get("data")
                    if data:
                        mp3_chunks.extend(data)

        fetch_task = asyncio.create_task(_fetch_edge())
        with self._state_lock:
            self._active_stream_task = fetch_task
        try:
            await fetch_task
        except asyncio.CancelledError:
            if not cancel_event.is_set():
                raise
        except Exception as exc:
            total_ms = (time.perf_counter() - t0) * 1000.0
            return TtsResult(
                ok=False,
                text=text,
                provider="edge",
                voice=voice,
                total_ms=round(total_ms, 2),
                error=_format_exc(exc),
            )
        finally:
            with self._state_lock:
                if self._active_stream_task is fetch_task:
                    self._active_stream_task = None

        ttfa_ms = (time.perf_counter() - t0) * 1000.0
        if cancel_event.is_set():
            return TtsResult(
                ok=False,
                text=text,
                provider="edge",
                voice=voice,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(ttfa_ms, 2),
                interrupted=True,
            )

        if not mp3_chunks:
            return TtsResult(
                ok=False,
                text=text,
                provider="edge",
                voice=voice,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(ttfa_ms, 2),
                error="edge-tts returned empty MP3 audio",
            )

        try:
            decoded = await asyncio.to_thread(
                miniaudio.decode,
                bytes(mp3_chunks),
                output_format=miniaudio.SampleFormat.SIGNED16,
                nchannels=1,
                sample_rate=24000,
            )
            pcm_bytes = bytes(decoded.samples)
            sample_rate = int(decoded.sample_rate)
        except Exception as exc:
            total_ms = (time.perf_counter() - t0) * 1000.0
            return TtsResult(
                ok=False,
                text=text,
                provider="edge",
                voice=voice,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(total_ms, 2),
                error=f"MP3 decode failed: {exc}",
            )

        return await self._play_pcm_buffer(
            text=text,
            provider="edge",
            voice=voice,
            pcm_bytes=pcm_bytes,
            sample_rate=sample_rate,
            t0=t0,
            ttfa_ms=ttfa_ms,
            cancel_event=cancel_event,
        )

    async def _play_pcm_buffer(
        self,
        *,
        text: str,
        provider: str,
        voice: str,
        pcm_bytes: bytes,
        sample_rate: int,
        t0: float,
        ttfa_ms: float,
        cancel_event: threading.Event,
    ) -> TtsResult:
        player = _InterruptiblePcmPlayer(
            sample_rate=sample_rate,
            volume_getter=lambda: self._config.volume,
            cancel_event=cancel_event,
        )
        with self._state_lock:
            self._active_player = player

        speaking_notified = True
        self._notify_speaking(True, text=text)
        try:
            player.start()
            player.feed(pcm_bytes)
            player.finish_input()
            await asyncio.to_thread(player.join)
        except asyncio.CancelledError:
            player.abort()
            await asyncio.to_thread(player.join, 0.5)
            raise
        finally:
            if speaking_notified:
                self._notify_speaking(False)

        total_ms = (time.perf_counter() - t0) * 1000.0
        if cancel_event.is_set():
            return TtsResult(
                ok=False,
                text=text,
                provider=provider,
                voice=voice,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(total_ms, 2),
                audio_duration_ms=round(player.audio_duration_ms, 2),
                interrupted=True,
            )

        if player.error:
            return TtsResult(
                ok=False,
                text=text,
                provider=provider,
                voice=voice,
                ttfa_ms=round(ttfa_ms, 2),
                total_ms=round(total_ms, 2),
                audio_duration_ms=round(player.audio_duration_ms, 2),
                error=player.error,
            )

        return TtsResult(
            ok=True,
            text=text,
            provider=provider,
            voice=voice,
            ttfa_ms=round(ttfa_ms, 2),
            total_ms=round(total_ms, 2),
            audio_duration_ms=round(player.audio_duration_ms, 2),
        )
