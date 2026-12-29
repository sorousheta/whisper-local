"""Local HTTP interface. No audio or transcript is saved by the application."""

import io
import json
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import engine

static = Path(__file__).parent / "static"
log = logging.getLogger("uvicorn.error")


class Service:
    def __init__(self):
        self.model = None
        self.state = "idle"
        self.lock = threading.Lock()

    def start(self):
        if not self.lock.acquire(blocking=False):
            return
        if self.model is not None:
            self.lock.release()
            return
        self.state = "loading"
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            log.info("Loading Whisper %s on CPU (INT8)", engine.MODEL)
            self.model = engine.load_model()
            self.state = "ready"
            log.info("Ready for transcription")
        except Exception:
            self.state = "error"
            log.exception("Model unavailable. Check connectivity, disk and model cache.")
        finally:
            self.lock.release()


service = Service()


@asynccontextmanager
async def lifespan(app):
    service.start()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
app.mount("/static", StaticFiles(directory=static), name="static")


@app.middleware("http")
async def local_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method == "POST" and origin and origin != str(request.base_url).rstrip("/"):
        return JSONResponse({"detail": "Invalid origin"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; media-src 'self' blob:; object-src 'none'; "
        "frame-ancestors 'none'; base-uri 'none'"
    )
    return response


@app.get("/")
def index():
    return FileResponse(static / "index.html")


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/api/status")
def status():
    return {"state": service.state, "model": engine.MODEL,
            "threads": engine.THREADS, "beam": engine.BEAM,
            "maxBytes": engine.MAX_BYTES, "maxSeconds": engine.MAX_SECONDS}


@app.post("/api/retry")
def retry():
    if service.state == "error":
        service.start()
    return status()


async def reserve_model():
    """A request-scoped dependency holds the slot through the last streamed byte."""
    if service.state != "ready":
        raise HTTPException(503, "مدل هنوز آماده نیست.")
    if not service.lock.acquire(blocking=False):
        raise HTTPException(409, "یک فایل در حال پردازش است. کمی بعد دوباره امتحان کن.")
    try:
        yield service.model
    finally:
        service.lock.release()


def stream_result(model, audio, language):
    try:
        for event in engine.events(model, audio, language):
            yield json.dumps(event, ensure_ascii=False) + "\n"
    except Exception:
        log.exception("Streaming transcription failed")
        yield json.dumps({"type": "error", "detail": "پردازش صدا کامل نشد. دوباره امتحان کن."}) + "\n"


@app.post("/api/transcribe")
async def transcribe(request: Request, language: Literal["fa", "auto", "en"] = "fa",
                     stream: bool = False, model=Depends(reserve_model, scope="request")):
    with io.BytesIO() as data:
        async for chunk in request.stream():
            if data.tell() + len(chunk) > engine.MAX_BYTES:
                raise HTTPException(413, "حجم فایل باید حداکثر ۵۰ مگابایت باشد.")
            data.write(chunk)
        if not data.tell():
            raise HTTPException(400, "صدایی دریافت نشد.")
        data.seek(0)
        try:
            audio = await run_in_threadpool(engine.decode, data)
        except engine.TooLong:
            raise HTTPException(413, "مدت صدا باید حداکثر ۱۰ دقیقه باشد.")
        except engine.InvalidAudio:
            raise HTTPException(422, "صدا خوانده نشد. یک فایل صوتی سالم انتخاب کن.")

    if stream:
        return StreamingResponse(stream_result(model, audio, language),
                                 media_type="application/x-ndjson",
                                 headers={"X-Accel-Buffering": "no"})
    try:
        return await run_in_threadpool(engine.recognize, model, audio, language)
    except Exception:
        log.exception("Transcription failed")
        raise HTTPException(500, "تبدیل انجام نشد. گزارش سرویس را بررسی کن.")
