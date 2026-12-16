"""youtube-helper-mcp — an MCP server for YouTube.

Fetches video metadata and transcripts, searches videos, reads channels, and
reads and exports playlists. With an optional Google sign-in (see oauth.py) it
also reads your private playlists and creates and edits playlists.

Reading public data needs a YouTube Data API v3 key in the YOUTUBE_API_KEY
environment variable, or the Google sign-in. get_transcript needs neither.
"""
import functools
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from youtube_transcript_api import YouTubeTranscriptApi

from . import oauth

mcp = MCPServer(
    "youtube-helper",
    instructions=(
        "Reads YouTube data. Use get_transcript to summarize a video, "
        "get_channel_uploads (cheap) rather than search_videos (costs 100 of "
        "the 10,000 daily API quota units) to see what a channel posted, and "
        "get_playlist_items / export_playlist for playlists. If the user has "
        "signed in to Google (check with sign_in_status), their own private "
        "playlists are readable and can be named by title, and the playlist "
        "editing tools work; each edit costs 50 quota units. Watch Later is "
        "never reachable."
    ),
)

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, openWorldHint=True)
DESTROY = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


def tool(**options: Any):
    """Register an MCP tool whose errors reach the client with their message.

    mcp 2.x hides the text of any exception that isn't a ToolError, and this
    server's errors ("quotaExceeded", "no public playlist found...") are
    exactly what the caller needs to see, so re-raise them as ToolError.
    """

    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            try:
                return fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as exc:
                raise ToolError(f"{type(exc).__name__}: {exc}") from exc

        return mcp.tool(**options)(wrapper)

    return decorate

YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY")
API_BASE = "https://www.googleapis.com/youtube/v3"

_VIDEO_ID_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/|embed/|v/))([A-Za-z0-9_-]{11})"
)
_CHANNEL_ID_RE = re.compile(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})")
_HANDLE_RE = re.compile(r"(?:^|youtube\.com/)(@[A-Za-z0-9_.-]+)")
_LEGACY_CHANNEL_RE = re.compile(r"youtube\.com/(?:c|user)/([A-Za-z0-9_.-]+)")
_PLAYLIST_ID_RE = re.compile(r"[?&]list=([A-Za-z0-9_-]+)")

def _export_dir() -> Path:
    """Where export_playlist writes. Set YOUTUBE_EXPORT_DIR to override.

    Not next to this file: once installed, the package lives inside uv's cache,
    which is hidden and gets wiped on reinstall.
    """
    override = os.environ.get("YOUTUBE_EXPORT_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / "youtube-helper-mcp" / "playlists"

# Playlists an API key can never read, however public the account looks.
_PRIVATE_PLAYLIST_IDS = {
    "WL": "Watch Later",
    "LL": "Liked videos",
    "LM": "Liked music",
}


def _error_detail(response: requests.Response) -> str:
    # Surface Google's own reason ("quotaExceeded", "keyInvalid", ...) rather
    # than a bare 403, since those are the failures the user has to act on.
    try:
        error = response.json()["error"]
        reason = error["errors"][0].get("reason", "")
        return f"{error.get('message', '')} (reason: {reason})"
    except (ValueError, KeyError, IndexError, TypeError):
        return response.text[:300]


def _request(
    method: str,
    endpoint: str,
    params: Optional[dict] = None,
    body: Optional[dict] = None,
    signed_in: bool = False,
) -> dict:
    """Call a YouTube Data API v3 endpoint.

    Uses the Google sign-in when there is one, otherwise the API key. Pass
    signed_in=True for calls that only work with the sign-in (anything that
    writes, or asks for "mine").
    """
    params = dict(params or {})
    headers = {}
    token = None
    try:
        token = oauth.access_token()
    except oauth.NotSignedIn:
        # A broken sign-in must not take the public, key-only tools down with it.
        if signed_in or not YOUTUBE_API_KEY:
            if signed_in or oauth.creds_path().exists():
                raise
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif YOUTUBE_API_KEY:
        params["key"] = YOUTUBE_API_KEY
    else:
        raise RuntimeError(
            "YOUTUBE_API_KEY is not set, so only get_transcript works. Getting a "
            "free key takes about five minutes; step-by-step instructions: "
            "https://github.com/talldean/youtube-helper-mcp#getting-a-youtube-api-key"
        )

    # playlistItems writes intermittently fail with 409 or 5xx (a long-standing
    # YouTube API quirk), so retry those a few times with a growing pause.
    for attempt in range(4):
        response = requests.request(
            method, f"{API_BASE}/{endpoint}", params=params, json=body, headers=headers, timeout=20
        )
        if response.ok:
            return response.json() if response.content else {}
        retryable = method != "GET" and response.status_code in (409, 500, 503)
        if not retryable or attempt == 3:
            break
        time.sleep(2 ** (attempt + 1))
    raise RuntimeError(f"YouTube API error {response.status_code}: {_error_detail(response)}")


def _api_get(endpoint: str, **params) -> dict:
    """GET a YouTube Data API v3 endpoint."""
    return _request("GET", endpoint, params)


def extract_video_id(video_url_or_id: str) -> str:
    video_url_or_id = video_url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_url_or_id):
        return video_url_or_id
    match = _VIDEO_ID_RE.search(video_url_or_id)
    if not match:
        raise ValueError(f"Could not extract a YouTube video ID from: {video_url_or_id}")
    return match.group(1)


