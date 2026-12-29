"""One resident multilingual Whisper model. Decode bounded uploads in memory."""

import io
import os
import re
import time

import av
import numpy as np

MODEL = os.getenv("WHISPER_MODEL", "small")
if MODEL not in {"tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"}:
    raise ValueError("Choose tiny, base, small, medium, large-v3 or large-v3-turbo.")
THREADS = int(os.getenv("WHISPER_THREADS", "4"))
BEAM = int(os.getenv("WHISPER_BEAM", "3"))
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


def speech_windows(audio):
    """Keep offsets on the original timeline. Prefer splits at pauses."""
    from faster_whisper.vad import get_speech_timestamps

    spans = get_speech_timestamps(
        audio, sampling_rate=RATE, min_silence_duration_ms=600,
        max_speech_duration_s=24, speech_pad_ms=300,
    )
    start = end = None
    for span in spans:
        left, right = span["start"], span["end"]
        if start is not None and (left - end > RATE or right - start > 24 * RATE):
            yield start, end
            start = None
        if start is None:
            start = left
        end = right
    if start is not None:
        yield start, end


def looks_repetitive(text):
    """Detect long runs even across subtitle breaks, without editing the text."""
    clean = re.sub(r"[\u064b-\u065f\u0640]", "", text.casefold())
    words = re.findall(r"\w+", clean.replace("ي", "ی").replace("ك", "ک"))
    for width in range(1, min(12, len(words) // 3) + 1):
        # A double greeting, a hesitation or a short count is normal.
        copies = {1: 8, 2: 5, 3: 4}.get(width, 3)
        run = 0
        for i in range(width, len(words)):
            run = run + 1 if words[i] == words[i - width] else 0
            if run >= width * (copies - 1):
                return True
    return False


def transcribe_window(model, samples, language, retry=False):
    # The old temperature=0.0 left no fallback after a failed compression check.
    # Restrict repeated token sequences only on a second pass over suspect audio.
    parts, info = model.transcribe(
        samples, language=language, task="transcribe",
        condition_on_previous_text=False, vad_filter=False,
        beam_size=max(5, BEAM) if retry else BEAM,
        temperature=0.0 if retry else (0.0, 0.2, 0.4), best_of=2,
        compression_ratio_threshold=2.4, log_prob_threshold=-1.0,
        repetition_penalty=1.08 if retry else 1.0,
        no_repeat_ngram_size=8 if retry else 0,
    )
    return [p for p in parts if p.text.strip()], info.language


def events(model, audio, language):
    """Emit only checked text. A failed window must not poison later windows."""
    started = time.perf_counter()
    duration = len(audio) / RATE
    selected = None if language == "auto" else language
    segments, uncertain = [], []
    retries = 0
    windows = list(speech_windows(audio))
    elapsed = time.perf_counter() - started
    for start, end in windows:
        started = time.perf_counter()
        samples = audio[start:end]
        parts, detected = transcribe_window(model, samples, selected)
        if looks_repetitive(" ".join(p.text for p in parts)):
            retries += 1
            parts, detected = transcribe_window(model, samples, selected, retry=True)
            if not parts or looks_repetitive(" ".join(p.text for p in parts)):
                uncertain.append({"start": round(start / RATE, 3), "end": round(end / RATE, 3)})
                parts = []

        window = []
        for part in parts:
            left = max(0, min(len(samples) / RATE, part.start))
            right = min(len(samples) / RATE, part.end)
            if right <= left:
                continue
            window.append({"start": round(start / RATE + left, 3),
                           "end": round(start / RATE + right, 3), "text": part.text.strip()})
        if window:
            selected = detected
            segments.extend(window)
        # Exclude network backpressure while a client reads an earlier event.
        elapsed += time.perf_counter() - started
        yield {"type": "progress", "through": round(end / RATE, 3),
               "duration": round(duration, 3), "text": " ".join(s["text"] for s in window)}

    yield {"type": "result", "data": {
        "text": " ".join(s["text"] for s in segments), "segments": segments,
        "duration": round(duration, 3), "processing": round(elapsed, 3),
        "rtf": round(elapsed / duration, 4), "language": selected or "und",
        "model": MODEL, "threads": THREADS, "beam": BEAM,
        "retries": retries, "uncertain": uncertain,
    }}


def recognize(model, audio, language):
    for event in events(model, audio, language):
        if event["type"] == "result":
            return event["data"]
