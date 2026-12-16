"""Benchmark Windows local zero-network TTS (SAPI Desktop + WinRT OneCore) silently in memory.

SILENT ONLY: Never plays audio to speakers (user is sleeping). Measures cold & warm synthesis ms.
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
import time
import wave
from pathlib import Path

import numpy as np

OUT_DIR = Path("benchmarks/tts_probe")
OUT_DIR.mkdir(parents=True, exist_ok=True)

PHRASES = [
    "好，我先打开浏览器帮你查天气",
    "后台已核实无误",
    "检测到弹窗遮挡，我先帮你按 Esc 关掉再继续。",
    "Opening browser to check today's weather.",
]

# Persistent PowerShell worker for System.Speech.Synthesis -> 16kHz 16-bit mono PCM WAV (base64 line per request)
PS_SAPI_WORKER = r"""
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$zh = ($synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh-*' } | Select-Object -First 1).VoiceInfo.Name
if ($zh) { $synth.SelectVoice($zh) }
$synth.Rate = 2
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono
)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::Out.WriteLine("READY:" + $zh)
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq "__EXIT__") { break }
    $ms = New-Object System.IO.MemoryStream
    $synth.SetOutputToAudioStream($ms, $fmt)
    $synth.Speak($line)
    $synth.SetOutputToNull()
    $b64 = [Convert]::ToBase64String($ms.ToArray())
    $ms.Dispose()
    [Console]::Out.WriteLine($b64)
    [Console]::Out.Flush()
}
$synth.Dispose()
"""

# Persistent PowerShell worker for WinRT Windows.Media.SpeechSynthesis (OneCore voices: Yaoyao/Kangkang/Huihui)
PS_WINRT_WORKER = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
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
$voiceNames = ($voices | ForEach-Object { "$($_.DisplayName) ($($_.Language))" }) -join "; "
$yaoyao = $voices | Where-Object { $_.DisplayName -like '*Yaoyao*' } | Select-Object -First 1
if (-not $yaoyao) { $yaoyao = $voices | Where-Object { $_.Language -like 'zh-*' } | Select-Object -First 1 }
if ($yaoyao) { $synth.Voice = $yaoyao }
[Console]::Out.WriteLine("READY:" + ($yaoyao.DisplayName) + " | ALL=" + $voiceNames)
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq "__EXIT__") { break }
    $stream = Await-WinRT ($synth.SynthesizeTextToStreamAsync($line)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
    $size = [uint32]$stream.Size
    $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
    $null = Await-WinRT ($reader.LoadAsync($size)) ([uint32])
    $bytes = New-Object byte[] $size
    $reader.ReadBytes($bytes)
    $reader.Dispose()
    $stream.Dispose()
    [Console]::Out.WriteLine([Convert]::ToBase64String($bytes))
    [Console]::Out.Flush()
}
$synth.Dispose()
"""


def inspect_audio(raw: bytes, is_raw_pcm16_16k: bool = False) -> dict:
    if is_raw_pcm16_16k or not raw.startswith(b"RIFF"):
        n_samples = len(raw) // 2
        arr = np.frombuffer(raw[: n_samples * 2], dtype=np.int16)
        rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))) if arr.size else 0.0
        return {
            "bytes": len(raw),
            "sample_rate": 16000,
            "channels": 1,
            "sampwidth": 2,
            "duration_ms": round(n_samples / 16000.0 * 1000.0, 1),
            "rms": round(rms, 1),
            "format": "pcm16",
        }
    with wave.open(io.BytesIO(raw), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nf = wf.getnframes()
        pcm = wf.readframes(nf)
    arr = np.frombuffer(pcm, dtype=np.int16)
    rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))) if arr.size else 0.0
    return {
        "bytes": len(raw),
        "sample_rate": sr,
        "channels": ch,
        "sampwidth": sw,
        "duration_ms": round(nf / sr * 1000.0, 1) if sr else 0.0,
        "rms": round(rms, 1),
        "format": "wav",
    }


def run_persistent_ps_bench(name: str, script: str, is_raw_pcm16_16k: bool = False) -> dict:
    t_spawn = time.perf_counter()
    proc = subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    ready_line = proc.stdout.readline().strip()
    startup_ms = round((time.perf_counter() - t_spawn) * 1000.0, 1)
    if not ready_line.startswith("READY:"):
        err = proc.stderr.read()
        proc.kill()
        print(f"\n=== {name} FAILED (startup={startup_ms}ms) ===\n  ready={ready_line!r}\n  err={err[:400]}")
        return {"name": name, "ok": False, "startup_ms": startup_ms, "ready": ready_line, "stderr": err[:500]}

    print(f"\n=== {name} (startup={startup_ms}ms) ===")
    print(f"  {ready_line}")
    runs = []
    for idx, phrase in enumerate(PHRASES):
        t0 = time.perf_counter()
        proc.stdin.write(phrase + "\n")
        proc.stdin.flush()
        b64 = proc.stdout.readline().strip()
        dt = round((time.perf_counter() - t0) * 1000.0, 1)
        if not b64:
            err = proc.stderr.read()
            runs.append({"idx": idx, "phrase": phrase, "ok": False, "stderr": err[:300]})
            print(f"  #{idx} EMPTY OUTPUT stderr={err[:200]}")
            break
        raw = base64.b64decode(b64)
        info = inspect_audio(raw, is_raw_pcm16_16k=is_raw_pcm16_16k)
        row = {"idx": idx, "phrase": phrase, "chars": len(phrase), "synth_ms": dt, **info}
        runs.append(row)
        print(
            f"  #{idx} len={len(phrase):2d} | synth={dt:6.1f}ms | sr={info['sample_rate']}Hz | "
            f"dur={info['duration_ms']:6.1f}ms | {info['bytes']/1024:5.1f}KB | rms={info['rms']:6.1f} | {phrase[:24]}"
        )

    proc.stdin.write("__EXIT__\n")
    proc.stdin.flush()
    proc.wait(timeout=5)
    return {"name": name, "ok": True, "startup_ms": startup_ms, "ready": ready_line, "runs": runs}


def main() -> None:
    res = {
        "sapi_persistent_ps": run_persistent_ps_bench("SAPI System.Speech (Persistent PS Worker)", PS_SAPI_WORKER, is_raw_pcm16_16k=True),
        "winrt_onecore_ps": run_persistent_ps_bench("WinRT OneCore SpeechSynthesizer (Persistent PS Worker)", PS_WINRT_WORKER, is_raw_pcm16_16k=False),
    }
    out = OUT_DIR / "out_02_local_tts.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {out}")


if __name__ == "__main__":
    main()
