"""
Where the key lives, and where downloaded months are kept.

Two small jobs, both about not asking the same question twice.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import date
from pathlib import Path

# The key goes in the user's home, not the repo. A key in a project directory
# ends up in a commit eventually. That is not a hypothetical, it is the single
# most common way API keys leak.
KEY_FILE = Path.home() / ".greyhoundapi" / "key"

# Downloaded data goes in the repo, because it is the thing being analysed and
# the user should be able to see it, diff it and delete it.
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


# Written into each finished file. A file without it, or with another, is not used.
FORMAT = 2


# ------------------------------------------------------------------------ key

def load_key() -> str | None:
    env = os.environ.get("GAPI_KEY")
    if env:
        return env.strip()
    try:
        k = KEY_FILE.read_text(encoding="utf-8").strip()
        return k or None
    except FileNotFoundError:
        return None
    except OSError:
        return None


def save_key(key: str) -> None:
    """Saved 0600. A key readable by every account on the machine is not saved,
    it is published slowly."""
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key.strip() + "\n", encoding="utf-8")
    try:
        KEY_FILE.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def forget_key() -> bool:
    try:
        KEY_FILE.unlink()
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------- cache

def _slug(date_from: str, date_to: str, region: str | None) -> str:
    return f"results_{date_from}_{date_to}_{region or 'ALL'}.jsonl"


def cache_path(date_from: str, date_to: str, region: str | None) -> Path:
    return DATA_DIR / _slug(date_from, date_to, region)


def _meta_path(p: Path) -> Path:
    return p.with_suffix(".meta.json")


class Writer:
    """Streams races to disk one line at a time.

    A year of one country is some 46,000 races. Held in memory that is hundreds
    of megabytes for no reason, so each page is appended as it arrives: memory
    stays flat however long the range is.

    The file is written under a .part name and renamed only when it is whole, so
    an interrupted run can never replace a good file with a broken one. Beside it
    stands how far it got. A year takes about 930 calls, and a connection that
    fails on call 900 should not cost the other 899: the next run goes on.
    """

    def __init__(self, date_from: str, date_to: str, region: str | None, go_on: bool = False):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.final = cache_path(date_from, date_to, region)
        self.part = self.final.with_suffix(".part")
        self.state = self.final.with_suffix(".part.json")
        self.n, self.cursor, size = 0, None, 0
        if go_on:
            try:
                s = json.loads(self.state.read_text(encoding="utf-8"))
                if s["format"] == FORMAT and s["cursor"] and self.part.stat().st_size >= s["size"]:
                    self.n, self.cursor, size = int(s["races"]), s["cursor"], int(s["size"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        self.fh = self.part.open("r+b" if size else "wb")
        # Anything after the last page that was noted is half a page.
        self.fh.truncate(size)
        self.fh.seek(size)

    def add(self, races: list[dict], cursor: str | None) -> None:
        for r in races:
            self.fh.write((json.dumps(r, separators=(",", ":")) + "\n").encode("utf-8"))
        self.n += len(races)
        self.fh.flush()
        os.fsync(self.fh.fileno())      # on disk, not merely handed to the OS
        new = self.state.with_suffix(".new")
        new.write_text(json.dumps({"format": FORMAT, "cursor": cursor, "races": self.n, "size": self.fh.tell()}), encoding="utf-8")
        new.replace(self.state)

    def restart(self) -> None:
        self.fh.truncate(0)
        self.fh.seek(0)
        self.n, self.cursor = 0, None

    def commit(self, meta: dict) -> Path:
        self.fh.close()
        self.part.replace(self.final)   # atomic: never a half-written cache
        _meta_path(self.final).write_text(
            json.dumps({**meta, "format": FORMAT, "races": self.n}, indent=1), encoding="utf-8")
        self.state.unlink()
        return self.final

    def leave(self) -> None:
        """Stops here, and keeps what has come for the next run."""
        self.fh.close()
        if not self.n:
            self.abandon()

    def abandon(self) -> None:
        self.fh.close()
        for p in (self.part, self.state):
            try:
                p.unlink()
            except OSError:
                pass


def is_whole(p: Path) -> bool:
    """Whether a file was written by a version that reads every page.

    Earlier versions counted pages, and the API counts no further than 2,000
    races. So a file of theirs can stop there and still say that it is complete.
    There is no telling which do, and none of them is used.
    """
    try:
        return json.loads(_meta_path(p).read_text(encoding="utf-8")).get("format") == FORMAT
    except (OSError, ValueError, AttributeError):
        return False


def load_cached(date_from: str, date_to: str, region: str | None):
    """Yield races from a cached range, or None if it should be fetched again.

    A generator, so `bias` over several years never holds more than one race in
    memory at a time. A truncated final line is skipped rather than fataling.
    That is what a killed run leaves behind, and the rest of the file is fine.

    A range ending TODAY is always re-fetched, because today is still filling
    up. It is still WRITTEN, though: the file is overwritten on the next run, so
    nothing goes stale and nothing is counted twice.
    """
    p = cache_path(date_from, date_to, region)
    if not p.exists() or not is_whole(p):
        return None
    if date_to >= date.today().isoformat():
        return None                     # exists, but incomplete: fetch it again
    return _read(p)


def _read(p: Path):
    with p.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue            # a partial last line from an interrupted run


def whole_files() -> list[Path]:
    return [p for p in sorted(DATA_DIR.glob("results_*.jsonl")) if is_whole(p)]


def old_files() -> list[Path]:
    """Files of an earlier version. See is_whole()."""
    return [p for p in sorted(DATA_DIR.glob("results_*.jsonl")) if not is_whole(p)]


def read_files(files):
    """Every race of these files, one at a time."""
    for p in files:
        yield from _read(p)


def cached_ranges() -> list[tuple[str, int]]:
    return [(p.name, int(json.loads(_meta_path(p).read_text(encoding="utf-8")).get("races", 0))) for p in whole_files()]
