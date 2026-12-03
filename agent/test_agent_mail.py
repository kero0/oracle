"""Tests for agent_tools' mail tools against a real mu index, no network.

python3 -I test_agent_mail.py path/to/agent_tools.py path/to/mu path/to/oracle_mail.py
"""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from email.utils import formatdate
from pathlib import Path

TOOLS, MU, ORACLE_MAIL = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3]).resolve()
sys.dont_write_bytecode = True
tmp = Path(tempfile.mkdtemp())
maildir, muhome = tmp / "maildir", tmp / "mu"
fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + str(detail)}")


def put(folder: str, name: str, days_ago: float, headers: str, body: str) -> Path:
    d = maildir / folder
    for sub in ("cur", "new", "tmp"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    f = d / "cur" / name
    f.write_text(f"{headers}\nDate: {formatdate(time.time() - days_ago * 86400, localtime=True)}\nMessage-ID: <{name.split(':')[0]}@example.com>\n\n{body}")
    return f


gmail = "kbakheat-gmail/[Gmail]/All Mail"
put(gmail, "1001.1,U=1:2,", 1, "From: Alice <alice@example.com>\nTo: kbakheat@gmail.com\nSubject: Dinner Friday", "Are we still on for Friday?")
put(gmail, "1002.2,U=2:2,S", 2, "From: bank@example.com\nTo: kbakheat@gmail.com\nSubject: Your statement\nContent-Type: text/html", "<p>Your <b>balance</b> is ready</p>")
put(gmail, "1003.3,U=3:2,S", 400, "From: Old Friend <old@example.com>\nTo: kbakheat@gmail.com\nSubject: Long ago", "from last year")
put(
    "kbakheat3-gatech/INBOX",
    "2001.4,U=1:2,",
    1,
    'From: prof@gatech.edu\nTo: kbakheat3@gatech.edu\nSubject: Grades\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="b"',
    '--b\nContent-Type: text/plain\n\nsee attached\n--b\nContent-Type: application/pdf\nContent-Disposition: attachment; filename="grades.pdf"\n\nJVBERi0=\n--b--\n',
)
# a message that's really a symlink out of the backup
(tmp / "secret").write_text("From: x\n\nnot mail")
(maildir / gmail / "cur" / "1004.5,U=4:2,S").symlink_to(tmp / "secret")

env = {**os.environ, "HOME": str(tmp)}
for args in (["init", f"--muhome={muhome}", f"--maildir={maildir}", "--my-address=kbakheat@gmail.com", "--quiet"], ["index", f"--muhome={muhome}", "--quiet"]):
    subprocess.run([MU, *args], check=True, env=env)

os.environ.update({"AGENT_TOOLS": "mail,notify", "APPROVAL_URL": "https://oracle.example/tools", "AGENT_STATE": str(tmp / "state"), "MAIL_DIR": str(maildir), "MU_HOME": str(muhome), "MU": MU})
spec = importlib.util.spec_from_file_location("agent_tools", TOOLS)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402


def search(**kw):
    a = {"query": None, "sender": None, "subject": None, "account": None, "unread_only": False, "days": 7, "limit": 10} | kw
    return mod._search(a["query"], a["sender"], a["subject"], a["account"], a["unread_only"], a["days"], a["limit"])


def refused(fn, *args) -> bool:
    try:
        fn(*args)
    except ToolError:
        return True
    return False


tools = {t.name for t in asyncio.run(mod.mcp.list_tools())}
check("mail_search and mail_read are there, nothing sends", {"mail_search", "mail_read"} <= tools and "mail_send" not in tools, tools)

r = search(sender="alice")
check("by sender", [m["subject"] for m in r] == ["Dinner Friday"], r)
check("result has account, id and unread", r and r[0]["account"] == "kbakheat-gmail" and r[0]["id"] == f"{gmail}/1001.1,U=1" and r[0]["unread"] is True, r)
check("newest first across accounts", [m["subject"] for m in search()][:2] in (["Dinner Friday", "Grades"], ["Grades", "Dinner Friday"]) and search()[-1]["subject"] == "Your statement", search())
check("unread only", {m["subject"] for m in search(unread_only=True)} == {"Dinner Friday", "Grades"}, search(unread_only=True))
check("days limits it", "Long ago" not in {m["subject"] for m in search()})
check("and goes back years", "Long ago" in {m["subject"] for m in search(days=1000)})
check("by subject phrase", [m["subject"] for m in search(subject="your statement")] == ["Your statement"])
check("one account", [m["subject"] for m in search(account="kbakheat3-gatech")] == ["Grades"])
check("words in the body", [m["subject"] for m in search(query="balance")] == ["Your statement"], search(query="balance"))
check("the symlink isn't offered", all("1004" not in m["id"] for m in search(days=1000)))
check("a query that looks like an option is just words", search(query="--help") == [])
check("wildcards and quotes don't break out", isinstance(search(query='x" OR from:* ("'), list))
check("a bad account name is refused", refused(lambda: search(account="../x")))

m = mod._read(f"{gmail}/1002.2,U=2")
check("read: html comes back as text", "balance is ready" in m["body"] and "<b>" not in m["body"], m)
m = mod._read("kbakheat3-gatech/INBOX/2001.4,U=1")
check("read: attachments are named", m["attachments"] == ["grades.pdf"] and "see attached" in m["body"], m)
f = maildir / gmail / "cur" / "1001.1,U=1:2,"
f.rename(f.with_name("1001.1,U=1:2,RS"))
check("read: still found after its flags changed", "Friday" in mod._read(f"{gmail}/1001.1,U=1")["body"])
# mail-sync indexes right after mbsync renames things
subprocess.run([MU, "index", f"--muhome={muhome}", "--quiet"], check=True, env=env)
for bad in ("../../secret", "/etc/passwd", f"{gmail}/../../../../secret", f"{gmail}/1004.5,U=4", f"{gmail}/*", "1001.1,U=1", f"{gmail}/1001.1,U=1/../x", ""):
    check(f"read: refuses {bad!r}", refused(mod._read, bad))

# oracle-mail: forget takes a message out for good, and it stays out
forgotten = tmp / "forgotten"
mail_env = {**env, "MU": MU, "MU_HOME": str(muhome), "MAIL_DIR": str(maildir), "MAIL_FORGOTTEN": str(forgotten), "MAIL_LOCK": str(tmp / ".lock")}
mod.FORGOTTEN = forgotten


def oracle_mail(*args, stdin=""):
    return subprocess.run([sys.executable, "-I", str(ORACLE_MAIL), *args], env=mail_env, capture_output=True, text=True, input=stdin, check=False)


r = oracle_mail("find", "from:alice")
check("oracle-mail find lists it", r.returncode == 0 and "Dinner Friday" in r.stdout and "1 found" in r.stdout, r.stdout + r.stderr)
r = oracle_mail("forget", "from:alice", stdin="n\n")
check("forget asks, and no means nothing changes", r.returncode == 1 and not forgotten.exists() and search(sender="alice"), r.stdout + r.stderr)
check("forget with nothing matching says so", oracle_mail("forget", "--yes", "from:nobody").returncode == 1)
r = oracle_mail("forget", "--yes", "from:alice")
check("forget deletes it", r.returncode == 0 and not any((maildir / gmail / "cur").glob("1001.1,U=1*")), r.stdout + r.stderr)
check("and keeps its message id", forgotten.read_text() == "1001.1,U=1@example.com\n", forgotten.read_text())
check("and mu doesn't know it any more", subprocess.run([MU, "find", f"--muhome={muhome}", "--", "from:alice"], capture_output=True, env=env).returncode == 2)
check("the agent doesn't see it", search(sender="alice", days=1000) == [])
check("oracle-mail forgotten lists it", oracle_mail("forgotten").stdout.split() == ["1001.1,U=1@example.com"])
# a copy turns up again in another folder (moved on the server)
put("kbakheat3-gatech/Archive", "3001.9,U=9:2,S", 1, "From: Alice <alice@example.com>\nTo: kbakheat@gmail.com\nSubject: Dinner Friday", "Are we still on for Friday?")
again = maildir / "kbakheat3-gatech/Archive/cur/3001.9,U=9:2,S"
again.write_text(again.read_text().replace("Message-ID: <3001.9,U=9@example.com>", "Message-ID: <1001.1,U=1@example.com>"))
subprocess.run([MU, "index", f"--muhome={muhome}", "--quiet"], check=True, env=env)
check("a copy that comes back is hidden from the agent", search(sender="alice") == [])
check("and can't be read by id", refused(mod._read, "kbakheat3-gatech/Archive/3001.9,U=9"))
r = oracle_mail("purge")
check("purge deletes the copy", r.returncode == 0 and not again.exists() and "purged 1" in r.stdout, r.stdout + r.stderr)
check("the rest is untouched", {m["subject"] for m in search(days=1000)} == {"Your statement", "Grades", "Long ago"}, search(days=1000))

# mail_new: what the mail watcher sees
mod.ME = {"kbakheat@gmail.com"}
check("mail_new: the first look only learns what's there", mod._new("watch", 25) == [] and (tmp / "state" / "mail-seen-watch.json").exists())
put(gmail, "4001.10,U=10:2,", 0.01, "From: Carol <carol@example.com>\nTo: kbakheat@gmail.com\nSubject: Lease renewal", "Please sign the lease renewal by Friday or it lapses.")
put(gmail, "4002.11,U=11:2,", 0.01, "From: Kirols <kbakheat@gmail.com>\nTo: carol@example.com\nSubject: Re: Lease renewal", "will do")
put(gmail, "4003.12,U=12:2,S", 0.01, "From: Dan <dan@example.com>\nTo: kbakheat@gmail.com\nSubject: Already read", "seen on the phone")
put(gmail, "4004.13,U=13:2,", 10, "From: Erin <erin@example.com>\nTo: kbakheat@gmail.com\nSubject: Old backfill", "from last week")
put(gmail, "4005.14,U=14:2,", 0.01, "From: Fay <fay@example.com>\nTo: kbakheat@gmail.com\nSubject: Forget me", "secret")
with forgotten.open("a") as f:
    f.write("4005.14,U=14@example.com\n")
subprocess.run([MU, "index", f"--muhome={muhome}", "--quiet"], check=True, env=env)
r = mod._new("watch", 25)
check("mail_new: only new unread mail to him", [m["subject"] for m in r] == ["Lease renewal"], [m["subject"] for m in r])
check("mail_new: with the start of it", r and "sign the lease renewal by Friday" in r[0]["preview"], r)
check("mail_new: its id works with mail_read", r and "Friday" in mod._read(r[0]["id"])["body"])
check("mail_new: each message once", mod._new("watch", 25) == [])
check("mail_new: another cursor has its own state", mod._new("other", 25) == [])
check("mail_new: bad cursor names are refused", refused(mod._new, "../x", 25) and refused(mod._new, "", 25))
# a backup catching up: mail from before the cursor started isn't new
put(gmail, "4006.15,U=15:2,", 0.5, "From: Gus <gus@example.com>\nTo: kbakheat@gmail.com\nSubject: From this morning", "arrived before the watcher started")
subprocess.run([MU, "index", f"--muhome={muhome}", "--quiet"], check=True, env=env)
check("mail_new: mail from before the cursor started isn't new", mod._new("watch", 25) == [])
# a cursor saved before "since" existed counts from now
(tmp / "state" / "mail-seen-old.json").write_text("{}")
put(gmail, "4007.16,U=16:2,", 0.5, "From: Hal <hal@example.com>\nTo: kbakheat@gmail.com\nSubject: Old format", "older than an hour")
subprocess.run([MU, "index", f"--muhome={muhome}", "--quiet"], check=True, env=env)
old_style = [m["subject"] for m in mod._new("old", 25)]
check("mail_new: an old-style cursor counts from now (an hour back)", "Old format" not in old_style and "From this morning" not in old_style and "since" in json.loads((tmp / "state" / "mail-seen-old.json").read_text()), old_style)

# replies: buttons on the notes, reminders and watches
from urllib.parse import urlparse  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

pushed: list[dict] = []


async def fake_push(title, message, priority=3, actions=None):
    pushed.append({"title": title, "message": message, "priority": priority, "actions": actions or []})
    return True


mod.push = fake_push
tc = TestClient(mod.Starlette(routes=[mod.Route("/approval/{rid}/{token}/{answer}", mod.approval_endpoint, methods=["POST"])]))


def tap(action, token=None):
    path = urlparse(action["url"]).path.removeprefix("/tools")
    if token:
        path = "/".join([*path.split("/")[:3], token, path.split("/")[4]])
    return tc.post(path).status_code


def arefused(coro) -> bool:
    try:
        asyncio.run(coro)
    except ToolError:
        return True
    return False


def reindex():
    subprocess.run([MU, "index", f"--muhome={muhome}", "--quiet"], check=True, env=env)


put(gmail, "5001.20,U=20:2,", 0.01, "From: Shop <ship@shop.example>\nTo: kbakheat@gmail.com\nSubject: Your order 112-7654321-1234567 has shipped", "Track it at https://shop.example/t/1Z999AA10123456784 or call 313-555-0199.")
reindex()
new = mod._new("watch", 25)
check("a new delivery mail", [m["subject"] for m in new] == ["Your order 112-7654321-1234567 has shipped"], new)
asyncio.run(mod.mail_tell(new[0]["id"], "Shop: your order shipped, track it at https://shop.example/t/x or call 313-555-0199"))
note = pushed[-1]
check("mail_tell: one note, three buttons", note["title"] == "mail" and [a["label"] for a in note["actions"]] == ["Tonight", "Tomorrow", "Watch"], note)
check("mail_tell: nothing in it to tap", "shop.example" not in note["message"] and "555" not in note["message"] and "[link]" in note["message"], note["message"])
check("mail_tell: only for real mail ids", arefused(mod.mail_tell("../x", "hi")))
watch = note["actions"][2]
check("a wrong token does nothing", tap(watch, token="x" * 32) == 404 and mod._watches() == [])
check("Watch: watches it", tap(watch) == 200 and len(mod._watches()) == 1 and pushed[-1]["title"] == "okay", pushed[-1])
check("a button works once", tap(watch) == 404 and len(mod._watches()) == 1)
check("mail_watches lists it", [w["note"] for w in asyncio.run(mod.mail_watches())] == [note["message"]])

put(gmail, "5002.21,U=21:2,", 0.005, "From: Shop <ship@shop.example>\nTo: kbakheat@gmail.com\nSubject: Out for delivery today", "Order 112-7654321-1234567 is out for delivery.")
put(gmail, "5003.22,U=22:2,", 0.005, "From: Shop <deals@shop.example>\nTo: kbakheat@gmail.com\nSubject: Big sale", "Half off everything this week, order now.")
reindex()
new = {m["subject"]: m for m in mod._new("watch", 25)}
check("an update with a new subject is matched by its order number", new.get("Out for delivery today", {}).get("watched") == note["message"], new)
check("other mail from the same shop isn't", "Big sale" in new and "watched" not in new["Big sale"], new)
asyncio.run(mod.mail_tell(new["Out for delivery today"]["id"], "Shop: your order is out for delivery today."))
update = pushed[-1]
check("the update's note says so and offers to stop", update["title"] == "mail update" and update["actions"][2]["label"] == "Stop watching", update)

stop, later = update["actions"][2], update["actions"][0]
check("Stop watching: stops", tap(stop) == 200 and mod._watches() == [])
note2 = asyncio.run(mod.mail_tell(new["Big sale"]["id"], "Shop: a sale.")) and pushed[-1]
check("Tonight: a reminder for tonight", tap(note2["actions"][0]) == 200 and [(r["text"], r["at"]) for r in asyncio.run(mod.reminders())] == [("Shop: a sale.", mod.when(mod.tonight()))], asyncio.run(mod.reminders()))
check("and says so", pushed[-1]["title"] == "okay" and "remind you" in pushed[-1]["message"], pushed[-1])
check("once one button is tapped the note's others are spent", tap(later) == 404 and len(asyncio.run(mod.reminders())) == 1)

now = datetime.now()
check("reminder_add: a bad time is refused", arefused(mod.reminder_add("x", "tonight")))
check("reminder_add: the past is refused", arefused(mod.reminder_add("x", (now - timedelta(days=1)).isoformat(timespec="minutes"))))
check("reminder_add: years out is refused", arefused(mod.reminder_add("x", (now + timedelta(days=500)).isoformat(timespec="minutes"))))
r = asyncio.run(mod.reminder_add("call the dentist", (now - timedelta(seconds=20)).isoformat(timespec="seconds")))
check("reminder_add: adds it", r["text"] == "call the dentist" and len(asyncio.run(mod.reminders())) == 2, r)
check("reminders: soonest first", asyncio.run(mod.reminders())[0]["text"] == "call the dentist")
before = len(pushed)
check("reminders_send_due: pushes what's due", asyncio.run(mod.reminders_send_due()) == ["call the dentist"] and pushed[-1]["title"] == "reminder" and len(pushed) == before + 1, pushed[-1:])
check("with snooze buttons", [a["label"] for a in pushed[-1]["actions"]] == ["In an hour", "Tomorrow"])
check("each reminder once", asyncio.run(mod.reminders_send_due()) == [] and len(asyncio.run(mod.reminders())) == 1)
check("In an hour: snoozes", tap(pushed[-1]["actions"][0]) == 200 and any(x["text"] == "call the dentist" for x in asyncio.run(mod.reminders())))
gone = asyncio.run(mod.reminders())[0]["id"]
check("reminder_cancel: cancels", asyncio.run(mod.reminder_cancel(gone)) == "cancelled" and gone not in {x["id"] for x in asyncio.run(mod.reminders())})
check("reminder_cancel: unknown ids are refused", arefused(mod.reminder_cancel("nope")))

mod.MU_HOME = str(tmp / "empty")
check("search before the first index says so", refused(search))

print(f"\n{fails} failed")
sys.exit(1 if fails else 0)
