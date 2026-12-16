Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer

Write-Host "Installed SAPI voices:"
$voices = $synth.GetInstalledVoices()
foreach ($v in $voices) {
    $info = $v.VoiceInfo
    Write-Host " - $($info.Name) | $($info.Culture.Name) | $($info.Gender)"
}

$zhVoice = ($voices | Where-Object { $_.VoiceInfo.Culture.Name -like "zh-*" } | Select-Object -First 1).VoiceInfo.Name
$enVoice = ($voices | Where-Object { $_.VoiceInfo.Culture.Name -like "en-*" } | Select-Object -First 1).VoiceInfo.Name
Write-Host "Selected ZH: $zhVoice | EN: $enVoice"

$outDir = "benchmarks\api_probe\assets\audio"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$clips = @(
    @{ name = "zh_seg1_short";   voice = $zhVoice; rate = 1; text = "帮我打开" },
    @{ name = "zh_seg2_mid";     voice = $zhVoice; rate = 1; text = "帮我打开浏览器" },
    @{ name = "zh_seg3_full";    voice = $zhVoice; rate = 1; text = "帮我打开浏览器搜索今天的天气" },
    @{ name = "zh_long_cmd";     voice = $zhVoice; rate = 0; text = "帮我打开浏览器搜索今天上海的天气，然后查看未来七天预报并把结果复制下来" },
    @{ name = "en_short";        voice = $enVoice; rate = 1; text = "Open browser" },
    @{ name = "en_mid";          voice = $enVoice; rate = 0; text = "Open Chrome and search for today weather in Shanghai" },
    @{ name = "zh_en_mixed";     voice = $zhVoice; rate = 0; text = "帮我打开 Chrome 浏览器，搜索 DeepSeek API 文档" }
)

$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono
)

foreach ($c in $clips) {
    if (-not $c.voice) { continue }
    $synth.SelectVoice($c.voice)
    $synth.Rate = $c.rate
    $wavPath = Join-Path $outDir "$($c.name).wav"
    $oggPath = Join-Path $outDir "$($c.name).ogg"
    $synth.SetOutputToWaveFile($wavPath, $fmt)
    $synth.Speak($c.text)
    $synth.SetOutputToNull()

    # Convert to Ogg Opus 24kbps 16kHz mono via ffmpeg
    & ffmpeg -y -loglevel error -i $wavPath -c:a libopus -b:a 24k -ar 16000 -ac 1 $oggPath

    $wavInfo = Get-Item $wavPath
    $oggInfo = Get-Item $oggPath
    $durSec = [math]::Round(($wavInfo.Length - 44) / 32000.0, 3)
    Write-Host ("{0,-16} dur={1,5:F2}s  wav={2,7}B  ogg={3,6}B  text='{4}'" -f $c.name, $durSec, $wavInfo.Length, $oggInfo.Length, $c.text)
}

# Also slice continuous utterance zh_seg3_full.wav into real streaming-prefix chunks (0.2s, 0.6s, 1.2s, 1.8s)
$fullWav = Join-Path $outDir "zh_seg3_full.wav"
if (Test-Path $fullWav) {
    foreach ($sec in @("0.2", "0.6", "1.2", "1.8")) {
        $tag = "stream_prefix_${sec}s" -replace '\.', 'p'
        $subWav = Join-Path $outDir "$tag.wav"
        $subOgg = Join-Path $outDir "$tag.ogg"
        & ffmpeg -y -loglevel error -i $fullWav -t $sec -ar 16000 -ac 1 -c:a pcm_s16le $subWav
        & ffmpeg -y -loglevel error -i $subWav -c:a libopus -b:a 24k -ar 16000 -ac 1 $subOgg
        $wi = Get-Item $subWav
        $oi = Get-Item $subOgg
        Write-Host ("{0,-18} dur={1,4}s  wav={2,7}B  ogg={3,6}B  (prefix slice of zh_seg3_full)" -f $tag, $sec, $wi.Length, $oi.Length)
    }
}

$synth.Dispose()