def resolve_channel_id(channel: str) -> str:
    """Turn a channel ID, @handle, channel URL, or plain channel name into a UC... ID."""
    channel = channel.strip()

    if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel):
        return channel

    match = _CHANNEL_ID_RE.search(channel)
    if match:
        return match.group(1)

    match = _HANDLE_RE.search(channel)
    if match:
        items = _api_get("channels", part="id", forHandle=match.group(1)).get("items", [])
        if items:
            return items[0]["id"]

    match = _LEGACY_CHANNEL_RE.search(channel)
    if match:
        items = _api_get("channels", part="id", forUsername=match.group(1)).get("items", [])
        if items:
            return items[0]["id"]
        channel = match.group(1)

    # Last resort: treat it as a name and take the best search hit.
    items = _api_get(
        "search", part="snippet", q=channel, type="channel", maxResults=1
    ).get("items", [])
    if not items:
        raise ValueError(f"Could not find a YouTube channel for: {channel}")
    return items[0]["snippet"]["channelId"]


def _video_details(video_ids: list[str]) -> dict:
    """Fetch duration/view counts for up to 50 video IDs, keyed by video ID."""
    if not video_ids:
        return {}
    items = _api_get(
        "videos", part="contentDetails,statistics", id=",".join(video_ids)
    ).get("items", [])
    return {
        item["id"]: {
            "duration": parse_iso8601_duration(
                item.get("contentDetails", {}).get("duration", "")
            ),
            "view_count": item.get("statistics", {}).get("viewCount"),
            "like_count": item.get("statistics", {}).get("likeCount"),
        }
        for item in items
    }


def parse_iso8601_duration(duration: str) -> str:
    # Days must be captured and folded into hours — a multi-day livestream VOD
    # like "P2DT5S" otherwise formats as "5s". Durations with no time component
    # at all ("P0D", which YouTube returns for live/upcoming streams) aren't real
    # runtimes, so they pass through unchanged rather than becoming "0s".
    match = re.fullmatch(
        r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration
    )
    if not match:
        return duration
    days, hours, minutes, seconds = (int(g) if g else 0 for g in match.groups())
    hours += days * 24
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes or hours:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


@tool(annotations=READ)
def get_video_metadata(video_url: str) -> dict:
    """Fetch title, channel, description, duration, publish date, and view/like counts
    for a YouTube video via the YouTube Data API.

    Args:
        video_url: A YouTube video URL (or bare 11-character video ID).
    """
    video_id = extract_video_id(video_url)
    items = _api_get(
        "videos", part="snippet,contentDetails,statistics", id=video_id
    ).get("items", [])
    if not items:
        raise ValueError(f"No video found for ID: {video_id}")

    item = items[0]
    snippet = item["snippet"]
    stats = item.get("statistics", {})
    content = item.get("contentDetails", {})

    return {
        "video_id": video_id,
        "title": snippet.get("title"),
        "channel": snippet.get("channelTitle"),
        "published_at": snippet.get("publishedAt"),
        "description": snippet.get("description"),
        "tags": snippet.get("tags", []),
        "duration": parse_iso8601_duration(content.get("duration", "")),
        "view_count": stats.get("viewCount"),
        "like_count": stats.get("likeCount"),
        "comment_count": stats.get("commentCount"),
        "url": f"https://www.youtube.com/watch?v={video_id}",
    }


