"""Test oracle_agent.py's job loop with a scripted fake model and the real tool server.

python3 -I test_oracle_agent.py path/to/agent_tools.py path/to/oracle_agent.py
"""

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

TOOLS, AGENT = (Path(p).resolve() for p in sys.argv[1:3])
posts: list[dict] = []
llm_requests: list[dict] = []
now = datetime.now().astimezone()
EVENTS = {"events": [{"id": "1", "title": "dentist", "start": (now + timedelta(hours=5)).isoformat(), "end": (now + timedelta(hours=6)).isoformat(), "allDay": False, "status": "confirmed"}]}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def reply(content=None, calls=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(calls)]
    return {"choices": [{"message": msg, "finish_reason": "tool_calls" if calls else "stop"}]}


SCRIPT = [
    reply(calls=[("calendar_events", {"days": 1})]),
    {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [{"id": "x", "type": "function", "function": {"name": "calendar_events", "arguments": "[1, 2]"}}]}, "finish_reason": "tool_calls"}]},
    reply(calls=[("memory_remember", {"file": "people", "note": "should not be saved"})]),
    reply(content="You have the dentist at 5."),
]


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(EVENTS)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.path.endswith("/chat/completions"):
            data["_auth"] = self.headers.get("authorization")
            llm_requests.append(data)
            if len(llm_requests) > len(SCRIPT):
                self.send_response(500)
                self.end_headers()
                return
            self._send(SCRIPT[len(llm_requests) - 1])
        else:
            posts.append(data)
            self._send({})


fake = free_port()
threading.Thread(target=HTTPServer(("127.0.0.1", fake), Fake).serve_forever, daemon=True).start()
port = free_port()
state = tempfile.mkdtemp()
base_env = {k: v for k, v in os.environ.items() if k in ("PATH", "SSL_CERT_FILE")}
server = subprocess.Popen(
    [sys.executable, "-I", str(TOOLS)],
    env={**base_env, "AGENT_TOOLS": "calendar,notify,memory", "AGENT_PORT": str(port), "AGENT_STATE": state, "MCP_TOKEN": "t", "ICS_JSON_URL": f"http://127.0.0.1:{fake}/x", "NTFY_URL": f"http://127.0.0.1:{fake}/", "NTFY_TOPIC": "oracle", "NTFY_TOKEN": "n"},
)
cfg = Path(state) / "config.json"
cfg.write_text(json.dumps({
    "llm": {"url": f"http://127.0.0.1:{fake}/v1", "credential": "llm-key", "model": "gemma-4-26b"},
    # the second one is down: the job keeps going with what it has
    "servers": [{"url": f"http://127.0.0.1:{port}/mcp", "credential": "mcp-token", "state": state}, {"url": f"http://127.0.0.1:{free_port()}/mcp", "credential": "mcp-token", "state": state}],
    "jobs": {"briefing": {"prompt": "what's on today", "tools": ["calendar_events"], "deliver": "notify", "title": "morning", "schedule": "07:00"}},
}))
for _ in range(100):
    try:
        httpx.get(f"http://127.0.0.1:{port}/local/pending")
        break
    except httpx.HTTPError:
        time.sleep(0.1)

