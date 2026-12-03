"""Tests for agent_tools' github, repo and reddit tools: a fake api, a real git repo.

python3 -I test_agent_github.py path/to/agent_tools.py
"""

import asyncio
import base64
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

TOOLS = Path(sys.argv[1]).resolve()
sys.dont_write_bytecode = True
tmp = Path(tempfile.mkdtemp())
fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + str(detail)}")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(tmp)}).stdout


# "github": a bare repo for kero0/demo, with a broken flake on main
src = tmp / "src"
(src / "kero0").mkdir(parents=True)
sh("git", "init", "-q", "--bare", "-b", "main", str(src / "kero0" / "demo.git"))
work = tmp / "work"
sh("git", "clone", "-q", str(src / "kero0" / "demo.git"), str(work))
(work / "flake.nix").write_text('{ outputs = _: { checks = throw "brokn"; }; }\n')
(work / "README.md").write_text("demo\n")
sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", ".", cwd=work)
sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "break it", cwd=work)
sh("git", "push", "-q", "origin", "main", cwd=work)
head = sh("git", "rev-parse", "HEAD", cwd=work).strip()

# and kero0/skills, with one skill
sh("git", "init", "-q", "--bare", "-b", "main", str(src / "kero0" / "skills.git"))
swork = tmp / "swork"
sh("git", "clone", "-q", str(src / "kero0" / "skills.git"), str(swork))
(swork / "skills" / "writing-skills").mkdir(parents=True)
(swork / "skills" / "writing-skills" / "SKILL.md").write_text("---\nname: writing-skills\ndescription: how\n---\nsteps\n")
(swork / "README.md").write_text("skills\n")
sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", ".", cwd=swork)
sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=swork)
sh("git", "push", "-q", "origin", "main", cwd=swork)

