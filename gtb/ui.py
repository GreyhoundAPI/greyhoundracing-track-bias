"""
Making the terminal readable.

The first version printed a wall of aligned numbers, which is technically a
table and practically a paragraph. This draws boxes, colours by meaning, and
puts a bar next to every percentage — because the eye reads a bar length in one
glance and a decimal in three.

Colour is switched off automatically when the output is not a terminal, so
`| less`, `> file` and CI logs stay clean.
"""

from __future__ import annotations

import os
import sys

W = 78                                  # inner width of every box


def _colour_ok() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty()


COLOUR = _colour_ok()

# When the output is JSON, every decorative line has to go to stderr instead —
# a progress bar in the middle of a document is not a document. Set once, read
# by every printer below.
QUIET = False


def set_quiet(on: bool) -> None:
    """Silence the narration entirely.

    The first attempt sent it to stderr, on the theory that you might want to
    watch a long fetch. In practice `--format json` is run to get a document,
    usually from a script, and printing a three-stage walkthrough to the
    terminal every time is noise nobody asked for. Off means off.
    """
    global QUIET
    QUIET = on


def _out(s: str = "") -> None:
    if not QUIET:
        print(s)


def c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if COLOUR else s


# The palette. Named for what they MEAN, so the meaning is chosen at the call
# site and the colour only here — otherwise every tweak is a search-and-replace.
BOLD    = lambda s: c("1", s)
GREEN   = lambda s: c("32", s)
RED     = lambda s: c("31", s)
AMBER   = lambda s: c("33", s)
BLUE    = lambda s: c("36", s)

# 37, not 90. Bright-black on a dark terminal is barely above the background —
# the default date rendered as unreadable, which is the opposite of what a
# default is for. 90 is now reserved for box borders, where invisible is fine.
GREY    = lambda s: c("37", s)
DIM     = lambda s: c("90", s)
LINE    = lambda s: c("90", s)


def _vis(s: str) -> int:
    """Length as the eye sees it — escape codes take no width, and getting this
    wrong is what makes boxes ragged."""
    out, i = 0, 0
    while i < len(s):
        if s[i] == "\033":
            j = s.find("m", i)
            if j < 0:
                break
            i = j + 1
            continue
        out += 1
        i += 1
    return out


# ------------------------------------------------------------------- boxes

def top(title: str = "") -> None:
    if title:
        t = f"─ {title} "
        _out(LINE("  ┌" + t + "─" * (W - _vis(t)) + "┐"))
    else:
        _out(LINE("  ┌" + "─" * W + "┐"))


def rule() -> None:
    _out(LINE("  ├" + "─" * W + "┤"))


def bottom() -> None:
    _out(LINE("  └" + "─" * W + "┘"))


def row(s: str = "") -> None:
    pad = " " * max(0, W - _vis(s) - 2)
    _out(LINE("  │ ") + s + pad + LINE(" │"))


def bar(pct: float, width: int = 26, even: float = 16.67) -> str:
    """A bar for a percentage, coloured by which side of even it falls.

    Anchored on `even` rather than on zero: every trap wins some races, so a bar
    from zero makes six near-identical blocks and says nothing. What matters is
    the distance from the share a trap would get if the draw were irrelevant.
    """
    filled = max(0, min(width, round(pct / 33.0 * width)))
    body = "█" * filled + DIM("░") * (width - filled)
    return GREEN(body) if pct >= even else RED(body)


def step(n: int, title: str, note: str = "") -> None:
    """A stage marker.

    Everything after the questions used to run together as one column of
    left-aligned lines — key, download and analysis all looking alike, so there
    was no way to tell at a glance which part was talking. Three labelled
    stages, each with a rule, so the eye can find its place.
    """
    label = f" {n} · {title} "
    tail = "─" * max(0, W - len(label) - 2)
    _out()
    _out(LINE("  ──") + BOLD(label) + LINE(tail))
    if note:
        _out(f"     {GREY(note)}")


def line(s: str = "", indent: int = 5) -> None:
    """A line inside a stage. Indented so it belongs to the rule above it."""
    _out(" " * indent + s)
