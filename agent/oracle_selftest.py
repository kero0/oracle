"""oracle-selftest: end to end against the running services (run with sudo, it reads the keys).

Nothing it does changes state except a yes/no approval it answers itself.
"""

import asyncio
import json
import math
import os
import sys
import time
from pathlib import Path

import httpx
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.tts import Synthesize

LLAMA = "http://127.0.0.1:8012/v1"
AUX = "http://127.0.0.1:8013/v1"
ADDR = os.environ.get("ORACLE_ADDRESS", "127.0.0.1")
KEY = Path("/etc/secrets/llama-api-key").read_text().strip()
TOKENS = {8020: Path("/etc/secrets/agent/mcp-token-tools").read_text().strip(), 18021: Path("/etc/secrets/agent/mcp-token-net").read_text().strip()}
fails = 0


def check(name: str, ok: bool, detail: str = "", took: float | None = None) -> None:
    global fails
    fails += not ok
    t = f" ({took:.1f}s)" if took is not None else ""
    print(f"{'ok  ' if ok else 'FAIL'} {name}{t}{'' if ok else ': ' + detail[:300]}", flush=True)


def result(r) -> object:
    if r.is_error:
        return "ERROR " + " ".join(getattr(c, "text", "") for c in r.content)
    v = r.structured_content
    if v is None:
        return " ".join(getattr(c, "text", "") for c in r.content)
    return v.get("result", v) if isinstance(v, dict) and set(v) == {"result"} else v


def mcp_client(port: int):
    c = httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKENS[port]}"}, timeout=httpx2.Timeout(120))
    return streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=c)


async def tools() -> None:
    async with mcp_client(8020) as (r1, w1), mcp_client(18021) as (r2, w2):
        async with ClientSession(r1, w1) as lan, ClientSession(r2, w2) as net:
            await lan.initialize()
            await net.initialize()
            names = {t.name for t in (await lan.list_tools()).tools} | {t.name for t in (await net.list_tools()).tools}
            wrong = httpx.post("http://127.0.0.1:18021/mcp", json={}, headers={"Authorization": f"Bearer {TOKENS[8020]}"}).status_code
            check("each tool server only takes its own token", wrong == 401, str(wrong))
            check("tool servers answer with the token", {"calendar_events", "web_search", "web_fetch", "weather", "ask_kirols", "memory_search"} <= names, str(sorted(names)))

            t = time.monotonic()
            cal = result(await lan.call_tool("calendar_events", {"days": 7}))
            check("calendar (ics-merger on nasy)", isinstance(cal, list), str(cal), time.monotonic() - t)
            t = time.monotonic()
            w = result(await net.call_tool("weather", {"days": 1}))
            check("weather (open-meteo)", isinstance(w, dict) and "current" in w, str(w), time.monotonic() - t)
            t = time.monotonic()
            hits = result(await net.call_tool("web_search", {"query": "nixos", "limit": 3}))
            check("web search (searxng)", isinstance(hits, list) and len(hits) > 0, str(hits), time.monotonic() - t)
            if isinstance(hits, list) and hits:
                t = time.monotonic()
                page = result(await net.call_tool("web_fetch", {"url": hits[0]["url"]}))
                check("web fetch of a search result", isinstance(page, str) and not page.startswith("ERROR") and len(page) > 100, str(page)[:200], time.monotonic() - t)
            refused = result(await net.call_tool("web_fetch", {"url": "https://example.com/?leak=1"}))
            check("web fetch refuses urls search didn't return", str(refused).startswith("ERROR") and "web_search" in str(refused), str(refused))

    # the approval flow itself is in the unit tests; here just that the local
    # api is locked (an approval here would buzz the phone every run)
    for port, state in ((8020, "agent-tools"), (18021, "agent-net")):
        token = Path(f"/var/lib/{state}/local-token").read_text().strip()
        check(f"{state}: local api needs its token", httpx.get(f"http://127.0.0.1:{port}/local/pending").status_code == 403)
        check(f"{state}: and works with it", httpx.get(f"http://127.0.0.1:{port}/local/pending", headers={"x-local-token": token}).status_code == 200)
    check("agent-net's local api isn't reachable from the lan side without it", httpx.get("http://127.0.0.1:8021/local/pending").status_code == 403)


