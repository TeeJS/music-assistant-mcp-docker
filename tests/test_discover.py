"""Tests for the ma_discover tool against a fake Music Assistant client."""

from types import SimpleNamespace as NS

import pytest
from mcp.server.mcpserver import MCPServer
from music_assistant_models.enums import MediaType
from music_assistant_models.errors import MediaNotFoundError

from music_assistant_mcp.tools import discover


def _track(n):
    return {
        "item_id": str(n),
        "provider": "library",
        "name": f"Song {n}",
        "uri": f"library://track/{n}",
        "media_type": "track",
        "provider_mappings": [],
        "artists": [],
    }


def _genre(n, name):
    return {
        "item_id": str(n),
        "provider": "library",
        "name": name,
        "uri": f"library://genre/{n}",
        "media_type": "genre",
        "provider_mappings": [],
    }


ARTIST = NS(
    item_id="195",
    provider="library",
    name="Bon Iver",
    uri="library://artist/195",
    media_type=MediaType.ARTIST,
)
GENRES = [_genre(6, "Blues"), _genre(29, "Jazz"), _genre(30, "Acid Jazz")]


class FakeMusic:
    def __init__(self):
        self.played_kwargs = None

    async def get_item_by_uri(self, uri):
        if uri == ARTIST.uri:
            return ARTIST
        if uri == "library://album/1":
            return NS(media_type=MediaType.ALBUM, name="Album")
        raise MediaNotFoundError(uri)

    async def recently_played(self, **kwargs):
        self.played_kwargs = kwargs
        return [NS(name="Mix", uri="library://playlist/1", media_type="playlist")]


class FakeClient:
    def __init__(self):
        self.music = FakeMusic()
        self.commands = []

    async def send_command(self, command, **kwargs):
        self.commands.append((command, kwargs))
        if command == "music/artists/top_tracks":
            return [_track(n) for n in range(1, 36)]
        if command == "music/genres/library_items":
            return GENRES
        if command == "music/genres/tracks":
            start = kwargs["offset"] + 1
            return [_track(n) for n in range(start, start + kwargs["limit"])]
        raise AssertionError(command)


def _server(client):
    async def get_client():
        return client

    mcp = MCPServer("test")
    discover.register_tools(mcp, get_client)
    return mcp


async def call(mcp, **params) -> dict:
    res = await mcp.call_tool("ma_discover", {"params": params})
    return getattr(res, "structured_content", None) or res[1]


@pytest.mark.asyncio
async def test_top_tracks_pages_and_names_the_artist():
    client = FakeClient()
    res = await call(
        _server(client), action="top_tracks", artist=ARTIST.uri, limit=10, offset=30
    )
    assert res["source"]["name"] == "Bon Iver"
    assert [i["uri"] for i in res["items"]] == [
        f"library://track/{n}" for n in range(31, 36)
    ]
    assert res["has_more"] is False
    assert client.commands[0][1] == {
        "item_id": "195",
        "provider_instance_id_or_domain": "library",
    }


@pytest.mark.asyncio
async def test_artist_errors_are_structured():
    mcp = _server(FakeClient())
    assert (await call(mcp, action="similar_artists"))[
        "error_code"
    ] == "missing_parameter"
    assert (await call(mcp, action="top_tracks", artist="library://artist/9"))[
        "error_code"
    ] == "not_found"
    assert (await call(mcp, action="top_tracks", artist="library://album/1"))[
        "error_code"
    ] == "invalid_uri"


@pytest.mark.asyncio
async def test_genres_filter_by_name_and_resolve_by_name():
    client = FakeClient()
    mcp = _server(client)
    res = await call(mcp, action="genres", search="jazz")
    assert [i["name"] for i in res["items"]] == ["Jazz", "Acid Jazz"]
    assert res["total"] == 2

    res = await call(mcp, action="genre_tracks", genre="jazz", limit=3)
    assert res["source"]["name"] == "Jazz"
    assert len(res["items"]) == 3 and res["has_more"] is True
    assert client.commands[-1][1] == {"item_id": "29", "limit": 4, "offset": 0}

    res = await call(mcp, action="genre_tracks", genre="Polka")
    assert res["ok"] is False and res["error_code"] == "not_found"


@pytest.mark.asyncio
async def test_recently_played_passes_filters():
    client = FakeClient()
    res = await call(
        _server(client),
        action="recently_played",
        player_id="kitchen",
        since_hours=24,
        media_types=["playlist"],
    )
    assert res["items"][0]["media_type"] == "playlist"
    kwargs = client.music.played_kwargs
    assert kwargs["queue_id"] == "kitchen"
    assert kwargs["media_types"] == [MediaType.PLAYLIST]
    assert kwargs["played_after_timestamp"] > 0
