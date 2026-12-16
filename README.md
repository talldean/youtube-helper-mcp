# youtube-helper-mcp
An MCP to help with things in Youtube, may require a personal API key.

Claude can't watch video through this server. It reads a video's
**transcript** and **metadata** instead, and can search YouTube, read channels,
and read and export public playlists.

## What it supports

| Area | Tool | What it does |
|---|---|---|
| Single video | `get_video_metadata` | Title, channel, description, tags, duration, view/like/comment counts |
| | `get_transcript` | Captions as plain text, optionally with `[mm:ss]` timestamps, with a language preference (no API key needed) |
| Discovery | `search_videos` | Search by query; can sort by relevance/date/views/rating/title, limit to one channel, or limit by date |
| | `get_channel_info` | Subscriber, video and view counts, handle, country |
| | `get_channel_uploads` | A channel's recent uploads, newest first, up to 200 |
| Playlists | `get_playlist_items` | Any **public** playlist, YouTube Music links included, up to 5000 tracks, with clean artist names (not "X - Topic") |
| | `export_playlist` | Writes the playlist as JSON + Markdown to a folder on your machine (see [Settings](#settings)) |

Videos accept any URL form or a bare ID. Channels accept an ID, `@handle`, URL or name. Playlists accept any URL with `list=`.

**Limits:** public data only (no private playlists, Watch Later, Liked videos or subscriptions). Search stops at 50 results and costs 100 of your 10,000 daily quota units per call. Transcripts only exist where the video has captions.

## Install

Each machine needs three things: [uv](https://docs.astral.sh/uv/), one install
command, and one config entry per Claude app. You don't clone anything or
manage a Python environment.

### 1. Install uv (once per machine)

```bash
brew install uv
```

No Homebrew, or not on a Mac? Use `curl -LsSf https://astral.sh/uv/install.sh | sh`
on macOS/Linux, or see [uv's install page](https://docs.astral.sh/uv/getting-started/installation/)
for Windows.

### 2. Install the server

```bash
uv tool install https://github.com/talldean/youtube-helper-mcp/archive/refs/heads/main.zip
```

This puts a `youtube-helper-mcp` command in uv's tool folder (on macOS/Linux,
`~/.local/bin`). To print the exact path for this machine:

```bash
echo "$(uv tool dir --bin)/youtube-helper-mcp"
```

> **Why a zip link instead of `git+https://…`?** This repo uses git's SHA-256
> format. Git and GitHub handle that fine, but uv's built-in git downloader
> only speaks SHA-1 and fails with "mismatched algorithms". The zip link
> doesn't use git at all.

### 3. Get a YouTube Data API key

Only `get_transcript` works without one.

1. In the [Google Cloud Console](https://console.cloud.google.com/), create or pick a project.
2. **APIs & Services → Library** → enable **YouTube Data API v3**.
3. **APIs & Services → Credentials → Create Credentials → API key**.
4. Restrict the key to the YouTube Data API v3, so a leaked key can't be used for anything else.

The key goes in your Claude config files, never in this repo.

### 4a. Claude Code

Replace `YOUR_KEY` and run:

```bash
claude mcp add youtube-helper -s user -e YOUTUBE_API_KEY=YOUR_KEY -- "$(uv tool dir --bin)/youtube-helper-mcp"
```

Your shell fills in the full path, so this works unchanged on any Mac or
Linux machine. `-s user` makes it available in every project. Check it with
`claude mcp list`, which should show `youtube-helper ... ✔ Connected`.

### 4b. Claude Desktop

Open the config file (**Settings → Developer → Edit Config** in the app, or
directly):

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Add this inside `"mcpServers"` (create that key if the file doesn't have it).
Use the **full path** that step 2 printed: this file doesn't expand `~` or
`$HOME`. Then fully quit and reopen Claude Desktop.

```json
{
  "mcpServers": {
    "youtube-helper": {
      "command": "/Users/YOUR_USERNAME/.local/bin/youtube-helper-mcp",
      "env": {
        "YOUTUBE_API_KEY": "YOUR_KEY"
      }
    }
  }
}
```

On Windows the command is `C:\\Users\\YOUR_USERNAME\\.local\\bin\\youtube-helper-mcp.exe`
(backslashes doubled, because it's JSON).

### Updating

```bash
uv tool upgrade youtube-helper-mcp
```

Then restart Claude Desktop, or start a new Claude Code session. This works
while Claude and other uv-run servers are running.

## Settings

Set these in the same `env` block as the API key (`-e NAME=value` for Claude Code).

| Variable | Default | Purpose |
|---|---|---|
| `YOUTUBE_API_KEY` | — | YouTube Data API v3 key. Required for every tool except `get_transcript`. |
| `YOUTUBE_EXPORT_DIR` | `~/youtube-helper-mcp/playlists` | Where `export_playlist` writes its files. |

## Notes

**API quota.** The default quota is 10,000 units/day. `search_videos` costs
100 per call and everything else costs 1–3, so `get_channel_uploads` is the
cheap way to see what a channel posted. When you run out, tools return a
`quotaExceeded` error. The quota resets at midnight Pacific time.

**Artist names on music playlists.** YouTube Music tracks belong to
auto-generated channels named like `"Ttrruuces - Topic"`. The playlist tools
replace those with the real artist from the track's credit line
(`Track · Artist`), so you get `"TTRRUUCES"`. When there's no usable credit
line, they just remove `" - Topic"`. Only the primary artist is kept.

**Exports.** `export_playlist` writes `<slug>.json` and `<slug>.md`, named
after the playlist title. If a file with that name already holds a *different*
playlist, the playlist ID is added to the name, so nothing gets overwritten.

**Errors.** Tool errors reach Claude with their full message (for example
`quotaExceeded` or "Watch Later is a private playlist"), so it can tell you
what went wrong.

## Run it from a local copy (development)

```bash
git clone https://github.com/talldean/youtube-helper-mcp
cd youtube-helper-mcp
YOUTUBE_API_KEY=YOUR_KEY uvx --from . youtube-helper-mcp
```

It speaks MCP over stdin/stdout, so it sits waiting for input. Press Ctrl-C to stop.

## License

MIT
