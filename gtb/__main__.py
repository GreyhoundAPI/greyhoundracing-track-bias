#!/usr/bin/env python3
"""
greyhound-racing-track-bias — which trap actually wins, and where.

Downloads greyhound results from greyhoundapi.com over a date range you choose,
caches them locally, and works out the trap bias for every track and distance.

    python -m gtb fetch 2024-01-01 2026-09-01
    python -m gtb bias
    python -m gtb status

The first run asks for your API key and remembers it. A free key works — the
results endpoint is on the free tier for a rolling seven-day window, which is
enough to see the tool work; a live key reaches the full archive, which is where
the numbers start meaning something.

    https://greyhoundapi.com/account
"""

from __future__ import annotations

import argparse
import csv
import os
import json
import sys
from datetime import date, datetime, timedelta, timezone

from .api import ApiError, Client
from .bias import MIN_RACES, build, rows, skipped
from .prompt import ask_choice, ask_date, parse_when
from . import ui
from .ui import (AMBER, BLUE, BOLD, DIM, GREEN, GREY, LINE, RED, bar,
                 bottom, line, row, rule, set_quiet, step, top)


def _quiet() -> bool:
    return ui.QUIET
from .store import (DATA_DIR, Writer, cache_path, cached_ranges, forget_key,
                    load_cached, load_key, read_all, save_key)


# ------------------------------------------------------------------- helpers

def _die(msg: str, code: int = 1):
    print(f"\n{msg}\n", file=sys.stderr)
    raise SystemExit(code)


def _valid_date(s: str) -> str:
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return s
    except ValueError:
        _die(f"'{s}' is not a date. Use YYYY-MM-DD, e.g. 2026-01-31.")


def _connect(ask: bool = True) -> Client:
    """Get a working client, or explain exactly why not.

    The key is CHECKED before any work starts. /v1/usage does not count against
    the rate limit, so this costs nothing and turns 'it failed somewhere around
    request 400' into 'your key was refused, here is where to get one'.
    """
    key = load_key()
    if not key and ask:
        print("No API key saved.\n")
        print("  A free key takes an email and nothing else: https://greyhoundapi.com/account")
        print("  It is stored in ~/.greyhoundapi/key, readable only by you.\n")
        try:
            key = input("  Paste your key: ").strip()
        except (EOFError, KeyboardInterrupt):
            _die("Cancelled.")
    if not key:
        _die("No key. Set GAPI_KEY, or run any command and paste one when asked.")

    c = Client(key)
    try:
        lim = c.check_key()
    except ApiError as e:
        forget_key()
        _die(f"{e.message}\n\n  (the saved key has been removed, so you will be asked again)")

    if load_key() != key:
        save_key(key)
        if not _quiet():
            print(f"  {GREY('saved to ~/.greyhoundapi/key')}")

    step(1, "Key")
    line(f"{BOLD(lim.tier)}  {GREY('·')}  {lim.per_minute} requests/minute  "
         f"{GREY('·')}  pacing at {lim.pace:.2f}s")
    return c


# -------------------------------------------------------------------- fetch

