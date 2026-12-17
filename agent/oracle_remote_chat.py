"""oracle-remote-chat: isolated remote-model Matrix bot (Copilot CLI in bwrap).

Runs in its own Matrix room (separate bot account), its own systemd user,
its own bwrap sandbox, and (when configured) its own Tailscale vpn-netns.
It has network access and read-only access to mirrored GitHub repos at /repos,
and zero access to oracle's personal data (mail, calendar, memory, workspaces,
or local oracle services).
"""

import asyncio
import contextlib
import json
import logging
import os
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

sys.path.insert(0, os.environ.get("ORACLE_LIB", str(Path(__file__).resolve().parent)))
from oracle_matrix_space import Space  # noqa: E402

log = logging.getLogger("oracle-remote-chat")

MAX_REPLY = 24000
HIDDEN_ETC = (
    "/etc/secrets",
    "/etc/credstore",
    "/etc/vpn-netns",
    "/etc/oracle-agent",
)

SANDBOX_INSTRUCTIONS = """# Remote Sandbox Environment

You are running in an isolated bubblewrap sandbox with no access to personal data and no push access to GitHub.

- `/repos` contains **read-only** mirrors of the user's GitHub repositories (`<owner>--<repo>`). Do not attempt to edit files in `/repos` or push to remote repositories.
- `/handoff` contains **read-only** context files explicitly handed off by the user.
- `/outbox` (host path `{outbox_host}`) is your **writable outbox** for delivering code changes to the user.

## Making repository changes
When asked to modify a repository:
1. Clone the read-only mirror from `/repos/<owner>--<repo>` into `/outbox/<repo>-<short-slug>` (for example, `git clone /repos/kero0--NixOS /outbox/NixOS-my-fix`).
2. Make your edits and run tests/builds in that clone (you have `nix` available via the daemon to run `nix shell`, `nix build`, `nix develop`, etc.).
3. Commit your changes on a descriptive branch and also write a patch file to `/outbox/<repo>-<short-slug>.patch` (e.g. `git format-patch -1 --stdout > /outbox/<repo>-<short-slug>.patch` or `git diff > ...`).
4. Never attempt `git push`. Instead, reply with a concise summary and the exact host paths under `{outbox_host}/` so the user can SSH in, inspect the diff, apply the patch, and push it themselves.
"""


def write_instructions(sandbox_home: Path, outbox_host: str) -> Path:
    dest = sandbox_home / ".copilot" / "copilot-instructions.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(SANDBOX_INSTRUCTIONS.format(outbox_host=outbox_host))
    return dest


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _cred(name: str) -> str:
    d = _env("CREDENTIALS_DIRECTORY")
    if not d:
        return ""
    p = Path(d) / name
    return p.read_text().strip() if p.is_file() else ""


class Matrix:
    def __init__(self, base: str, token: str) -> None:
        self.http = httpx.AsyncClient(
            base_url=base.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=90,
        )
        self.me = ""

    async def call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        r = await self.http.request(method, path, **kw)
        r.raise_for_status()
        return r.json() if r.content else {}

    async def whoami(self) -> str:
        self.me = (await self.call("GET", "/_matrix/client/v3/account/whoami"))["user_id"]
        return self.me

    async def sync(self, since: str | None, timeout: int = 30000) -> dict[str, Any]:
        params: dict[str, Any] = {"timeout": timeout if since else 0}
        if since:
            params["since"] = since
        else:
            params["filter"] = json.dumps({"room": {"timeline": {"limit": 0}}})
        return await self.call("GET", "/_matrix/client/v3/sync", params=params)

    async def send(self, room: str, content: dict[str, Any], kind: str = "m.room.message") -> str:
        txn = secrets.token_hex(8)
        return (
            await self.call("PUT", f"/_matrix/client/v3/rooms/{quote(room)}/send/{kind}/{txn}", json=content)
        ).get("event_id", "")

    async def typing(self, room: str, on: bool) -> None:
        with contextlib.suppress(httpx.HTTPError):
            await self.call(
                "PUT",
                f"/_matrix/client/v3/rooms/{quote(room)}/typing/{quote(self.me)}",
                json={"typing": on, "timeout": 30000} if on else {"typing": False},
            )

    async def join(self, room: str) -> None:
        await self.call("POST", f"/_matrix/client/v3/join/{quote(room)}", json={})

    async def joined(self) -> list[str]:
        return (await self.call("GET", "/_matrix/client/v3/joined_rooms")).get("joined_rooms", [])

    async def encrypted(self, room: str) -> bool:
        try:
            await self.call("GET", f"/_matrix/client/v3/rooms/{quote(room)}/state/m.room.encryption/")
            return True
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return False
            raise

    async def create(self, invite: list[str], name: str) -> str:
        return (
            await self.call(
                "POST",
                "/_matrix/client/v3/createRoom",
                json={"name": name, "preset": "private_chat", "is_direct": True, "invite": invite},
            )
        )["room_id"]


