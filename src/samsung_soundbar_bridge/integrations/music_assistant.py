"""Minimal Music Assistant HTTP API client used only to pause/stop/resume.

Playback itself is started from Home Assistant / Music Assistant / Spotify.
The controller only pauses or stops Music Assistant when the user takes the
soundbar back (external source or power-off), and never logs the token.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from ..config import MusicAssistantConfig

logger = logging.getLogger(__name__)


class MusicAssistantClient:
    """HTTP client for ``POST /api`` JSON commands (Bearer token)."""

    def __init__(self, config: MusicAssistantConfig, *, session: Any | None = None) -> None:
        self.config = config
        self._session = session
        self._owns_session = session is None

    @property
    def enabled(self) -> bool:
        return self.config.enabled and bool(self.config.player_id) and bool(self.config.token)

    async def _get_session(self) -> Any:
        if self._session is None:
            import aiohttp  # imported lazily so unit tests need no running loop/session

            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        if self._session is not None and self._owns_session:
            await self._session.close()
        self._session = None

    async def _command(self, command: str, args: dict[str, Any]) -> bool:
        if not (self.config.enabled and self.config.player_id):
            return False
        if not self.config.token:
            logger.warning("Music Assistant is enabled but no token is configured (SSB_MA_TOKEN); command skipped")
            return False
        session = await self._get_session()
        payload = {
            "message_id": uuid.uuid4().hex,
            "command": command,
            "args": args,
        }
        headers = {"Authorization": f"Bearer {self.config.token}", "Content-Type": "application/json"}
        try:
            async with session.post(
                self.config.resolved_api_url(),
                json=payload,
                headers=headers,
                timeout=self.config.timeout,
            ) as response:
                if response.status < 200 or response.status >= 300:
                    logger.warning("Music Assistant command %s failed with HTTP %s", command, response.status)
                    return False
                return True
        except Exception as exc:
            # Exception text from aiohttp never includes the Authorization header.
            logger.warning("Music Assistant command %s failed: %s", command, type(exc).__name__)
            return False

    async def pause(self) -> bool:
        return await self._command("players/cmd/pause", {"player_id": self.config.player_id})

    async def stop(self) -> bool:
        return await self._command("players/cmd/stop", {"player_id": self.config.player_id})

    async def play(self) -> bool:
        return await self._command("players/cmd/play", {"player_id": self.config.player_id})


__all__ = ["MusicAssistantClient"]