def cmd_fetch(args) -> None:
    c = _connect()
    df, dt = _valid_date(args.date_from), _valid_date(args.date_to)
    if df > dt:
        df, dt = dt, df

    # A range ending today is not cached: today is still filling up, and a
    # half-day cached as if complete is a wrong answer that looks right.
    # ALWAYS written. Whether it can be REUSED is a separate question, answered
    # in load_cached() — a range ending today is saved so the analysis can read
    # it, and re-fetched next run because the day was not finished.
    today = date.today().isoformat()
    complete_range = dt < today

    if not args.refresh:
        got = load_cached(df, dt, args.region)
        if got is not None:
            step(2, "Download")
            line(f"{GREY('already have')} {df} {GREY('..')} {dt}"
                 + (f"  {GREY('·')}  {args.region}" if args.region else ""))
            line(GREY(f"cached in {cache_path(df, dt, args.region).name} — nothing fetched"))
            return

    step(2, "Download")
    line(f"{df} {GREY('..')} {dt}" + (f"  {GREY('·')}  {args.region}" if args.region else ""))

    # Streamed to disk page by page. Holding a year in memory is what corrupted
    # a good cache file the first time this ran.
    w = Writer(df, dt, args.region)
    n, page, pages = 0, 1, None

    try:
        while True:
            try:
                r = c.results_page(df, dt, page, args.region, limit=200)
            except ApiError as e:
                if e.code == "outside_sandbox_window":
                    _die(f"{e.message}\n\n  A free key reaches back 7 days. For the archive you "
                         f"need a live key: https://greyhoundapi.com/pricing")
                _die(f"{e.code}: {e.message}")

            data = r.get("data", [])
            meta = r.get("meta", {})
            n += len(data)
            if w:
                w.add(data)

            if pages is None:
                pages = meta.get("total_pages") or 1
                total = meta.get("total")
                if total:
                    est = f"  {GREY('·')}  about {pages * c.limits.pace / 60:.1f} min" if pages > 1 else ""
                    line(f"{BOLD(f'{total:,}')} races  {GREY('·')}  {pages} page(s) of 200{est}")

            # One line, rewritten in place. 236 pages of scrollback tells you
            # nothing that the current line does not.
            left = f"  {GREY('·')}  {c.limits.remaining} req left" if c.limits.remaining is not None else ""
            if not _quiet():
                print(f"\r     page {page}/{pages}  {GREY('·')}  {n:,} races{left}   ",
                      end="", flush=True)

            nxt = meta.get("next_page")
            if not nxt or page >= (pages or 1):
                break
            page = nxt
    except KeyboardInterrupt:
        if w:
            w.abandon()
        print("\n\n  stopped — nothing written\n")
        return

    if not _quiet():
        print("\r" + " " * 70 + "\r", end="")
    p = w.commit({
        "date_from": df, "date_to": dt, "region": args.region,
        "downloaded_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "api_calls": c.calls, "complete_range": complete_range,
    })
    tail = "" if complete_range else GREY("  ·  re-fetched next run, today is not over")
    line(f"{BOLD(f'{n:,}')} races  {GREY('·')}  {c.calls} API call(s)  "
         f"{GREY('·')}  data/{p.name}{tail}")


# --------------------------------------------------------------------- bias

