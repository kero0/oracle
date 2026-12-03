"""OpenAI-style speech on top of the wyoming whisper and piper servers.

POST /v1/audio/transcriptions  (multipart: file, language?, response_format?)
POST /v1/audio/speech          (json: input, response_format? = mp3|wav|opus|flac|pcm)
"""

import asyncio
import hmac
import io
import logging
import os
import wave
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.tts import Synthesize

log = logging.getLogger("speech-api")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
STT = os.environ.get("STT", "127.0.0.1:10300").split(":")
TTS = os.environ.get("TTS", "127.0.0.1:10200").split(":")
MAX_UPLOAD = 25 * 1024 * 1024
MAX_TEXT = 4096
# a tiny low-bitrate file can decode to gigabytes, so the audio is capped too
MAX_SECONDS = 600
DEADLINE = 120
# ffmpeg args and content type; ogg alone would pick vorbis, not opus
FORMATS = {
    "mp3": (["-c:a", "libmp3lame", "-f", "mp3"], "audio/mpeg"),
    "opus": (["-c:a", "libopus", "-f", "ogg"], "audio/ogg"),
    "flac": (["-c:a", "flac", "-f", "flac"], "audio/flac"),
    "aac": (["-c:a", "aac", "-f", "adts"], "audio/aac"),
}


def key() -> str:
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    if creds and (Path(creds) / "api-key").exists():
        return (Path(creds) / "api-key").read_text().strip()
    return os.environ["API_KEY"]


KEY = f"Bearer {key()}"


async def capped_body(request: Request, limit: int) -> bytes | None:
    """The body, or None past `limit`. Counted while it streams, so chunked
    uploads (open webui's aiohttp sends those) work and still can't be huge."""
    length = request.headers.get("content-length")
    if length and int(length) > limit:
        return None
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            return None
    # starlette parses the form from this instead of the spent stream
    request._body = bytes(buf)
    return request._body


def authorized(request: Request) -> bool:
    return hmac.compare_digest(request.headers.get("authorization", ""), KEY)


# two at a time keeps the worst case (upload + decoded audio) under MemoryMax
busy = asyncio.Semaphore(2)


async def ffmpeg(args: list[str], data: bytes) -> bytes:
    p = await asyncio.create_subprocess_exec(FFMPEG, "-hide_banner", "-loglevel", "error", *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(data), DEADLINE)
    except TimeoutError:
        p.kill()
        await p.wait()
        raise ValueError("took too long") from None
    if p.returncode != 0:
        raise ValueError(err.decode(errors="replace").strip()[:300] or "ffmpeg failed")
    return out


async def transcriptions(request: Request) -> Response:
    if not authorized(request):
        return JSONResponse({"error": {"message": "unauthorized"}}, status_code=401)
    async with busy:
        return await _transcriptions(request)


async def _transcriptions(request: Request) -> Response:
    # max_part_size doesn't cover files, so cap the whole body first
    if await capped_body(request, MAX_UPLOAD) is None:
        return JSONResponse({"error": {"message": "upload is over 25 MB"}}, status_code=413)
    form = await request.form(max_files=1, max_part_size=MAX_UPLOAD)
    upload = form.get("file")
    if upload is None or isinstance(upload, str):
        return JSONResponse({"error": {"message": "file is required"}}, status_code=400)
    audio = await upload.read()
    try:
        pcm = await ffmpeg(["-i", "pipe:0", "-t", str(MAX_SECONDS), "-f", "s16le", "-ac", "1", "-ar", "16000", "pipe:1"], audio)
    except ValueError as e:
        return JSONResponse({"error": {"message": f"couldn't decode the audio: {e}"}}, status_code=400)
    language = form.get("language") or None
    async with asyncio.timeout(DEADLINE), AsyncTcpClient(STT[0], int(STT[1])) as c:
        await c.write_event(Transcribe(language=language).event())
        await c.write_event(AudioStart(rate=16000, width=2, channels=1).event())
        for i in range(0, len(pcm), 32000):
            await c.write_event(AudioChunk(rate=16000, width=2, channels=1, audio=pcm[i : i + 32000]).event())
        await c.write_event(AudioStop().event())
        while True:
            e = await c.read_event()
            if e is None:
                return JSONResponse({"error": {"message": "whisper hung up"}}, status_code=502)
            if Transcript.is_type(e.type):
                text = Transcript.from_event(e).text.strip()
                break
    log.info("transcribed %.1fs of audio", len(pcm) / 32000)
    if form.get("response_format") == "text":
        return PlainTextResponse(text)
    return JSONResponse({"text": text})


async def speech(request: Request) -> Response:
    if not authorized(request):
        return JSONResponse({"error": {"message": "unauthorized"}}, status_code=401)
    async with busy:
        return await _speech(request)


async def _speech(request: Request) -> Response:
    if await capped_body(request, 64 * 1024) is None:
        return JSONResponse({"error": {"message": "request is too big"}}, status_code=413)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": {"message": "body is json"}}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": {"message": "body is a json object"}}, status_code=400)
    text = (body.get("input") or "").strip() if isinstance(body.get("input"), str) else ""
    if not text or len(text) > MAX_TEXT:
        return JSONResponse({"error": {"message": f"input is 1 to {MAX_TEXT} characters"}}, status_code=400)
    fmt = body.get("response_format", "mp3")
    if fmt not in (*FORMATS, "wav", "pcm"):
        return JSONResponse({"error": {"message": f"response_format is one of {', '.join([*FORMATS, 'wav', 'pcm'])}"}}, status_code=400)
    pcm, rate, width, channels = bytearray(), 22050, 2, 1
    async with asyncio.timeout(DEADLINE), AsyncTcpClient(TTS[0], int(TTS[1])) as c:
        await c.write_event(Synthesize(text=text).event())
        while True:
            e = await c.read_event()
            if e is None:
                return JSONResponse({"error": {"message": "piper hung up"}}, status_code=502)
            if AudioStart.is_type(e.type):
                s = AudioStart.from_event(e)
                rate, width, channels = s.rate, s.width, s.channels
            elif AudioChunk.is_type(e.type):
                pcm += AudioChunk.from_event(e).audio
            elif AudioStop.is_type(e.type):
                break
    log.info("spoke %d characters", len(text))
    if fmt == "pcm":
        return Response(bytes(pcm), media_type="audio/pcm")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(bytes(pcm))
    if fmt == "wav":
        return Response(buf.getvalue(), media_type="audio/wav")
    codec, media = FORMATS[fmt]
    return Response(await ffmpeg(["-i", "pipe:0", *codec, "pipe:1"], buf.getvalue()), media_type=media)


async def models(request: Request) -> Response:
    if not authorized(request):
        return JSONResponse({"error": {"message": "unauthorized"}}, status_code=401)
    return JSONResponse({"object": "list", "data": [{"id": "whisper", "object": "model"}, {"id": "piper", "object": "model"}]})


app = Starlette(
    routes=[
        Route("/v1/audio/transcriptions", transcriptions, methods=["POST"]),
        Route("/v1/audio/speech", speech, methods=["POST"]),
        Route("/v1/models", models),
    ]
)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8014")), log_level="warning")
