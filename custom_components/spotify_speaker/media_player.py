"""The player. It is off while Spotify does not use the speaker."""

from datetime import timedelta
import re
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .client import SpeakerError
from .const import DOMAIN
from .coordinator import SpeakerConfigEntry, SpeakerCoordinator
from .entity import SpeakerEntity

PLAYABLE = re.compile(
    r"(?:spotify:|https?://open\.spotify\.com/(?:intl-[a-z-]+/)?)"
    r"(track|episode|album|playlist)[:/]([A-Za-z0-9]{22})(?:[?#].*)?"
)
STATES = {
    "playing": MediaPlayerState.PLAYING,
    "paused": MediaPlayerState.PAUSED,
    "buffering": MediaPlayerState.BUFFERING,
    "idle": MediaPlayerState.IDLE,
}
REPEAT = {
    RepeatMode.OFF: "off",
    RepeatMode.ALL: "context",
    RepeatMode.ONE: "track",
}


def spotify_uri(text: str) -> str | None:
    """Turn a Spotify URI or share link into a URI the player accepts."""
    match = PLAYABLE.fullmatch(text.strip())
    return f"spotify:{match[1]}:{match[2]}" if match else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SpeakerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the player."""
    async_add_entities([SpeakerPlayer(entry.runtime_data, "player")])


class SpeakerPlayer(SpeakerEntity, MediaPlayerEntity):
    """Spotify on the speaker."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_volume_step = 0.06  # Spotify's slider has 16 steps
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.SHUFFLE_SET
        | MediaPlayerEntityFeature.REPEAT_SET
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.PLAY_MEDIA
    )

    def __init__(self, coordinator: SpeakerCoordinator, key: str) -> None:
        """Start from the state the coordinator already has."""
        super().__init__(coordinator, key)
        self._take()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.last_update_success:
            self._take()
        super()._handle_coordinator_update()

    def _take(self) -> None:
        data = self.coordinator.data
        active = data["active"]  # otherwise the server says nothing about the music
        item = (data.get("item") or {}) if active else {}
        uri = item.get("uri") or None
        state = (
            STATES.get(data.get("status"), MediaPlayerState.IDLE)
            if active
            else MediaPlayerState.OFF
        )
        self._take_position(data if item else {}, state, uri)
        self._attr_state = state
        self._attr_media_content_id = uri
        self._attr_media_content_type = (
            None
            if uri is None
            else MediaType.PODCAST
            if uri.startswith("spotify:episode:")
            else MediaType.MUSIC
        )
        self._attr_media_title = item.get("title")
        self._attr_media_artist = ", ".join(item.get("artists") or []) or None
        self._attr_media_album_name = item.get("album")
        self._attr_media_image_url = item.get("cover")
        self._attr_media_duration = round((item.get("duration") or 0) / 1000) or None
        self._attr_media_playlist = data.get("context") if active else None
        self._attr_app_name = "Spotify" if active else None
        volume = data.get("volume") if active else None
        self._attr_volume_level = None if volume is None else volume / 100
        self._attr_shuffle = data.get("shuffle") if active else None
        self._attr_repeat = (
            {v: k for k, v in REPEAT.items()}.get(data.get("repeat"))
            if active
            else None
        )

    def _take_position(
        self, data: dict[str, Any], state: MediaPlayerState, uri: str | None
    ) -> None:
        """Move the position only when it jumped, so steady playback writes no new states."""
        position = data.get("position")
        if not position:
            self._attr_media_position = self._attr_media_position_updated_at = None
            return
        # the server's clock may differ from ours: count back from its "now"
        age = max(data["now"] - position["timestamp_ms"], 0) / 1000
        seconds = position["position_ms"] / 1000
        now = dt_util.utcnow()
        if state is MediaPlayerState.PLAYING:
            seconds += age * (position.get("speed") or 1)
        if (
            self._attr_media_position is not None
            and self._attr_media_position_updated_at is not None
            and state == self._attr_state
            and uri == self._attr_media_content_id
        ):
            expected = self._attr_media_position
            if state is MediaPlayerState.PLAYING:
                expected += (now - self._attr_media_position_updated_at).total_seconds()
            if abs(expected - seconds) < 2:
                return
        whole = int(seconds)
        self._attr_media_position = whole
        self._attr_media_position_updated_at = now - timedelta(seconds=seconds - whole)

    async def _do(self, command: str, value: Any = None) -> None:
        try:
            await self.coordinator.client.command(command, value)
        except SpeakerError as err:
            raise HomeAssistantError(f"Spotify speaker: {err}") from err

    async def async_turn_on(self) -> None:
        """Bring Spotify to the speaker and play."""
        await self._do("here")

    async def async_turn_off(self) -> None:
        """Stop, and free the speaker for other people."""
        if self.coordinator.data["active"]:
            await self._do("release")

    async def async_media_play(self) -> None:
        """Resume."""
        await self._do("play")

    async def async_media_pause(self) -> None:
        """Pause."""
        await self._do("pause")

    async def async_media_next_track(self) -> None:
        """Skip to the next song."""
        await self._do("next")

    async def async_media_previous_track(self) -> None:
        """Go back a song."""
        await self._do("prev")

    async def async_media_seek(self, position: float) -> None:
        """Jump to a position in seconds."""
        await self._do("seek", round(position * 1000))

    async def async_set_volume_level(self, volume: float) -> None:
        """Set the speaker's own volume."""
        await self._do("volume", round(volume * 100))

    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Turn shuffle on or off."""
        await self._do("shuffle", shuffle)

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        """Set the repeat mode."""
        await self._do("repeat", REPEAT[repeat])

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play a song, episode, album or playlist by its Spotify link."""
        if (uri := spotify_uri(media_id)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_playable"
            )
        await self._do("here", uri)
