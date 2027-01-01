"""Talks to player/web.py: a stream of events, and one address for commands."""

from collections.abc import AsyncGenerator
import json
from typing import Any

import aiohttp
import yarl

# The server sends something at least every 20 s, so a longer silence means it is gone.
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=10, sock_read=45)
# The server itself gives the player up to 6 s per step, and some commands take several.
COMMAND_TIMEOUT = aiohttp.ClientTimeout(total=25)


class SpeakerError(Exception):
    """The speaker server cannot be reached, or refused a command."""


def normalize_url(text: str) -> str:
    """Accept "speaker.local:8097" as well as a full address."""
    text = text.strip()
    url = yarl.URL(text if "://" in text else f"http://{text}")
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError("not a web address")
    return str(url.origin()).rstrip("/")


class SpeakerClient:
    """Client for the speaker server."""

    def __init__(self, session: aiohttp.ClientSession, url: str) -> None:
        """Remember where the server is."""
        self._session = session
        self.url = url

    async def states(self) -> AsyncGenerator[dict[str, Any]]:
        """Yield the full state now and after every change, until the connection ends."""
        try:
            async with self._session.get(
                f"{self.url}/events", timeout=STREAM_TIMEOUT, read_bufsize=2**20
            ) as response:
                if (
                    response.status != 200
                    or response.content_type != "text/event-stream"
                ):
                    raise SpeakerError(f"Unexpected answer ({response.status})")
                kind = ""
                async for raw in response.content:
                    line = raw.decode().rstrip("\r\n")
                    if line.startswith("event: "):
                        kind = line[7:]
                    elif line.startswith("data: ") and kind == "state":
                        state = json.loads(line[6:])
                        if not isinstance(state, dict) or "active" not in state:
                            raise SpeakerError("Not a speaker server")
                        yield state
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise SpeakerError(str(err) or type(err).__name__) from err

    async def command(self, do: str, value: Any = None) -> None:
        """Run a command; raise with the server's own explanation if it refuses."""
        try:
            async with self._session.post(
                f"{self.url}/do",
                json={"do": do, "value": value},
                headers={"X-Speaker": "1"},
                timeout=COMMAND_TIMEOUT,
            ) as response:
                if response.status == 200:
                    return
                try:
                    message = (await response.json())["error"]
                except (aiohttp.ClientError, ValueError, KeyError, TypeError):
                    message = f"Unexpected answer ({response.status})"
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SpeakerError(str(err) or type(err).__name__) from err
        raise SpeakerError(message)