@tool(annotations=READ)
def search_videos(
    query: str,
    max_results: int = 10,
    order: str = "relevance",
    channel: Optional[str] = None,
    published_after: Optional[str] = None,
) -> list[dict]:
    """Search YouTube for videos matching a query.

    Note: each call costs 100 units of the 10,000/day default API quota, so
    prefer a few well-chosen searches over many broad ones.

    Args:
        query: Search terms.
        max_results: How many videos to return, 1-50. Defaults to 10.
        order: One of "relevance", "date", "viewCount", "rating", "title".
        channel: Optional channel ID, @handle, URL, or name to restrict the search to.
        published_after: Optional RFC3339 timestamp, e.g. "2026-01-01T00:00:00Z";
            only videos published after this are returned.
    """
    max_results = max(1, min(int(max_results), 50))
    allowed_orders = {"relevance", "date", "viewCount", "rating", "title"}
    if order not in allowed_orders:
        raise ValueError(f"order must be one of {sorted(allowed_orders)}, got: {order}")

    params = {
        "part": "snippet",
        "q": query,
        "type": "video",
        "order": order,
        "maxResults": max_results,
    }
    if channel:
        params["channelId"] = resolve_channel_id(channel)
    if published_after:
        params["publishedAfter"] = published_after

    items = _api_get("search", **params).get("items", [])
    results = [
        {
            "video_id": item["id"]["videoId"],
            "title": item["snippet"]["title"],
            "channel": item["snippet"]["channelTitle"],
            "channel_id": item["snippet"]["channelId"],
            "published_at": item["snippet"]["publishedAt"],
            "description": item["snippet"]["description"],
            "url": f"https://www.youtube.com/watch?v={item['id']['videoId']}",
        }
        for item in items
    ]

    # search.list omits duration and view counts; one extra videos.list call
    # (1 quota unit) fills them in for the whole page.
    details = _video_details([r["video_id"] for r in results])
    for result in results:
        result.update(details.get(result["video_id"], {}))
    return results


@tool(annotations=READ)
def get_channel_info(channel: str) -> dict:
    """Look up a YouTube channel's title, description, and subscriber/video counts.

    Args:
        channel: A channel ID (UC...), @handle, channel URL, or plain channel name.
    """
    channel_id = resolve_channel_id(channel)
    items = _api_get(
        "channels", part="snippet,statistics,contentDetails", id=channel_id
    ).get("items", [])
    if not items:
        raise ValueError(f"No channel found for ID: {channel_id}")

    item = items[0]
    snippet = item["snippet"]
    stats = item.get("statistics", {})
    return {
        "channel_id": channel_id,
        "title": snippet.get("title"),
        "handle": snippet.get("customUrl"),
        "description": snippet.get("description"),
        "published_at": snippet.get("publishedAt"),
        "country": snippet.get("country"),
        "subscriber_count": stats.get("subscriberCount"),
        "video_count": stats.get("videoCount"),
        "view_count": stats.get("viewCount"),
        "uploads_playlist_id": item["contentDetails"]["relatedPlaylists"]["uploads"],
        "url": f"https://www.youtube.com/channel/{channel_id}",
    }


# YouTube's list of "my playlists" lags a few seconds behind a create, rename or
# delete. Remember this process's own recent changes so the next call can find
# a playlist that was only just made.
_recent_playlists: dict[str, tuple[float, Optional[dict]]] = {}
_RECENT_SECONDS = 120


def _remember_playlist(playlist_id: str, item: Optional[dict]) -> None:
    """Record a playlist this process just created/changed (item) or deleted (None)."""
    _recent_playlists[playlist_id] = (time.time(), item)


def _my_playlists() -> list[dict]:
    """Every playlist in the signed-in account (needs the Google sign-in)."""
    items: list[dict] = []
    page_token = None
    while True:
        params = {"part": "snippet,contentDetails,status", "mine": "true", "maxResults": 50}
        if page_token:
            params["pageToken"] = page_token
        page = _request("GET", "playlists", params, signed_in=True)
        items.extend(page.get("items", []))
        page_token = page.get("nextPageToken")
        if not page_token:
            break

    for playlist_id, (when, item) in list(_recent_playlists.items()):
        if time.time() - when > _RECENT_SECONDS:
            del _recent_playlists[playlist_id]
            continue
        items = [existing for existing in items if existing["id"] != playlist_id]
        if item is not None:
            items.insert(0, item)
    return items


def _my_playlist_by_title(title: str) -> Optional[str]:
    """ID of the signed-in account's playlist with this title, if exactly one fits."""
    wanted = title.strip().casefold()
    playlists = _my_playlists()
    exact = [p for p in playlists if p["snippet"]["title"].strip().casefold() == wanted]
    if len(exact) == 1:
        return exact[0]["id"]
    if len(exact) > 1:
        raise ValueError(
            f"{len(exact)} of your playlists are titled {title!r}. Use the playlist's URL or ID."
        )
    partial = [p for p in playlists if wanted in p["snippet"]["title"].casefold()]
    if len(partial) == 1:
        return partial[0]["id"]
    return None