def cmd_bias(args) -> None:
    if getattr(args, "format", "table") == "json":
        set_quiet(True)

    files = sorted(DATA_DIR.glob("results_*.jsonl"))
    if not files:
        _die("Nothing downloaded yet. Try:\n\n"
             "  python -m gtb fetch 2026-01-01 2026-08-31")

    # Streamed, so several years costs no more memory than one month.
    step(3, "Trap bias")
    grid = build(read_all())
    total = sum(c["races"] for c in grid.values())
    line(GREY(f"{total:,} usable races from {len(files)} file(s) on disk"))
    print()
    table = rows(grid, args.min_races)
    thin = skipped(grid, args.min_races)

    if not table:
        # Say WHICH of the two problems this is. "Nothing qualified" reads as a
        # broken tool when it usually means the range was short, and reads as a
        # short range when it sometimes means the data had no usable runners.
        if not grid:
            _die("None of the downloaded races carried a trap-identified winner.\n"
                 "  That is a data shape problem, not a threshold — check one race with:\n\n"
                 "    head -1 data/*.jsonl | python3 -m json.tool | head -40")
        biggest = max(grid.values(), key=lambda c: c["races"])
        _die(f"No track/distance reaches {args.min_races} races yet — the largest is "
             f"{biggest['track']} {biggest['distance_m']}m with {biggest['races']:,}.\n\n"
             f"  A month is about 200 races per track/distance, which is too few to measure.\n"
             f"  Fetch a year:   python -m gtb fetch 2025-09-01 2026-08-31\n"
             f"  Or see it anyway:  python -m gtb bias --min-races {max(50, biggest['races'])}")

    shown = [r for r in table if not args.region or r["region"] == args.region]

    # JSON is the whole answer, not a rendering of it: every row, every trap,
    # the counts the threshold was applied to, and what was excluded. A machine
    # reading this should not have to re-derive anything the tool already knew.
    if getattr(args, "format", "table") == "json":
        print(json.dumps({
            "meta": {
                "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source": "greyhoundapi.com/v1/results",
                # The criteria, stated. A file found six months from now should
                # say what it covers without anyone having to remember the
                # command that produced it.
                "criteria": {
                    "date_from": getattr(args, "date_from", None),
                    "date_to": getattr(args, "date_to", None),
                    "region": args.region or "all",
                    "min_races": args.min_races,
                    "counted": "winners only, one per race",
                    "excluded": "dead heats, races without a trap-identified winner, "
                                "and any track/distance under min_races",
                },
                "races_analysed": total,
                "combinations": len(shown),
                "excluded_thin": len(thin),
                "note": ("Winners only. even_pct is the share one trap would win if the "
                         "draw were irrelevant, from the measured field size. spread_pp "
                         "describes the gap between best and worst trap; significance is "
                         "the chi-squared test in p_value, and `significant` is p < 0.001."),
            },
            "combinations": shown,
            "excluded": thin,
        }, indent=1))
        return
    if not shown:
        # Say what IS there. "Nothing for AU" alone leaves you guessing between
        # "no AU data", "not enough AU data" and "the tool is broken".
        by_region: dict[str, int] = {}
        for cell in grid.values():
            by_region[cell["region"]] = by_region.get(cell["region"], 0) + cell["races"]
        near = [cc for cc in grid.values() if cc["region"] == args.region]

        top(BOLD("NOTHING TO SHOW") + GREY(f" · {args.region}"))
        if not near:
            row(f"No {BOLD(args.region)} races in what you have downloaded.")
            row("")
            row(GREY("On disk:"))
            for rg, cnt in sorted(by_region.items(), key=lambda kv: -kv[1]):
                row(f"  {BOLD(rg)}   {cnt:,} races")
            row("")
            row("Fetch some:")
            row(f"  {BOLD('python -m gtb --region ' + str(args.region))}")
        else:
            big = max(near, key=lambda cc: cc["races"])
            n_big = big["races"]
            row(f"{BOLD(args.region)} races are here, but no track and distance reaches "
                f"{args.min_races}.")
            row("")
            row(f"Largest: {BOLD(big['track'])} {big['distance_m']}m "
                f"{GREY('·')} {BOLD(format(n_big, ','))} races")
            row("")
            row(GREY("A week is a few hundred races per combination — too few to measure."))
            row("")
            row("Fetch a year:")
            row(f"  {BOLD('python -m gtb --region ' + str(args.region) + " '1 year ago' yesterday")}")
            row("Or lower the bar:")
            row(f"  {BOLD('python -m gtb bias --region ' + str(args.region) + ' --min-races ' + str(max(50, n_big)))}")
        bottom()
        print()
        raise SystemExit(1)


    # ---- headline ------------------------------------------------------
    strong = [r for r in shown if r.get("significant")]
    top(BOLD("TRAP BIAS") + GREY(f" · {args.region or 'GB + AU'}"))
    row(f"{BOLD(f'{len(shown)}')} track/distance combinations, "
        f"{BOLD(f'{sum(r['races'] for r in shown):,}')} races")
    row(GREY(f"{args.min_races}+ races each · {len(strong)} where the draw is "
             f"measurably not neutral (chi-squared, p < 0.001)"))
    rule()

    # ---- the strongest, with bars --------------------------------------
    row(BOLD("Where the draw matters most"))
    row("")
    for r in shown[:6]:
        even = r["even_pct"]
        best = max(r["traps"].items(), key=lambda kv: kv[1]["pct"])
        worst = min(r["traps"].items(), key=lambda kv: kv[1]["pct"])
        verdict = GREEN("real") if r.get("significant") else AMBER("not proven")
        row(f"{BOLD(r['track'][:18]):<18} {GREY(str(r['distance_m']) + 'm'):<7} "
            f"{GREY(f'{r['races']:,} races'):<14} "
            f"spread {BOLD(f'{r['spread_pp']:.1f}pp')}  {verdict}")
        for t in range(1, 7):
            v = r["traps"].get(t)
            if not v:
                continue
            d = v["vs_even"]
            mark = GREEN("▸") if t == best[0] else (RED("▸") if t == worst[0] else " ")
            diff = (GREEN(f"{d:+5.1f}") if d >= 0 else RED(f"{d:+5.1f}"))
            row(f"  {mark} Trap {t}  {bar(v['pct'], 24, even)} "
                f"{BOLD(f'{v['pct']:5.1f}%')} {diff}")
        row("")
    rule()

    # ---- the full grid, compact ----------------------------------------
    row(BOLD("Every combination") + GREY("  · green above the even share, red below"))
    row("")
    # 76 visible characters, because row() prints into a 78-wide box. The first
    # version was 85 and pushed the right border off the end.
    row(GREY(f"{'Track':<14}{'Dist':>6}{'Races':>8}  " +
             "".join(f"T{t}".rjust(6) for t in range(1, 7)) + " Spread"))
    for r in shown:
        even = r["even_pct"]
        cells = ""
        for t in range(1, 7):
            v = r["traps"].get(t)
            if not v:
                cells += GREY("     —")
                continue
            txt = f"{v['pct']:5.1f}"
            cells += (GREEN(txt) if v["vs_even"] >= 0 else RED(txt)) + " "
        sig = GREEN("*") if r.get("significant") else " "
        row(f"{r['track'][:14]:<14}{str(r['distance_m']) + 'm':>6}"
            f"{r['races']:>8,}  {cells}{BOLD(f"{r['spread_pp']:5.1f}")}{sig}")

    if thin:
        rule()
        row(AMBER(f"{len(thin)} combination(s) left out") +
            GREY(f" — under {args.min_races} races, where a percentage is noise"))
        for t in thin[:4]:
            row(GREY(f"  {t['track']} {t['distance_m']}m — {t['races']} races"))
        if len(thin) > 4:
            row(GREY(f"  … and {len(thin) - 4} more"))
    bottom()
    print()

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["track", "region", "distance_m", "races", "typical_field",
                        "even_pct", "std_error_pp", "spread_pp", "chi2", "p_value", "significant"]
                       + [f"trap{t}_pct" for t in range(1, 7)])
            for tr in table:
                w.writerow([tr["track"], tr["region"], tr["distance_m"], tr["races"],
                            tr["typical_field"], tr["even_pct"], tr["std_error_pp"],
                            tr["spread_pp"], tr["chi2"], tr["p_value"], tr["significant"]]
                           + [(tr["traps"].get(t) or {}).get("pct", "") for t in range(1, 7)])
        print(f"\n  written to {args.csv}")
    print()