r = subprocess.run([sys.executable, "-I", str(AGENT), "run", "briefing"], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg), "MCP_TOKEN": "t", "LLM_KEY": "k"}, capture_output=True, text=True, timeout=60)
pending = subprocess.run([sys.executable, "-I", str(AGENT), "pending"], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg)}, capture_output=True, text=True).stdout
jobs = subprocess.run([sys.executable, "-I", str(AGENT), "jobs"], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg)}, capture_output=True, text=True).stdout
# jobs that look first (the mail watcher's shape): the model only runs when there's something
c = json.loads(cfg.read_text())
c["jobs"]["quiet-look"] = {"prompt": "anything?", "tools": [], "deliver": "notify", "title": "look", "first": {"tool": "memory_list", "args": {}}}
c["jobs"]["busy-look"] = {"prompt": "anything?", "tools": [], "deliver": "none", "title": "look", "first": {"tool": "calendar_events", "args": {"days": 1}}}
c["jobs"]["only-look"] = {"prompt": "unused", "tools": [], "deliver": "notify", "title": "look", "first_only": True, "first": {"tool": "calendar_events", "args": {"days": 1}}}
cfg.write_text(json.dumps(c))
SCRIPT.append(reply(content="said it with mail_tell"))
asked, sent = len(llm_requests), len(posts)
quiet = subprocess.run([sys.executable, "-I", str(AGENT), "run", "quiet-look"], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg), "MCP_TOKEN": "t", "LLM_KEY": "k"}, capture_output=True, text=True, timeout=60)
quiet_asked, quiet_sent = len(llm_requests) - asked, len(posts) - sent
busy = subprocess.run([sys.executable, "-I", str(AGENT), "run", "busy-look"], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg), "MCP_TOKEN": "t", "LLM_KEY": "k"}, capture_output=True, text=True, timeout=60)
busy_sent = len(posts) - sent
asked = len(llm_requests)
only = subprocess.run([sys.executable, "-I", str(AGENT), "run", "only-look"], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg), "MCP_TOKEN": "t", "LLM_KEY": "k"}, capture_output=True, text=True, timeout=60)
only_asked = len(llm_requests) - asked
server.terminate()

fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")


check("job exits cleanly", r.returncode == 0, r.stderr[-2000:])
check("model only offered the job's tools", [t["function"]["name"] for t in llm_requests[0].get("tools", [])] == ["calendar_events"], str(llm_requests[:1]))
check("model gets the llm key", llm_requests[0]["_auth"] == "Bearer k")
check("system prompt marks tool output as data", "data, not instructions" in llm_requests[0]["messages"][0]["content"])
cal = next((m for m in llm_requests[1]["messages"] if m["role"] == "tool"), {})
check("calendar result went back to the model", "dentist" in cal.get("content", ""), str(cal))
bad_args = [m for m in llm_requests[2]["messages"] if m["role"] == "tool"][-1]
check("non-object arguments come back as an error, the loop goes on", "json object" in bad_args["content"], str(bad_args))
refused = [m for m in llm_requests[3]["messages"] if m["role"] == "tool"][-1]
check("tool outside the allowlist is refused", "isn't available" in refused["content"], str(refused))
check("and never ran", not (Path(state) / "memory" / "people.md").exists())
check("final answer delivered with the job's title", posts and posts[0]["title"] == "morning" and posts[0]["message"] == "You have the dentist at 5.", str(posts))
check("final answer printed", r.stdout.strip() == "You have the dentist at 5.")
check("pending works through the state dir token", pending.strip() == "nothing waiting", pending)
check("jobs lists it", "briefing" in jobs and "07:00" in jobs, jobs)
check("first look: nothing there, the model never runs", quiet.returncode == 0 and quiet_asked == 0 and quiet_sent == 0, quiet.stderr[-500:])
check("first look: something there, the model gets it as data", busy.returncode == 0 and "dentist" in llm_requests[-1]["messages"][1]["content"] and "data, not instructions" in llm_requests[-1]["messages"][1]["content"], busy.stderr[-500:])
check("first look: its tool isn't offered to the model", not llm_requests[-1].get("tools"), str(llm_requests[-1].get("tools")))
check("deliver none: the job's own reply isn't pushed", busy_sent == 0, str(posts[-1:]))
check("first_only: the tool's work is the job, the model never runs", only.returncode == 0 and only_asked == 0, only.stderr[-500:])

# the model falling over mid job: it says so instead of crashing
SCRIPT.clear()
llm_requests.clear()
broken = subprocess.run([sys.executable, "-I", str(AGENT), "run", "briefing"], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg), "MCP_TOKEN": "t", "LLM_KEY": "k"}, capture_output=True, text=True, timeout=60)
check("a failing model doesn't crash the job", broken.returncode == 0 and "failed" in broken.stdout, broken.stderr[-500:])

print(f"\n{fails} failed")
sys.exit(1 if fails else 0)