def extract_playlist_id(playlist: str) -> str:
    """Turn a playlist URL, a bare playlist ID, or (when signed in to Google)
    the title of one of your own playlists into a playlist ID."""
    value = playlist.strip()
    signed_in = oauth.is_signed_in()

    match = _PLAYLIST_ID_RE.search(value)
    if match:
        value = match.group(1)
    else:
        looks_like_id = bool(re.fullmatch(r"[A-Za-z0-9_-]{2,}", value)) and not value.startswith("http")
        if signed_in and not value.startswith("http"):
            # A title wins over an ID: "sleep" is far more likely your playlist's
            # name than a playlist ID.
            found = _my_playlist_by_title(value)
            if found:
                return found
        if not looks_like_id:
            hint = (
                " It also matches none of your own playlists' titles."
                if signed_in
                else " (Naming one of your own playlists by title needs the Google sign-in.)"
            )
            raise ValueError(f"Could not find a YouTube playlist from: {playlist}.{hint}")

    if value == "WL":
        raise ValueError(
            "Watch Later (WL) cannot be read or changed through the YouTube Data "
            "API at all, even when signed in."
        )
    if value in _PRIVATE_PLAYLIST_IDS and not signed_in:
        raise ValueError(
            f"{_PRIVATE_PLAYLIST_IDS[value]} ({value}) is a private, per-account "
            "playlist that an API key cannot read. It needs the Google sign-in: "
            "run `youtube-helper-mcp-authorize` once in a terminal."
        )
    return value


def _playlist_meta(playlist_id: str) -> dict:
    """Fetch a playlist's title, owner, and item count."""
    items = _api_get(
        "playlists", part="snippet,contentDetails", id=playlist_id
    ).get("items", [])
    if not items:
        if oauth.is_signed_in():
            raise ValueError(
                f"No playlist found for ID: {playlist_id}. It may be deleted, or "
                "private in an account other than the one signed in."
            )
        raise ValueError(
            f"No public playlist found for ID: {playlist_id}. It may be private "
            "or deleted — an API key can only read public playlists. Your own "
            "private playlists need the Google sign-in (`youtube-helper-mcp-authorize`)."
        )
    item = items[0]
    return {
        "playlist_id": playlist_id,
        "title": item["snippet"].get("title"),
        "channel": item["snippet"].get("channelTitle"),
        "description": item["snippet"].get("description"),
        "published_at": item["snippet"].get("publishedAt"),
        "item_count": item.get("contentDetails", {}).get("itemCount"),
        "playlist_url": f"https://www.youtube.com/playlist?list={playlist_id}",
    }


_TOPIC_SUFFIX = " - Topic"


def _resolve_artist(
    title: Optional[str], channel: Optional[str], description: Optional[str]
) -> Optional[str]:
    """Best artist name for a track owned by an auto-generated "X - Topic" channel.

    YouTube Music's art tracks report their owner as e.g. "Ttrruuces - Topic" —
    a suffix nobody wants, often with the wrong casing. The auto-generated
    description carries the real credit on a "Track · Artist · Feature" line, so
    prefer that; fall back to stripping the suffix. Non-Topic channels are
    returned untouched.
    """
    if not channel or not channel.endswith(_TOPIC_SUFFIX):
        return channel

    stripped = channel[: -len(_TOPIC_SUFFIX)]
    if title and description:
        for line in description.splitlines()[:8]:
            if " · " not in line:
                continue
            parts = [part.strip() for part in line.split(" · ")]
            # Only trust the line if it really is this track's credit line —
            # descriptions contain other "·" text (label, publisher) too.
            if len(parts) >= 2 and parts[0].casefold() == title.strip().casefold():
                return parts[1]
    return stripped


def _playlist_items(playlist_id: str, max_results: int) -> list[dict]:
    """Page through a playlist, returning up to max_results videos in playlist order."""
    videos: list[dict] = []
    page_token = None

    while len(videos) < max_results:
        params = {
            "part": "id,snippet,contentDetails",
            "playlistId": playlist_id,
            "maxResults": min(50, max_results - len(videos)),
        }
        if page_token:
            params["pageToken"] = page_token

        page = _api_get("playlistItems", **params)
        for item in page.get("items", []):
            snippet = item["snippet"]
            video_id = item["contentDetails"]["videoId"]
            raw_channel = snippet.get("videoOwnerChannelTitle")
            artist = _resolve_artist(
                snippet.get("title"), raw_channel, snippet.get("description")
            )
            entry = {
                "position": len(videos) + 1,
                "video_id": video_id,
                "title": snippet.get("title"),
                "channel": artist,
                "published_at": item["contentDetails"].get("videoPublishedAt"),
                "description": snippet.get("description"),
                "url": f"https://www.youtube.com/watch?v={video_id}",
            }
            if artist != raw_channel:
                entry["channel_raw"] = raw_channel
            entry["_item_id"] = item["id"]  # internal; stripped before returning
            videos.append(entry)

        page_token = page.get("nextPageToken")
        if not page_token:
            break

    return videos


