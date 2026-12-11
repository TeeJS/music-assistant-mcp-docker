"""Discovery tools for Music Assistant MCP server.

Find music beyond a plain search: an artist's top tracks and similar
artists, genres and their tracks, and what was recently added or played.
All read-only.
"""

import re
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from music_assistant_client import MusicAssistantClient
from music_assistant_models.enums import MediaType
from music_assistant_models.errors import MusicAssistantError
from music_assistant_models.media_items import media_from_dict
from pydantic import BaseModel, Field

from ..client import tool_errors, with_reconnect
from .music import _media_brief
from .result import error_result
from .schemas import DiscoverPayload

_GENRE_URI = re.compile(r"^library://genre/(?P<item_id>\d+)$")

DiscoverAction = Literal[
    "top_tracks",
    "similar_artists",
    "genres",
    "genre_tracks",
    "recently_added",
    "recently_played",
]

GENRE_LIMIT = 2000

RECENT_MEDIA_TYPES = ["artist", "album", "track", "playlist", "radio"]


def _media_type_name(item) -> str:
    media_type = getattr(item, "media_type", None)
    return str(getattr(media_type, "value", media_type) or "unknown")


def _brief(item) -> dict[str, Any]:
    return _media_brief(item, _media_type_name(item))


def _items(raw) -> list:
    """Parse command results (dicts) into media items."""
    return [media_from_dict(r) if isinstance(r, dict) else r for r in raw or []]


def discover_payload(
    action: str,
    items: list,
    offset: int,
    limit: int,
    *,
    source=None,
    total: int | None = None,
    has_more: bool | None = None,
) -> dict[str, Any]:
    """Structured result. Pass every fetched item; this pages them.

    Lists already paged by the server pass has_more explicitly instead.
    """
    if has_more is None:
        page = items[offset : offset + limit]
        has_more = offset + len(page) < len(items)
    else:
        page = items
    return {
        "ok": True,
        "action": action,
        "source": _brief(source) if source is not None else None,
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": has_more,
        "items": [_brief(i) for i in page],
    }


HEADINGS = {
    "top_tracks": "Top tracks by {source}",
    "similar_artists": "Artists like {source}",
    "genres": "Genres",
    "genre_tracks": "{source} tracks",
    "recently_added": "Recently added tracks",
    "recently_played": "Recently played",
}


def format_discover(payload: dict[str, Any]) -> str:
    source = (payload.get("source") or {}).get("name") or "?"
    lines = [f"# {HEADINGS[payload['action']].format(source=source)}\n"]
    if not payload["items"]:
        lines.append("Nothing found.")
    for n, item in enumerate(payload["items"], start=payload["offset"] + 1):
        by = f" — {item['artist']}" if item.get("artist") else ""
        kind = (
            f" ({item['media_type']})" if payload["action"] == "recently_played" else ""
        )
        lines.append(f"{n}. {item['name']}{by}{kind} `{item['uri']}`")
    if payload["has_more"]:
        next_offset = payload["offset"] + len(payload["items"])
        lines.append(f"\n**More available.** Use `offset={next_offset}`.")
    hint = (
        "Use genre URIs with ma_discover(action='genre_tracks')."
        if payload["action"] == "genres"
        else "Play URIs with ma_play_media, or add tracks with ma_edit_playlist."
    )
    lines.append(f"\n*{hint}*")
    return "\n".join(lines)


async def _all_genres(client: MusicAssistantClient) -> list:
    """Every genre that has music (the default listing leaves some out)."""
    return _items(
        await client.send_command(
            "music/genres/library_items", hide_empty=True, limit=GENRE_LIMIT
        )
    )


def match_genres(genres: list, search: str | None) -> list:
    """Case-insensitive name filter (server search also matches aliases loosely)."""
    if not search:
        return genres
    needle = search.casefold()
    return [g for g in genres if needle in (getattr(g, "name", "") or "").casefold()]


