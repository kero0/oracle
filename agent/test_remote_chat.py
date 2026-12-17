"""Tests for oracle_remote_chat.py."""

import asyncio
import importlib.util
import sys
import tempfile
from pathlib import Path
from typing import Any


def load_module(path: Path):
    spec = importlib.util.spec_from_file_location("oracle_remote_chat", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check(name: str, cond: bool, detail: Any = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL: {name}" + (f" ({detail})" if detail else ""))
    print(f"ok: {name}")


class FakeMatrix:
    def __init__(self) -> None:
        self.me = "@copilot:example.org"
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.typing_calls: list[tuple[str, bool]] = []

    async def send(self, room: str, content: dict[str, Any], kind: str = "m.room.message") -> str:
        self.sent.append((room, content))
        return f"$ev{len(self.sent)}"

    async def typing(self, room: str, on: bool) -> None:
        self.typing_calls.append((room, on))


def main() -> None:
    mod = load_module(Path(sys.argv[1]))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        repos = tmp / "mirrors"
        (repos / "kero0--NixOS").mkdir(parents=True)
        (repos / "kero0--oracle").mkdir(parents=True)
        handoff = tmp / "handoff"
        handoff.mkdir()
        (handoff / "2026-12-17-130000.md").write_text("# Handoff\nhello\n")
        outbox = tmp / "outbox"
        outbox.mkdir()
        (outbox / "NixOS-fix.patch").write_text("diff --git a/a b/a\n")
        home = tmp / "home"
        home.mkdir()

        instr = mod.write_instructions(home, "/var/lib/oracle-outbox")
        instr_text = instr.read_text()
        check("copilot instructions written", instr.is_file() and "/outbox" in instr_text and "Never attempt `git push`" in instr_text)

        cmd = mod.build_bwrap_command(
            bwrap="/bin/bwrap",
            copilot="/bin/copilot",
            sandbox_home=home,
            sandbox_path="/bin",
            ssl_cert_file="/etc/ssl/ca.crt",
            repos_dir=repos,
            handoff_dir=handoff,
            outbox_dir=outbox,
            allow_nix=True,
            copilot_token="tok-copilot",
            gh_token="tok-gh",
            prompt="hello",
            session_id="11111111-1111-1111-1111-111111111111",
            resume=False,
            model="claude-sonnet-4",
        )
        check("bwrap uses --clearenv", "--clearenv" in cmd)
        check("bwrap unshares ipc/uts and ro-binds /proc", all(f in cmd for f in ("--unshare-ipc", "--unshare-uts")) and "--ro-bind" in cmd and "/proc" in cmd)
        check("repos mounted read-only at /repos", "--ro-bind" in cmd and str(repos) in cmd and "/repos" in cmd)
        ro_idx = [i for i, x in enumerate(cmd) if x == "--ro-bind" and cmd[i + 1] == str(repos)]
        check("repos is strictly --ro-bind", bool(ro_idx) and cmd[ro_idx[0] + 2] == "/repos")
        ho_idx = [i for i, x in enumerate(cmd) if x == "--ro-bind" and cmd[i + 1] == str(handoff)]
        check("handoff is strictly --ro-bind at /handoff", bool(ho_idx) and cmd[ho_idx[0] + 2] == "/handoff")
        ob_idx = [i for i, x in enumerate(cmd) if x == "--bind" and cmd[i + 1] == str(outbox)]
        check("outbox is writable --bind at /outbox", bool(ob_idx) and cmd[ob_idx[0] + 2] == "/outbox")
        check("binds nix daemon socket and sets NIX_REMOTE=daemon", "/nix/var/nix/daemon-socket" in cmd and "NIX_REMOTE" in cmd)
        check("passes --session-id on first turn", "--session-id=11111111-1111-1111-1111-111111111111" in cmd)
        check("passes --model", "--model=claude-sonnet-4" in cmd)
        check("passes --no-ask-user and --no-auto-update", "--no-ask-user" in cmd and "--no-auto-update" in cmd)
        check("passes --add-dir /repos, /handoff, /outbox", "--add-dir" in cmd and "/repos" in cmd and "/handoff" in cmd and "/outbox" in cmd)

        cmd_resume = mod.build_bwrap_command(
            bwrap="/bin/bwrap",
            copilot="/bin/copilot",
            sandbox_home=home,
            sandbox_path="/bin",
            ssl_cert_file="/etc/ssl/ca.crt",
            repos_dir=repos,
            handoff_dir=None,
            outbox_dir=None,
            allow_nix=False,
            copilot_token="tok-copilot",
            gh_token="",
            prompt="follow up",
            session_id="11111111-1111-1111-1111-111111111111",
            resume=True,
            model=None,
        )
        check("passes --resume on subsequent turns", "--resume=11111111-1111-1111-1111-111111111111" in cmd_resume)
        check("omits GH_TOKEN when empty", "GH_TOKEN" not in cmd_resume)
        check("omits nix daemon socket when allow_nix=False", "/nix/var/nix/daemon-socket" not in cmd_resume)

        check("list_repos formats owner/name", mod.list_repos(repos) == ["kero0/NixOS", "kero0/oracle"])
        check("list_handoffs lists files", mod.list_handoffs(handoff) == ["2026-12-17-130000.md"])
        check("list_outbox lists entries", mod.list_outbox(outbox) == ["NixOS-fix.patch"])
        check(
            "parse_models filters picker-enabled models",
            mod.parse_models(
                {
                    "data": [
                        {"id": "gpt-5", "model_picker_enabled": True},
                        {"id": "hidden-embed", "model_picker_enabled": False},
                        {"id": "claude-sonnet-4", "model_picker_enabled": True},
                    ]
                }
            )
            == ["claude-sonnet-4", "gpt-5"],
        )

        fake = FakeMatrix()
        state = mod.State(tmp / "state.json")
        calls: list[tuple[str, str, bool, str | None]] = []

        bot = mod.Bot(
            fake,
            state,
            allowed={"@kirols:example.org"},
            bwrap="/bin/bwrap",
            copilot="/bin/copilot",
            sandbox_home=home,
            sandbox_path="/bin",
            ssl_cert_file="/etc/ssl/ca.crt",
            repos_dir=repos,
            handoff_dir=handoff,
            outbox_dir=outbox,
            allow_nix=True,
            copilot_token="tok",
            gh_token="",
            default_model="gpt-5",
            timeout=60,
        )

        async def fake_run(prompt: str, session_id: str, resume: bool, model: str | None) -> tuple[int, str]:
            calls.append((prompt, session_id, resume, model))
            return 0, f"reply:{prompt}"

        bot.run_copilot = fake_run  # type: ignore[method-assign]

        async def fake_models() -> list[str]:
            return ["claude-sonnet-4", "gpt-5"]

        bot.get_models = fake_models  # type: ignore[method-assign]

        async def scenario() -> None:
            # unauthorized sender ignored
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@other:example.org", "content": {"msgtype": "m.text", "body": "hi"}})
            check("ignores unauthorized sender", len(fake.sent) == 0)

            # !repos command
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@kirols:example.org", "content": {"msgtype": "m.text", "body": "!repos"}})
            check("!repos lists mirrors", "kero0/NixOS" in fake.sent[-1][1]["body"])

            # first turn starts new session, second turn resumes same session
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@kirols:example.org", "content": {"msgtype": "m.text", "body": "first"}})
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@kirols:example.org", "content": {"msgtype": "m.text", "body": "second"}})
            check("two turns executed", len(calls) == 2)
            check("first turn not resumed", calls[0][2] is False and calls[0][3] == "gpt-5")
            check("second turn resumed same session", calls[1][2] is True and calls[1][1] == calls[0][1])

            # !model (no args) lists available models
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@kirols:example.org", "content": {"msgtype": "m.text", "body": "!model"}})
            check("!model lists available models", "claude-sonnet-4" in fake.sent[-1][1]["body"] and "gpt-5" in fake.sent[-1][1]["body"])

            # !model <name> and !new
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@kirols:example.org", "content": {"msgtype": "m.text", "body": "!model claude-opus-4"}})
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@kirols:example.org", "content": {"msgtype": "m.text", "body": "!new"}})
            await bot.handle("!r:x", {"type": "m.room.message", "sender": "@kirols:example.org", "content": {"msgtype": "m.text", "body": "third"}})
            check("!new starts fresh session with updated model", calls[2][2] is False and calls[2][1] != calls[0][1] and calls[2][3] == "claude-opus-4")

        asyncio.run(scenario())


if __name__ == "__main__":
    main()