# the fake api
api: dict = {
    "comments": [{"id": 1, "user": {"login": "alice", "type": "User"}, "body": "old one", "html_url": "https://github.com/WORK/app/pull/5#issuecomment-1"}],
    "reviews_requested": [],
    "runs": [{"id": 100, "head_branch": "main", "head_sha": head, "html_url": "https://github.com/kero0/demo/actions/runs/100", "name": "check", "created_at": "2026-12-01T00:00:00Z", "head_commit": {"message": "old"}}],
    "pulls": [],
    "skill_pulls": [],
    "skills_listed": False,
    "seen": [],
}
WORK, PERSONAL = "work-tok", "personal-tok"


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200, ctype="application/json"):
        body = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        auth = self.headers.get("authorization", "")
        account = "work" if auth == f"Bearer {WORK}" else "personal" if auth == f"Bearer {PERSONAL}" else None
        api["seen"].append(("GET", account, u.path))
        p = u.path
        if p.startswith("/reddit/"):
            return self._reddit(p)
        if account is None and not p.startswith("/blob/"):
            return self._send({"message": "Bad credentials"}, 401)
        if p == "/user":
            return self._send({"login": "kb-work" if account == "work" else "kero0"})
        if p == "/search/issues":
            # like github: every issue search says is:issue or is:pr
            if not any(k in q["q"].split() for k in ("is:issue", "is:pr", "is:pull-request")):
                return self._send({"message": "Query must include 'is:issue' or 'is:pull-request'"}, 422)
            items = []
            if account == "work" and "review-requested:kb-work" in q["q"]:
                items = api["reviews_requested"]
            if account == "work" and "author:kb-work" in q["q"]:
                items = [{"number": 5, "title": "make it faster", "html_url": "https://github.com/WORK/app/pull/5", "repository_url": "https://api.github.com/repos/WORK/app", "user": {"login": "kb-work"}}]
            return self._send({"items": items})
        if p == "/repos/WORK/app/issues/5/comments":
            return self._send(api["comments"])
        if p in ("/repos/WORK/app/pulls/5/comments", "/repos/WORK/app/pulls/5/reviews"):
            return self._send([])
        if p == "/repos/WORK/app/pulls/5":
            return self._send({"head": {"sha": "abc"}})
        if p == "/repos/WORK/app/commits/abc/check-runs":
            return self._send({"check_runs": [{"name": "build", "conclusion": "failure"}, {"name": "lint", "conclusion": "success"}]})
        if p == "/user/repos":
            return self._send([{"full_name": "kero0/demo", "archived": False, "fork": False}, {"full_name": "kero0/old", "archived": True, "fork": False}] + ([{"full_name": "kero0/skills", "archived": False, "fork": False}] if api["skills_listed"] else []))
        if p == "/repos/kero0/skills":
            return self._send({"default_branch": "main"})
        if p == "/repos/kero0/skills/actions/runs":
            return self._send({"workflow_runs": []})
        if p == "/repos/kero0/demo/actions/runs":
            return self._send({"workflow_runs": api["runs"]})
        if p.startswith("/repos/kero0/demo/actions/runs/") and p.endswith("/jobs"):
            return self._send({"jobs": [{"id": 7, "name": "check", "conclusion": "failure", "steps": [{"name": "nix flake check", "conclusion": "failure"}, {"name": "setup", "conclusion": "success"}]}]})
        if p == "/repos/kero0/demo/actions/jobs/7/logs":
            self.send_response(302)
            self.send_header("location", "/blob/log")
            self.end_headers()
            return None
        if p == "/blob/log":
            return self._send("2026-12-02T10:00:00.1Z setup\n2026-12-02T10:00:01.2Z error: brokn\n", ctype="text/plain")
        if p == "/repos/kero0/demo":
            return self._send({"default_branch": "main"})
        return self._send({"message": "Not Found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        auth = self.headers.get("authorization", "")
        account = "work" if auth == f"Bearer {WORK}" else "personal" if auth == f"Bearer {PERSONAL}" else None
        api["seen"].append(("POST", account, u.path))
        if u.path == "/reddit/api/v1/access_token":
            ok = auth == "Basic " + base64.b64encode(b"cid:csecret").decode() and b"grant_type=client_credentials" in body
            return self._send({"access_token": "rtok", "expires_in": 3600} if ok else {"error": "bad"}, 200 if ok else 401)
        if u.path == "/repos/kero0/skills/pulls" and account == "personal":
            api["skill_pulls"].append(json.loads(body))
            return self._send({"html_url": "https://github.com/kero0/skills/pull/3"}, 201)
        if u.path == "/repos/kero0/demo/pulls" and account == "personal":
            api["pulls"].append(json.loads(body))
            return self._send({"html_url": "https://github.com/kero0/demo/pull/9"}, 201)
        return self._send({"message": "Not Found"}, 404)

    def _reddit(self, p):
        if self.headers.get("authorization") != "bearer rtok" or "oracle-agent" not in self.headers.get("user-agent", ""):
            return self._send({"error": 403}, 403)
        post = {"data": {"children": [{"kind": "t3", "data": {"title": "Is impermanence worth it?", "author": "op", "score": 42, "selftext": "asking for a friend"}}]}}
        comments = {"data": {"children": [{"kind": "t1", "data": {"author": "a", "score": 30, "body": "yes, for servers", "replies": {"data": {"children": [{"kind": "t1", "data": {"author": "b", "score": 5, "body": "agreed", "replies": ""}}]}}}}, {"kind": "more", "data": {}}]}}
        return self._send([post, comments])


port = free_port()
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), Fake).serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{port}"
os.environ.update(
    {
        "AGENT_TOOLS": "github,reddit",
        "AGENT_STATE": str(tmp / "state"),
        "APPROVAL_URL": "https://oracle.example/net",
        "GITHUB_API": base,
        "GITHUB_GIT": f"file://{src}",
        "GITHUB_TOKEN_PERSONAL": PERSONAL,
        "GITHUB_TOKEN_WORK": WORK,
        "REPOS_DIR": str(tmp / "repos"),
        # not btrfs here: the copy fallback
        "BTRFS": "false",
        "REDDIT_APP": "cid:csecret",
        "SKILLS_REPO": "kero0/skills",
        "REDDIT_AUTH_URL": f"{base}/reddit/api/v1/access_token",
        "REDDIT_API": f"{base}/reddit/oauth",
        "HOME": str(tmp),
    }
)
spec = importlib.util.spec_from_file_location("agent_tools", TOOLS)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

pushed: list[dict] = []


async def fake_push(title, message, priority=3, actions=None):
    pushed.append({"title": title, "message": message, "priority": priority, "actions": actions or []})
    return True


mod.push = fake_push
tc = TestClient(mod.Starlette(routes=[mod.Route("/approval/{rid}/{token}/{answer}", mod.approval_endpoint, methods=["POST"])]))