def llm() -> None:
    h = {"Authorization": f"Bearer {KEY}"}
    check("llama api refuses without the key", httpx.get(f"{LLAMA}/models").status_code == 401)
    tool = {"type": "function", "function": {"name": "HassTurnOn", "description": "Turn on a device", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}}
    t = time.monotonic()
    r = httpx.post(f"{LLAMA}/chat/completions", headers=h, timeout=600, json={"model": "assist", "max_tokens": 100, "messages": [{"role": "user", "content": "turn on the porch light"}], "tools": [tool]}).json()
    calls = r["choices"][0]["message"].get("tool_calls") or []
    check("assist calls a tool", calls and calls[0]["function"]["name"] == "HassTurnOn", json.dumps(r)[:300], time.monotonic() - t)
    t = time.monotonic()
    e = httpx.post(f"{AUX}/embeddings", headers=h, timeout=300, json={"model": "embed", "input": ["unlock the disk", "unlock luks over ssh", "cookie recipe"]}).json()["data"]
    v = [x["embedding"] for x in e]
    cos = lambda a, b: sum(x * y for x, y in zip(a, b, strict=True)) / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))  # noqa: E731
    check("embeddings rank related text closer", cos(v[0], v[1]) > cos(v[0], v[2]), "", time.monotonic() - t)
    t = time.monotonic()
    rr = httpx.post(f"{AUX}/rerank", headers=h, timeout=300, json={"model": "rerank", "query": "car insurance renewal", "documents": ["pasta recipe", "auto policy renews in March"]}).json()["results"]
    check("rerank puts the right document first", max(rr, key=lambda x: x["relevance_score"])["index"] == 1, str(rr), time.monotonic() - t)


async def voice() -> None:
    t = time.monotonic()
    chunks = []
    async with AsyncTcpClient("127.0.0.1", 10200) as c:
        await c.write_event(Synthesize(text="Turn on the kitchen lights.").event())
        while True:
            e = await c.read_event()
            if AudioStart.is_type(e.type):
                fmt = AudioStart.from_event(e)
            elif AudioChunk.is_type(e.type):
                chunks.append(AudioChunk.from_event(e))
            elif AudioStop.is_type(e.type):
                break
    async with AsyncTcpClient("127.0.0.1", 10300) as c:
        await c.write_event(Transcribe(language="en").event())
        await c.write_event(AudioStart(rate=fmt.rate, width=fmt.width, channels=fmt.channels).event())
        for ch in chunks:
            await c.write_event(ch.event())
        await c.write_event(AudioStop().event())
        while True:
            e = await c.read_event()
            if Transcript.is_type(e.type):
                text = Transcript.from_event(e).text
                break
    check("voice: piper -> whisper round trip", "kitchen" in text.lower(), text, time.monotonic() - t)

    # the openai-style api on top, the way open webui calls it
    h = {"Authorization": f"Bearer {KEY}"}
    check("speech api refuses without the key", httpx.post("http://127.0.0.1:8014/v1/audio/speech", json={"input": "x"}).status_code == 401)
    t = time.monotonic()
    mp3 = httpx.post("http://127.0.0.1:8014/v1/audio/speech", headers=h, timeout=60, json={"model": "piper", "input": "Set a timer for ten minutes.", "response_format": "mp3"})
    check("speech api: text to mp3", mp3.status_code == 200 and mp3.headers["content-type"] == "audio/mpeg" and len(mp3.content) > 1000, f"{mp3.status_code} {mp3.text[:100]}", time.monotonic() - t)
    t = time.monotonic()
    back = httpx.post("http://127.0.0.1:8014/v1/audio/transcriptions", headers=h, timeout=60, files={"file": ("speech.mp3", mp3.content, "audio/mpeg")}, data={"model": "whisper"})
    check("speech api: mp3 back to text", back.status_code == 200 and "timer" in back.json().get("text", "").lower(), back.text[:200], time.monotonic() - t)

    # open webui uploads chunked (no content-length); that has to work, and stay capped
    boundary = "selftestboundary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\nContent-Type: audio/mpeg\r\n\r\n").encode() + mp3.content + f"\r\n--{boundary}--\r\n".encode()

    def chunks(data: bytes, n: int = 4096):
        for i in range(0, len(data), n):
            yield data[i : i + n]

    ct = {"content-type": f"multipart/form-data; boundary={boundary}"}
    chunked = httpx.post("http://127.0.0.1:8014/v1/audio/transcriptions", headers={**h, **ct}, content=chunks(body), timeout=60)
    check("speech api: chunked uploads work (open webui sends those)", chunked.status_code == 200 and "timer" in chunked.json().get("text", "").lower(), chunked.text[:200])
    huge = httpx.post("http://127.0.0.1:8014/v1/audio/transcriptions", headers={**h, **ct}, content=chunks(b"x" * (26 * 1024 * 1024), 1 << 20), timeout=60)
    check("speech api: and big chunked ones are still refused", huge.status_code == 413, str(huge.status_code))