def etc_mounts(etc: Path) -> list[str]:
    mounts: list[str] = []
    for entry in sorted(etc.iterdir()):
        target = f"/etc/{entry.name}"
        if target in HIDDEN_ETC or entry.name == "resolv.conf":
            continue
        if entry.is_symlink():
            mounts += ["--symlink", os.readlink(entry), target]
        else:
            mounts += ["--ro-bind", str(entry), target]
    resolv = etc / "resolv.conf"
    if resolv.exists():
        mounts += ["--ro-bind", str(resolv), "/etc/resolv.conf"]
    return mounts


def build_bwrap_command(
    *,
    bwrap: str,
    copilot: str,
    sandbox_home: Path,
    sandbox_path: str,
    ssl_cert_file: str,
    repos_dir: Path | None,
    handoff_dir: Path | None,
    outbox_dir: Path | None,
    allow_nix: bool,
    copilot_token: str,
    gh_token: str,
    prompt: str,
    session_id: str,
    resume: bool,
    model: str | None,
) -> list[str]:
    has_repos = repos_dir is not None and repos_dir.is_dir()
    has_handoff = handoff_dir is not None and handoff_dir.is_dir()
    has_outbox = outbox_dir is not None and outbox_dir.is_dir()
    chdir = "/outbox" if has_outbox else ("/repos" if has_repos else "/home/copilot")
    cmd = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-ipc",
        "--unshare-uts",
        "--ro-bind", "/nix/store", "/nix/store",
        "--tmpfs", "/etc",
        "--dev", "/dev",
        "--ro-bind", "/proc", "/proc",
        "--tmpfs", "/tmp",
        "--tmpfs", "/run",
        "--bind", str(sandbox_home), "/home/copilot",
        "--chdir", chdir,
        "--clearenv",
        "--setenv", "HOME", "/home/copilot",
        "--setenv", "USER", "copilot",
        "--setenv", "PATH", sandbox_path,
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "TERM", "dumb",
        "--setenv", "XDG_CACHE_HOME", "/home/copilot/.cache",
        "--setenv", "SSL_CERT_FILE", ssl_cert_file,
        "--setenv", "COPILOT_GITHUB_TOKEN", copilot_token,
    ]
    if gh_token:
        cmd += ["--setenv", "GH_TOKEN", gh_token]
    if allow_nix:
        cmd += [
            "--bind-try", "/nix/var/nix/daemon-socket", "/nix/var/nix/daemon-socket",
            "--ro-bind-try", "/nix/var/nix/profiles", "/nix/var/nix/profiles",
            "--setenv", "NIX_REMOTE", "daemon",
        ]
    cmd += etc_mounts(Path("/etc"))
    if has_repos and repos_dir is not None:
        cmd += ["--ro-bind", str(repos_dir), "/repos"]
    if has_handoff and handoff_dir is not None:
        cmd += ["--ro-bind", str(handoff_dir), "/handoff"]
    if has_outbox and outbox_dir is not None:
        cmd += ["--bind", str(outbox_dir), "/outbox"]

    copilot_args = [
        copilot,
        "-p", prompt,
        "-s",
        "--allow-all",
        "--no-ask-user",
        "--no-auto-update",
    ]
    if has_repos:
        copilot_args += ["--add-dir", "/repos"]
    if has_handoff:
        copilot_args += ["--add-dir", "/handoff"]
    if has_outbox:
        copilot_args += ["--add-dir", "/outbox"]
    if resume:
        copilot_args += [f"--resume={session_id}"]
    else:
        copilot_args += [f"--session-id={session_id}"]
    if model:
        copilot_args += [f"--model={model}"]
    return [*cmd, "--", *copilot_args]


def list_repos(repos_dir: Path | None) -> list[str]:
    if repos_dir is None or not repos_dir.is_dir():
        return []
    return sorted(p.name.replace("--", "/", 1) for p in repos_dir.iterdir() if p.is_dir())


def list_handoffs(handoff_dir: Path | None) -> list[str]:
    if handoff_dir is None or not handoff_dir.is_dir():
        return []
    return sorted((p.name for p in handoff_dir.iterdir() if p.is_file()), reverse=True)[:20]


