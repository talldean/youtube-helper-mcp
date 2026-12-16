# youtube-helper-mcp
An MCP to help with things in Youtube, may require a personal API key.

## What it supports

| Area | Tool | What it does |
|---|---|---|
| Single video | `get_video_metadata` | Title, channel, description, tags, duration, view/like/comment counts |
| | `get_transcript` | Captions as plain text, optionally with `[mm:ss]` timestamps, with a language preference (no API key needed) |
| Discovery | `search_videos` | Search by query; can sort by relevance/date/views/rating/title, limit to one channel, or limit by date |
| | `get_channel_info` | Subscriber, video and view counts, handle, country |
| | `get_channel_uploads` | A channel's recent uploads, newest first, up to 200 |
| Playlists | `get_playlist_items` | Any **public** playlist, YouTube Music links included, up to 5000 tracks, with clean artist names (not "X - Topic") |
| | `export_playlist` | Writes the playlist as JSON + Markdown to a `playlists/` folder next to the server |

Videos accept any URL form or a bare ID. Channels accept an ID, `@handle`, URL or name. Playlists accept any URL with `list=`.

**Limits:** public data only (no private playlists, Watch Later, Liked videos or subscriptions). Search stops at 50 results and costs 100 of your 10,000 daily quota units per call. Transcripts only exist where the video has captions.