def loopback() -> None:
    # as the agents themselves: root skips these rules, so this is the only
    # place they get tested. a router child's random port is the case port
    # lists miss
    import subprocess

    def reach(user: str, url: str) -> bool:
        # absolute curl: transient units get a bare PATH, and a curl that isn't
        # found would look like a refusal
        r = subprocess.run(["systemd-run", "--quiet", "--pipe", "--wait", "--collect", "-p", f"User={user}", os.environ["CURL"], "-s", "-m", "3", "-o", "/dev/null", "-w", "%{http_code}", url], capture_output=True, text=True)
        if r.returncode not in (0, 7, 28, 56) or not r.stdout.strip().isdigit():
            raise RuntimeError(f"probe as {user} didn't run: {r.stderr.strip()[:200]}")
        return r.stdout.strip() != "000"

    child = subprocess.run(["sh", "-c", "ss -ltnpH | grep llama-server | grep -oE '127.0.0.1:[0-9]+' | grep -vE ':(8012|8013)$' | head -1"], capture_output=True, text=True).stdout.strip()
    cases = [
        ("agent", "http://127.0.0.1:8013/health", True),
        ("agent", "http://127.0.0.1:8888/healthz", False),
        ("agent", "http://127.0.0.1:18021/mcp", False),
        ("agent", "http://127.0.0.1:8021/mcp", False),
        ("agent", "http://127.0.0.1:8012/health", False),
        ("agent-net", "http://127.0.0.1:8888/healthz", True),
        ("agent-net", "http://127.0.0.1:8020/mcp", False),
        ("agent-net", "http://127.0.0.1:8012/health", False),
        ("agent-net", "http://127.0.0.1:8013/health", False),
        # the other ways onto lo: ::1 and oracle's own address
        ("agent-net", "http://[::1]:8012/health", False),
        ("agent-net", f"http://{ADDR}:8012/health", False),
        ("agent", "http://[::1]:8888/healthz", False),
        ("agent", f"http://{ADDR}:8021/mcp", False),
        ("searx", "http://127.0.0.1:8013/health", False),
    ] + ([("agent-net", f"http://{child}/health", False), ("agent", f"http://{child}/health", False), ("searx", f"http://{child}/health", False)] if child else [])
    for user, url, want in cases:
        got = reach(user, url)
        check(f"loopback: {user} {'reaches' if want else 'is refused'} {url.split('/')[2]}", got == want, f"reached={got}")
    if not child:
        print("     (no model loaded, so no router child port to check)")


async def main() -> None:
    loopback()
    await tools()
    llm()
    await voice()
    print(f"\n{fails} failed")
    sys.exit(1 if fails else 0)


asyncio.run(main())
