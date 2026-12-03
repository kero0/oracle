"""oracle-sandbox's checks and the unit it asks for, with a fake systemd-run
that writes down its properties and runs the command.

python3 -I test_sandbox.py path/to/oracle_sandbox.py
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SANDBOX = Path(sys.argv[1]).resolve()
tmp = Path(tempfile.mkdtemp())
root = tmp / "workspaces"
(root / "fix-a" / ".git").mkdir(parents=True)
(root / "fix-a" / "test.sh").write_text("echo hi from $PWD; exit 3\n")
(root / "worktree").mkdir()
(root / "worktree" / ".git").write_text("gitdir: /elsewhere\n")
(tmp / "outside").mkdir()
(root / "link").symlink_to(tmp / "outside")
(root / "afile").write_text("")
args = tmp / "args"
fake = tmp / "systemd-run"
fake.write_text(f"""#!/bin/sh
printf '%s\\n' "$@" > {args}
while [ "$1" != -- ]; do shift; done
shift
cd {root}/fix-a
exec "$@"
""")
fake.chmod(0o755)
env = {"PATH": os.environ["PATH"], "SANDBOX_ROOT": str(root), "SYSTEMD_RUN": str(fake), "SANDBOX_TIMEOUT": "120", "SANDBOX_PATH": "/toolchain/bin", "SANDBOX_SHELL": "sh"}


def ask(req) -> dict:
    data = req if isinstance(req, str) else json.dumps(req)
    r = subprocess.run([sys.executable, "-I", str(SANDBOX)], input=data + "\n", capture_output=True, text=True, env=env, timeout=60)
    return json.loads(r.stdout)


fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")


out = ask({"workspace": "fix-a", "command": "sh test.sh"})
props = args.read_text().splitlines()
check("runs and answers with the exit code and output", out.get("exit") == 3 and "hi from" in out.get("output", ""), str(out))
for want in (
    "PrivateNetwork=yes",
    "IPAddressDeny=any",
    "NoNewPrivileges=yes",
    "ProtectSystem=strict",
    "User=oracle-sandbox",
    f"BindPaths={root}/fix-a:/srv/work",
    f"BindReadOnlyPaths={root}/fix-a/.git:/srv/work/.git",
    "Environment=PATH=/toolchain/bin HOME=/tmp TMPDIR=/tmp LANG=C.UTF-8 TERM=dumb GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/srv/work",
    "IPAddressAllow=localhost",
    "RuntimeMaxSec=120",
):
    check(f"unit has {want.split('=')[0]}={want.split('=', 1)[1][:40]}", want in props, "\n".join(props))
tmpfs = next((p for p in props if p.startswith("TemporaryFileSystem=")), "")
check("the host's state and sockets are hidden", all(d in tmpfs.split("=", 1)[1].split() for d in ("/run", "/var", "/srv", "/nix/var")), tmpfs)
check("io_uring is off", any("io_uring_setup" in p for p in props if p.startswith("SystemCallFilter=~")))
check("the command is the last thing, after --", props[props.index("--") + 1 :] == ["sh", "-c", "sh test.sh"], str(props[-4:]))

check("timeouts are capped", (ask({"workspace": "fix-a", "command": "true", "timeout": 99999}), "RuntimeMaxSec=120" in args.read_text())[1])
for name, req in (
    ("a path", {"workspace": "../outside", "command": "true"}),
    ("a slash", {"workspace": "fix-a/.git", "command": "true"}),
    ("a symlink", {"workspace": "link", "command": "true"}),
    ("a file", {"workspace": "afile", "command": "true"}),
    ("missing", {"workspace": "nope", "command": "true"}),
    ("a worktree's .git file", {"workspace": "worktree", "command": "true"}),
    ("no command", {"workspace": "fix-a", "command": ""}),
    ("a nul", {"workspace": "fix-a", "command": "a\0b"}),
):
    args.unlink(missing_ok=True)
    got = ask(req)
    check(f"refuses {name}", "error" in got and not args.exists(), str(got))
check("refuses what isn't json", "error" in ask("not json"))
check("refuses a list", "error" in ask(json.dumps(["fix-a"])))
big = ask({"workspace": "fix-a", "command": "head -c 200000 /dev/zero | tr '\\0' x"})
check("long output is cut to its end", len(big["output"]) < 70000 and big["output"].startswith("(first "), str(len(big.get("output", ""))))

print(f"\n{fails} failed")
sys.exit(1 if fails else 0)
