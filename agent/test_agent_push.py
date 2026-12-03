"""Tests for agent_push.py (and agent_tools' push through it), no network.

python3 -I test_agent_push.py path/to/agent_push.py path/to/agent_tools.py
"""

import asyncio
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

PUSH, TOOLS = (Path(p).resolve() for p in sys.argv[1:3])
sys.dont_write_bytecode = True
posts: list[dict] = []
PREFIX = "https://oracle.example/net/approval/"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Ntfy(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["content-length"])))
        data["_auth"] = self.headers.get("authorization")
        posts.append(data)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")


ntfy = free_port()
threading.Thread(target=HTTPServer(("127.0.0.1", ntfy), Ntfy).serve_forever, daemon=True).start()
tmp = Path(tempfile.mkdtemp())
sock = tmp / "push.sock"
base = {k: v for k, v in os.environ.items() if k in ("PATH", "SSL_CERT_FILE")}
relay_env = {**base, "PUSH_SOCKET": str(sock), "NTFY_URL": f"http://127.0.0.1:{ntfy}/", "NTFY_TOPIC": "oracle", "APPROVAL_PREFIX": PREFIX, "NTFY_TOKEN": "secret"}
relay = subprocess.Popen([sys.executable, "-I", str(PUSH)], env=relay_env)
for _ in range(100):
    if sock.exists():
        break
    time.sleep(0.05)
client = httpx.Client(transport=httpx.HTTPTransport(uds=str(sock)), base_url="http://agent-push")
fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")


def send(**body):
    return client.post("/push", json=body)


good_url = PREFIX + "abcd1234/" + "t" * 32 + "/yes"
r = send(title="approve?", message="send mail", priority=9, actions=[{"action": "http", "label": "Approve", "url": good_url, "method": "POST"}])
check("relay: a good push goes to ntfy with the token", r.json() == {"sent": True} and posts[-1]["_auth"] == "Bearer secret" and posts[-1]["topic"] == "oracle", f"{r.text} {posts[-1:]}")
check("relay: priority is clamped", posts[-1]["priority"] == 5)
check("relay: the button is passed on", posts[-1]["actions"][0]["url"] == good_url)
before = len(posts)
for name, url in [
    ("another host", "https://evil.example/net/approval/abcd1234/" + "t" * 32 + "/yes"),
    ("encoded traversal", PREFIX + "%2e%2e/" + "t" * 32 + "/yes"),
    ("extra path", good_url + "/x"),
    ("a query", good_url + "?x=1"),
    ("not yes or no", PREFIX + "abcd1234/" + "t" * 32 + "/maybe"),
    ("dot segments", PREFIX + "../../../" + "x" * 20 + "/yes"),
]:
    r = send(title="t", message="m", actions=[{"action": "http", "label": "Approve", "url": url, "method": "POST"}])
    check(f"relay: refuses a button to {name}", r.status_code == 400, r.text)
r = send(title="t", message="m", actions=[{"action": "http", "label": "x", "url": good_url, "method": "POST"}] * 4)
check("relay: refuses a fourth button", r.status_code == 400)
r = send(title="t", message="m", actions=[{"action": "view", "label": "x", "url": good_url}])
check("relay: refuses view buttons to anything but github pages", r.status_code == 400)
for bad_view in ("https://github.com.evil.example/a/b/pull/1", "https://github.com/a/b/settings/tokens", "http://github.com/a/b/pull/1", "https://github.com/a/b/pull/1?x=<script>", "javascript:alert(1)"):
    check(f"relay: refuses a view button to {bad_view}", send(title="t", message="m", actions=[{"action": "view", "label": "Open", "url": bad_view}]).status_code == 400)
check("relay: refuses huge messages", send(title="t", message="m" * 5000).status_code == 400)
check("relay: refuses a missing title", send(message="m").status_code == 400)
check("relay: nothing refused reached ntfy", len(posts) == before)
view = "https://github.com/kero0/nixos/actions/runs/123"
r = send(title="fix ready", message="m", actions=[{"action": "http", "label": "Push", "url": good_url, "method": "POST"}, {"action": "http", "label": "Discard", "url": PREFIX + "abcd1234/" + "t" * 32 + "/no", "method": "POST"}, {"action": "view", "label": "Open", "url": view}])
check("relay: two approval buttons and a github view button go through", r.json() == {"sent": True} and [a["action"] for a in posts[-1]["actions"]] == ["http", "http", "view"] and posts[-1]["actions"][2]["url"] == view, r.text)
before = len(posts)
relay.terminate()
relay.wait(5)

# no token: says so, sends nothing
relay = subprocess.Popen([sys.executable, "-I", str(PUSH)], env={**relay_env, "NTFY_TOKEN": ""})
for _ in range(100):
    try:
        r = send(title="t", message="m")
        break
    except httpx.HTTPError:
        time.sleep(0.05)
check("relay: without a token nothing is sent", r.json().get("sent") is False and len(posts) == before, r.text)
relay.terminate()
relay.wait(5)

# agent_tools pushes through it when NTFY_RELAY is set
relay = subprocess.Popen([sys.executable, "-I", str(PUSH)], env=relay_env)
for _ in range(100):
    try:
        send(title="warmup", message="m")
        break
    except httpx.HTTPError:
        time.sleep(0.05)
os.environ.update({"AGENT_TOOLS": "", "AGENT_STATE": tempfile.mkdtemp(), "NTFY_RELAY": str(sock)})
spec = importlib.util.spec_from_file_location("agent_tools", TOOLS)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
sent = asyncio.run(mod.push("from agent-net", "hello", 3))
check("agent-net: push goes through the relay", sent is True and posts[-1]["title"] == "from agent-net", str(posts[-1:]))
check("agent-net: its approvals say phone", "on his phone" in mod.ASK)
relay.terminate()
relay.wait(5)
sent = asyncio.run(mod.push("relay down", "kept", 3))
check("agent-net: relay down is a false, and it's still in the inbox", sent is False and "relay down" in mod.INBOX.read_text())

print(f"\n{fails} failed")
sys.exit(1 if fails else 0)
