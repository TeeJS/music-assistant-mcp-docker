"""Integration tests for ma_discover (read-only, nothing is played)."""

import pytest
from mcp.server.mcpserver import MCPServer
from music_assistant_client import MusicAssistantClient

from music_assistant_mcp.tools import discover


@pytest.fixture
def mcp(client: MusicAssistantClient) -> MCPServer:
    async def get_client() -> MusicAssistantClient:
        return client

    server = MCPServer("test")
    discover.register_tools(server, get_client)
    return server


async def call(mcp: MCPServer, **params) -> dict:
    res = await mcp.call_tool("ma_discover", {"params": params})
    return getattr(res, "structured_content", None) or res[1]


@pytest.fixture
async def artist_uri(client: MusicAssistantClient) -> str:
    artists = await client.music.get_library_artists(
        limit=1, order_by="play_count_desc"
    )
    if not artists:
        pytest.skip("No library artists")
    return artists[0].uri


async def test_artist_discovery(mcp: MCPServer, artist_uri: str):
    top = await call(mcp, action="top_tracks", artist=artist_uri, limit=5)
    assert top["ok"] and top["source"]["uri"] == artist_uri
    assert all(i["media_type"] == "track" and i["uri"] for i in top["items"])

    similar = await call(mcp, action="similar_artists", artist=artist_uri, limit=5)
    assert similar["ok"]
    assert all(i["media_type"] == "artist" for i in similar["items"])
    assert len(similar["items"]) <= 5


async def test_genre_discovery(mcp: MCPServer):
    genres = await call(mcp, action="genres", limit=100)
    if not genres["items"]:
        pytest.skip("No genres in the library")
    genre = genres["items"][0]
    assert genre["uri"].startswith("library://genre/")

    by_uri = await call(mcp, action="genre_tracks", genre=genre["uri"], limit=3)
    by_name = await call(mcp, action="genre_tracks", genre=genre["name"], limit=3)
    assert by_uri["source"]["name"] == by_name["source"]["name"] == genre["name"]
    assert by_uri["items"] == by_name["items"]
    assert len(by_uri["items"]) <= 3


async def test_recent(mcp: MCPServer):
    added = await call(mcp, action="recently_added", limit=3)
    assert added["ok"] and len(added["items"]) <= 3
    played = await call(
        mcp, action="recently_played", media_types=["track", "album"], limit=5
    )
    assert played["ok"]
    assert {i["media_type"] for i in played["items"]} <= {"track", "album"}
