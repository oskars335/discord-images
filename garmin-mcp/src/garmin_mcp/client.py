"""Authenticated, cached, read-only access to Garmin Connect."""

from __future__ import annotations

import inspect
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from mcp.server.mcpserver.exceptions import ToolError

RECENT_TTL_S = 300
WORKERS = 4  # gentle on Garmin's rate limits

# get_* methods that are not plain account reads.
BLOCKED = {"get_dog_stats", "get_consent_text"}


def token_dir() -> str:
    return os.getenv("GARMIN_MCP_TOKENS") or str(Path.home() / ".garminconnect")


def read_methods() -> dict[str, inspect.Signature]:
    """Every Garmin library method the server is willing to call."""
    return {
        name: inspect.signature(fn)
        for name, fn in inspect.getmembers(Garmin, inspect.isfunction)
        if name.startswith("get_") and name not in BLOCKED
    }


class GarminReader:
    def __init__(self, api: Any = None) -> None:
        self._api = api
        self._lock = threading.Lock()
        self._cache: dict[tuple, tuple[float, Any]] = {}

    def _connected(self) -> Any:
        with self._lock:
            if self._api is None:
                api = Garmin()  # no credentials: only saved tokens are ever used
                api.login(token_dir())
                self._api = api
            return self._api

    def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call a get_* method, caching the answer briefly."""
        if not method.startswith("get_") or method in BLOCKED:
            raise ToolError(f"{method} is not an allowed read-only method.")
        key = (method, args, repr(sorted(kwargs.items())))
        hit = self._cache.get(key)
        if hit and time.monotonic() < hit[0]:
            return hit[1]
        try:
            value = getattr(self._connected(), method)(*args, **kwargs)
        except GarminConnectAuthenticationError as e:
            self._api = None
            raise ToolError(
                "Not logged in to Garmin, or the saved session expired. Ask the user "
                "to run `uv run garmin-mcp login` in the garmin-mcp folder, then retry."
            ) from e
        except GarminConnectTooManyRequestsError as e:
            raise ToolError(
                "Garmin is rate limiting requests. Wait several minutes before retrying."
            ) from e
        except GarminConnectConnectionError as e:
            raise ToolError(f"Garmin request {method} failed: {e}") from e
        except (TypeError, ValueError) as e:
            raise ToolError(f"Bad arguments for {method}: {e}") from e
        self._cache[key] = (time.monotonic() + RECENT_TTL_S, value)
        return value

    def optional(self, method: str, *args: Any, **kwargs: Any) -> tuple[Any, str | None]:
        """Like call(), but a metric this account lacks becomes (None, reason).

        Login and rate-limit problems still raise: they affect every metric.
        """
        try:
            return self.call(method, *args, **kwargs), None
        except ToolError as e:
            if isinstance(e.__cause__, GarminConnectConnectionError):
                return None, str(e)
            raise

    def days(self, end: date, count: int) -> tuple[list[tuple[str, dict, dict]], list[str]]:
        """(date, daily summary, sleep) for `count` days ending at `end`, oldest first."""
        dates = [(end - timedelta(days=i)).isoformat() for i in range(count - 1, -1, -1)]
        self._connected_or_error()
        with ThreadPoolExecutor(WORKERS) as pool:
            summaries = list(pool.map(lambda d: self.optional("get_user_summary", d), dates))
            sleeps = list(pool.map(lambda d: self.optional("get_sleep_data", d), dates))
        errors = [e for _, e in summaries + sleeps if e]
        rows = [(d, s[0] or {}, z[0] or {}) for d, s, z in zip(dates, summaries, sleeps)]
        return rows, errors

    def _connected_or_error(self) -> None:
        """Log in once up front so worker threads cannot each attempt it."""
        self.call("get_full_name")

    def activities(self, start: date, end: date, sport: str | None = None) -> list[dict]:
        raw = self.call("get_activities_by_date", start.isoformat(), end.isoformat(), sport)
        raw = [a for a in raw or [] if isinstance(a, dict)]
        # A multisport parent already contains its legs' time and load.
        ids = {a.get("activityId") for a in raw}
        return [a for a in raw if not a.get("parentId") or a["parentId"] not in ids]

    def add_missing_zones(self, activities: list[dict]) -> None:
        """Fill `zone_s` for normalized activities whose list entry lacked HR zones."""
        todo = [a for a in activities if a["zone_s"] is None and a["avg_hr"]][:40]
        with ThreadPoolExecutor(WORKERS) as pool:
            found = pool.map(
                lambda a: self.optional("get_activity_hr_in_timezones", str(a["id"]))[0], todo
            )
            for a, zones in zip(todo, found):
                if isinstance(zones, list) and zones:
                    by_n = {z.get("zoneNumber"): z.get("secsInZone") or 0 for z in zones}
                    a["zone_s"] = [by_n.get(n, 0) for n in range(1, 6)]
