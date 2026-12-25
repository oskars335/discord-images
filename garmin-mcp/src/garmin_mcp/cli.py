"""`garmin-mcp`: run the server, log in to Garmin, or register with Claude Desktop."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
from pathlib import Path


def login(force: bool) -> None:
    from garminconnect import Garmin, GarminConnectAuthenticationError

    from .client import token_dir

    path = token_dir()
    if not force:
        try:
            api = Garmin()
            api.login(path)
            print(f"Already logged in as {api.get_full_name() or api.display_name}.")
            return
        except GarminConnectAuthenticationError:
            pass  # no usable saved session: ask below
    os.environ.pop("GARMINTOKENS", None)  # would override the credentials typed here
    print("Your password goes to Garmin only and is not saved.")
    api = Garmin(
        input("Garmin email: ").strip(),
        getpass.getpass("Garmin password: "),
        prompt_mfa=lambda: input("MFA code: ").strip(),
    )
    api.login()
    api.client.dump(path)
    print(f"Logged in as {api.get_full_name() or api.display_name}. Session saved in {path}")


def desktop_config_paths() -> list[Path]:
    if sys.platform == "darwin":
        return [Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"]
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        roaming = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
        # The Microsoft Store build keeps its config in a sandboxed folder.
        store = [
            p / "LocalCache/Roaming/Claude/claude_desktop_config.json"
            for p in local.glob("Packages/Claude_*")
        ]
        classic = roaming / "Claude/claude_desktop_config.json"
        return store + ([classic] if classic.parent.exists() or not store else [])
    return [Path.home() / ".config/Claude/claude_desktop_config.json"]


def install(path: Path) -> None:
    """Add this server to a Claude Desktop config, leaving everything else alone."""
    config = {}
    if path.exists():
        try:
            config = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
            servers = config.setdefault("mcpServers", {})
            servers["garmin"] = {}
        except (json.JSONDecodeError, AttributeError, TypeError) as e:
            sys.exit(f"{path} is not a valid Claude config ({e}). Nothing was changed.")
        shutil.copy2(path, path.with_suffix(".json.bak"))
    entry = {"command": sys.executable, "args": ["-m", "garmin_mcp"]}
    if os.getenv("GARMIN_MCP_TOKENS"):
        entry["env"] = {"GARMIN_MCP_TOKENS": os.environ["GARMIN_MCP_TOKENS"]}
    config.setdefault("mcpServers", {})["garmin"] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    print(f"Added 'garmin' to {path}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="garmin-mcp", description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the MCP server on stdio (default)")
    p = sub.add_parser("login", help="log in to Garmin Connect once")
    p.add_argument("--force", action="store_true", help="replace the saved session")
    sub.add_parser("install", help="register with Claude Desktop")
    args = parser.parse_args()

    if args.cmd == "login":
        try:
            login(args.force)
        except KeyboardInterrupt:
            sys.exit("\nCancelled.")
        except Exception as e:
            sys.exit(f"Login failed: {e}")
    elif args.cmd == "install":
        for path in desktop_config_paths():
            install(path)
        print("Quit Claude Desktop completely and open it again.")
    else:
        from .server import mcp

        mcp.run("stdio")
