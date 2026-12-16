# youtube-helper-mcp

An MCP server for YouTube. Sibling project: `sonos-open-source-mcp`
(github.com/talldean/sonos-open-source-mcp), a Sonos MCP.

## Which MCP does a feature go in?

- **Involves YouTube but not Sonos → this repo.** Example: adding a song to a
  YouTube playlist, reading a transcript.
- **Involves Sonos and YouTube together → `sonos-open-source-mcp`.** Example:
  playing a YouTube Music link on a speaker.
- Involves Sonos only → `sonos-open-source-mcp`.

Decide this before writing code, and say which repo you chose and why.

## Working in this repo

- Packaged with hatchling: code in `src/youtube_helper_mcp/`, entry points
  `youtube-helper-mcp` (the server) and `youtube-helper-mcp-authorize` (Google
  sign-in). Uses `mcp` 2.x (`MCPServer`, not `FastMCP`).
- Register tools with the local `tool()` wrapper, not `mcp.tool()` directly.
  mcp 2.x hides the text of any exception that isn't a `ToolError`.
- Bump `version` in `pyproject.toml` on every change that ships. Users update
  with `uv tool upgrade youtube-helper-mcp`, which does nothing if the version
  is unchanged.
- Install instructions use the GitHub zip URL, never `git+https://`. The repo
  uses git's SHA-256 format, which uv's git fetcher cannot read.
- Two ways to authenticate: `YOUTUBE_API_KEY` (public data) and the Google
  sign-in in `oauth.py` (the user's own account; needed for every write).
  `_request()` picks between them. Never write a key, client secret or token
  into the repo, a commit, or a test file.
- YouTube reads lag a few seconds behind writes. Playlist-editing tools call
  `_settle()` after writing; keep that when adding new ones.
- Test with a real MCP client over stdio against the local copy
  (`uv run --no-project --with-editable . youtube-helper-mcp`). When testing
  writes, use a throwaway playlist and delete it afterwards. Each write costs
  50 of the 10,000 daily quota units, and a search costs 100.
- Keep the README's "What it supports" table in step with the tools.
