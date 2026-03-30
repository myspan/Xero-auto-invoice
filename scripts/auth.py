"""
auth.py — Xero OAuth 2.0 authentication manager.

Usage:
  python auth.py --setup    # One-time browser authorization
  python auth.py --status   # Check current token status
"""

import os
import sys
import json
import time
import webbrowser
import urllib.parse
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from threading import Thread

import requests
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "..", ".env"))

TOKEN_FILE = Path(__file__).parent.parent / "token_store" / "tokens.json"
XERO_TOKEN_URL = "https://identity.xero.com/connect/token"
XERO_AUTH_URL = "https://login.xero.com/identity/connect/authorize"
XERO_CONNECTIONS_URL = "https://api.xero.com/connections"


class AuthError(Exception):
    pass


def _get_credentials():
    client_id = os.environ.get("XERO_CLIENT_ID")
    client_secret = os.environ.get("XERO_CLIENT_SECRET")
    redirect_uri = os.environ.get("XERO_REDIRECT_URI", "http://localhost:8080/callback")
    scopes = os.environ.get(
        "XERO_SCOPES",
        "openid profile email accounting.transactions accounting.contacts offline_access"
    )
    if not client_id or not client_secret:
        raise AuthError("XERO_CLIENT_ID and XERO_CLIENT_SECRET must be set in .env")
    return client_id, client_secret, redirect_uri, scopes


def _exchange_code_for_token(code: str, client_id: str, client_secret: str, redirect_uri: str) -> dict:
    """Exchange authorization code for access + refresh tokens."""
    resp = requests.post(
        XERO_TOKEN_URL,
        auth=(client_id, client_secret),
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        }
    )
    resp.raise_for_status()
    token = resp.json()
    token["obtained_at"] = time.time()
    return token


def _refresh_token(token: dict, client_id: str, client_secret: str) -> dict:
    """Refresh an expired access token using the refresh token."""
    resp = requests.post(
        XERO_TOKEN_URL,
        auth=(client_id, client_secret),
        data={
            "grant_type": "refresh_token",
            "refresh_token": token["refresh_token"],
        }
    )
    resp.raise_for_status()
    new_token = resp.json()
    new_token["obtained_at"] = time.time()
    TOKEN_FILE.write_text(json.dumps(new_token, indent=2))
    return new_token


def load_token() -> dict:
    """Load token from disk, refreshing if the access token is expired."""
    if not TOKEN_FILE.exists():
        raise AuthError("No Xero token found. Run: python scripts/auth.py --setup")

    token = json.loads(TOKEN_FILE.read_text())
    client_id, client_secret, _, _ = _get_credentials()

    # Check if access token is expired (with 60s buffer)
    obtained_at = token.get("obtained_at", 0)
    expires_in = token.get("expires_in", 1800)
    if time.time() > obtained_at + expires_in - 60:
        try:
            token = _refresh_token(token, client_id, client_secret)
        except requests.HTTPError as e:
            if e.response.status_code in (400, 401):
                raise AuthError(
                    "Xero refresh token expired. Re-authorize with: python scripts/auth.py --setup"
                ) from e
            raise AuthError(f"Token refresh failed: {e}") from e

    return token


def get_tenant_id(access_token: str) -> str:
    """Get the first connected Xero organization's tenant ID."""
    resp = requests.get(
        XERO_CONNECTIONS_URL,
        headers={"Authorization": f"Bearer {access_token}"}
    )
    resp.raise_for_status()
    connections = resp.json()
    if not connections:
        raise AuthError(
            "No Xero organizations connected. "
            "Re-authorize and ensure you select an organization: python scripts/auth.py --setup"
        )
    return connections[0]["tenantId"]


def setup_oauth():
    """Interactive one-time OAuth 2.0 authorization flow."""
    client_id, client_secret, redirect_uri, scopes = _get_credentials()

    # Parse the redirect URI to get the port
    parsed = urllib.parse.urlparse(redirect_uri)
    port = parsed.port or 8080

    # Shared state for the callback handler
    state = {"code": None, "error": None}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed_path = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed_path.query)

            if "code" in params:
                state["code"] = params["code"][0]
                body = b"<html><body><h2>Authorization successful!</h2><p>You can close this window and return to the terminal.</p></body></html>"
                self.send_response(200)
            else:
                state["error"] = params.get("error", ["unknown"])[0]
                body = b"<html><body><h2>Authorization failed.</h2><p>Check the terminal for details.</p></body></html>"
                self.send_response(400)

            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass  # Suppress access logs

    # Build authorization URL
    auth_params = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scopes,
        "state": "xero-skill",
    })
    auth_url = f"{XERO_AUTH_URL}?{auth_params}"

    # Start local callback server
    server = HTTPServer(("localhost", port), CallbackHandler)

    def serve_once():
        server.handle_request()  # Handle exactly one request then stop

    server_thread = Thread(target=serve_once, daemon=True)
    server_thread.start()

    print(f"\nOpening Xero authorization page in your browser...")
    print(f"If it doesn't open automatically, visit:\n  {auth_url}\n")
    webbrowser.open(auth_url)

    # Wait for callback (up to 120 seconds)
    server_thread.join(timeout=120)

    if state["error"]:
        raise AuthError(f"Authorization denied: {state['error']}")
    if not state["code"]:
        raise AuthError("Authorization timed out. Please try again.")

    # Exchange code for tokens
    print("Exchanging authorization code for tokens...")
    token = _exchange_code_for_token(state["code"], client_id, client_secret, redirect_uri)

    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(token, indent=2))
    TOKEN_FILE.chmod(0o600)  # Owner read/write only

    # Verify by fetching tenant ID
    tenant_id = get_tenant_id(token["access_token"])
    print(f"\nSuccess! Xero authorization complete.")
    print(f"Connected organization tenant ID: {tenant_id}")
    print(f"Tokens saved to: {TOKEN_FILE}")


def check_status():
    """Check the current authentication status."""
    try:
        token = load_token()
        tenant_id = get_tenant_id(token["access_token"])
        obtained_at = token.get("obtained_at", 0)
        expires_in = token.get("expires_in", 1800)
        expires_at = obtained_at + expires_in
        remaining = max(0, int(expires_at - time.time()))
        print(f"Xero authentication: OK")
        print(f"Tenant ID: {tenant_id}")
        print(f"Access token expires in: {remaining}s")
        print(f"Refresh token present: {'Yes' if 'refresh_token' in token else 'No'}")
    except AuthError as e:
        print(f"Not authenticated: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    if "--setup" in sys.argv:
        setup_oauth()
    elif "--status" in sys.argv:
        check_status()
    else:
        print("Usage:")
        print("  python auth.py --setup    # First-time Xero authorization")
        print("  python auth.py --status   # Check token status")
