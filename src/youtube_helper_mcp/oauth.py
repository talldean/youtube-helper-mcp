"""Optional Google sign-in (OAuth), for reading and editing your own playlists.

An API key only reads public data. Editing a playlist, or reading a private
one, needs the account owner's permission, which Google grants through OAuth.

The sign-in is stored in one JSON file (see `creds_path`):

    {
      "client_id": "...apps.googleusercontent.com",   # your OAuth "Desktop app" client
      "client_secret": "...",
      "access_token": "...",      # filled in by `youtube-helper-mcp-authorize`
      "refresh_token": "...",
      "expires_at": 1234567890.0
    }

Run `youtube-helper-mcp-authorize` once to create it.
"""
from __future__ import annotations

import http.server
import json
import os
import secrets
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube"
PORT = 8352
REDIRECT_URI = f"http://localhost:{PORT}/callback"
SETUP_URL = "https://github.com/talldean/youtube-helper-mcp#signing-in-to-edit-your-playlists"


class NotSignedIn(RuntimeError):
    """No usable Google sign-in; the message says how to fix it."""


def creds_path() -> Path:
    """The sign-in file. Set YOUTUBE_OAUTH_FILE to keep it somewhere else."""
    override = os.environ.get("YOUTUBE_OAUTH_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".youtube-helper-mcp" / "google_credentials.json"


def _load() -> dict:
    path = creds_path()
    if not path.exists():
        raise NotSignedIn(
            "This needs a Google sign-in, and none is set up. Run "
            f"`youtube-helper-mcp-authorize` once in a terminal. Instructions: {SETUP_URL}"
        )
    return json.loads(path.read_text())


def _save(creds: dict) -> None:
    path = creds_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(creds, indent=2))
    path.chmod(0o600)


def is_signed_in() -> bool:
    try:
        return bool(_load().get("refresh_token"))
    except (NotSignedIn, ValueError, OSError):
        return False


def access_token() -> str:
    """A valid access token, refreshed when it is about to expire."""
    creds = _load()
    if not creds.get("refresh_token"):
        raise NotSignedIn(
            f"{creds_path()} has no sign-in yet. Run `youtube-helper-mcp-authorize` "
            f"once in a terminal. Instructions: {SETUP_URL}"
        )
    if time.time() > creds.get("expires_at", 0) - 60:
        response = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": creds["refresh_token"],
                "client_id": creds["client_id"],
                "client_secret": creds["client_secret"],
            },
            timeout=15,
        )
        if not response.ok:
            # "invalid_grant" means Google dropped the sign-in: revoked, unused for
            # six months, or (for an OAuth app left in "Testing") older than 7 days.
            raise NotSignedIn(
                "The Google sign-in has expired or was revoked "
                f"({response.status_code}: {response.text[:200]}). Run "
                "`youtube-helper-mcp-authorize` again in a terminal."
            )
        token = response.json()
        creds["access_token"] = token["access_token"]
        creds["expires_at"] = time.time() + token.get("expires_in", 3600)
        _save(creds)
    return creds["access_token"]


def authorize() -> None:
    """Command-line sign-in: `youtube-helper-mcp-authorize`."""
    path = creds_path()
    creds: dict = {}
    if path.exists():
        creds = json.loads(path.read_text())
    if not creds.get("client_id") or not creds.get("client_secret"):
        print(
            "This signs youtube-helper-mcp in to your Google account so it can read and\n"
            "edit your playlists. You need an OAuth client ID of type \"Desktop app\"\n"
            f"from Google Cloud first. Steps: {SETUP_URL}\n"
        )
        creds["client_id"] = input("Client ID: ").strip()
        creds["client_secret"] = input("Client secret: ").strip()
        if not creds["client_id"] or not creds["client_secret"]:
            sys.exit("Both the client ID and the client secret are needed.")

    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": creds["client_id"],
            "response_type": "code",
            "scope": SCOPE,
            "redirect_uri": REDIRECT_URI,
            "state": state,
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    print(f"Opening your browser to sign in to Google.\nIf it doesn't open, visit:\n\n{url}\n")
    webbrowser.open(url)

    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("state", [None])[0] != state:
                self.send_error(400, "State mismatch")
                return
            result["code"] = query.get("code", [None])[0]
            result["error"] = query.get("error", [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            message = "Signed in. You can close this tab." if result["code"] else "Sign-in was not completed."
            self.wfile.write(f"<h2>{message}</h2>".encode())

        def log_message(self, *args) -> None:
            pass

    with http.server.HTTPServer(("localhost", PORT), Handler) as httpd:
        while "code" not in result:
            httpd.handle_request()
    if not result["code"]:
        sys.exit(f"Google did not grant access ({result['error']}).")

    response = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": result["code"],
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "redirect_uri": REDIRECT_URI,
        },
        timeout=15,
    )
    if not response.ok:
        sys.exit(f"Google refused the sign-in ({response.status_code}): {response.text[:300]}")
    token = response.json()
    if "refresh_token" not in token:
        sys.exit(
            "Google returned no refresh token. Remove this app's access at "
            "https://myaccount.google.com/permissions and run this again."
        )
    creds.update(
        access_token=token["access_token"],
        refresh_token=token["refresh_token"],
        expires_at=time.time() + token.get("expires_in", 3600),
    )
    _save(creds)
    print(f"Signed in. Saved to {path}. Restart Claude to use the playlist tools.")


if __name__ == "__main__":
    authorize()
