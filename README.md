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

## Quick install

Works on macOS, Linux and Windows, for both Claude Code and Claude Desktop.
Details for each step are under [Install](#install).

1. **Install uv:** `brew install uv` (or see [uv's installer](https://docs.astral.sh/uv/getting-started/installation/)).
2. **Install the server:**
   `uv tool install https://github.com/talldean/youtube-helper-mcp/archive/refs/heads/main.zip`
3. **Get a free YouTube API key** (about five minutes): [Getting a YouTube API key](#getting-a-youtube-api-key).
   You can skip this at first; `get_transcript` works without one.
4. **Add it to Claude:**
   - Claude Code: `claude mcp add youtube-helper -s user -e YOUTUBE_API_KEY=YOUR_KEY -- "$(uv tool dir --bin)/youtube-helper-mcp"`
   - Claude Desktop: add the JSON entry in [4b. Claude Desktop](#4b-claude-desktop), then restart the app.
5. **Check it:** `claude mcp list` shows `youtube-helper ... ✔ Connected`.

To update later: `uv tool upgrade youtube-helper-mcp`, then restart Claude.

### For AI agents installing this

- Run steps 1–2 and 4–5 yourself. Ask the user for the API key, or walk them
  through [getting one](#getting-a-youtube-api-key); you can't create one for them.
  If they don't have one yet, install without it (leave out `-e YOUTUBE_API_KEY=…`)
  and add it later.
- The key goes only in the user's Claude config. Never write it into this
  repo, a commit, or a file you create.
- Use `uv tool install` from the zip URL above, not `uvx --from git+https://…`.
  That form fails on this repo (see the note in [Install](#2-install-the-server)).
- Claude Desktop's config needs an absolute path. Get it from
  `echo "$(uv tool dir --bin)/youtube-helper-mcp"` and don't use `~` or `$HOME`.
  Editing it takes effect only after the user fully quits and reopens the app.
- To confirm it works, call `get_transcript` on `dQw4w9WgXcQ` (no key needed),
  then `get_video_metadata` on the same ID (needs the key).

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

Only `get_transcript` works without one. It's free and takes about five
minutes; follow [Getting a YouTube API key](#getting-a-youtube-api-key) below.
You can do this step later and add the key to your config then.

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

## Getting a YouTube API key

The key lets this server use Google's **YouTube Data API v3**. Everything here
is free: you need a Google account, but no credit card or billing setup. You
get 10,000 quota units a day, which covers about 100 searches or thousands of
other calls.

### 1. Open Google Cloud and make a project

Go to the [Google Cloud Console](https://console.cloud.google.com/) and sign in
with any Google account. The first time, Google asks you to pick a country and
accept its terms.

Google keeps API keys inside **projects**, which are just folders. Use the
project picker at the top of the page → **New project**, name it something like
`youtube-helper`, and click **Create**. Make sure the new project is selected in
the picker before you go on.

### 2. Turn on the YouTube Data API

Open the [YouTube Data API v3 page](https://console.cloud.google.com/apis/library/youtube.googleapis.com)
and click **Enable**. If this step is skipped, every call fails with an
"API has not been used in project … or it is disabled" error.

### 3. Create the key

Open [Credentials](https://console.cloud.google.com/apis/credentials) →
**Create credentials** → **API key**. Google shows a long string starting
with `AIza`. That's your key. Copy it.

### 4. Restrict the key (recommended)

On the Credentials page, click the key's name. Under **API restrictions**,
choose **Restrict key**, tick **YouTube Data API v3**, and **Save**. Then a key
that leaks can only read public YouTube data and can't be used for any other
Google service.

Leave **Application restrictions** at **None**. The other options (websites,
IP addresses, apps) block a server running on your own computer.

### 5. Test it (optional)

Replace `YOUR_KEY` and run:

```bash
curl -s "https://www.googleapis.com/youtube/v3/videos?part=snippet&id=dQw4w9WgXcQ&key=YOUR_KEY" | head -c 300
```

A working key prints JSON that includes `"title": "Rick Astley - Never Gonna Give You Up…`.
New keys can take a minute or two to start working.

### 6. Add it to Claude

Put the key in your Claude config as shown in [4a](#4a-claude-code) or
[4b](#4b-claude-desktop). If you already added the server without a key, in
Claude Code run `claude mcp remove youtube-helper -s user` and add it again
with `-e YOUTUBE_API_KEY=…`. In Claude Desktop, add the `env` block and restart.

**Keep the key private.** It goes in your Claude config files only. Don't
paste it into a repo, an issue, or a shared document. If it leaks, delete it on
the Credentials page and create a new one.

### When something goes wrong

The server passes Google's error message through to Claude, so you'll see one
of these:

| Message contains | What it means | Fix |
|---|---|---|
| `YOUTUBE_API_KEY is not set` | The server started without a key | Add the key to your Claude config (step 6) and restart |
| `API key not valid` | The key is mistyped, or was deleted | Copy it again from the Credentials page. Watch for missing characters or extra spaces |
| `has not been used in project` or `is disabled` | The YouTube Data API isn't enabled for the key's project | Do step 2 in the **same** project that holds the key, then wait a minute |
| `are blocked` | The key is restricted to a different API | In step 4, tick **YouTube Data API v3** |
| `quotaExceeded` | You've used the day's 10,000 units | Wait for the reset at midnight Pacific time. Use `get_channel_uploads` instead of `search_videos` where you can |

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