def register_tools(
    mcp: MCPServer, get_client: Callable[[], Awaitable[MusicAssistantClient]]
):
    """Register discovery tools with the MCP server."""

    class DiscoverInput(BaseModel):
        """Input for music discovery."""

        action: DiscoverAction = Field(
            description=(
                "'top_tracks' = an artist's most popular tracks (needs artist), "
                "'similar_artists' = artists like an artist (needs artist), "
                "'genres' = list library genres (optional search), "
                "'genre_tracks' = tracks in a genre (needs genre), "
                "'recently_added' = newest tracks in the library, "
                "'recently_played' = play history (optional player_id, "
                "since_hours, media_types)"
            )
        )
        artist: str | None = Field(
            default=None,
            description="Artist URI from ma_search, e.g. 'library://artist/195'",
        )
        genre: str | None = Field(
            default=None,
            description=(
                "Genre URI from action='genres' (e.g. 'library://genre/29') "
                "or an exact genre name such as 'Jazz'"
            ),
        )
        search: str | None = Field(
            default=None, description="For genres: only names containing this"
        )
        player_id: str | None = Field(
            default=None,
            description="For recently_played: only what played on this player",
        )
        since_hours: float | None = Field(
            default=None,
            gt=0,
            description="For recently_played: only the last N hours",
        )
        media_types: (
            list[Literal["artist", "album", "track", "playlist", "radio"]] | None
        ) = Field(
            default=None,
            description="For recently_played: item types to include (default: all)",
        )
        limit: int = Field(default=20, ge=1, le=100, description="Items to return")
        offset: int = Field(default=0, ge=0, description="Items to skip for paging")

    @mcp.tool()
    @with_reconnect
    @tool_errors
    async def ma_discover(
        params: DiscoverInput,
    ) -> Annotated[CallToolResult, DiscoverPayload]:
        """Discover music: top tracks, similar artists, genres, new and recent.

        Use it to seed playlists or pick something to play:
        - "Play something like Bon Iver": ma_search the artist →
          action='similar_artists' → action='top_tracks' for one of them
        - "Make a jazz playlist": action='genre_tracks', genre='Jazz'
        - "What did we play in the kitchen today?": action='recently_played',
          player_id='kitchen', since_hours=24

        Every item carries a URI for ma_play_media or ma_edit_playlist.
        top_tracks can take a while the first time for an artist while
        providers are asked; it is quick after that.
        """
        client = await get_client()
        action = params.action
        limit, offset = params.limit, params.offset

        if action in ("top_tracks", "similar_artists"):
            if not params.artist:
                return error_result(
                    f"'{action}' requires artist", error_code="missing_parameter"
                )
            try:
                artist = await client.music.get_item_by_uri(params.artist)
            except MusicAssistantError as exc:
                return error_result(f"Artist not found: {exc}", error_code="not_found")
            if _media_type_name(artist) != "artist":
                return error_result(
                    f"{params.artist} is a {_media_type_name(artist)}, not an artist",
                    error_code="invalid_uri",
                )
            if action == "top_tracks":
                raw = await client.send_command(
                    "music/artists/top_tracks",
                    item_id=str(artist.item_id),
                    provider_instance_id_or_domain=artist.provider,
                )
            else:
                raw = await client.send_command(
                    "music/artists/similar_artists",
                    item_id=str(artist.item_id),
                    provider_instance_id_or_domain=artist.provider,
                    limit=offset + limit + 1,
                )
            payload = discover_payload(
                action, _items(raw), offset, limit, source=artist
            )

        elif action == "genres":
            raw = await _all_genres(client)
            genres = match_genres(_items(raw), params.search)
            payload = discover_payload(action, genres, offset, limit, total=len(genres))

        elif action == "genre_tracks":
            if not params.genre:
                return error_result(
                    "'genre_tracks' requires genre", error_code="missing_parameter"
                )
            genre = await _resolve_genre(client, params.genre)
            if genre is None:
                return error_result(
                    f"No genre matches {params.genre!r}. List them with "
                    "action='genres'.",
                    error_code="not_found",
                )
            raw = _items(
                await client.send_command(
                    "music/genres/tracks",
                    item_id=genre.item_id,
                    limit=limit + 1,
                    offset=offset,
                )
            )
            payload = discover_payload(
                action,
                raw[:limit],
                offset,
                limit,
                source=genre,
                has_more=len(raw) > limit,
            )

        elif action == "recently_added":
            raw = await client.send_command(
                "music/recently_added_tracks", limit=offset + limit + 1
            )
            payload = discover_payload(action, _items(raw), offset, limit)

        else:  # recently_played
            since = (
                int(time.time() - params.since_hours * 3600)
                if params.since_hours
                else None
            )
            items = await client.music.recently_played(
                limit=offset + limit + 1,
                media_types=[
                    MediaType(t) for t in (params.media_types or RECENT_MEDIA_TYPES)
                ],
                queue_id=params.player_id,
                played_after_timestamp=since,
            )
            payload = discover_payload(action, items, offset, limit)

        return CallToolResult(
            content=[TextContent(type="text", text=format_discover(payload))],
            structured_content=payload,
        )

    async def _resolve_genre(client: MusicAssistantClient, genre: str):
        """Resolve a genre URI or exact (case-insensitive) name."""
        match = _GENRE_URI.match(genre)
        if match:
            try:
                return await client.music.get_item_by_uri(genre)
            except MusicAssistantError:
                return None
        raw = await _all_genres(client)
        wanted = genre.casefold()
        for g in _items(raw):
            if (getattr(g, "name", "") or "").casefold() == wanted:
                return g
        return None
