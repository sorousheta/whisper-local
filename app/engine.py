"""One resident multilingual Whisper model. Decode bounded uploads in memory."""

import io
import os
import time

import av
import numpy as np

MODEL = os.getenv("WHISPER_MODEL", "small")
if MODEL not in {"tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"}:
    raise ValueError("Choose tiny, base, small, medium, large-v3 or large-v3-turbo.")
THREADS = int(os.getenv("WHISPER_THREADS", "4"))
BEAM = int(os.getenv("WHISPER_BEAM", "1"))
if not (1 <= THREADS <= 64 and 1 <= BEAM <= 10):
    raise ValueError("WHISPER_THREADS must be 1..64 and WHISPER_BEAM must be 1..10.")

MAX_BYTES = 50 * 1024 * 1024
MAX_SECONDS = 600
RATE = 16000


class TooLong(Exception):
    pass


class InvalidAudio(Exception):
    pass


def load_model():
    from faster_whisper import WhisperModel

    options = dict(device="cpu", compute_type="int8", cpu_threads=THREADS)
    try:
        # A warm restart should work even if Hugging Face is unreachable.
        return WhisperModel(MODEL, local_files_only=True, **options)
    except (OSError, RuntimeError, ValueError):
        if os.getenv("HF_HUB_OFFLINE", "0").lower() in {"1", "yes", "on", "true"}:
            raise
        return WhisperModel(MODEL, **options)


def decode(file):
    output = io.BytesIO()
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)

    def convert(frame):
        for chunk in resampler.resample(frame):
            if output.tell() + chunk.samples * 2 > RATE * MAX_SECONDS * 2:
                raise TooLong
            output.write(chunk.to_ndarray().tobytes())

    try:
        # Accept self-contained media, never playlists or external references.
        opts = {"protocol_whitelist": "none",
                "format_whitelist": "wav,mp3,flac,ogg,aac,mov,mp4,matroska,webm"}
        with av.open(file, mode="r", options=opts) as container:
            if not container.streams.audio:
                raise InvalidAudio
            for frame in container.decode(audio=0):
                frame.pts = None
                convert(frame)
            convert(None)
    except (av.error.FFmpegError, OSError, ValueError, OverflowError) as exc:
        raise InvalidAudio from exc
    if not output.tell():
        raise InvalidAudio
    return np.frombuffer(output.getbuffer(), dtype=np.int16).astype(np.float32) / 32768.0


def recognize(model, file, language):
    audio = decode(file)
    duration = len(audio) / RATE
    started = time.perf_counter()
    parts, info = model.transcribe(
        audio, language=None if language == "auto" else language,
        task="transcribe", beam_size=BEAM, temperature=0.0, vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 600},
    )
    # Inference is lazy. Include iteration and VAD in the elapsed time.
    segments = [
        {"start": round(part.start, 3), "end": round(part.end, 3),
         "text": part.text.strip()}
        for part in parts if part.text.strip()
    ]
    elapsed = time.perf_counter() - started
    return {
        "text": " ".join(s["text"] for s in segments), "segments": segments,
        "duration": round(duration, 3), "processing": round(elapsed, 3),
        "rtf": round(elapsed / duration, 4), "language": info.language,
        "model": MODEL, "threads": THREADS, "beam": BEAM,
    }
