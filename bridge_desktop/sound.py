"""Windows 零依赖清脆提示音播放器（基于 winsound 内存 WAV 合成）。"""

from __future__ import annotations

import io
import math
import struct
import threading
import wave

try:
    import winsound
except ImportError:  # pragma: no cover - 非 Windows 兼容
    winsound = None


def normalize_volume(volume: int | float) -> int:
    try:
        val = int(round(float(volume)))
    except (TypeError, ValueError):
        return 80
    return max(0, min(100, val))


def build_chime_wav(level: str = "normal", volume: int = 80) -> bytes:
    """生成轻量柔和的提示音 WAV 字节流（无需外部音频文件）。"""
    vol = normalize_volume(volume)
    sample_rate = 22050
    gain = (vol / 100.0) * 0.28
    # high 风险审批用三音清脆提醒，done 任务完成用轻盈上升双和弦，normal 审批用柔和双音
    if level == "high":
        notes = [(660.0, 0.09), (880.0, 0.09), (1174.66, 0.14)]
    elif level == "done":
        notes = [(523.25, 0.08), (659.25, 0.08), (783.99, 0.15)]
    else:
        notes = [(587.33, 0.10), (880.0, 0.14)]

    frames = bytearray()
    for freq, dur in notes:
        total = int(sample_rate * dur)
        attack = max(1, int(sample_rate * 0.008))
        release = max(1, int(sample_rate * 0.035))
        for i in range(total):
            env = 1.0
            if i < attack:
                env = i / attack
            elif i > total - release:
                env = max(0.0, (total - i) / release)
            t = i / sample_rate
            sample = math.sin(2.0 * math.pi * freq * t) + 0.22 * math.sin(4.0 * math.pi * freq * t)
            pcm = int(max(-32767, min(32767, sample * gain * env * 32767)))
            frames.extend(struct.pack("<h", pcm))
        # 音符间 20ms 静默
        frames.extend(b"\x00\x00" * int(sample_rate * 0.02))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def play_chime_async(level: str = "normal", volume: int = 80) -> bool:
    """后台非阻塞播放提示音，绝不阻塞 UI 线程。"""
    vol = normalize_volume(volume)
    if vol <= 0 or winsound is None:
        return False
    wav_bytes = build_chime_wav(level=level, volume=vol)

    def _worker() -> None:
        try:
            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except Exception:
            pass

    threading.Thread(target=_worker, name="bridge-desktop-chime", daemon=True).start()
    return True