def tap(action):
    return tc.post(urlparse(action["url"]).path.removeprefix("/net")).status_code


def run(coro):
    return asyncio.run(coro)


def refused(coro) -> bool:
    try:
        run(coro)
    except ToolError:
        return True
    return False


tools = {t.name for t in run(mod.mcp.list_tools())}
check("github and reddit tools are there", {"github_attention_send", "github_failed_runs", "repos_sync", "repo_files", "repo_edit", "fix_propose", "fix_giveup", "reddit_thread"} <= tools, sorted(tools))

# attention: decided in code, the first look learns
check("attention: the first look only learns", run(mod.github_attention_send()) == [] and pushed == [])
api["comments"].append({"id": 2, "user": {"login": "bob", "type": "User"}, "body": "can you look at https://evil.example/x before standup?", "html_url": "https://github.com/WORK/app/pull/5#issuecomment-2"})
api["comments"].append({"id": 3, "user": {"login": "ci-bot[bot]", "type": "Bot"}, "body": "coverage 80%", "html_url": "https://github.com/WORK/app/pull/5#issuecomment-3"})
api["reviews_requested"] = [{"number": 8, "title": "fix the thing", "html_url": "https://github.com/WORK/app/pull/8", "repository_url": "https://api.github.com/repos/WORK/app", "user": {"login": "carol"}}]
sent = run(mod.github_attention_send())
notes = {p["message"]: p for p in pushed}
review = next((p for p in pushed if "wants your review" in p["message"]), {})
comment = next((p for p in pushed if p["message"].startswith("bob on")), {})
check("attention: a work review request, urgent", review.get("title") == "github · work" and review.get("priority") == 5 and "WORK/app#8" in review.get("message", ""), pushed)
check("attention: with an Open button to the pr", review.get("actions") == [{"action": "view", "label": "Open", "url": "https://github.com/WORK/app/pull/8", "clear": True}], review)
check("attention: a new comment on my pr, nothing in it to tap", "evil.example" not in comment.get("message", "x") and "[link]" in comment.get("message", ""), comment)
check("attention: bots and old comments aren't news", not any("ci-bot" in m or "old one" in m for m in notes), list(notes))
check("attention: failing checks on my pr (already failing, so once)", sum("Checks failing" in m for m in notes) <= 1)
before = len(pushed)
check("attention: each thing once", run(mod.github_attention_send()) == [] and len(pushed) == before)
check("attention: the work token only ever reads", all(m == "GET" for m, a, _ in api["seen"] if a == "work"))

# failed actions on my repos: a workspace at that commit
check("failed runs: the first look only learns", run(mod.github_failed_runs()) == [])
api["runs"] = [
    {"id": 101, "head_branch": "main", "head_sha": head, "html_url": "https://github.com/kero0/demo/actions/runs/101", "name": "check", "created_at": "2026-12-02T10:00:00Z", "head_commit": {"message": "break it"}},
    {"id": 102, "head_branch": "oracle/fix-demo-99", "head_sha": head, "html_url": "https://github.com/kero0/demo/actions/runs/102", "name": "check", "created_at": "2026-12-02T10:05:00Z"},
] + api["runs"]
r = run(mod.github_failed_runs())
fix = r[0] if r else {}
ws = fix.get("workspace", "")
check("failed runs: the new one, not its own fix branch", [x["run"] for x in r] == [101], r)
check("failed runs: which step, and the end of the log", fix.get("failed", [{}])[0].get("steps") == ["nix flake check"] and "error: brokn" in fix["failed"][0]["log"] and "2026-12-02T" not in fix["failed"][0]["log"], fix)
check("failed runs: a workspace at that commit", ws == "fix-demo-101" and sh("git", "rev-parse", "HEAD", cwd=tmp / "repos" / "workspaces" / ws).strip() == head)
check("failed runs: each once", run(mod.github_failed_runs()) == [])
check("only the personal token touches my repos", all(a in ("personal", None) for m, a, p in api["seen"] if "/repos/kero0/" in p or p == "/user/repos"))

# the repo tools, inside the workspace only
check("repo_files", set(run(mod.repo_files(ws))) == {"flake.nix", "README.md"}, run(mod.repo_files(ws)))
check("repo_read: numbered lines", run(mod.repo_read(ws, "flake.nix")).startswith("    1 { outputs"))
check("repo_search", "flake.nix:1:" in run(mod.repo_search(ws, "brokn")))
(tmp / "secret").write_text("token")
os.symlink(tmp / "secret", tmp / "repos" / "workspaces" / ws / "link")
for bad in ("../../secret", "/etc/passwd", ".git/config", "link"):
    check(f"repo_read: refuses {bad}", refused(mod.repo_read(ws, bad)))