def _public(videos: list[dict]) -> list[dict]:
    """Drop internal fields before a track list goes back to the client."""
    return [{k: v for k, v in video.items() if not k.startswith("_")} for video in videos]


def _count_unavailable(videos: list[dict]) -> int:
    """Count deleted/private entries, which keep their slot but carry no real title."""
    return sum(
        1
        for v in videos
        if v["title"] in ("Deleted video", "Private video") or not v["channel"]
    )


@tool(annotations=READ)
def get_channel_uploads(channel: str, max_results: int = 10) -> list[dict]:
    """List a channel's most recent uploads, newest first.

    Cheaper than search_videos (a few quota units vs. 100), so prefer this when
    you just want what a channel posted recently.

    Args:
        channel: A channel ID (UC...), @handle, channel URL, or plain channel name.
        max_results: How many videos to return, 1-200. Defaults to 10.
    """
    max_results = max(1, min(int(max_results), 200))
    uploads_playlist_id = get_channel_info(channel)["uploads_playlist_id"]
    videos = _public(_playlist_items(uploads_playlist_id, max_results))

    # Enrich the first page's worth with duration/views; beyond 50 it isn't
    # worth the extra round trips.
    details = _video_details([v["video_id"] for v in videos[:50]])
    for video in videos:
        video.update(details.get(video["video_id"], {}))
    return videos


@tool(annotations=READ)
def get_playlist_items(playlist: str, max_results: int = 100) -> dict:
    """List the videos in a YouTube playlist, in playlist order.

    Public playlists always work. When signed in to Google, your own private
    playlists and Liked videos work too, and you can name one of your
    playlists by its title.

    Args:
        playlist: A playlist URL (anything with `list=`), a bare playlist ID,
            or the title of one of your own playlists.
        max_results: How many videos to return, 1-5000. Defaults to 100.
    """
    max_results = max(1, min(int(max_results), 5000))
    playlist_id = extract_playlist_id(playlist)
    meta = _playlist_meta(playlist_id)
    videos = _public(_playlist_items(playlist_id, max_results))

    # Enrich the first page's worth with duration/views; beyond 50 it isn't
    # worth the extra round trips.
    details = _video_details([v["video_id"] for v in videos[:50]])
    for video in videos:
        video.update(details.get(video["video_id"], {}))

    return {
        **meta,
        "returned_count": len(videos),
        "unavailable_count": _count_unavailable(videos),
        "videos": videos,
    }


def _write_playlist_export(meta: dict, videos: list[dict]) -> dict:
    """Write <slug>.json and <slug>.md for a playlist. Returns file paths."""
    title = meta["title"] or "playlist"
    tracks = [
        {
            "position": v["position"],
            "title": v["title"],
            "channel": v["channel"],
            "video_id": v["video_id"],
            "url": v["url"],
        }
        for v in videos
    ]
    data = {
        "playlist": title,
        "playlist_id": meta["playlist_id"],
        "playlist_url": meta["playlist_url"],
        "track_count": len(tracks),
        "tracks": tracks,
    }

    export_dir = _export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "playlist"

    # Don't clobber a same-titled export of a *different* playlist — the slug
    # comes from the title, and titles collide easily ("Favorites", "Workout").
    json_path = export_dir / f"{slug}.json"
    if json_path.exists():
        try:
            existing_id = json.loads(json_path.read_text()).get("playlist_id")
        except (ValueError, OSError):
            existing_id = None
        if existing_id and existing_id != meta["playlist_id"]:
            slug = f"{slug}-{meta['playlist_id']}"
            json_path = export_dir / f"{slug}.json"

    json_path.write_text(json.dumps(data, indent=2))

    md_lines = [
        f"# {title}",
        "",
        f"{len(tracks)} tracks · [Open playlist]({meta['playlist_url']})",
        "",
    ]
    for track in tracks:
        channel = f" — {track['channel']}" if track["channel"] else ""
        md_lines.append(f"{track['position']}. [{track['title']}]({track['url']}){channel}")
    md_path = export_dir / f"{slug}.md"
    md_path.write_text("\n".join(md_lines) + "\n")

    return {"json": str(json_path), "markdown": str(md_path)}


