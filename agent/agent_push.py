"""agent-push: ntfy for agent-net, which has no way to nasy itself.

It listens on a unix socket systemd opens for the agent-net group (fd 3) and
only passes on notifications that look like oracle's: short, and with action
buttons that can only point at agent-net's own approval urls.
"""

import logging
import os
import re
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

log = logging.getLogger("agent-push")
GITHUB_PAGE = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/(?:pull|issues|actions/runs|commit)/[\w./#=-]+")
http = httpx.AsyncClient(timeout=15, follow_redirects=False)


def token() -> str | None:
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    if creds and (Path(creds) / "ntfy-token").exists():
        return (Path(creds) / "ntfy-token").read_text().strip() or None
    return os.environ.get("NTFY_TOKEN") or None


def bad(why: str) -> JSONResponse:
    log.warning("refused: %s", why)
    return JSONResponse({"sent": False, "error": why}, status_code=400)


async def push(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return bad("not json")
    if not isinstance(body, dict):
        return bad("not an object")
    title, message, priority = body.get("title"), body.get("message"), body.get("priority", 3)
    if not isinstance(title, str) or not isinstance(message, str) or not 0 < len(title) <= 200 or not 0 < len(message) <= 4000:
        return bad("title and message are text, up to 200 and 4000 characters")
    if not isinstance(priority, int):
        return bad("priority is a number")
    # exactly <prefix><id>/<token>/(yes|no), nothing encoded or extra
    shape = re.compile(re.escape(os.environ["APPROVAL_PREFIX"]) + r"[A-Za-z0-9_-]{1,32}/[A-Za-z0-9_-]{16,64}/(yes|no)")
    actions: list[dict[str, Any]] = []
    for a in body.get("actions") or []:
        if not isinstance(a, dict):
            return bad("buttons are objects")
        url, label = a.get("url"), a.get("label")
        if not isinstance(label, str) or not 0 < len(label) <= 20 or not isinstance(url, str):
            return bad("a button has a short label and a url")
        if a.get("action") == "view":
            # opening a page: only a github pr, issue, run or commit
            if not GITHUB_PAGE.fullmatch(url):
                return bad("view buttons only open github pages")
            actions.append({"action": "view", "label": label, "url": url, "clear": bool(a.get("clear", True))})
            continue
        if a.get("action") != "http" or a.get("method") != "POST":
            return bad("only http POST and github view buttons")
        # the phone does what the button says, so only oracle's own approval urls
        if not shape.fullmatch(url):
            return bad("buttons only go to oracle's approval urls")
        actions.append({"action": "http", "label": label, "url": url, "method": "POST", "clear": bool(a.get("clear", True))})
    if len(actions) > 3:
        return bad("three buttons at most")
    t = token()
    if not t:
        return JSONResponse({"sent": False, "error": "no ntfy token"})
    msg: dict[str, Any] = {"topic": os.environ["NTFY_TOPIC"], "title": title, "message": message, "priority": max(1, min(5, priority))}
    if actions:
        msg["actions"] = actions
    try:
        r = await http.post(os.environ["NTFY_URL"], json=msg, headers={"Authorization": f"Bearer {t}"})
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("ntfy failed: %s", e)
        return JSONResponse({"sent": False, "error": "ntfy didn't take it"})
    log.info("pushed %r", title)
    return JSONResponse({"sent": True})


app = Starlette(routes=[Route("/push", push, methods=["POST"])])

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    if os.environ.get("LISTEN_FDS"):
        # socket activation: systemd made the socket with agent-net's group
        uvicorn.run(app, fd=3, log_level="warning")
    else:
        sock = os.environ["PUSH_SOCKET"]
        Path(sock).unlink(missing_ok=True)
        uvicorn.run(app, uds=sock, log_level="warning")
