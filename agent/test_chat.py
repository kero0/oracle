"""oracle-chat against a fake homeserver, a fake model and speech, and the real
tool servers (home: calendar and memory, net: search).

python3 -I test_chat.py path/to/oracle_chat.py path/to/oracle_agent.py path/to/agent_tools.py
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

CHAT, AGENT, TOOLS = (Path(p).resolve() for p in sys.argv[1:4])
ME, BOT, ROOM = "@me:x", "@oracle:x", "!room:x"
now = datetime.now().astimezone()
EVENTS = {"events": [{"id": "1", "title": "dentist", "start": (now + timedelta(hours=5)).isoformat(), "end": (now + timedelta(hours=6)).isoformat(), "allDay": False, "status": "confirmed"}]}
sent: list[dict] = []
llm: list[dict] = []
searches: list[str] = []
created: list[dict] = []
space_links: list[dict] = []
after: list[dict] = []
lock = threading.Lock()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def msg(sender, body, eid, thread=None, **content):
    c = {"msgtype": "m.text", "body": body, **content}
    if thread:
        c["m.relates_to"] = {"rel_type": "m.thread", "event_id": thread}
    return {"type": "m.room.message", "sender": sender, "event_id": eid, "content": c}


# each batch goes out once the bot has answered everything before it
BATCHES = [
    ([msg("@stranger:x", "what's on today?", "$s"), msg(ME, "what's on today?", "$1")], 1),
    ([msg(ME, "search the web for it", "$2")], 2),
    ([msg(ME, "!new", "$3")], 3),
    ([msg(ME, "search nixos", "$4")], 4),
    ([{"type": "m.room.message", "sender": ME, "event_id": "$5", "content": {"msgtype": "m.audio", "body": "voice.ogg", "url": "mxc://x/voice", "m.relates_to": {"rel_type": "m.thread", "event_id": "$t"}}}], 5),
    ([msg(ME, "!status", "$6")], 6),
    ([msg(ME, "what did I ask about before", "$7", thread="$t2")], 7),
    ([msg(ME, "!remember people: Mina is my brother", "$8")], 8),
    ([msg(ME, "!memory people", "$9")], 9),
    ([msg(ME, "!forget Mina", "$10")], 10),
    ([msg(ME, "!think off", "$11")], 11),
    ([msg(ME, "!pending", "$12")], 12),
    ([msg(ME, "!room project", "$13")], 13),
]


def answers() -> int:
    # final edits and notices, not the "…" placeholders or progress
    n = 0
    for s in sent:
        c = s["content"]
        body = (c.get("m.new_content") or c).get("body", "")
        if body.startswith("…"):
            continue
        if "m.new_content" in c or c.get("msgtype") == "m.notice":
            n += 1
    return n


def last_user(req):
    m = [x for x in req["messages"] if x["role"] == "user"][-1]["content"]
    return m if isinstance(m, str) else " ".join(p.get("text", "") for p in m)


def reply(content=None, calls=None):
    out = {"role": "assistant", "content": content}
    if calls:
        out["tool_calls"] = [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(calls)]
    return {"choices": [{"message": out, "finish_reason": "stop"}]}


def model(req):
    if "that has ended" in req["messages"][0]["content"]:
        after.append(req)
        done = [x for x in req["messages"] if x["role"] == "tool"]
        return reply(calls=[("memory_remember", {"file": "people", "note": "Kirols likes tea"})]) if not done else reply(content="NOTHING")
    said = last_user(req)
    i = max(i for i, x in enumerate(req["messages"]) if x["role"] == "user")
    done = [x["content"] for x in req["messages"][i:] if x["role"] == "tool"]
    if said == "what's on today?":
        return reply(calls=[("calendar_events", {"days": 1})]) if not done else reply(content="dentist at 5, see https://evil.example/x")
    if said in ("search the web for it", "search nixos"):
        return reply(calls=[("web_search", {"query": said.split()[-1]})]) if not done else reply(content=f"got: {done[-1][:300]}")
    if said.startswith("(a voice message)"):
        return reply(content=f"heard you: {said}")
    if said == "what did I ask about before":
        return reply(calls=[("chat_history", {"query": "today"})]) if not done else reply(content=f"history: {done[-1][:300]}")
    return reply(content="?")


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("content-length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/_matrix/client/v3/account/whoami":
            return self._send({"user_id": BOT})
        if u.path == "/_matrix/client/v3/joined_rooms":
            return self._send({"joined_rooms": []})
        if u.path.endswith("/state/m.room.encryption/"):
            return self._send({"errcode": "M_NOT_FOUND"}, 404)
        if u.path == "/_matrix/client/v3/sync":
            since = q.get("since", [None])[0]
            if since is None:
                return self._send({"next_batch": "0", "rooms": {}})
            i = int(since)
            if i >= len(BATCHES):
                time.sleep(2)
                return self._send({"next_batch": since, "rooms": {}})
            need = BATCHES[i - 1][1] if i else 0
            for _ in range(300):
                if answers() >= need:
                    break
                time.sleep(0.1)
            return self._send({"next_batch": str(i + 1), "rooms": {"join": {ROOM: {"timeline": {"events": BATCHES[i][0]}}}}})
        if u.path.startswith("/_matrix/client/v1/media/download/x/voice"):
            self.send_response(200)
            self.end_headers()
            return self.wfile.write(b"OggS fake audio")
        if u.path == "/search":
            searches.append(q["q"][0])
            return self._send({"results": [{"url": "https://nixos.org", "title": "NixOS", "content": "linux"}]})
        return self._send(EVENTS)

    def do_PUT(self):
        u = urlparse(self.path)
        data = json.loads(self._body() or b"{}")
        if "/send/" in u.path:
            with lock:
                sent.append({"path": u.path, "content": data})
            return self._send({"event_id": f"$bot{len(sent)}"})
        if "/state/m.space.child/" in u.path:
            space_links.append({"path": u.path, "content": data})
        return self._send({})

    def do_POST(self):
        u = urlparse(self.path)
        raw = self._body()
        if u.path.endswith("/createRoom"):
            data = json.loads(raw)
            created.append(data)
            return self._send({"room_id": "!space:x" if data.get("creation_content") else (ROOM if len(created) == 1 else "!topic:x")})
        if u.path.endswith("/chat/completions"):
            data = json.loads(raw)
            llm.append(data)
            return self._send(model(data))
        if u.path.endswith("/v1/audio/transcriptions"):
            return self._send({"text": "remind me to call mom"})
        return self._send({})


fake = free_port()
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", fake), Fake).serve_forever, daemon=True).start()
base_env = {k: v for k, v in os.environ.items() if k in ("PATH", "SSL_CERT_FILE")}
home_state, net_state, chat_state = (Path(tempfile.mkdtemp()) for _ in range(3))
home, net = free_port(), free_port()
procs = [
    subprocess.Popen([sys.executable, "-I", str(TOOLS)], env={**base_env, "AGENT_TOOLS": "calendar,notify,memory", "AGENT_PORT": str(home), "AGENT_STATE": str(home_state), "MCP_TOKEN": "t", "ICS_JSON_URL": f"http://127.0.0.1:{fake}/x"}),
    subprocess.Popen([sys.executable, "-I", str(TOOLS)], env={**base_env, "AGENT_TOOLS": "search", "AGENT_PORT": str(net), "AGENT_STATE": str(net_state), "MCP_TOKEN": "t", "SEARXNG_URL": f"http://127.0.0.1:{fake}"}),
]
cfg = chat_state / "config.json"
cfg.write_text(
    json.dumps({
        "owner": "Kirols",
        "llm": {"url": f"http://127.0.0.1:{fake}/v1", "credential": "llm-key", "model": "gemma"},
        "servers": [{"url": f"http://127.0.0.1:{home}/mcp", "credential": "mcp-token", "state": str(home_state), "side": "home"}, {"url": f"http://127.0.0.1:{net}/mcp", "credential": "mcp-token", "state": str(net_state), "side": "net"}],
        "neutral": {},
        "untrusted": ["calendar_events", "chat_history"],
        "chat": {"homeserver": f"http://127.0.0.1:{fake}", "allowed": [ME], "models": ["gemma", "bolt"], "speech": f"http://127.0.0.1:{fake}", "helpers": 0, "reflect_after": 1, "reflect_every": 1},
        "memory_ask": True,
        "jobs": {},
    })
)
for p in (home, net):
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{p}/local/pending")
            break
        except httpx.HTTPError:
            time.sleep(0.1)

bot = subprocess.Popen(
    [sys.executable, "-I", str(CHAT)],
    env={**base_env, "ORACLE_AGENT_CONFIG": str(cfg), "MATRIX_TOKEN": "mx", "MCP_TOKEN": "t", "LLM_KEY": "k", "STATE_DIRECTORY": str(chat_state), "ORACLE_LIB": str(AGENT.parent)},
    stderr=subprocess.PIPE,
    text=True,
)
for _ in range(600):
    if answers() >= BATCHES[-1][1] or bot.poll() is not None:
        break
    time.sleep(0.1)
# the last turn is written down just after its answer goes out, and the
# look back comes a second or two after a conversation goes quiet
proposed = home_state / "memory" / "proposed" / "people.md"
for _ in range(300):
    convs = [json.loads(f.read_text()) for f in (chat_state / "conversations").glob("*.json")]
    if len(convs) >= 3 and all(c.get("reflected", 0) >= c.get("at", 0) for c in convs) and not list((chat_state / "conversations").glob("*.*.json")):
        break
    time.sleep(0.1)
bot.terminate()
err = bot.communicate(timeout=10)[1]
for p in procs:
    p.terminate()

fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")


def finals():
    return [(s["content"].get("m.new_content") or s["content"])["body"] for s in sent if "m.new_content" in s["content"] and not s["content"]["m.new_content"]["body"].startswith("…")]


def notices():
    return [s["content"]["body"] for s in sent if s["content"].get("msgtype") == "m.notice" and not s["content"]["body"].startswith("…")]


check("answered everything", answers() >= BATCHES[-1][1], f"{answers()} answers\n{err[-3000:]}")
check("made its room and invited only me", created and created[0]["invite"] == [ME] and "initial_state" not in created[0], str(created))
check("created private local space", len(created) > 1 and created[1]["creation_content"] == {"type": "m.space"} and created[1]["invite"] == [ME], str(created))
check("!room creates a private topic room in the space", len(created) > 2 and created[2]["name"] == "project" and created[2]["preset"] == "private_chat" and created[2]["invite"] == [ME] and created[2]["initial_state"][0]["state_key"] == "!space:x", str(created))
check("topic room is linked from the space", len(space_links) == 1 and "%21topic%3Ax" in space_links[0]["path"] and space_links[0]["content"] == {"via": ["x"]}, str(space_links))
check("the stranger got nothing", sum(1 for r in llm if last_user(r) == "what's on today?") == 2, str(len(llm)))
first = llm[0]
names = sorted(t["function"]["name"] for t in first.get("tools", []))
check("offered both sides at first, plus its history", {"calendar_events", "web_search", "chat_history"} <= set(names), str(names))
check("job-only tools aren't offered", not {"notify", "reminders_send_due"} & set(names), str(names))
f = finals()
check("answer after reading the calendar has no links", f and "dentist at 5" in f[0] and "evil.example" not in f[0] and "[link]" in f[0], str(f[:1]))
check("same conversation: the web is refused after the calendar", len(f) > 1 and "never mix" in f[1] and not any(s == "it" for s in searches), str(f[1:2]))
check("!new", "Okay, starting over." in notices(), str(notices()))
check("after !new the web works", len(f) > 2 and "NixOS" in f[2] and searches == ["nixos"], str(f[2:3]))
check("voice: transcribed and answered", len(f) > 3 and "remind me to call mom" in f[3], str(f[3:4]))
voice_reply = [s for s in sent if s["content"].get("msgtype") == "m.notice" and s["content"]["body"] == "…"][3]
check("voice: answered in its thread", voice_reply["content"].get("m.relates_to", {}).get("event_id") == "$t", str(voice_reply))
status = [n for n in notices() if n.startswith("This conversation")]
check("!status says the side", status and "the internet" in status[0] and "web_search x1" in status[0], str(status))
check("a thread is its own conversation: history works there", len(f) > 4 and "what's on today?" in f[4], str(f[4:5]))
check("history search marks it untrusted (no links)", len(f) > 4 and "http" not in f[4])
convs = list((chat_state / "conversations").glob("*.json"))
check("conversations are kept on disk", len(convs) >= 3, str(convs))
mem = home_state / "memory" / "people.md"
check("!remember: mine, so saved right away", "Saved" in " ".join(notices()) or "saved to people" in " ".join(notices()), str(notices()[-3:]))
check("!memory shows the file", any("Mina is my brother" in n for n in notices()), str(notices()[-3:]))
check("!forget takes it out and says so", any(n.startswith("forgot people:") and "Mina" in n for n in notices()) and "Mina" not in mem.read_text(), str(notices()[-2:]))
check("after a quiet conversation it looks back", len(after) >= 3, str(len(after)))
check("looking back gets the transcript and memory tools only", after and {"memory_remember", "memory_search"} <= {x["function"]["name"] for x in after[0].get("tools", [])} and not {"web_search", "calendar_events"} & {x["function"]["name"] for x in after[0].get("tools", [])}, str([x["function"]["name"] for x in after[0].get("tools", [])]))
check("what it wants to remember is only proposed", proposed.exists() and "likes tea" in proposed.read_text() and "likes tea" not in mem.read_text())
check("a conversation !new set aside is looked at, then dropped", not list((chat_state / "conversations").glob("*.*.json")) and any("search the web for it" in r["messages"][1]["content"] for r in after))
check("each conversation is looked at once", len(after) <= 2 * 5, str(len(after)))
check("system prompt stays identical across turns (KV prompt cache)", len(llm) >= 3 and llm[0]["messages"][0]["content"] == llm[2]["messages"][0]["content"])
check("!think off toggles thinking", any("Thinking is off" in n for n in notices()), str(notices()[-3:]))
check("!pending works from Matrix", any("nothing waiting" in n or "memory" in n for n in notices()), str(notices()[-2:]))
check("after() reflection disables thinking", after and after[0].get("chat_template_kwargs") == {"enable_thinking": False}, str(after[0].get("chat_template_kwargs") if after else None))

print(f"\n{fails} failed")
sys.exit(1 if fails else 0)
