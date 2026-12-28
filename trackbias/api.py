"""
Talking to greyhoundapi.com, politely.

Everything here exists because the API tells you what you are allowed to do and
most clients ignore it. This one asks first, paces itself from the answer, and
waits when told to rather than hammering a limit it has already hit.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

BASE = "https://api.greyhoundapi.com/v1"
PAGE = 50
"""Races in one answer. The API gives no more, whatever is asked for."""
WAITS = (2, 8, 20)
"""Seconds before another try after a server error or a lost connection."""
UA = "greyhound-racing-track-bias/1.1"


class ApiError(Exception):
    """A refusal we understood. The message is already fit to show a human."""

    def __init__(self, status: int, code: str, message: str, payload: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.payload = payload or {}


@dataclass
class Limits:
    """What this key may do: read from the API, never assumed."""

    tier: str = "unknown"
    per_minute: int = 60
    remaining: int | None = None
    reset: int | None = None

    @property
    def pace(self) -> float:
        """Seconds to leave between requests.

        90% of the allowance, not 100%. Pacing exactly to the limit means hitting
        it the moment two clocks round differently, and the entire point of
        pacing is never to see a 429.
        """
        return 60.0 / max(1.0, self.per_minute * 0.9)


class Client:
    def __init__(self, key: str, verbose: bool = True):
        self.key = key
        self.verbose = verbose
        self.limits = Limits()
        self.calls = 0
        self._last = 0.0

    # --------------------------------------------------------------- plumbing

    def _pace(self) -> None:
        wait = self.limits.pace - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def _read_limits(self, headers) -> None:
        def num(name):
            v = headers.get(name)
            return int(v) if v and str(v).lstrip("-").isdigit() else None

        lim = num("X-RateLimit-Limit")
        if lim:
            self.limits.per_minute = lim
        self.limits.remaining = num("X-RateLimit-Remaining")
        self.limits.reset = num("X-RateLimit-Reset")

    def get(self, path: str, params: dict | None = None, count: bool = True, tries: int = 0) -> dict:
        if count:
            self._pace()

        url = f"{BASE}{path}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)

        req = urllib.request.Request(url, headers={"X-API-Key": self.key, "User-Agent": UA})

        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = json.loads(r.read().decode("utf-8"))
                self._read_limits(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            self._read_limits(e.headers)
            try:
                err = json.loads(raw).get("error", {})
            except Exception:
                err = {}
            code = err.get("code", f"http_{e.code}")
            msg = err.get("message", raw[:200])

            # 429 is worth handling rather than reporting: the API says exactly
            # when to come back, so come back then.
            if e.code == 429 and code != "quota_exceeded" and self.limits.reset and tries < 4:
                wait = min(65, max(1, self.limits.reset - int(time.time())) + 1)
                if self.verbose:
                    print(f"    rate limited, waiting {wait}s (the API said when)")
                time.sleep(wait)
                return self.get(path, params, count=count, tries=tries + 1)

            if e.code >= 500 and tries < len(WAITS):
                time.sleep(WAITS[tries])
                return self.get(path, params, count=count, tries=tries + 1)

            raise ApiError(e.code, code, msg, err) from None
        except (OSError, http.client.HTTPException) as e:  # no connection, or one that stopped part way
            if tries < len(WAITS):
                time.sleep(WAITS[tries])
                return self.get(path, params, count=count, tries=tries + 1)
            raise ApiError(0, "network", f"Could not reach the API: {getattr(e, 'reason', e)}") from None

        if count:
            self.calls += 1
        return body

    # ------------------------------------------------------------------ calls

    def check_key(self) -> Limits:
        """Validate the key and learn its allowance, before doing any work.

        /v1/usage is the right door: the documentation says it does not count
        against the limit, so checking costs the user nothing. Doing it first
        means a bad key fails in one call with a reason, rather than on request
        four hundred of an export.
        """
        try:
            u = self.get("/usage", count=False)
        except ApiError as e:
            # Only the API's own refusal codes get the "get a key" wording. A 403
            # from a proxy on the way is a different problem with the same number.
            if e.code in ("unauthorized", "key_suspended"):
                raise ApiError(
                    e.status, e.code,
                    f"That key was refused: {e.message}\n"
                    f"Check or create one at https://greyhoundapi.com/account",
                ) from None
            raise

        d = u.get("data", u) or {}
        self.limits.tier = str(d.get("plan") or d.get("tier") or "unknown")
        # The per-minute figure is inside data.minute.limit. The response headers
        # carry it too, and _read_limits has already taken it from there, but the
        # body is the documented place so it is read as well.
        minute = d.get("minute") or {}
        if isinstance(minute.get("limit"), int) and minute["limit"] > 0:
            self.limits.per_minute = minute["limit"]
        return self.limits

    def tracks(self) -> list[dict]:
        """Every track that has raced lately, with its region.

        Fetched, never hard-coded. Tracks close (Crayford has gone) and a list
        baked into a tool goes wrong silently, which is the worst way for a list
        to be wrong.
        """
        return self.get("/tracks").get("data") or []

    def results_page(self, date_from: str, date_to: str, region: str | None = None, cursor: str | None = None) -> dict:
        """One page of results, and in its meta the cursor of the next.

        By cursor and not by page number: the API counts no further than 2,000
        races (`total_capped` says so), so page numbers end at 40 however many
        races there are. The cursor goes on until it is empty.
        """
        return self.get("/results", {
            "date_from": date_from,
            "date_to": date_to,
            "region": region,
            "limit": PAGE,
            "cursor": cursor,
        })
