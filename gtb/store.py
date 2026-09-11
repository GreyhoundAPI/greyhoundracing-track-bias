"""
Where the key lives, and where downloaded months are kept.

Two small jobs, both about not asking the same question twice.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

# The key goes in the user's home, not the repo. A key in a project directory
# ends up in a commit eventually — that is not a hypothetical, it is the single
# most common way API keys leak.
KEY_FILE = Path.home() / ".greyhoundapi" / "key"

# Downloaded data goes in the repo, because it is the thing being analysed and
# the user should be able to see it, diff it and delete it.
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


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

    The first version built a list of every race in memory and wrote one large
    JSON document at the end. A year is 47,000 races, which is hundreds of
    megabytes held in RAM for no reason, and it cost a previously-good cache
    file when the process grew: the write completed into the page cache, was
    read back happily, and the dirty pages never reached disk.

    JSON Lines instead. One race per line, appended as each page arrives, so
    memory stays flat however long the range and a run that dies half way leaves
    a file that is still readable up to the last complete line.

    The file is written under a .part name and renamed only on success, so an
    interrupted run can never replace a good cache with a broken one.
    """

    def __init__(self, date_from: str, date_to: str, region: str | None):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.final = cache_path(date_from, date_to, region)
        self.part = self.final.with_suffix(".part")
        self.fh = self.part.open("w", encoding="utf-8")
        self.n = 0

    def add(self, races: list[dict]) -> None:
        for r in races:
            self.fh.write(json.dumps(r, separators=(",", ":")) + "\n")
            self.n += 1
        self.fh.flush()
        os.fsync(self.fh.fileno())      # on disk, not merely handed to the OS

    def commit(self, meta: dict) -> Path:
        self.fh.close()
        self.part.replace(self.final)   # atomic: never a half-written cache
        _meta_path(self.final).write_text(
            json.dumps({**meta, "races": self.n}, indent=1), encoding="utf-8")
        return self.final

    def abandon(self) -> None:
        try:
            self.fh.close()
            self.part.unlink()
        except OSError:
            pass


def load_cached(date_from: str, date_to: str, region: str | None):
    """Yield races from a cached range, or None if it should be fetched again.

    A generator, so `bias` over several years never holds more than one race in
    memory at a time. A truncated final line is skipped rather than fataling —
    that is what a killed run leaves behind, and the rest of the file is fine.

    A range ending TODAY is always re-fetched, because today is still filling
    up. It is still WRITTEN, though — the previous version skipped the write
    entirely for such ranges, so the races were downloaded, reported, and then
    discarded before the analysis could read them. The file is overwritten on
    the next run, so nothing goes stale and nothing is counted twice.
    """
    p = cache_path(date_from, date_to, region)
    if not p.exists():
        return None
    if date_to >= _today():
        return None                     # exists, but incomplete — fetch it again
    return _read(p)


def _today() -> str:
    from datetime import date
    return date.today().isoformat()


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


def read_all():
    """Every cached race, from every file, one at a time."""
    if not DATA_DIR.exists():
        return
    for p in sorted(DATA_DIR.glob("results_*.jsonl")):
        yield from _read(p)


def cached_ranges() -> list[tuple[str, int]]:
    if not DATA_DIR.exists():
        return []
    out = []
    for p in sorted(DATA_DIR.glob("results_*.jsonl")):
        try:
            m = json.loads(_meta_path(p).read_text(encoding="utf-8"))
            n = int(m.get("races", 0))
        except Exception:
            n = sum(1 for _ in p.open(encoding="utf-8"))
        out.append((p.name, n))
    return out
