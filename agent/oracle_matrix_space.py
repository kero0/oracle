"""Private Matrix spaces and user-requested topic rooms."""

import logging
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger("oracle-matrix-space")


class Space:
    def __init__(self, matrix: Any, state: Path, allowed: set[str], name: str) -> None:
        self.matrix, self.state, self.allowed, self.name = matrix, state, allowed, name
        self.id: str | None = None

    async def start(self) -> None:
        if self.state.exists():
            self.id = self.state.read_text().strip()
            if not self.id:
                raise ValueError(f"empty space ID in {self.state}")
            return
        result = await self.matrix.call(
            "POST",
            "/_matrix/client/v3/createRoom",
            json={
                "name": self.name,
                "preset": "private_chat",
                "creation_content": {"type": "m.space"},
                "invite": sorted(self.allowed),
            },
        )
        self.id = result["room_id"]
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(self.id + "\n")
        tmp.replace(self.state)
        log.info("created space %s", self.id)

    async def room(self, name: str) -> str:
        if not self.id:
            raise RuntimeError("Matrix space has not been initialized")
        server = self.matrix.me.split(":", 1)[1]
        via = [server]
        result = await self.matrix.call(
            "POST",
            "/_matrix/client/v3/createRoom",
            json={
                "name": name,
                "preset": "private_chat",
                "invite": sorted(self.allowed),
                "initial_state": [
                    {"type": "m.space.parent", "state_key": self.id, "content": {"via": via, "canonical": True}}
                ],
            },
        )
        room = result["room_id"]
        try:
            await self.matrix.call(
                "PUT",
                f"/_matrix/client/v3/rooms/{quote(self.id, safe='')}/state/m.space.child/{quote(room, safe='')}",
                json={"via": via},
            )
        except httpx.HTTPError as e:
            log.exception("created room %s but failed to add it to space %s", room, self.id)
            raise RuntimeError(f"Created {room}, but could not add it to the space: {e}") from e
        return room