@tool()
def export_playlist(playlist: str, max_results: int = 500) -> dict:
    """Export a playlist's track list — positions, titles, channels, video
    IDs and URLs — to <slug>.json and <slug>.md files, so other Claude sessions
    and tools can read it. Files go to ~/youtube-helper-mcp/playlists/ unless the
    YOUTUBE_EXPORT_DIR environment variable names another folder. Returns the
    file paths and the track list. Private playlists of your own need the
    Google sign-in.

    Args:
        playlist: A playlist URL (anything with `list=`), a bare playlist ID,
            or the title of one of your own playlists.
        max_results: Maximum tracks to export, 1-5000. Defaults to 500.
    """
    max_results = max(1, min(int(max_results), 5000))
    playlist_id = extract_playlist_id(playlist)
    meta = _playlist_meta(playlist_id)
    videos = _playlist_items(playlist_id, max_results)
    paths = _write_playlist_export(meta, videos)

    return {
        "playlist": meta["title"],
        "playlist_id": playlist_id,
        "playlist_url": meta["playlist_url"],
        "track_count": len(videos),
        "total_in_playlist": meta["item_count"],
        "unavailable_count": _count_unavailable(videos),
        "json": paths["json"],
        "markdown": paths["markdown"],
        "tracks": json.loads(Path(paths["json"]).read_text())["tracks"],
    }


# --------------------------------------------------------------------------- #
# Your own playlists (these need the Google sign-in)
# --------------------------------------------------------------------------- #

_PRIVACY = ("private", "unlisted", "public")


def _playlist_summary(item: dict) -> dict:
    return {
        "playlist_id": item["id"],
        "title": item["snippet"].get("title"),
        "description": item["snippet"].get("description"),
        "privacy": item.get("status", {}).get("privacyStatus"),
        "item_count": item.get("contentDetails", {}).get("itemCount"),
        "playlist_url": f"https://www.youtube.com/playlist?list={item['id']}",
    }


def _own_playlist(playlist: str) -> dict:
    """The signed-in account's playlist named by URL, ID or title."""
    playlist_id = extract_playlist_id(playlist)
    for item in _my_playlists():
        if item["id"] == playlist_id:
            return item
    raise ValueError(
        f"{playlist!r} is not one of your own playlists, so it cannot be edited. "
        "list_my_playlists shows the ones that can."
    )


def _settle(playlist_id: str, check) -> bool:
    """Wait for an edit to show up when the playlist is read back.

    YouTube answers reads from servers that lag a few seconds behind a write,
    and an edit made against a stale list lands on the wrong entry. Wait until
    two reads in a row show the change, for at most ~12 seconds.
    """
    agreed = 0
    for _ in range(12):
        try:
            agreed = agreed + 1 if check(_playlist_items(playlist_id, 5000)) else 0
        except Exception:
            agreed = 0
        if agreed >= 2:
            return True
        time.sleep(1)
    return False


@tool(annotations=READ)
def sign_in_status() -> dict:
    """Report whether this server is signed in to a Google account, which the
    playlist editing tools and private playlists need, and how to sign in."""
    path = str(oauth.creds_path())
    how = (
        "Run `youtube-helper-mcp-authorize` once in a terminal, then restart Claude. "
        f"Instructions: {oauth.SETUP_URL}"
    )
    if not oauth.is_signed_in():
        return {"signed_in": False, "sign_in_file": path, "how_to_sign_in": how}
    try:
        items = _request(
            "GET", "channels", {"part": "snippet", "mine": "true"}, signed_in=True
        ).get("items", [])
    except Exception as exc:
        return {"signed_in": False, "sign_in_file": path, "problem": str(exc), "how_to_sign_in": how}
    channel = items[0]["snippet"].get("title") if items else None
    return {"signed_in": True, "account_channel": channel, "sign_in_file": path}


@tool(annotations=READ)
def list_my_playlists() -> list[dict]:
    """List every playlist in your YouTube account, private ones included.
    YouTube Music playlists are the same playlists. Needs the Google sign-in."""
    return [_playlist_summary(item) for item in _my_playlists()]


@tool(annotations=WRITE)
def create_playlist(title: str, description: str = "", privacy: str = "private") -> dict:
    """Create a new playlist in your YouTube account. Needs the Google sign-in.

    Args:
        title: The playlist's name.
        description: Optional description.
        privacy: "private" (default), "unlisted" or "public".
    """
    if privacy not in _PRIVACY:
        raise ValueError(f"privacy must be one of {list(_PRIVACY)}")
    if not title.strip():
        raise ValueError("title is empty")
    item = _request(
        "POST",
        "playlists",
        {"part": "snippet,status,contentDetails"},
        {"snippet": {"title": title.strip(), "description": description},
         "status": {"privacyStatus": privacy}},
        signed_in=True,
    )
    _remember_playlist(item["id"], item)
    return _playlist_summary(item)


