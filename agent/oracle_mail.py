"""oracle-mail: look through oracle's mail backup and take messages out of it.

  oracle-mail find QUERY...         what matches (mu's query syntax)
  sudo oracle-mail forget QUERY...  delete the matches from the backup for good
  oracle-mail forgotten             the message ids that are kept out
  oracle-mail purge                 mail-sync runs this after every sync

A forgotten message's id is kept, so a copy that turns up again (moved to
another folder, say) is deleted on the next sync, and the agent's mail tools
never show it either.
"""

import argparse
import fcntl
import json
import os
import pwd
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

MU = os.environ.get("MU", "mu")
MU_HOME = os.environ.get("MU_HOME", "/var/lib/mail/mu")
MAIL_DIR = Path(os.environ.get("MAIL_DIR", "/var/lib/mail/maildir")).resolve()
FORGOTTEN = Path(os.environ.get("MAIL_FORGOTTEN", "/var/lib/mail/forgotten"))
LOCK = Path(os.environ.get("MAIL_LOCK", "/var/lib/mail/.lock"))
MANY = 100


def mu_find(query: list[str], limit: int | None = None) -> list[dict]:
    args = [MU, "find", f"--muhome={MU_HOME}", "--format=json", "--sortfield=date", "--reverse"]
    if limit:
        args.append(f"--maxnum={limit}")
    r = subprocess.run([*args, "--", *query], capture_output=True, text=True, check=False)
    if r.returncode == 2 or "no matches" in r.stderr:
        return []
    if r.returncode != 0:
        sys.exit(f"mu find failed: {r.stderr.strip()}")
    return json.loads(r.stdout)


def forgotten() -> set[str]:
    try:
        return {line.strip() for line in FORGOTTEN.read_text().splitlines() if line.strip()}
    except FileNotFoundError:
        return set()


def show(msgs: list[dict]) -> None:
    for m in msgs:
        date = datetime.fromtimestamp(m.get(":date-unix", 0)).strftime("%Y-%m-%d %H:%M")
        account = m.get(":maildir", "/?").strip("/").split("/")[0]
        sender = (m.get(":from") or [{}])[0]
        who = sender.get(":name") or sender.get(":email", "?")
        print(f"{date}  {account:<17} {who[:28]:<28}  {m.get(':subject', '')[:70]}")


def inside(path: str) -> Path | None:
    # only real files in the backup: never something a path or symlink points out to
    p = Path(path)
    if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(MAIL_DIR):
        return None
    return p


def current(path: str) -> list[Path]:
    """The file mu knows, or the same message renamed since (mbsync renames a
    file when its flags change, mu only notices on the next index)."""
    p = inside(path)
    if p is not None:
        return [p]
    old = Path(path)
    unique = old.name.split(":2,")[0]
    found = []
    for sub in ("cur", "new"):
        d = old.parent.parent / sub
        if d.is_dir():
            found += [q for n in os.listdir(d) if (n == unique or n.startswith(unique + ":2,")) and (q := inside(str(d / n)))]
    return found


def drop(msgs: list[dict]) -> list[str]:
    """Delete the files and take them out of mu. Runs under the lock."""
    paths = []
    for m in msgs:
        for p in current(m[":path"]):
            p.unlink()
        paths.append(m[":path"])
    if paths:
        remove = [MU, "remove", f"--muhome={MU_HOME}", *paths]
        # the index belongs to mail-sync: root writing to it would leave files it can't touch
        owner = Path(MU_HOME).stat().st_uid
        if os.geteuid() != owner:
            remove = ["runuser", "-u", pwd.getpwuid(owner).pw_name, "-g", "mail-read", "--", *remove]
        subprocess.run(remove, check=True, capture_output=True)
    return paths


def locked():
    f = LOCK.open("a")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def remember(ids: set[str]) -> None:
    keep = sorted(forgotten() | ids)
    fd, tmp = tempfile.mkstemp(dir=FORGOTTEN.parent, prefix=".forgotten.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("".join(f"{i}\n" for i in keep))
        os.chmod(tmp, 0o640)
        if os.geteuid() == 0:
            os.chown(tmp, 0, FORGOTTEN.parent.stat().st_gid)
        os.replace(tmp, FORGOTTEN)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def cmd_find(a) -> int:
    msgs = mu_find(a.query, a.limit)
    show(msgs)
    print(f"\n{len(msgs)} found" + (f" (showing the newest {a.limit})" if len(msgs) == a.limit else ""))
    return 0


def cmd_forget(a) -> int:
    if os.geteuid() not in (0, Path(MU_HOME).stat().st_uid):
        sys.exit("forget changes the backup: run it with sudo")
    msgs = mu_find(a.query)
    if not msgs:
        print("nothing matches")
        return 1
    show(msgs)
    if len(msgs) > MANY and not a.many:
        sys.exit(f"\n{len(msgs)} messages: narrow the query, or add --many if you mean all of them")
    if not a.yes and input(f"\nforget these {len(msgs)}? they're deleted from the backup for good [y/N] ").strip().lower() != "y":
        print("nothing changed")
        return 1
    ids = {m[":message-id"] for m in msgs if m.get(":message-id")}
    with locked():
        remember(ids)
        drop(msgs)
    print(f"forgot {len(msgs)}. the hourly snapshots still have them for up to 4 weeks (root only).")
    if len(ids) < len(msgs):
        print(f"{len(msgs) - len(ids)} had no message id, so a copy that comes back won't be caught")
    return 0


def cmd_forgotten(_a) -> int:
    for i in sorted(forgotten()):
        print(i)
    return 0


def cmd_purge(_a) -> int:
    ids = forgotten()
    if not ids:
        return 0
    with locked():
        # exact matches only: mu's query parser has its own idea of some characters
        back = [m for i in ids for m in mu_find([f'msgid:"{i}"']) if m.get(":message-id") == i]
        drop(back)
    if back:
        print(f"purged {len(back)} forgotten message(s) that came back")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="oracle-mail", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find", help="list what matches")
    f.add_argument("query", nargs="+")
    f.add_argument("-n", "--limit", type=int, default=50)
    f.set_defaults(fn=cmd_find)
    g = sub.add_parser("forget", help="delete the matches from the backup for good")
    g.add_argument("query", nargs="+")
    g.add_argument("-y", "--yes", action="store_true", help="don't ask")
    g.add_argument("--many", action="store_true", help=f"allow more than {MANY}")
    g.set_defaults(fn=cmd_forget)
    sub.add_parser("forgotten", help="the ids that are kept out").set_defaults(fn=cmd_forgotten)
    sub.add_parser("purge", help="delete forgotten messages that came back").set_defaults(fn=cmd_purge)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