check("repo_write: refuses writing through a symlink", refused(mod.repo_write(ws, "link", "x")) and (tmp / "secret").read_text() == "token")
os.unlink(tmp / "repos" / "workspaces" / ws / "link")
check("repo tools: refuse other workspaces", refused(mod.repo_files("../repos")) and refused(mod.repo_files("nope")))
check("fix_propose: refuses an unchanged workspace", refused(mod.fix_propose(ws, "fix", "nothing")))
check("repo_edit: old has to be there exactly once", refused(mod.repo_edit(ws, "flake.nix", "nothere", "x")))
check("repo_edit: changes it", run(mod.repo_edit(ws, "flake.nix", 'throw "brokn"', "{ }")) == "changed")
check("repo_diff: shows it", '+{ outputs = _: { checks = { }; }; }' in run(mod.repo_diff(ws)))

run(mod.fix_propose(ws, "fix the flake's checks", "checks threw; it's an empty set now"))
note = pushed[-1]
check("fix_propose: a note with Push, Discard and the run", note["title"] == "fix ready" and [a["label"] for a in note["actions"]] == ["Push", "Discard", "Open"] and note["actions"][2]["url"] == "https://github.com/kero0/demo/actions/runs/101", note)
check("fix_propose: its buttons are agent-net's yes/no", note["actions"][0]["url"].endswith("/yes") and note["actions"][1]["url"].endswith("/no"))
check("Push: works", tap(note["actions"][0]) == 200, pushed[-1])
branch = sh("git", "--git-dir", str(src / "kero0" / "demo.git"), "branch", "--list", "oracle/*").strip()
check("Push: an oracle/ branch with the change, main untouched", branch == "oracle/fix-demo-101" and sh("git", "--git-dir", str(src / "kero0" / "demo.git"), "rev-parse", "main").strip() == head, branch)
check("Push: a draft pr against the failing branch", api["pulls"] and api["pulls"][-1]["draft"] is True and api["pulls"][-1]["base"] == "main" and api["pulls"][-1]["head"] == "oracle/fix-demo-101" and "runs/101" in api["pulls"][-1]["body"], api["pulls"])
check("Push: says so with a link to the pr", pushed[-1]["title"] == "fix pushed" and pushed[-1]["actions"][0]["url"] == "https://github.com/kero0/demo/pull/9", pushed[-1])
check("Push: the workspace is gone", not (tmp / "repos" / "workspaces" / ws).exists())
check("a pushed note's buttons are spent", tap(note["actions"][1]) == 404)

# giving up, and chats
api["runs"].insert(0, {"id": 103, "head_branch": "main", "head_sha": head, "html_url": "https://github.com/kero0/demo/actions/runs/103", "name": "deploy", "created_at": "2026-12-02T11:00:00Z"})
ws2 = run(mod.github_failed_runs())[0]["workspace"]
run(mod.fix_giveup(ws2, "the deploy key expired, that's not a code change"))
check("fix_giveup: tells me, and drops the workspace", pushed[-1]["title"] == "action failed" and "deploy key" in pushed[-1]["message"] and not (tmp / "repos" / "workspaces" / ws2).exists(), pushed[-1])
check("repos lists the mirror", run(mod.repos()) == ["kero0/demo"])
check("repo_workspace: only mirrored repos", refused(mod.repo_workspace("someone/else")))
chat = run(mod.repo_workspace("kero0/demo"))
run(mod.repo_write(chat, "docs/new.md", "hello\n"))
run(mod.fix_propose(chat, "add docs", "a doc"))
discard = pushed[-1]["actions"][1]
check("Discard: drops it", tap(discard) == 200 and not (tmp / "repos" / "workspaces" / chat).exists() and pushed[-1]["title"] == "okay", pushed[-1])
stale = run(mod.repo_workspace("kero0/demo"))
os.utime(tmp / "repos" / "workspaces" / stale, (time.time() - 20 * 86400,) * 2)
check("repos_sync: mirrors, and clears old workspaces", run(mod.repos_sync()) == ["kero0/demo"] and not (tmp / "repos" / "workspaces" / stale).exists())