# ---------------------------------------------------------------------- run

def cmd_run(args) -> None:
    """Key, region, range, fetch, analyse — one command.

    Three separate steps suited me writing it rather than anyone using it: every
    extra command is another chance to run the wrong one, in the wrong order, or
    to stop after the download and never see the point.

    Anything already cached is not re-fetched, so a second run is instant.
    """
    end_default = date.today() - timedelta(days=1)   # today is still filling up
    start_default = end_default - timedelta(days=364)

    region = args.region
    df = args.date_from
    dt = args.date_to

    as_json = getattr(args, "format", "table") == "json"
    if as_json:
        # Narration to stderr, so `> bias.json` is a valid document and you can
        # still watch it work.
        set_quiet(True)
        # And it cannot stop to ask: a script piping this has nobody at the
        # keyboard. Say exactly which argument is missing rather than hanging.
        if region is None and not args.both:
            _die("--format json cannot ask questions.\n\n"
                 "  Give it everything on the command line:\n\n"
                 "    python -m gtb --format json --region GB 2025-09-01 2026-08-31\n"
                 "    python -m gtb --format json --both '6 months ago' yesterday\n")

    if not as_json and not args.yes and (region is None or df is None):
        top(BOLD("GREYHOUND TRAP BIAS"))
        row("Which trap wins, at every track and distance.")
        row(GREY("Counted from real results. Nothing is guessed."))
        bottom()
        print()

        if region is None:
            region = ask_choice("Region", [
                ("GB", "Great Britain", "24 tracks, from 2018"),
                ("AU", "Australia", "15 tracks, from 2022"),
                (None, "Both", "everything we hold"),
            ], default=1)
            print()

        if df is None:
            print(f"  {BOLD('Range')}   {DIM("a date, or how long ago — '30 days ago', '6 months'")}")
            d_from = ask_date("From", start_default)
            d_to = ask_date("To", end_default)
            if d_from > d_to:
                d_from, d_to = d_to, d_from
            df, dt = d_from.isoformat(), d_to.isoformat()
            print()

    df = df or start_default.isoformat()
    dt = dt or end_default.isoformat()

    # 1. fetch, or notice it is already here
    cmd_fetch(argparse.Namespace(
        date_from=df, date_to=dt, region=region, refresh=False, func=None))

    # 2. straight into the analysis — no second command
    cmd_bias(argparse.Namespace(
        min_races=args.min_races, region=region, csv=args.csv,
        date_from=df, date_to=dt,
        format=getattr(args, "format", "table"), func=None))