@tool(annotations=WRITE)
def update_playlist(
    playlist: str,
    title: Optional[str] = None,
    description: Optional[str] = None,
    privacy: Optional[str] = None,
) -> dict:
    """Rename one of your playlists, or change its description or privacy.
    Leave a setting out to keep it. Needs the Google sign-in.

    Args:
        playlist: The playlist's URL, ID or title.
        title: New name.
        description: New description.
        privacy: "private", "unlisted" or "public".
    """
    if privacy is not None and privacy not in _PRIVACY:
        raise ValueError(f"privacy must be one of {list(_PRIVACY)}")
    current = _own_playlist(playlist)
    snippet = current["snippet"]
    item = _request(
        "PUT",
        "playlists",
        {"part": "snippet,status,contentDetails"},
        {
            "id": current["id"],
            "snippet": {
                "title": (title if title is not None else snippet.get("title", "")).strip(),
                "description": description if description is not None else snippet.get("description", ""),
            },
            "status": {"privacyStatus": privacy or current.get("status", {}).get("privacyStatus", "private")},
        },
        signed_in=True,
    )
    _remember_playlist(item["id"], item)
    return _playlist_summary(item)


@tool(annotations=DESTROY)
def delete_playlist(playlist: str) -> dict:
    """Permanently delete one of your playlists. This cannot be undone. The
    playlist must be named by its exact title, its URL or its ID. Needs the
    Google sign-in.
    """
    current = _own_playlist(playlist)
    named_exactly = playlist.strip().casefold() == current["snippet"]["title"].strip().casefold()
    if not named_exactly and current["id"] not in playlist:
        raise ValueError(
            f"To delete, give the exact title ({current['snippet']['title']!r}), the URL or the ID."
        )
    _request("DELETE", "playlists", {"id": current["id"]}, signed_in=True)
    _remember_playlist(current["id"], None)
    return {"deleted": _playlist_summary(current)}


@tool(annotations=WRITE)
def add_to_playlist(
    playlist: str,
    videos: list[str],
    position: Optional[int] = None,
    skip_duplicates: bool = True,
) -> dict:
    """Add videos (songs, on YouTube Music) to one of your playlists. Needs the
    Google sign-in. Each video added costs 50 of the 10,000 daily quota units.

    Args:
        playlist: The playlist's URL, ID or title.
        videos: Video URLs or IDs, in the order to add them. YouTube Music
            links work.
        position: Where the first one goes, numbered from 1. Defaults to the end.
        skip_duplicates: Leave out videos the playlist already has. Default true.
    """
    current = _own_playlist(playlist)
    video_ids = [extract_video_id(v) for v in videos]
    if not video_ids:
        raise ValueError("videos is empty")
    existing = _playlist_items(current["id"], 5000)
    if position is not None and not 1 <= position <= len(existing) + 1:
        raise ValueError(f"position must be between 1 and {len(existing) + 1}")
    have = {v["video_id"] for v in existing}

    added, skipped = [], []
    for video_id in video_ids:
        if skip_duplicates and video_id in have:
            skipped.append(video_id)
            continue
        snippet: dict = {
            "playlistId": current["id"],
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        }
        if position is not None:
            snippet["position"] = position - 1 + len(added)
        item = _request(
            "POST", "playlistItems", {"part": "snippet"}, {"snippet": snippet}, signed_in=True
        )
        have.add(video_id)
        added.append(
            {
                "video_id": video_id,
                "title": item["snippet"].get("title"),
                "position": item["snippet"].get("position", 0) + 1,
            }
        )
    if added:
        wanted = {a["video_id"] for a in added}
        _settle(current["id"], lambda items: wanted <= {v["video_id"] for v in items})
    return {
        "playlist": current["snippet"]["title"],
        "playlist_id": current["id"],
        "added": added,
        "skipped_already_in_playlist": skipped,
        "item_count": len(existing) + len(added),
    }


