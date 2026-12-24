import io
import json
import math
import queue
import struct
import time
import wave
from pathlib import Path

import sounddevice as sd
from PySide6.QtCore import QThread, Signal as pyqtSignal
from vosk import KaldiRecognizer, Model, SetLogLevel

SetLogLevel(-1)

APP_DIR = Path(__file__).resolve().parent
MODEL_DIR = APP_DIR / "models" / "vosk-model-small-en-us-0.15"

DEFAULT_WAKE_WORDS = [
    "hi nyx",
    "hello nyx",
    "hey nyx",
    "hi bella",
    "hello bella",
    "hey bella",
    "hi villa",
    "hello villa",
]


def pcm16_rms(chunk: bytes) -> float:
    """Compute RMS amplitude of 16-bit signed PCM mono audio."""
    count = len(chunk) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", chunk[: count * 2])
    sq = sum(s * s for s in samples)
    return math.sqrt(sq / count)


def pcm16_to_wav(raw: bytes, samplerate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(samplerate)
        wf.writeframes(raw)
    return buf.getvalue()


class WakeWordListener(QThread):
    """Offline Vosk wake-word detector + auto-silence voice command recorder."""

    woke_up = pyqtSignal()
    command_recorded = pyqtSignal(bytes)
    mic_status = pyqtSignal(str)

    def __init__(self, wake_words: list[str] | None = None):
        super().__init__()
        self.wake_words = [w.lower().strip() for w in (wake_words or DEFAULT_WAKE_WORDS)]
        self._stop_flag = False
        self._paused = False

    def stop(self):
        self._stop_flag = True

    def set_paused(self, paused: bool):
        self._paused = paused

    def _matches_wake(self, text: str) -> bool:
        t = text.lower().strip()
        return any(w in t for w in self.wake_words)

    def run(self):
        if not MODEL_DIR.exists():
            self.mic_status.emit("Wake model missing")
            return

        try:
            sd.query_devices(kind="input")
        except Exception:
            self.mic_status.emit("No mic")
            return

        model = Model(str(MODEL_DIR))
        rec = KaldiRecognizer(model, 16000)
        audio_q: queue.Queue[bytes] = queue.Queue()

        def _callback(indata, frames, time_info, status):
            if not self._paused and not self._stop_flag:
                audio_q.put(bytes(indata))

        try:
            with sd.RawInputStream(
                samplerate=16000,
                blocksize=4000,
                dtype="int16",
                channels=1,
                callback=_callback,
            ):
                self.mic_status.emit("Wake ready")
                while not self._stop_flag:
                    if self._paused:
                        time.sleep(0.15)
                        continue
                    try:
                        chunk = audio_q.get(timeout=0.3)
                    except queue.Empty:
                        continue

                    triggered = False
                    if rec.AcceptWaveform(chunk):
                        res = json.loads(rec.Result())
                        if self._matches_wake(res.get("text", "")):
                            triggered = True
                    else:
                        part = json.loads(rec.PartialResult())
                        if self._matches_wake(part.get("partial", "")):
                            triggered = True

                    if triggered:
                        rec.Reset()
                        self.woke_up.emit()
                        wav_bytes = self._capture_command(audio_q)
                        if wav_bytes:
                            self.command_recorded.emit(wav_bytes)
                        # Drain any stale buffered audio before listening for wake word again
                        while not audio_q.empty():
                            try:
                                audio_q.get_nowait()
                            except queue.Empty:
                                break
                        rec.Reset()
        except Exception as exc:
            self.mic_status.emit(f"Mic error: {exc}")

    def _capture_command(self, audio_q: queue.Queue[bytes]) -> bytes | None:
        """Record user speech after wake word until 1.4s of silence (or 12s max)."""
        chunks: list[bytes] = []
        started = time.time()
        last_voice = started
        heard_speech = False
        silence_thresh = 380.0

        while not self._stop_flag and not self._paused:
            now = time.time()
            if now - started > 12.0:
                break
            if heard_speech and (now - last_voice) > 1.4:
                break
            if not heard_speech and (now - started) > 5.0:
                break
            try:
                chunk = audio_q.get(timeout=0.25)
            except queue.Empty:
                continue
            chunks.append(chunk)
            if pcm16_rms(chunk) > silence_thresh:
                heard_speech = True
                last_voice = time.time()

        raw = b"".join(chunks)
        if not heard_speech or len(raw) < 4800:
            return None
        return pcm16_to_wav(raw, 16000)