# ------------------------------------------------------------------- status

def cmd_status(args) -> None:
    key = load_key()
    print(f"  key: {'saved' if key else 'not saved'}"
          + (f" ({key[:14]}…)" if key else ""))
    got = cached_ranges()
    if not got:
        print(f"  data: nothing downloaded yet\n")
        return
    print(f"  data: {len(got)} file(s) in {DATA_DIR}")
    for name, n in got:
        print(f"    {name}  {n:,} races")
    print()


def cmd_forget(args) -> None:
    print("  key removed\n" if forget_key() else "  no key was saved\n")


# ---------------------------------------------------------------------- main

def main(argv=None) -> None:
    p = argparse.ArgumentParser(
        prog="gtb", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    # Not required: `python -m gtb` on its own runs the whole thing, which is
    # what someone who has just cloned this actually wants.
    sub = p.add_subparsers(dest="cmd", required=False)

    f = sub.add_parser("fetch", help="download results for a date range")
    f.add_argument("date_from")
    f.add_argument("date_to", nargs="?", default=date.today().isoformat())
    f.add_argument("--region", choices=["GB", "AU"], default=None)
    f.add_argument("--refresh", action="store_true", help="re-download even if cached")
    f.set_defaults(func=cmd_fetch)

    b = sub.add_parser("bias", help="compute trap bias from what you have downloaded")
    b.add_argument("--min-races", type=int, default=MIN_RACES)
    b.add_argument("--region", choices=["GB", "AU"], default=None)
    b.add_argument("--csv", default=None, help="also write a CSV")
    b.add_argument("--format", choices=["table", "json"], default="table")
    b.set_defaults(func=cmd_bias)

    r = sub.add_parser("run", help="fetch and analyse in one go (the default)")
    r.add_argument("date_from", nargs="?", default=None)
    r.add_argument("date_to", nargs="?", default=None)
    r.add_argument("--region", choices=["GB", "AU"], default=None)
    r.add_argument("--both", action="store_true", help="both regions, no prompt")
    r.add_argument("--min-races", type=int, default=MIN_RACES)
    r.add_argument("--csv", default=None)
    r.add_argument("-y", "--yes", action="store_true", help="skip the prompts")
    r.add_argument("--format", choices=["table", "json"], default="table",
                   help="json prints the data and asks nothing")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("status", help="what is saved locally")
    s.set_defaults(func=cmd_status)

    g = sub.add_parser("forget-key", help="remove the saved key")
    g.set_defaults(func=cmd_forget)

    # Decide BEFORE parsing. Letting argparse try first and falling back after
    # does not work: it errors and exits on `--region GB` rather than returning,
    # so the fallback never runs.
    argv = list(sys.argv[1:] if argv is None else argv)
    known = {"fetch", "bias", "run", "status", "forget-key", "-h", "--help"}
    if not argv or argv[0] not in known:
        argv = ["run"] + argv

    args = p.parse_args(argv)
    try:
        args.func(args)
    except KeyboardInterrupt:
        print("\n  stopped\n")
    except BrokenPipeError:
        # `| head` closes the pipe once it has what it wants. That is normal and
        # not our problem, but Python prints a scary traceback about it at
        # interpreter shutdown unless stdout is closed deliberately first.
        try:
            sys.stdout.close()
        except Exception:
            pass
        os._exit(0)


if __name__ == "__main__":
    main()