@tool(annotations=DESTROY)
def remove_from_playlist(
    playlist: str,
    positions: Optional[list[int]] = None,
    videos: Optional[list[str]] = None,
) -> dict:
    """Remove entries from one of your playlists, by position, by video, or
    both. Needs the Google sign-in. Each removal costs 50 quota units.

    Args:
        playlist: The playlist's URL, ID or title.
        positions: Positions to remove, numbered from 1 as get_playlist_items shows.
        videos: Video URLs or IDs to remove; every copy in the playlist goes.
    """
    if not positions and not videos:
        raise ValueError("Give positions, videos, or both")
    current = _own_playlist(playlist)
    existing = _playlist_items(current["id"], 5000)
    doomed: dict[str, dict] = {}
    for pos in positions or []:
        if not 1 <= pos <= len(existing):
            raise ValueError(f"Position {pos} is out of range (playlist has {len(existing)} entries)")
        doomed[existing[pos - 1]["_item_id"]] = existing[pos - 1]
    for video in videos or []:
        video_id = extract_video_id(video)
        matches = [v for v in existing if v["video_id"] == video_id]
        if not matches:
            raise ValueError(f"{video} is not in the playlist")
        for match in matches:
            doomed[match["_item_id"]] = match
    for item_id in doomed:
        _request("DELETE", "playlistItems", {"id": item_id}, signed_in=True)
    _settle(current["id"], lambda items: not ({v["_item_id"] for v in items} & set(doomed)))
    return {
        "playlist": current["snippet"]["title"],
        "playlist_id": current["id"],
        "removed": [
            {"position": v["position"], "video_id": v["video_id"], "title": v["title"]}
            for v in sorted(doomed.values(), key=lambda v: v["position"])
        ],
        "item_count": len(existing) - len(doomed),
    }


@tool(annotations=WRITE)
def move_in_playlist(playlist: str, from_position: int, to_position: int) -> dict:
    """Move one entry to a new position in one of your playlists (positions
    numbered from 1). Needs the Google sign-in. Costs 50 quota units.

    Args:
        playlist: The playlist's URL, ID or title.
        from_position: Where the entry is now.
        to_position: Where it should end up.
    """
    current = _own_playlist(playlist)
    existing = _playlist_items(current["id"], 5000)
    for pos in (from_position, to_position):
        if not 1 <= pos <= len(existing):
            raise ValueError(f"Position {pos} is out of range (playlist has {len(existing)} entries)")
    entry = existing[from_position - 1]
    _request(
        "PUT",
        "playlistItems",
        {"part": "snippet"},
        {
            "id": entry["_item_id"],
            "snippet": {
                "playlistId": current["id"],
                "resourceId": {"kind": "youtube#video", "videoId": entry["video_id"]},
                "position": to_position - 1,
            },
        },
        signed_in=True,
    )
    _settle(
        current["id"],
        lambda items: len(items) >= to_position
        and items[to_position - 1]["_item_id"] == entry["_item_id"],
    )
    return {
        "playlist": current["snippet"]["title"],
        "playlist_id": current["id"],
        "moved": {"video_id": entry["video_id"], "title": entry["title"],
                  "from_position": from_position, "to_position": to_position},
    }


def _normalize_segments(fetched) -> list[dict]:
    segments = []
    for s in fetched:
        if isinstance(s, dict):
            segments.append({"text": s["text"], "start": s["start"]})
        else:
            segments.append({"text": s.text, "start": s.start})
    return segments


def _fetch_transcript_segments(video_id: str, languages: list[str]) -> list[dict]:
    # youtube-transcript-api changed from static methods to an instance-based API
    # in v1.0; support both since either may be installed.
    try:
        fetched = YouTubeTranscriptApi().fetch(video_id, languages=languages)
    except AttributeError:
        fetched = YouTubeTranscriptApi.get_transcript(video_id, languages=languages)
    return _normalize_segments(fetched)


def _fetch_any_available_transcript(video_id: str) -> list[dict]:
    try:
        transcript_list = YouTubeTranscriptApi().list(video_id)
    except AttributeError:
        transcript_list = YouTubeTranscriptApi.list_transcripts(video_id)
    first_available = next(iter(transcript_list))
    return _normalize_segments(first_available.fetch())


@tool(annotations=READ)
def get_transcript(
    video_url: str,
    languages: Optional[list[str]] = None,
    include_timestamps: bool = False,
) -> str:
    """Fetch the transcript/captions of a YouTube video as plain text, for summarizing.

    Args:
        video_url: A YouTube video URL (or bare 11-character video ID).
        languages: Preferred transcript language codes in priority order, e.g.
            ["en", "en-US"]. Defaults to English, falling back to any available
            language if no English transcript exists.
        include_timestamps: If True, prefix each line with its start time, e.g. "[00:12]".
    """
    video_id = extract_video_id(video_url)
    preferred = languages or ["en", "en-US"]

    try:
        segments = _fetch_transcript_segments(video_id, preferred)
    except Exception:
        segments = _fetch_any_available_transcript(video_id)

    if not segments:
        raise ValueError(f"No transcript segments found for video: {video_id}")

    if include_timestamps:
        lines = []
        for seg in segments:
            start = int(seg["start"])
            lines.append(f"[{start // 60:02d}:{start % 60:02d}] {seg['text']}")
        return "\n".join(lines)

    return " ".join(seg["text"] for seg in segments)


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
