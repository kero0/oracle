"""oracle-sandbox: run one command in a fix workspace as a throwaway unit.

systemd starts this per connection on /run/oracle-sandbox.sock (only agent-net
can open it). It reads one json line, {workspace, command, timeout}, and
answers with {exit, output, seconds, timed_out} or {error}.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

WS = re.compile(r"[a-z0-9][a-z0-9._-]{0,90}")
KEEP = 64 * 1024


def env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def argv(req: dict) -> list[str]:
    """The systemd-run line for a request, or ValueError."""
    root = Path(env("SANDBOX_ROOT", "/srv/repos/workspaces"))
    ws, command = req.get("workspace"), req.get("command")
    if not isinstance(ws, str) or not WS.fullmatch(ws):
        raise ValueError("no such workspace")
    w = root / ws
    # agent-net owns these and could swap one for a symlink to anywhere
    if w.is_symlink() or not w.is_dir() or w.resolve().parent != root.resolve():
        raise ValueError("no such workspace")
    if not isinstance(command, str) or not 0 < len(command) <= 4000 or "\0" in command:
        raise ValueError("command is up to 4000 characters")
    limit = int(env("SANDBOX_TIMEOUT", "600"))
    timeout = max(10, min(int(req.get("timeout") or limit), limit))
    git = w / ".git"
    props = {
        "User": env("SANDBOX_USER", "oracle-sandbox"),
        "Group": env("SANDBOX_GROUP", "agent-net"),
        "UMask": "0007",
        "WorkingDirectory": "/srv/work",
        # git won't work in someone else's repo without safe.directory, and
        # from the environment it can't be written to the repo's config
        "Environment": f"PATH={env('SANDBOX_PATH', '/run/current-system/sw/bin')} HOME=/tmp TMPDIR=/tmp LANG=C.UTF-8 TERM=dumb GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/srv/work",
        "RuntimeMaxSec": str(timeout),
        "MemoryMax": env("SANDBOX_MEMORY", "4G"),
        "MemorySwapMax": "0",
        "TasksMax": "512",
        "CPUWeight": "20",
        "IOWeight": "20",
        "Nice": "10",
        # no network at all, and nothing of the host's but the store
        "PrivateNetwork": "yes",
        # its own lo is fine (tests start servers), there's nothing else
        "IPAddressAllow": "localhost",
        "IPAddressDeny": "any",
        "PrivateTmp": "yes",
        "PrivateDevices": "yes",
        "PrivateIPC": "yes",
        "ProtectSystem": "strict",
        "ProtectHome": "tmpfs",
        "ProtectProc": "invisible",
        "ProcSubset": "pid",
        "ProtectKernelTunables": "yes",
        "ProtectKernelModules": "yes",
        "ProtectKernelLogs": "yes",
        "ProtectControlGroups": "yes",
        "ProtectClock": "yes",
        "ProtectHostname": "yes",
        "NoNewPrivileges": "yes",
        "CapabilityBoundingSet": "",
        "RestrictSUIDSGID": "yes",
        "RestrictNamespaces": "yes",
        "RestrictRealtime": "yes",
        "LockPersonality": "yes",
        "SystemCallArchitectures": "native",
        "RestrictAddressFamilies": "AF_UNIX AF_INET AF_INET6",
        # /run has agent-push's and this socket, /var every service's state
        "TemporaryFileSystem": "/srv /var /run /nix/var /etc/secrets /etc/credstore",
        "BindPaths": f"{w}:/srv/work",
    }
    lines = [f"{k}={v}" for k, v in props.items()]
    lines += ["SystemCallFilter=@system-service", "SystemCallFilter=~@privileged io_uring_setup io_uring_enter io_uring_register"]
    if git.is_dir() and not git.is_symlink():
        # its history is readable, its config and hooks aren't writable:
        # agent-net runs git here afterwards (diff, commit, push)
        lines.append(f"BindReadOnlyPaths={git}:/srv/work/.git")
    elif git.exists():
        raise ValueError("the workspace's .git isn't a plain directory")
    out = [env("SYSTEMD_RUN", "systemd-run"), "--quiet", "--wait", "--pipe", "--collect", "--service-type=exec", f"--unit=oracle-sandbox-run-{secrets.token_hex(4)}"]
    for line in lines:
        out += ["-p", line]
    return [*out, "--", env("SANDBOX_SHELL", "bash"), "-c", command]


def run(req: dict) -> dict:
    try:
        cmd = argv(req)
    except (ValueError, TypeError) as e:
        return {"error": str(e)}
    start = time.monotonic()
    timeout = next(int(p.split("=", 1)[1]) for p in cmd if p.startswith("RuntimeMaxSec="))
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout + 30, check=False)
        code, raw = p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        code, raw = -1, e.stdout or b""
    seconds = round(time.monotonic() - start, 1)
    text = raw.decode(errors="replace")
    if len(text) > KEEP:
        text = f"(first {len(text) - KEEP} characters cut)\n" + text[-KEEP:]
    return {"exit": code, "output": text, "seconds": seconds, "timed_out": seconds >= timeout}


def main() -> int:
    try:
        req = json.loads(sys.stdin.buffer.readline(64 * 1024))
    except ValueError:
        req = None
    out = run(req) if isinstance(req, dict) else {"error": "one json object per connection"}
    print(f"oracle-sandbox: {req.get('workspace') if isinstance(req, dict) else '?'}: {out.get('error') or f'exit {out['exit']} in {out['seconds']}s'}", file=sys.stderr)
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
