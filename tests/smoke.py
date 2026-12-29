"""Run against the real service with Python's standard library."""

import argparse
import io
import json
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path


def check(url, audio):
    def call(path, body=None, expected=200, origin=None):
        headers = {"Content-Type": "application/octet-stream"}
        if origin:
            headers["Origin"] = origin
        request = urllib.request.Request(url + path, data=body, headers=headers)
        try:
            response = urllib.request.urlopen(request, timeout=300)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            payload = response.read()
            if response.status != expected:
                raise RuntimeError(f"{path} returned {response.status}, expected {expected}")
            return payload

    assert json.loads(call("/healthz"))["ok"]
    assert b"Whisper Local" in call("/")
    assert b"MediaRecorder" in call("/static/app.js")
    assert b"AudioWorkletProcessor" in call("/static/preview.js")
    for _ in range(600):
        status = json.loads(call("/api/status"))
        if status["state"] == "error":
            raise RuntimeError("Model failed to load. Check docker compose logs whisper")
        if status["state"] == "ready":
            break
        time.sleep(1)
    else:
        raise TimeoutError("Model not ready after ten minutes")

    call("/api/transcribe", b"", 400)
    call("/api/transcribe", b"invalid media", 422)
    call("/api/transcribe?language=unsupported", b"audio", 422)
    call("/api/transcribe", b"invalid origin", 403, "https://example.org")
    with io.BytesIO() as data:
        with wave.open(data, "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "none"))
            stream.writeframes(bytes(32000))
        silence = json.loads(call("/api/transcribe", data.getvalue()))
        streamed = call("/api/transcribe?stream=true", data.getvalue())
        assert json.loads(streamed)["data"]["text"] == ""
    assert not silence["text"] and silence["duration"] == 1
    print("Health, UI, validation and silence checks passed.", status["model"])

    if audio:
        result = json.loads(call("/api/transcribe?language=fa", audio.read_bytes()))
        assert result["text"] and result["duration"] > 0 and result["processing"] > 0
        assert all(0 <= s["start"] <= s["end"] for s in result["segments"])
        print("Speech recognized.", result["duration"], "seconds, RTF", result["rtf"])
        lines = call("/api/transcribe?language=fa&stream=true", audio.read_bytes()).splitlines()
        *progress, final = map(json.loads, lines)
        assert final["type"] == "result" and progress
        assert all(event["type"] == "progress" for event in progress)
        text = " ".join(event["text"] for event in progress if event["text"])
        assert text == final["data"]["text"]
        assert text == " ".join(part["text"] for part in final["data"]["segments"])
        assert final["data"]["duration"] == result["duration"]
        print("Streaming and final transcript agree.", len(progress), "windows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8081")
    parser.add_argument("--audio", type=Path, help="Short Persian speech file")
    args = parser.parse_args()
    check(args.url.rstrip("/"), args.audio)