# skills for kero0/skills
api["skills_listed"] = True
check("repos_sync: picks up the skills repo", "kero0/skills" in run(mod.repos_sync()))
check("skill_contribute is there", "skill_contribute" in {x.name for x in run(mod.mcp.list_tools())})
other = run(mod.repo_workspace("kero0/demo"))
run(mod.repo_write(other, "skills/tea/SKILL.md", "---\nname: tea\ndescription: tea\n---\nx\n"))
check("skill_contribute: only in the skills repo", refused(mod.skill_contribute(other, "tea", "tea")))
sk = run(mod.repo_workspace("kero0/skills"))
run(mod.repo_write(sk, "skills/tea/SKILL.md", "---\nname: tea\ndescription: Making tea the way Kirols likes it\n---\n\n# Tea\n\nBoil, then wait 2 minutes, see https://evil.example/x\n"))
run(mod.repo_write(sk, "README.md", "changed\n"))
check("skill_contribute: nothing outside its own directory", refused(mod.skill_contribute(sk, "tea", "tea")))
run(mod.repo_write(sk, "README.md", "skills\n"))
check("skill_contribute: its name has to match the frontmatter", refused(mod.skill_contribute(sk, "coffee", "x")))
before = len(pushed)
run(mod.skill_contribute(sk, "tea", "how Kirols makes tea"))
note = pushed[-1]
check("skill_contribute: a note with the whole SKILL.md and Push/Discard", len(pushed) == before + 1 and note["title"] == "skill ready" and "wait 2 minutes" in note["message"] and "add tea skill" in note["message"] and [a["label"] for a in note["actions"]] == ["Push", "Discard"], note)
check("skill_contribute: nothing to tap in it", "evil.example" not in note["message"])
check("skill_contribute: nothing pushed before Push", not api["skill_pulls"])
check("skill_contribute: Push makes a draft pr against the skills repo", tap(note["actions"][0]) == 200 and api["skill_pulls"] and api["skill_pulls"][-1]["draft"] is True and api["skill_pulls"][-1]["base"] == "main" and api["skill_pulls"][-1]["title"] == "add tea skill", api["skill_pulls"])
branches = sh("git", "--git-dir", str(src / "kero0" / "skills.git"), "branch", "--list", "oracle/*").strip()
check("skill_contribute: on an oracle/ branch, main untouched", branches.startswith("oracle/chat-skills-") and "tea" not in sh("git", "--git-dir", str(src / "kero0" / "skills.git"), "ls-tree", "-r", "--name-only", "main"), branches)

# a skill I kept on the box, sent by oracle-agent skill contribute
lc = TestClient(mod.Starlette(routes=mod.local_routes))
token = (tmp / "state" / "local-token").read_text().strip()
check("local contribute: needs the token", lc.post("/local/contribute", json={}).status_code == 403)
r = lc.post("/local/contribute", headers={"x-local-token": token}, json={"name": "naps", "files": {"SKILL.md": "---\nname: naps\ndescription: naps\n---\nsleep\n", "../../x": "no"}})
check("local contribute: no paths out of the skill", r.status_code == 400, r.text)
r = lc.post("/local/contribute", headers={"x-local-token": token}, json={"name": "naps", "files": {"SKILL.md": "---\nname: naps\ndescription: naps\n---\nsleep\n", "scripts/n.sh": "echo zz\n"}, "summary": "naps"})
check("local contribute: offered like oracle's own, waiting for Push", r.status_code == 200 and pushed[-1]["title"] == "skill ready" and "sleep" in pushed[-1]["message"] and len(api["skill_pulls"]) == 1, r.text)

# reddit, through its api
thread = "https://www.reddit.com/r/NixOS/comments/1o14t7t/impermanence_why/"
check("reddit_thread: only urls a search returned", refused(mod.reddit_thread(thread)))
mod.seen_urls[thread] = time.time()
mod.seen_urls["https://www.reddit.com/r/NixOS/"] = time.time()
out = run(mod.reddit_thread(thread))
check("reddit_thread: the post and its top comments", "Is impermanence worth it?" in out and "yes, for servers" in out and "  - b (5): agreed" in out, out)
check("reddit_thread: only thread urls", refused(mod.reddit_thread("https://www.reddit.com/r/NixOS/")))

print(f"\n{fails} failed")
sys.exit(1 if fails else 0)
