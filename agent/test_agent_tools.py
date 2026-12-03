"""Tests for agent_tools.py against fake calendar and ntfy servers, no network.

python3 -I test_agent_tools.py path/to/agent_tools.py
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

SERVER = Path(sys.argv[1]).resolve()
TOKEN = "test-token"
ntfy_posts: list[dict] = []


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


now = datetime.now().astimezone()
EVENTS = {
    "generatedAt": now.isoformat(),
    "sourceCount": 1,
    "failedSourceCount": 0,
    "events": [
        {"id": "1", "title": "dentist", "start": (now + timedelta(days=1)).isoformat(), "end": (now + timedelta(days=1, hours=1)).isoformat(), "allDay": False, "status": "confirmed", "availability": "busy", "description": "x" * 1000, "location": None},
        {"id": "2", "title": "past", "start": (now - timedelta(days=2)).isoformat(), "end": (now - timedelta(days=2, hours=-1)).isoformat(), "allDay": False, "status": "confirmed", "availability": "busy", "description": "", "location": None},
        {"id": "3", "title": "cancelled", "start": (now + timedelta(hours=3)).isoformat(), "end": (now + timedelta(hours=4)).isoformat(), "allDay": False, "status": "cancelled", "availability": "busy", "description": "", "location": None},
        {"id": "4", "title": "far away", "start": (now + timedelta(days=30)).isoformat(), "end": (now + timedelta(days=30, hours=1)).isoformat(), "allDay": False, "status": "confirmed", "availability": "busy", "description": "", "location": None},
        {"id": "5", "title": "soon", "start": (now + timedelta(hours=2)).isoformat(), "end": (now + timedelta(hours=3)).isoformat(), "allDay": False, "status": "confirmed", "availability": "busy", "description": "", "location": "home"},
    ],
}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps(EVENTS).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.path.endswith("/embeddings"):
            # a fake embedder: meaning by keyword bucket
            def vec(t):
                t = t.lower()
                return [float(any(w in t for w in ("brother", "sibling"))), float(any(w in t for w in ("coffee", "drink"))), 0.1]
            body = json.dumps({"data": [{"embedding": vec(t)} for t in data["input"]]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/refuse":
            self.send_response(403)
            self.end_headers()
            return
        data["_auth"] = self.headers.get("authorization")
        ntfy_posts.append(data)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")


fake_port = free_port()
threading.Thread(target=HTTPServer(("127.0.0.1", fake_port), Fake).serve_forever, daemon=True).start()

port = free_port()
state = tempfile.mkdtemp()
proc = subprocess.Popen(
    [sys.executable, "-I", str(SERVER)],
    env={
        **{k: v for k, v in os.environ.items() if k in ("PATH", "SSL_CERT_FILE")},
        "AGENT_TOOLS": "calendar,notify,memory,search",
        "AGENT_PORT": str(port),
        # like agent-net behind its proxy
        "AGENT_PUBLIC_PORT": "8021",
        "AGENT_STATE": state,
        "MCP_TOKEN": TOKEN,
        "NTFY_TOKEN": "ntfy-secret",
        "ICS_JSON_URL": f"http://127.0.0.1:{fake_port}/merged.json",
        "NTFY_URL": f"http://127.0.0.1:{fake_port}/",
        "NTFY_TOPIC": "oracle",
        "APPROVAL_URL": f"http://127.0.0.1:{port}",
        "APPROVAL_TIMEOUT": "3",
        "SEARXNG_URL": f"http://127.0.0.1:{fake_port}",
        "EMBED_URL": f"http://127.0.0.1:{fake_port}/v1/embeddings",
        "LLM_KEY": "k",
    },
)
URL = f"http://127.0.0.1:{port}"
failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")


async def call(session: ClientSession, tool: str, **args):
    r = await session.call_tool(tool, args)
    if r.is_error:
        return ("error", " ".join(getattr(c, "text", "") for c in r.content))
    if r.structured_content is not None:
        v = r.structured_content
        return v.get("result", v) if isinstance(v, dict) and set(v) == {"result"} else v
    return " ".join(getattr(c, "text", "") for c in r.content)


async def main() -> None:
    for _ in range(100):
        try:
            httpx.get(f"{URL}/local/pending")
            break
        except httpx.HTTPError:
            await asyncio.sleep(0.1)

    check("no token is rejected", httpx.post(f"{URL}/mcp", json={}).status_code == 401)
    local_token = (Path(state) / "local-token").read_text().strip()
    check("local api: no token is refused (even from 127.0.0.1)", httpx.get(f"{URL}/local/pending").status_code == 403)
    check("local api: wrong token is refused", httpx.get(f"{URL}/local/pending", headers={"x-local-token": "nope"}).status_code == 403)
    check("local api: state dir token works", httpx.get(f"{URL}/local/pending", headers={"x-local-token": local_token}).json() == [])
    check("local api: token file isn't world readable", (Path(state) / "local-token").stat().st_mode & 0o007 == 0)
    check("wrong token is rejected", httpx.post(f"{URL}/mcp", json={}, headers={"Authorization": "Bearer nope"}).status_code == 401)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    mcp_headers = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json, text/event-stream"}
    for host in (f"127.0.0.1:{port}", "127.0.0.1:8021"):
        r = httpx.post(f"{URL}/mcp", json=init, headers={**mcp_headers, "Host": host})
        check(f"host check passes {host.split(':')[1] == '8021' and 'the public port' or 'the real port'}", r.status_code == 200, f"{r.status_code} {r.text[:100]}")
    r = httpx.post(f"{URL}/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}", "Host": "evil.example"})
    check("dns rebinding host is rejected", r.status_code in (400, 421), str(r.status_code))

    client = httpx2_client()
    async with streamable_http_client(f"{URL}/mcp", http_client=client) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            check("only enabled groups", set(tools) == {"calendar_events", "notify", "ask_kirols", "memory_list", "memory_read", "memory_search", "memory_remember", "memory_forget", "memory_propose", "memory_core", "web_search", "reminder_add", "reminders", "reminder_cancel", "reminders_send_due"}, str(sorted(tools)))
            check("read tools are marked read-only", all(tools[n].annotations.read_only_hint for n in ("calendar_events", "memory_read", "memory_search", "memory_list")))
            check("write tools aren't", not tools["memory_remember"].annotations.read_only_hint and not tools["notify"].annotations.read_only_hint)

            ev = await call(session, "calendar_events", days=7)
            titles = [e["title"] for e in ev] if isinstance(ev, list) else ev
            check("calendar: upcoming only, no cancelled, sorted", titles == ["soon", "dentist"], str(titles))
            check("calendar: descriptions trimmed", isinstance(ev, list) and len(ev[1]["description"]) <= 303)

            r = await call(session, "notify", title="hi", message="test", priority=9)
            check("notify goes to ntfy", r == "sent" and ntfy_posts[-1]["priority"] == 5 and ntfy_posts[-1]["_auth"] == "Bearer ntfy-secret", f"{r} {ntfy_posts[-1:]}")
            inbox = [json.loads(line) for line in (Path(state) / "inbox.jsonl").read_text().splitlines()]
            check("notify is kept in the inbox", inbox[-1]["title"] == "hi")

            # ask_kirols, answered the way oracle-agent approve does it
            async def answer_locally(yes: bool):
                for _ in range(200):
                    items = httpx.get(f"{URL}/local/pending", headers={"x-local-token": local_token}).json()
                    if items:
                        return httpx.post(f"{URL}/local/answer/{items[0]['id']}/{'yes' if yes else 'no'}", headers={"x-local-token": local_token}).status_code
                    await asyncio.sleep(0.05)
            answer, status = await asyncio.gather(call(session, "ask_kirols", question="water the plants?"), answer_locally(True))
            check("ask_kirols: yes from the local api", answer == "yes" and status == 200, f"{answer} {status}")
            answer, _ = await asyncio.gather(call(session, "ask_kirols", question="sell the car?"), answer_locally(False))
            check("ask_kirols: no from the local api", answer.startswith("no"), answer)
            check("ask_kirols: lan side can't answer without the token", httpx.post(f"{URL}/local/answer/x/yes").status_code == 403)

            newline = await call(session, "memory_remember", file="people\n", note="x")
            check("memory: a trailing newline in the name is refused", newline[0] == "error", str(newline))
            bad = await call(session, "memory_remember", file="../etc/passwd", note="x")
            check("memory: bad names refused with a reason the model can use", bad[0] == "error" and "lowercase letters" in bad[1], str(bad))
            check("memory: remember", await call(session, "memory_remember", file="preferences", note="likes his coffee black") == "saved to preferences")
            check("memory: no duplicates", await call(session, "memory_remember", file="preferences", note="Likes his coffee black") == "already remembered")
            await call(session, "memory_remember", file="people", note="Mina is his brother")
            hits = await call(session, "memory_search", query="coffee black")
            # the date's the server's, which can be another day than ours near midnight utc
            check("memory: search", len(hits) == 1 and hits[0].startswith("preferences: - likes his coffee black (20"), str(hits))
            related = await call(session, "memory_search", query="siblings")
            check("memory: paraphrases come back as related", len(related) == 1 and related[0].startswith("related (") and "Mina is his brother" in related[0], str(related))
            check("memory: embeddings are cached", (Path(state) / "embeddings.json").exists())
            listed = await call(session, "memory_list")
            check("memory: list", listed == [{"file": "people", "notes": 1}, {"file": "preferences", "notes": 1}], str(listed))
            gone = await call(session, "memory_forget", file="preferences", text="coffee")
            check("memory: forget", len(gone) == 1 and "coffee" not in (await call(session, "memory_read", file="preferences")))
            # someone in the group plants a symlink to the token as a memory file
            (Path(state) / "memory" / "evil.md").symlink_to(Path(state) / "local-token")
            leak = await call(session, "memory_read", file="evil")
            check("memory: a symlinked file isn't read", leak[0] == "error" and local_token not in str(leak), str(leak)[:100])
            check("memory: or listed", "evil" not in str(await call(session, "memory_list")))
            (Path(state) / "memory" / "evil.md").unlink()
            log = subprocess.run(["git", "-C", f"{state}/memory", "log", "--format=%s"], capture_output=True, text=True).stdout.split("\n")
            check("memory: every change is a commit", log[:4] == ["forget in preferences", "remember in people", "remember in preferences", "start"], str(log))

    await approvals()

    proc.terminate()
    proc.wait(5)
    print(f"\n{failures} failed")
    sys.exit(1 if failures else 0)


def httpx2_client():
    import httpx2

    return httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=httpx2.Timeout(30))


async def approvals() -> None:
    # import the server module in-process to exercise approve() for real; the
    # state dir starts with an empty token file, which must not mean "no auth"
    st = tempfile.mkdtemp()
    (Path(st) / "local-token").write_text("")
    os.environ.update({"AGENT_TOOLS": "search,fetch", "SEARXNG_URL": "http://127.0.0.1:9", "AGENT_STATE": st, "NTFY_URL": f"http://127.0.0.1:{fake_port}/", "NTFY_TOPIC": "oracle", "APPROVAL_URL": "http://approve.test", "APPROVAL_TIMEOUT": "2", "NTFY_TOKEN": "ntfy-secret"})
    import importlib.util

    sys.dont_write_bytecode = True  # no __pycache__ next to the source
    spec = importlib.util.spec_from_file_location("agent_tools", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from starlette.testclient import TestClient

    check("local token: an empty file is remade", len(mod.LOCAL_TOKEN) == 64 and (Path(st) / "local-token").read_text().strip() == mod.LOCAL_TOKEN)

    # web_fetch: only searched urls, only public addresses, and hostile html is cheap
    from mcp.server.mcpserver.exceptions import ToolError

    async def refused(url: str) -> str:
        try:
            await mod.web_fetch(url=url)
        except ToolError as e:
            return str(e)
        return "fetched"

    check("web_fetch: urls search didn't return are refused", "web_search" in await refused("https://example.com/?leak=1"))
    for url in ("http://127.0.0.1:9100/metrics", "http://10.5.10.147/", "http://[::1]/", "http://169.254.169.254/latest/"):
        mod.seen_urls[url] = time.time()
        reason = await refused(url)
        check(f"web_fetch: {url.split('/')[2]} is refused even if search returned it", "public internet" in reason or "resolve" in reason, reason)
    t = time.monotonic()
    mod.html_text("<script>" * 80000 + "<" * 300000)
    check("html_text: hostile pages are linear (85s with the old regex)", time.monotonic() - t < 2, f"{time.monotonic() - t:.1f}s")
    check("html_text: drops scripts, keeps text", mod.html_text("<p>hi <script>evil()</script>there &amp; back</p>").split() == ["hi", "there", "&", "back"])

    async def tap(answer: str, token_override: str | None = None):
        while not mod.pending:
            await asyncio.sleep(0.01)
        rid, entry = next(iter(mod.pending.items()))
        while not (ntfy_posts and f"({rid})" in ntfy_posts[-1].get("title", "")):
            await asyncio.sleep(0.01)
        post = ntfy_posts[-1]
        url = next(a["url"] for a in post["actions"] if a["label"] == ("Approve" if answer == "yes" else "Deny"))
        if token_override:
            url = url.replace(entry["tokens"][answer], token_override)
        path = url.removeprefix("http://approve.test")
        status = await asyncio.to_thread(lambda: TestClient(mod.Starlette(routes=[mod.Route("/approval/{rid}/{token}/{answer}", mod.approval_endpoint, methods=["POST"])])).post(path).status_code)
        return status

    r, status = await asyncio.gather(mod.approve("send mail to x"), tap("yes"))
    check("approval: approve button grants", r is True and status == 200)
    check("approval: ntfy got both buttons", [a["label"] for a in ntfy_posts[-1]["actions"]] == ["Approve", "Deny"] and ntfy_posts[-1]["priority"] == 4)
    r, status = await asyncio.gather(mod.approve("delete everything"), tap("no"))
    check("approval: deny button denies", r is False and status == 200)
    r, status = await asyncio.gather(mod.approve("buy a car"), tap("yes", token_override="forged"))
    check("approval: forged token is refused and it times out as no", r is False and status == 404)
    check("approval: nothing left pending", mod.pending == {})

    # the deny button's token can't be replayed as an approve
    async def replay_deny_as_yes():
        while not mod.pending:
            await asyncio.sleep(0.01)
        rid, entry = next(iter(mod.pending.items()))
        while not (ntfy_posts and f"({rid})" in ntfy_posts[-1].get("title", "")):
            await asyncio.sleep(0.01)
        deny = next(a["url"] for a in ntfy_posts[-1]["actions"] if a["label"] == "Deny")
        path = deny.removeprefix("http://approve.test").removesuffix("/no") + "/yes"
        return await asyncio.to_thread(lambda: TestClient(mod.Starlette(routes=[mod.Route("/approval/{rid}/{token}/{answer}", mod.approval_endpoint, methods=["POST"])])).post(path).status_code)

    r, status = await asyncio.gather(mod.approve("wire money"), replay_deny_as_yes())
    check("approval: the deny token can't approve", r is False and status == 404, f"{r} {status}")

    # a symlink planted as the token file or its temp file isn't followed
    victim = Path(st) / "victim"
    victim.write_text("untouched")
    (Path(st) / "local-token").unlink()
    (Path(st) / "local-token").symlink_to(victim)
    token = mod.local_token(Path(st) / "local-token")
    check("symlinks: a symlinked token file is replaced, not followed", victim.read_text() == "untouched" and not (Path(st) / "local-token").is_symlink() and len(token) == 64)

    # compressed pages are refused (a few kb of gzip can inflate to gigabytes) and raw bytes are capped
    import gzip
    import http.server

    class Pages(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("content-type", "text/html")
            if self.path == "/gz":
                body = gzip.compress(b"<p>" + b"a" * 10_000_000 + b"</p>")
                self.send_header("content-encoding", "gzip")
            else:
                body = b"<p>" + b"b" * 5_000_000 + b"</p>"
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    pages = free_port()
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", pages), Pages).serve_forever, daemon=True).start()
    real = mod.public_ipv4

    async def fake_public(host, port):
        return "127.0.0.1"

    mod.public_ipv4 = fake_public
    for path in ("gz", "big"):
        mod.seen_urls[f"http://pages.test:{pages}/{path}"] = time.time()
    reason = await refused(f"http://pages.test:{pages}/gz")
    check("web_fetch: compressed responses are refused", "compressed" in reason, reason)
    big = await mod.web_fetch(url=f"http://pages.test:{pages}/big")
    check("web_fetch: big pages come back capped", 0 < len(big) <= 8003, str(len(big)))
    mod.public_ipv4 = real

    # push is best effort: no token means inbox only, a refused push still lands in the inbox
    before = len(ntfy_posts)
    os.environ.pop("NTFY_TOKEN")
    sent = await mod.push("no token", "kept")
    check("push: without a token nothing is posted", sent is False and len(ntfy_posts) == before)
    os.environ["NTFY_TOKEN"] = "x"
    os.environ["NTFY_URL"] = f"http://127.0.0.1:{fake_port}/refuse"
    sent = await mod.push("refused", "kept too")
    titles = [json.loads(line)["title"] for line in mod.INBOX.read_text().splitlines()]
    check("push: a refused push returns false and is still in the inbox", sent is False and titles[-2:] == ["no token", "refused"], str(titles))


asyncio.run(main())