def list_outbox(outbox_dir: Path | None) -> list[str]:
    if outbox_dir is None or not outbox_dir.is_dir():
        return []
    return sorted(
        (f"{p.name}/" if p.is_dir() else p.name for p in outbox_dir.iterdir()),
        reverse=True,
    )[:30]


def parse_models(payload: Any) -> list[str]:
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []
    picked = [
        m["id"]
        for m in items
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m.get("model_picker_enabled", True)
    ]
    if not picked:
        picked = [m["id"] for m in items if isinstance(m, dict) and isinstance(m.get("id"), str)]
    return sorted(set(picked))


async def fetch_models(copilot_token: str) -> list[str]:
    headers = {
        "Authorization": f"Bearer {copilot_token}",
        "Accept": "application/json",
        "Copilot-Integration-Id": "copilot-developer-cli",
        "Editor-Version": "copilot-cli/1.0",
    }
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get("https://api.githubcopilot.com/models", headers=headers)
        if r.status_code == 401:
            tok = await client.get(
                "https://api.github.com/copilot_internal/v2/token",
                headers={"Authorization": f"token {copilot_token}", "Accept": "application/json"},
            )
            tok.raise_for_status()
            ephemeral = (tok.json() or {}).get("token", "")
            if not ephemeral:
                return []
            r = await client.get(
                "https://api.githubcopilot.com/models",
                headers={**headers, "Authorization": f"Bearer {ephemeral}"},
            )
        r.raise_for_status()
        return parse_models(r.json())


