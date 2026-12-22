"""One-time OAuth 2.0 helper to generate YouTube API credentials for GitHub Secrets.

Reads `client_secret.json` from the repository root (or the path passed via
--client-secret), runs a local InstalledAppFlow browser sign-in with the
required YouTube scopes, and prints YT_CLIENT_ID, YT_CLIENT_SECRET, and
YT_REFRESH_TOKEN for copying into GitHub Actions secrets or a local .env file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]

DEFAULT_CLIENT_SECRET = Path(__file__).resolve().parent.parent / "client_secret.json"


def load_client_credentials(path: Path) -> tuple[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    section = data.get("installed") or data.get("web")
    if not section:
        raise ValueError(
            f"Expected 'installed' or 'web' key in {path}, found: {list(data.keys())}"
        )
    client_id = section.get("client_id")
    client_secret = section.get("client_secret")
    if not client_id or not client_secret:
        raise ValueError(f"Missing client_id or client_secret in {path}")
    return client_id, client_secret


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run one-time YouTube OAuth flow and print credentials."
    )
    parser.add_argument(
        "--client-secret",
        type=Path,
        default=DEFAULT_CLIENT_SECRET,
        help="Path to client_secret.json (default: repo root)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local redirect server port (0 picks a free port automatically).",
    )
    args = parser.parse_args()

    client_secret_path = args.client_secret.expanduser().resolve()
    if not client_secret_path.exists():
        print(f"Error: {client_secret_path} not found.", file=sys.stderr)
        return 1

    client_id, client_secret = load_client_credentials(client_secret_path)

    flow = InstalledAppFlow.from_client_secrets_file(
        str(client_secret_path),
        scopes=SCOPES,
    )
    credentials = flow.run_local_server(
        port=args.port,
        access_type="offline",
        prompt="consent",
    )

    if not credentials.refresh_token:
        print(
            "Warning: No refresh token returned. Re-run after revoking prior app access "
            "at https://myaccount.google.com/permissions.",
            file=sys.stderr,
        )
        return 1

    print("\nAdd these values as GitHub Actions secrets (or in your local .env):\n")
    print(f"YT_CLIENT_ID={client_id}")
    print(f"YT_CLIENT_SECRET={client_secret}")
    print(f"YT_REFRESH_TOKEN={credentials.refresh_token}")
    print(
        "\nNote: commentThreads.list officially requires the 'youtube.force-ssl' scope "
        "in some cases. If scripts/agent.py logs a 403 on commentThreads.list, add "
        "'https://www.googleapis.com/auth/youtube.force-ssl' to SCOPES and re-run."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
