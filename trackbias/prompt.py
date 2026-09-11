"""
Asking questions properly.

Three things that go wrong with a naive prompt: backspace does not work, dates
have to be typed in full, and the panel is so dim it reads as disabled rather
than as a question. All three are handled here.
"""

from __future__ import annotations

import re
import sys
from datetime import date, datetime, timedelta

from .ui import BOLD, DIM, GREEN, GREY, RED

# Line editing. Without this, input() is a raw read: backspace inserts a control
# character, and the arrow keys emit escape sequences into the middle of what you
# are typing. One import fixes both.
try:
    import readline  # noqa: F401
except ImportError:      # Windows: input() already edits a line there
    pass


# --------------------------------------------------------------------- dates

_REL = re.compile(r"^\s*(\d+)\s*(day|days|week|weeks|month|months|year|years)\s*(ago)?\s*$", re.I)


def parse_when(s: str, default: date | None = None) -> date | None:
    """A date, or how long ago.

    Accepts `2026-04-15`, `7 days ago`, `6 months`, `2 years ago`, `yesterday`,
    `today`. Typing a full ISO date to mean "last week" is a small tax charged
    every single run, and there is no reason to charge it.
    """
    s = (s or "").strip()
    if not s:
        return default

    low = s.lower()
    if low == "today":
        return date.today()
    if low == "yesterday":
        return date.today() - timedelta(days=1)

    m = _REL.match(low)
    if m:
        n, unit = int(m.group(1)), m.group(2).rstrip("s")
        days = {"day": 1, "week": 7, "month": 30, "year": 365}[unit] * n
        return date.today() - timedelta(days=days)

    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


# -------------------------------------------------------------------- asking

def ask(label: str, default: str = "", hint: str = "") -> str:
    """One line, with the default shown and editable."""
    # Padded BEFORE colouring: :<8 on a coloured string counts the escape
    # codes, which is why labels do not line up otherwise.
    tail = GREY(f"[{default}]".ljust(14)) if default else " " * 14
    if hint:
        print(GREY(f"    {hint}"))
    try:
        got = input(f"  {BOLD(label.ljust(6))} {tail} {GREEN('›')} ").strip()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("\n")
    return got or default


def ask_date(label: str, default: date) -> date:
    """Keeps asking until it gets something it understands, rather than dying on
    a typo after you have already answered three other questions."""
    while True:
        got = ask(label, default.isoformat())
        d = parse_when(got, default)
        if d:
            return d
        print(RED(f"    Not a date: {got}") +
              GREY("   try 2026-04-15, '30 days ago' or 'yesterday'"))


def _read_key() -> str:
    """One keypress, unbuffered. Returns 'up', 'down', 'enter' or the character."""
    try:
        import termios
        import tty
    except ImportError:                  # Windows has no termios
        return _read_key_windows()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        if ch == "\x1b":                     # an escape sequence: arrow keys
            nxt = sys.stdin.read(2)
            return {"[A": "up", "[B": "down"}.get(nxt, "esc")
        if ch in ("\r", "\n"):
            return "enter"
        if ch == "\x03":
            raise KeyboardInterrupt
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _read_key_windows() -> str:
    """The same, on Windows. Arrow keys arrive as a prefix byte and a letter."""
    import msvcrt
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        nxt = msvcrt.getwch()
        return {"H": "up", "P": "down"}.get(nxt, "esc")
    if ch in ("\r", "\n"):
        return "enter"
    if ch == "\x03":
        raise KeyboardInterrupt
    return ch


def ask_choice(title: str, options: list[tuple], default: int = 1):
    """Pick with the arrow keys.

    Reading a list, mapping it to a number and then typing the number is three
    steps to answer a question with three answers. Up, down, enter.

    Falls back to typing when there is no terminal: a pipe or a CI run has no
    arrow keys, and hanging on a raw read there would be worse than asking.
    """
    idx = default - 1

    if not sys.stdin.isatty():
        print(f"  {BOLD(title)}")
        for i, (_v, name, note) in enumerate(options, 1):
            print(f"    {BOLD(str(i))}  {name:<16} {GREY(note)}")
        tail = GREY(f"[{default}]".ljust(14))
        try:
            got = input(f"  {BOLD('Choose'.ljust(6))} {tail} {GREEN('›')} ").strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit("\n")
        return options[int(got) - 1][0] if got.isdigit() else options[idx][0]

    print(f"  {BOLD(title)}   {DIM('↑ ↓ to move, enter to choose')}")
    for _ in options:
        print()

    def draw():
        # Back up over the list and rewrite it in place, so choosing does not
        # leave a trail of every state the menu passed through.
        sys.stdout.write(f"\033[{len(options)}A")
        for i, (_v, name, note) in enumerate(options):
            sel = i == idx
            mark = GREEN("▸") if sel else " "
            label = BOLD(name.ljust(16)) if sel else name.ljust(16)
            sys.stdout.write(f"\r\033[K    {mark} {label} {GREY(note)}\n")
        sys.stdout.flush()

    draw()
    while True:
        try:
            k = _read_key()
        except KeyboardInterrupt:
            print()
            raise SystemExit("\n")
        if k == "up":
            idx = (idx - 1) % len(options)
            draw()
        elif k == "down":
            idx = (idx + 1) % len(options)
            draw()
        elif k == "enter":
            return options[idx][0]
        elif k.isdigit() and 1 <= int(k) <= len(options):
            idx = int(k) - 1
            draw()
            return options[idx][0]