class State:
    """Persist sync token and per-thread Copilot session metadata."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {"since": None, "threads": {}}
        if path.is_file():
            with contextlib.suppress(OSError, ValueError):
                loaded = json.loads(path.read_text())
                if isinstance(loaded, dict):
                    self.data["since"] = loaded.get("since")
                    if isinstance(loaded.get("threads"), dict):
                        self.data["threads"] = loaded["threads"]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2) + "\n")
        tmp.replace(self.path)

    @property
    def since(self) -> str | None:
        return self.data.get("since")

    @since.setter
    def since(self, value: str | None) -> None:
        self.data["since"] = value
        self.save()

    def thread(self, key: str) -> dict[str, Any]:
        t = self.data["threads"].setdefault(key, {})
        return t


class Bot:
    def __init__(
        self,
        matrix: Matrix,
        state: State,
        *,
        allowed: set[str],
        bwrap: str,
        copilot: str,
        sandbox_home: Path,
        sandbox_path: str,
        ssl_cert_file: str,
        repos_dir: Path | None,
        handoff_dir: Path | None,
        outbox_dir: Path | None,
        allow_nix: bool,
        copilot_token: str,
        gh_token: str,
        default_model: str | None,
        timeout: int,
    ) -> None:
        self.matrix = matrix
        self.state = state
        self.allowed = allowed
        self.space = Space(matrix, state.path.parent / "space-id", allowed, "oracle (remote)")
        self.bwrap = bwrap
        self.copilot = copilot
        self.sandbox_home = sandbox_home
        self.sandbox_path = sandbox_path
        self.ssl_cert_file = ssl_cert_file
        self.repos_dir = repos_dir
        self.handoff_dir = handoff_dir
        self.outbox_dir = outbox_dir
        self.allow_nix = allow_nix
        self.copilot_token = copilot_token
        self.gh_token = gh_token
        self.default_model = default_model
        self.timeout = timeout
        self.locks: dict[str, asyncio.Lock] = {}

    async def get_models(self) -> list[str]:
        return await fetch_models(self.copilot_token)

    async def reply(self, room: str, root: str | None, text: str) -> None:
        text = text.strip() or "(empty response)"
        chunks = [text[i : i + MAX_REPLY] for i in range(0, len(text), MAX_REPLY)]
        for chunk in chunks:
            content: dict[str, Any] = {"msgtype": "m.text", "body": chunk}
            if root:
                content["m.relates_to"] = {
                    "rel_type": "m.thread",
                    "event_id": root,
                    "is_falling_back": True,
                    "m.in_reply_to": {"event_id": root},
                }
            await self.matrix.send(room, content)

    async def run_copilot(self, prompt: str, session_id: str, resume: bool, model: str | None) -> tuple[int, str]:
        self.sandbox_home.mkdir(parents=True, exist_ok=True)
        write_instructions(self.sandbox_home, str(self.outbox_dir or "/var/lib/oracle-outbox"))
        cmd = build_bwrap_command(
            bwrap=self.bwrap,
            copilot=self.copilot,
            sandbox_home=self.sandbox_home,
            sandbox_path=self.sandbox_path,
            ssl_cert_file=self.ssl_cert_file,
            repos_dir=self.repos_dir,
            handoff_dir=self.handoff_dir,
            outbox_dir=self.outbox_dir,
            allow_nix=self.allow_nix,
            copilot_token=self.copilot_token,
            gh_token=self.gh_token,
            prompt=prompt,
            session_id=session_id,
            resume=resume,
            model=model,
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, f"Timed out after {self.timeout}s."
        text = out.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0 and not text:
            err_text = err.decode("utf-8", errors="replace").strip()
            text = f"Copilot exited with {proc.returncode}:\n{err_text[-2000:]}" if err_text else f"Copilot exited with {proc.returncode}."
        return proc.returncode or 0, text

    async def handle(self, room: str, event: dict[str, Any]) -> None:
        if event.get("type") != "m.room.message":
            return
        sender = event.get("sender", "")
        if sender == self.matrix.me or sender not in self.allowed:
            return
        content = event.get("content") or {}
        if content.get("msgtype") != "m.text":
            return
        body = (content.get("body") or "").strip()
        if not body:
            return
        rel = content.get("m.relates_to") or {}
        root = rel.get("event_id") if rel.get("rel_type") == "m.thread" else None
        key = f"{room}:{root or 'main'}"
        lock = self.locks.setdefault(key, asyncio.Lock())

        async with lock:
            t = self.state.thread(key)
            if body == "!room" or body.startswith("!room "):
                name = body[len("!room"):].strip()
                if not name or len(name) > 200:
                    await self.reply(room, root, "Usage: !room <name> (up to 200 characters)")
                else:
                    try:
                        created = await self.space.room(name)
                        await self.reply(room, root, f"Created room {created} in the remote space; check your invitations.")
                    except (httpx.HTTPError, RuntimeError) as e:
                        log.exception("failed to create topic room")
                        await self.reply(room, root, f"Could not create topic room: {e}")
                return
            if body == "!help":
                await self.reply(room, root, "!room <name> creates a topic room in the remote space. !new starts over; !model lists or selects models; !status, !repos, !handoffs and !outbox show available state. Each room and thread has its own session.")
                return
            if body == "!new":
                t.pop("session_id", None)
                t.pop("started", None)
                self.state.save()
                await self.reply(room, root, "Started a fresh Copilot session.")
                return
            if body == "!repos":
                repos = list_repos(self.repos_dir)
                msg = "Read-only repos at /repos:\n" + "\n".join(f"- {r}" for r in repos) if repos else "No mirrored repos available."
                await self.reply(room, root, msg)
                return
            if body == "!handoffs":
                items = list_handoffs(self.handoff_dir)
                msg = "Read-only handoffs at /handoff:\n" + "\n".join(f"- /handoff/{f}" for f in items) if items else "No handoffs available."
                await self.reply(room, root, msg)
                return
            if body == "!outbox":
                items = list_outbox(self.outbox_dir)
                host = str(self.outbox_dir or "/var/lib/oracle-outbox")
                msg = f"Outbox ({host}):\n" + "\n".join(f"- {f}" for f in items) if items else f"Outbox ({host}) is empty."
                await self.reply(room, root, msg)
                return
            if body == "!status":
                sid = t.get("session_id", "(none yet)")
                model = t.get("model") or self.default_model or "(default)"
                repos = list_repos(self.repos_dir)
                handoffs = list_handoffs(self.handoff_dir)
                outbox = list_outbox(self.outbox_dir)
                await self.reply(room, root, f"session: {sid}\nmodel: {model}\nread-only repos: {len(repos)}\nhandoffs: {len(handoffs)}\noutbox items: {len(outbox)}\nnix: {'on' if self.allow_nix else 'off'}")
                return
            if body in ("!model", "!models") or body.startswith("!model "):
                arg = body[len("!model") :].strip() if body.startswith("!model ") else ""
                if not arg:
                    model = t.get("model") or self.default_model or "(default)"
                    try:
                        models = await self.get_models()
                    except httpx.HTTPError as e:
                        await self.reply(room, root, f"model: {model}\n(failed to fetch model list: {e})")
                        return
                    if models:
                        listing = "\n".join(f"- {m}" for m in models)
                        await self.reply(room, root, f"current model: {model}\n\navailable models:\n{listing}")
                    else:
                        await self.reply(room, root, f"current model: {model}\n(no models returned)")
                elif arg in ("default", "reset", "-"):
                    t.pop("model", None)
                    self.state.save()
                    await self.reply(room, root, f"model reset to {self.default_model or '(default)'}")
                else:
                    t["model"] = arg
                    self.state.save()
                    await self.reply(room, root, f"model set to {arg}")
                return

            session_id = t.get("session_id")
            resume = bool(session_id and t.get("started"))
            if not session_id:
                session_id = str(uuid.uuid4())
                t["session_id"] = session_id
                self.state.save()
            model = t.get("model") or self.default_model

            stop_typing = asyncio.Event()

            async def keep_typing() -> None:
                while not stop_typing.is_set():
                    await self.matrix.typing(room, True)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_typing.wait(), timeout=20)
                await self.matrix.typing(room, False)

            typer = asyncio.create_task(keep_typing())
            try:
                rc, text = await self.run_copilot(body, session_id, resume, model)
                if rc == 0:
                    t["started"] = True
                    self.state.save()
                await self.reply(room, root, text)
            finally:
                stop_typing.set()
                await typer


async def run() -> None:
    logging.basicConfig(level=logging.INFO, format="oracle-remote-chat: %(message)s")
    homeserver = _env("REMOTE_CHAT_HOMESERVER")
    allowed = {u.strip() for u in _env("REMOTE_CHAT_ALLOWED").split(",") if u.strip()}
    room_name = _env("REMOTE_CHAT_ROOM_NAME", "oracle (remote)")
    bwrap = _env("REMOTE_CHAT_BWRAP", "bwrap")
    copilot = _env("REMOTE_CHAT_COPILOT", "copilot")
    sandbox_path = _env("REMOTE_CHAT_PATH")
    ssl_cert_file = _env("REMOTE_CHAT_SSL_CERT_FILE", "/etc/ssl/certs/ca-bundle.crt")
    repos_raw = _env("REMOTE_CHAT_REPOS_DIR")
    repos_dir = Path(repos_raw) if repos_raw else None
    handoff_raw = _env("REMOTE_CHAT_HANDOFF_DIR")
    handoff_dir = Path(handoff_raw) if handoff_raw else None
    outbox_raw = _env("REMOTE_CHAT_OUTBOX_DIR")
    outbox_dir = Path(outbox_raw) if outbox_raw else None
    allow_nix = _env("REMOTE_CHAT_ALLOW_NIX", "1") == "1"
    default_model = _env("REMOTE_CHAT_MODEL") or None
    timeout = int(_env("REMOTE_CHAT_TIMEOUT", "600"))
    state_dir = Path(_env("STATE_DIRECTORY", "/var/lib/oracle-remote-chat"))

    matrix_token = _cred("remote-matrix-token")
    copilot_token = _cred("copilot-token")
    gh_token = _cred("remote-github-token")
    if not homeserver or not allowed:
        raise SystemExit("REMOTE_CHAT_HOMESERVER and REMOTE_CHAT_ALLOWED must be set")
    if not matrix_token:
        raise SystemExit("missing credential: remote-matrix-token")
    if not copilot_token:
        raise SystemExit("missing credential: copilot-token")

    matrix = Matrix(homeserver, matrix_token)
    me = await matrix.whoami()
    log.info("logged in as %s", me)

    joined = await matrix.joined()
    if not joined:
        room = await matrix.create(sorted(allowed), room_name)
        log.info("created room %s (%s)", room, room_name)

    state = State(state_dir / "state.json")
    bot = Bot(
        matrix,
        state,
        allowed=allowed,
        bwrap=bwrap,
        copilot=copilot,
        sandbox_home=state_dir / "home",
        sandbox_path=sandbox_path,
        ssl_cert_file=ssl_cert_file,
        repos_dir=repos_dir,
        handoff_dir=handoff_dir,
        outbox_dir=outbox_dir,
        allow_nix=allow_nix,
        copilot_token=copilot_token,
        gh_token=gh_token,
        default_model=default_model,
        timeout=timeout,
    )
    await bot.space.start()

    while True:
        try:
            data = await matrix.sync(state.since)
            next_batch = data.get("next_batch")
            rooms = data.get("rooms") or {}
            for room_id, invite in (rooms.get("invite") or {}).items():
                events = (invite.get("invite_state") or {}).get("events") or []
                inviter = next(
                    (e.get("sender") for e in events if e.get("type") == "m.room.member" and e.get("state_key") == me),
                    None,
                )
                if inviter in allowed:
                    await matrix.join(room_id)
                    log.info("joined %s (invited by %s)", room_id, inviter)
            for room_id, rdata in (rooms.get("join") or {}).items():
                events = (rdata.get("timeline") or {}).get("events") or []
                if not events:
                    continue
                if await matrix.encrypted(room_id):
                    continue
                for ev in events:
                    asyncio.create_task(bot.handle(room_id, ev))
            if next_batch:
                state.since = next_batch
        except httpx.HTTPError as e:
            log.warning("sync error: %s", e)
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(run())
