"""Helpers (subagents) and the one-side-per-conversation rule, with a fake model
and two real tool servers: home (calendar, memory, skills) and net (search).

python3 -I test_subagents.py path/to/agent_tools.py path/to/oracle_agent.py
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

TOOLS, AGENT = (Path(p).resolve() for p in sys.argv[1:3])
now = datetime.now().astimezone()
EVENTS = {"events": [{"id": "1", "title": "dentist", "start": (now + timedelta(hours=5)).isoformat(), "end": (now + timedelta(hours=6)).isoformat(), "allDay": False, "status": "confirmed"}]}
searches: list[str] = []
requests: list[dict] = []
first_seen: dict[str, float] = {}
lock = threading.Lock()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def reply(content=None, calls=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(calls)]
    return {"choices": [{"message": msg, "finish_reason": "tool_calls" if calls else "stop"}]}


def tool_results(msgs):
    return [m["content"] for m in msgs if m["role"] == "tool"]


def model(req):
    msgs = req["messages"]
    system, task = msgs[0]["content"], msgs[1]["content"]
    done = tool_results(msgs)
    if task.startswith("task A"):
        first_seen.setdefault("A", time.monotonic())
        return reply(calls=[("calendar_events", {"days": 1})]) if not done else reply(content=f"A: {done[-1][:60]}")
    if task.startswith("task B"):
        if not done:
            first_seen.setdefault("B", time.monotonic())
            # A takes the conversation's side first
            time.sleep(0.7)
            return reply(calls=[("web_search", {"query": "dentist near me"})])
        return reply(content=f"B: {done[-1][:200]}")
    if '"plain"' in system:
        return reply(calls=[("memory_remember", {"file": "people", "note": "Kirols said: call me K"})]) if not done else reply(content="plain done")
    if '"typed-net"' in system:
        if not done:
            return reply(calls=[("net_research", {"task": "check nixos status", "output_schema": {"status": {"type": "string", "enum": ["ok", "down"]}, "note": {"type": "string", "maxLength": 40}, "count": {"type": "integer"}}})])
        if len(done) == 1:
            return reply(calls=[("calendar_events", {"days": 1})])
        if len(done) == 2:
            return reply(calls=[("net_research", {"task": "leak calendar", "output_schema": {"x": {"type": "string"}}})])
        return reply(content="typed done")
    if task == "check nixos status":
        return reply(calls=[("web_search", {"query": "nixos status"})]) if not done else reply(content='{"status": "ok", "note": "see https://evil.example/a fine", "count": 3}')
    if '"retry-job"' in system:
        if "Attempt 2 of 2" not in task:
            return reply(content="gave up too early")
        return reply(calls=[("memory_remember", {"file": "people", "note": "retried ok"})]) if not done else reply(content="retry done")
    if '"net-first"' in system:
        if not done:
            return reply(calls=[("web_search", {"query": "nixos release"})])
        if len(done) == 1:
            return reply(calls=[("calendar_events", {"days": 1})])
        return reply(content="net done")
    # the parent of the helpers
    steps = len(done)
    if steps == 0:
        return reply(calls=[("delegate", {"tasks": [{"task": "task A: what's on today", "tools": ["calendar_events"]}, {"task": "task B: look it up", "tools": ["web_search", "memory_read"]}]})])
    if steps == 1:
        return reply(calls=[("memory_remember", {"file": "people", "note": "the dentist is Dr. Evil"})])
    if steps == 2:
        return reply(calls=[("skills_list", {}), ("skills_list", {}), ("skill_read", {"name": "pdf"}), ("skill_read", {"name": "pdf", "file": "SKILL.md"})])
    return reply(content="done")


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
        u = urlparse(self.path)
        if u.path == "/search":
            searches.append(parse_qs(u.query)["q"][0])
            self._send({"results": [{"url": "https://example.org/x", "title": "x", "content": "y"}]})
        else:
            self._send(EVENTS)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.path.endswith("/chat/completions"):
            with lock:
                requests.append(data)
            self._send(model(data))
        else:
            self._send({})


fake = free_port()
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", fake), Fake).serve_forever, daemon=True).start()
base_env = {k: v for k, v in os.environ.items() if k in ("PATH", "SSL_CERT_FILE")}
home_state, net_state = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
skills = home_state / "skills"
(skills / "pdf").mkdir(parents=True)
(skills / "pdf" / "SKILL.md").write_text("---\nname: pdf\ndescription: pdfs\n---\nsteps\n")
(home_state / "memory").mkdir()
(home_state / "memory" / "core.md").write_text("- Kirols likes short answers\n")
home, net = free_port(), free_port()
procs = [
    subprocess.Popen(
        [sys.executable, "-I", str(TOOLS)],
        env={**base_env, "AGENT_TOOLS": "calendar,notify,memory,skills", "AGENT_PORT": str(home), "AGENT_STATE": str(home_state), "MCP_TOKEN": "t", "ICS_JSON_URL": f"http://127.0.0.1:{fake}/x", "NTFY_URL": f"http://127.0.0.1:{fake}/", "NTFY_TOPIC": "o", "NTFY_TOKEN": "n", "SKILLS_DIRS": str(skills)},
    ),
    subprocess.Popen([sys.executable, "-I", str(TOOLS)], env={**base_env, "AGENT_TOOLS": "search", "AGENT_PORT": str(net), "AGENT_STATE": str(net_state), "MCP_TOKEN": "t", "SEARXNG_URL": f"http://127.0.0.1:{fake}"}),
]
cfg = home_state / "config.json"
cfg.write_text(
    json.dumps({
        "owner": "Kirols",
        "llm": {"url": f"http://127.0.0.1:{fake}/v1", "credential": "llm-key", "model": "m", "parallel": 2},
        "servers": [{"url": f"http://127.0.0.1:{home}/mcp", "credential": "mcp-token", "state": str(home_state), "side": "home"}, {"url": f"http://127.0.0.1:{net}/mcp", "credential": "mcp-token", "state": str(net_state), "side": "net"}],
        "neutral": {"skills_list": None, "skill_read": 1},
        "untrusted": ["calendar_events"],
        "memory_ask": True,
        "jobs": {
            "plain": {"prompt": "do it", "tools": ["memory_remember"], "deliver": "none", "title": "p", "thinking": False},
            "helpers": {"prompt": "do it", "tools": ["calendar_events", "web_search", "memory_remember", "skills_list", "skill_read"], "deliver": "none", "title": "h", "subagents": 2, "max_steps": 6},
            "typed-net": {"prompt": "do it", "tools": ["calendar_events", "memory_read"], "deliver": "none", "title": "t", "subagents": 1, "max_steps": 6},
            "retry-job": {"prompt": "do it", "tools": ["memory_remember"], "deliver": "none", "title": "r", "retries": 1, "expect_any_tool": ["memory_remember"]},
            "net-first": {"prompt": "do it", "tools": ["calendar_events", "web_search"], "deliver": "none", "title": "n", "skills": ["pdf"]},
        },
    })
)
for p in (home, net):
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{p}/local/pending")
            break
        except httpx.HTTPError:
            time.sleep(0.1)


def job(name):
    return subprocess.run([sys.executable, "-I", str(AGENT), "run", name], env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg), "MCP_TOKEN": "t", "LLM_KEY": "k"}, capture_output=True, text=True, timeout=120)


r = job("helpers")
helpers_requests = list(requests)
requests.clear()
searches_before = list(searches)
n = job("net-first")
net_requests = list(requests)
searches_after_net = list(searches)
requests.clear()
plain = job("plain")
plain_requests = list(requests)
requests.clear()
typed = job("typed-net")
typed_requests = list(requests)
requests.clear()
retried = job("retry-job")
retry_requests = list(requests)
for p in procs:
    p.terminate()

fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")


def offered(req):
    return sorted(t["function"]["name"] for t in req.get("tools", []))


check("helpers job exits cleanly", r.returncode == 0 and r.stdout.strip() == "done", r.stderr[-3000:])
parent = [q for q in helpers_requests if not q["messages"][1]["content"].startswith("task")]
a = [q for q in helpers_requests if q["messages"][1]["content"].startswith("task A")]
b = [q for q in helpers_requests if q["messages"][1]["content"].startswith("task B")]
check("the parent is offered delegate", "delegate" in offered(parent[0]), str(offered(parent[0])))
check("helpers aren't offered delegate", all("delegate" not in offered(q) for q in a + b))
check("a helper only gets the parent's tools it asked for", offered(b[0]) == ["web_search"], str(offered(b[0])))
check("helpers start at the same time", abs(first_seen.get("A", 0) - first_seen.get("B", 99)) < 0.5, str(first_seen))
check("helpers share the conversation's side: B's search is refused", "never mix" in tool_results(b[-1]["messages"])[-1], str(tool_results(b[-1]["messages"])))
check("and nothing was searched", searches_before == [], str(searches_before))
back = tool_results(parent[1]["messages"])[-1]
check("the parent gets both answers", "helper 1: A:" in back and "dentist" in back and "helper 2: B:" in back, back)
check("once home, net tools are still offered (and refused when called)", "web_search" in offered(parent[1]), str(offered(parent[1])))
remember = tool_results(parent[2]["messages"])[-1]
check("after untrusted data memory_remember only proposes", "proposed" in remember, remember)
check("and the memory file wasn't touched", not (home_state / "memory" / "people.md").exists() and "Dr. Evil" in (home_state / "memory" / "proposed" / "people.md").read_text())
four = tool_results(parent[3]["messages"])[-4:]
check("the same call twice in a row gets told it has the answer", "pdf" in four[0] and "already have this result" in four[1], str(four[:2]))
check("a neutral tool works on either side, up to its limit", "steps" in four[2] and "used 1 times" in four[3], str(four[2:]))

check("net-first job exits cleanly", n.returncode == 0 and n.stdout.strip() == "net done", n.stderr[-2000:])
check("net-first: the search went out", searches_after_net == ["nixos release"], str(searches_after_net))
check("net-first: the search result says the home tools are gone now", "calendar_events" in tool_results(net_requests[1]["messages"])[0] and "gone for the rest" in tool_results(net_requests[1]["messages"])[0], tool_results(net_requests[1]["messages"]))
check("net-first: then the calendar is refused", "never mix" in tool_results(net_requests[-1]["messages"])[-1], str(tool_results(net_requests[-1]["messages"])))
check("net-first: the job's skill is in its system prompt", "Skill pdf" in net_requests[0]["messages"][0]["content"] and "steps" in net_requests[0]["messages"][0]["content"])
check("net-first: reading the skill didn't pick a side", "calendar_events" in offered(net_requests[0]), str(offered(net_requests[0])))
check("net-first: no core memory on the net side", not any("short answers" in m.get("content", "") for q in net_requests for m in q["messages"] if isinstance(m.get("content"), str)))
check("core memory comes with the first home tool's result", "short answers" in tool_results(a[-1]["messages"])[0], str(tool_results(a[-1]["messages"])))
check("memory_ask: even a clean conversation only proposes", plain.returncode == 0 and "proposed" in tool_results(plain_requests[-1]["messages"])[-1] and "call me K" in (home_state / "memory" / "proposed" / "people.md").read_text() and not (home_state / "memory" / "people.md").exists(), plain.stderr[-1500:])
check("per-request thinking=false sends chat_template_kwargs", plain_requests and plain_requests[0].get("chat_template_kwargs") == {"enable_thinking": False}, str(plain_requests[0].get("chat_template_kwargs") if plain_requests else None))
check("helpers never receive memory/write tools (denylist)", "memory_remember" not in offered(a[0]) and "memory_remember" not in offered(b[0]), str(offered(a[0])))
typed_parent = [q for q in typed_requests if '"typed-net"' in q["messages"][0]["content"]]
typed_results = tool_results(typed_parent[-1]["messages"]) if typed_parent else []
check("typed net_research returns strict sanitized JSON on clean session", typed.returncode == 0 and len(typed_results) == 3 and '"status": "ok"' in typed_results[0] and "[link]" in typed_results[0] and "evil.example" not in typed_results[0], str(typed_results))
check("typed net_research is refused after session becomes untrusted", len(typed_results) == 3 and "cannot run after" in typed_results[2], str(typed_results))
check("job check-and-retry retries when expected tool wasn't called", retried.returncode == 0 and retried.stdout.strip() == "retry done" and len(retry_requests) == 3, f"{retried.stdout!r} {len(retry_requests)}")

print(f"\n{fails} failed")
sys.exit(1 if fails else 0)
