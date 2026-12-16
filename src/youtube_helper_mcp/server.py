"""youtube-helper-mcp — an MCP server for reading YouTube.

Fetches video metadata and transcripts, searches videos, reads channels, and
reads and exports public playlists. Everything except get_transcript needs a
YouTube Data API v3 key in the YOUTUBE_API_KEY environment variable.
"""
import functools
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from youtube_transcript_api import YouTubeTranscriptApi

mcp = MCPServer(
    "youtube-helper",
    instructions=(
        "Reads public YouTube data. Use get_transcript to summarize a video, "
        "get_channel_uploads (cheap) rather than search_videos (costs 100 of "
        "the 10,000 daily API quota units) to see what a channel posted, and "
        "get_playlist_items / export_playlist for public playlists. Private "
        "data (Watch Later, Liked videos, private playlists) is not reachable."
    ),
)

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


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


def _api_get(endpoint: str, **params) -> dict:
    """Call a YouTube Data API v3 endpoint, injecting the API key."""
    if not YOUTUBE_API_KEY:
        raise RuntimeError(
            "YOUTUBE_API_KEY is not set, so only get_transcript works. Getting a "
            "free key takes about five minutes; step-by-step instructions: "
            "https://github.com/talldean/youtube-helper-mcp#getting-a-youtube-api-key"
        )

    response = requests.get(
        f"{API_BASE}/{endpoint}",
        params={**params, "key": YOUTUBE_API_KEY},
        timeout=15,
    )
    if not response.ok:
        # Surface Google's own reason ("quotaExceeded", "keyInvalid", ...) rather
        # than a bare 403, since those are the failures the user has to act on.
        try:
            error = response.json()["error"]
            reason = error["errors"][0].get("reason", "")
            detail = f"{error.get('message', '')} (reason: {reason})"
        except (ValueError, KeyError, IndexError):
            detail = response.text[:300]
        raise RuntimeError(f"YouTube API error {response.status_code}: {detail}")
    return response.json()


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


def extract_playlist_id(playlist_url_or_id: str) -> str:
    """Turn a playlist URL or bare playlist ID into a playlist ID."""
    value = playlist_url_or_id.strip()

    match = _PLAYLIST_ID_RE.search(value)
    if match:
        value = match.group(1)
    elif value.startswith("http") or not re.fullmatch(r"[A-Za-z0-9_-]{2,}", value):
        raise ValueError(
            f"Could not extract a YouTube playlist ID from: {playlist_url_or_id}"
        )

    if value in _PRIVATE_PLAYLIST_IDS:
        raise ValueError(
            f"{_PRIVATE_PLAYLIST_IDS[value]} ({value}) is a private, per-account "
            "playlist that the YouTube Data API cannot read with an API key, even "
            "for your own account. Reading it needs OAuth sign-in, which this "
            "server does not do."
        )
    return value


def _playlist_meta(playlist_id: str) -> dict:
    """Fetch a playlist's title, owner, and item count."""
    items = _api_get(
        "playlists", part="snippet,contentDetails", id=playlist_id
    ).get("items", [])
    if not items:
        raise ValueError(
            f"No public playlist found for ID: {playlist_id}. It may be private, "
            "unlisted, or deleted — an API key can only read public playlists."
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
            "part": "snippet,contentDetails",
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
            videos.append(entry)

        page_token = page.get("nextPageToken")
        if not page_token:
            break

    return videos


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
    videos = _playlist_items(uploads_playlist_id, max_results)

    # Enrich the first page's worth with duration/views; beyond 50 it isn't
    # worth the extra round trips.
    details = _video_details([v["video_id"] for v in videos[:50]])
    for video in videos:
        video.update(details.get(video["video_id"], {}))
    return videos


@tool(annotations=READ)
def get_playlist_items(playlist: str, max_results: int = 100) -> dict:
    """List the videos in a public YouTube playlist, in playlist order.

    Args:
        playlist: A playlist URL (anything with `list=`) or a bare playlist ID.
        max_results: How many videos to return, 1-5000. Defaults to 100.
    """
    max_results = max(1, min(int(max_results), 5000))
    playlist_id = extract_playlist_id(playlist)
    meta = _playlist_meta(playlist_id)
    videos = _playlist_items(playlist_id, max_results)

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
    """Export a public playlist's track list — positions, titles, channels, video
    IDs and URLs — to <slug>.json and <slug>.md files, so other Claude sessions
    and tools can read it. Files go to ~/youtube-helper-mcp/playlists/ unless the
    YOUTUBE_EXPORT_DIR environment variable names another folder. Returns the
    file paths and the track list.

    Args:
        playlist: A playlist URL (anything with `list=`) or a bare playlist ID.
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
