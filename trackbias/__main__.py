#!/usr/bin/env python3
"""
greyhound-racing-track-bias: does early pace win here?

Downloads greyhound results from greyhoundapi.com over a date range you choose,
caches them locally, and works out, for every track and distance, how often the
dog in front at the first split goes on to win, and how often the race is won
from second or from further back.

    python -m trackbias
    python -m trackbias fetch 2024-01-01 2026-09-01
    python -m trackbias bias
    python -m trackbias status

The first run asks for your API key and remembers it. A free key works: it
reads yesterday's racing, which is enough to see the tool work. A live key reaches
the full archive, which is where the numbers start meaning something.

    https://greyhoundapi.com/account
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

from . import ui
from .api import PAGE, ApiError, Client
from .bias import BUCKETS, LABELS, MIN_RACES, baselines, build, rows, skipped
from .prompt import ask_choice, ask_date, parse_when
from .store import (DATA_DIR, Writer, cache_path, cached_ranges, forget_key,
                    load_cached, load_key, old_files, read_files, save_key,
                    whole_files)
from .ui import (AMBER, BLUE, BOLD, DIM, GREEN, GREY, RED, bar, blank,
                 bottom, line, row, rule, set_quiet, step, top)


# ------------------------------------------------------------------- helpers

def _die(msg: str, code: int = 1):
    print(f"\n{msg}\n", file=sys.stderr)
    raise SystemExit(code)


def _valid_date(s: str) -> str:
    """ISO in, ISO out, with relative phrases resolved: `fetch '30 days ago'`
    should work exactly as well as typing it at the prompt does."""
    d = parse_when(s)
    if d is None:
        _die(f"'{s}' is not a date. Use YYYY-MM-DD, e.g. 2026-01-31, or '30 days ago'.")
    return d.isoformat()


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
        _die("No key. Set GAPI_KEY, or run once without --format json and paste one when asked.")

    # Quiet mode is JSON mode: the 429 wait message must not land in the document.
    c = Client(key, verbose=not ui.QUIET)
    try:
        lim = c.check_key()
    except ApiError as e:
        # A refused key is forgotten so the next run asks again. Only the API's
        # own refusal codes count: a 403 from a proxy on the way, or a network
        # failure, is not the key's fault, and throwing it away for one would
        # mean re-pasting it every time the wifi blinks.
        if e.code in ("unauthorized", "key_suspended"):
            forget_key()
            _die(f"{e.message}\n\n  (the saved key has been removed, so you will be asked again)")
        _die(e.message)

    step(1, "Key")
    line(f"{BOLD(lim.tier)}  {GREY('·')}  {lim.per_minute} requests/minute  "
         f"{GREY('·')}  pacing at {lim.pace:.2f}s")
    if load_key() != key:
        save_key(key)
        line(GREY("saved to ~/.greyhoundapi/key"))
    return c


# -------------------------------------------------------------------- fetch

def cmd_fetch(args) -> str:
    """Downloads a range, or finds it on disk. Gives back the file it is in."""
    c = getattr(args, "client", None) or _connect(ask=not ui.QUIET)
    df, dt = _valid_date(args.date_from), _valid_date(args.date_to)
    if df > dt:
        df, dt = dt, df

    # A range ending today is ALWAYS written and never REUSED: today is still
    # filling up, and a half day cached as complete is a wrong answer that looks
    # right. load_cached() makes the reuse decision; the write always happens so
    # the analysis has something to read.
    complete_range = dt < date.today().isoformat()
    where = f"{df} {GREY('..')} {dt}" + (f"  {GREY('·')}  {args.region}" if args.region else "")

    step(2, "Download")
    if not args.refresh and load_cached(df, dt, args.region) is not None:
        line(f"{GREY('already have')} {where}")
        line(GREY(f"cached in {cache_path(df, dt, args.region).name}, nothing fetched"))
        return cache_path(df, dt, args.region)
    line(where)

    # Streamed to disk page by page, so memory stays flat. What an earlier run
    # of the same range left behind is gone on from.
    w = Writer(df, dt, args.region, go_on=complete_range and not args.refresh)
    if w.n:
        line(GREY(f"{w.n:,} races are here from a run that was cut off, going on from there"))
    n, cursor, resumed, total, capped, first, page = w.n, w.cursor, bool(w.n), None, False, None, 0
    span = max(1, (date.fromisoformat(dt) - date.fromisoformat(df)).days)
    began = time.monotonic()

    def stop(why: str) -> None:
        w.leave()
        kept = f"\n\n  {w.n:,} races are kept. The same command goes on from there." if w.n and complete_range else ""
        _die(why + kept)

    try:
        while True:
            try:
                r = c.results_page(df, dt, args.region, cursor)
            except ApiError as e:
                if resumed and page == 0 and e.status == 400:
                    # The place it had reached is no longer known to the API.
                    w.restart()
                    n, cursor, resumed = 0, None, False
                    continue
                if e.status == 403:
                    stop(f"{e.message}\n\n  A free key reads yesterday's racing only. The archive needs a paid plan: "
                         f"https://greyhoundapi.com/pricing")
                stop(f"{e.code}: {e.message}")

            data, meta = r.get("data") or [], r.get("meta") or {}
            following = meta.get("next_cursor")
            if following and following == cursor:
                stop("The API gave the same page twice, so the download was stopped.")
            page += 1
            n += len(data)
            w.add(data, following)

            if page == 1:
                total, capped = meta.get("total"), bool(meta.get("total_capped"))
                if total and not resumed:
                    pages = -(-total // PAGE)
                    if capped:
                        # The API counts no further than this, so it is not the number of races.
                        line(f"{BOLD(f'{total:,} or more')} races  {GREY('·')}  {PAGE} a page, the time left shows below")
                    else:
                        est = f"  {GREY('·')}  about {pages * c.limits.pace / 60:.1f} min" if pages > 1 else ""
                        line(f"{BOLD(f'{total:,}')} races  {GREY('·')}  {pages} page(s) of {PAGE}{est}")

            # One line, rewritten in place. A thousand pages of scrollback tell
            # you nothing that the current line does not.
            if not ui.QUIET:
                day = next((d for d in (_day(x) for x in reversed(data)) if d), None)
                first = first or next((d for d in (_day(x) for x in data) if d), None)
                note = ""
                if day and first:
                    # Races come in order of time, so the day reached says how far it is.
                    done = min(1.0, abs((day - first).days) / span)
                    if done > 0.02 and following:
                        mins = (time.monotonic() - began) * (1 - done) / done / 60
                        note = f"  {GREY('·')}  at {day}  {GREY('·')}  about {max(1, round(mins))} min left"
                print(f"\r     {n:,} races{note}".ljust(78), end="", flush=True)

            cursor = following
            if not cursor:
                break
    except KeyboardInterrupt:
        print()
        stop("Stopped.")

    if not ui.QUIET:
        print("\r" + " " * 78 + "\r", end="")
    if complete_range and total and not capped and not resumed and n < total:
        w.abandon()
        _die(f"Only {n:,} of {total:,} races came, so nothing was saved. Try again in a few minutes.")
    p = w.commit({
        "date_from": df, "date_to": dt, "region": args.region,
        "downloaded_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "api_calls": c.calls, "complete_range": complete_range,
    })
    tail = "" if complete_range else GREY("  ·  re-fetched next run, today is not over")
    line(f"{BOLD(f'{n:,}')} races  {GREY('·')}  {c.calls} API call(s)  "
         f"{GREY('·')}  data/{p.name}{tail}")
    return p


def _day(race: dict):
    """The day of a race, or None."""
    start = race.get("scheduled_start")
    when = race.get("date_local") or (start or {}).get("local") if isinstance(start, dict) or race.get("date_local") else start
    try:
        return date.fromisoformat(str(when)[:10])
    except ValueError:
        return None


# --------------------------------------------------------------------- bias

def cmd_bias(args) -> None:
    as_json = getattr(args, "format", "table") == "json"
    if as_json:
        set_quiet(True)

    # After a download only its own range counts. Asked for by itself, everything on disk does.
    files = getattr(args, "files", None) or whole_files()
    if not files:
        if old_files():
            _die("What is on disk was downloaded by an earlier version, which could stop at 2,000 races.\n"
                 f"  It is not used any more. Download the range again:\n\n  python -m trackbias fetch '1 year ago' yesterday")
        _die("Nothing downloaded yet. Try:\n\n"
             "  python -m trackbias fetch 2026-01-01 2026-08-31")

    # Streamed, so several years costs no more memory than one month.
    step(3, "Track bias")
    grid, pools, stats = build(read_files(files))
    total_all = sum(c["races_all"] for c in grid.values())
    total = sum(c["races"] for c in grid.values())
    line(GREY(f"{total:,} timed races of {total_all:,} usable, "
              f"from {len(files)} file(s) on disk"))
    if stats["duplicates"]:
        # Said out loud, because a silent skip is a count nobody can check.
        line(GREY(f"{stats['duplicates']:,} races held in more than one file, "
                  f"each counted once"))
    blank()

    table = rows(grid, pools, args.min_races)
    thin = skipped(grid, args.min_races)
    base = baselines(pools)

    if not table:
        # Say WHICH problem this is. "Nothing qualified" reads as a broken tool
        # when it usually means the range was short, and reads as a short range
        # when it sometimes means the data had no splits at all.
        if not grid:
            _die("None of the downloaded races carried a clean winner.\n"
                 "  That is a data shape problem, not a threshold. Check one race with:\n\n"
                 "    head -1 data/*.jsonl | python3 -m json.tool | head -40")
        if total == 0:
            _die(f"{total_all:,} usable races, and not one with a split on every runner.\n"
                 "  Sprints carry no split, and where the timing gear did not record one\n"
                 "  the field is null. A longer range over the standard trips fixes this:\n\n"
                 "    python -m trackbias fetch 2025-09-01 2026-08-31")
        pool_cells = [c for c in grid.values() if not args.region or c["region"] == args.region]
        biggest = max(pool_cells or grid.values(), key=lambda c: c["races"])
        _die(f"No track/distance reaches {args.min_races} timed races yet. The largest is "
             f"{biggest['track']} {biggest['distance_m']}m with {biggest['races']:,} "
             f"(of {biggest['races_all']:,} run).\n\n"
             f"  About two thirds of GB races carry splits, so a month is around 130 timed\n"
             f"  races per track and distance, which is too few to measure.\n"
             f"  Fetch a year:      python -m trackbias fetch 2025-09-01 2026-08-31\n"
             f"  Or see it anyway:  python -m trackbias bias --min-races {max(50, biggest['races'])}")

    shown = [r for r in table if not args.region or r["region"] == args.region]
    thin = [t for t in thin if not args.region or t["region"] == args.region]

    # JSON is the whole answer, not a rendering of it: every row, every bucket,
    # the regional baselines, the counts the threshold was applied to, and what
    # was excluded and why. A machine reading this should not have to re-derive
    # anything the tool already knew.
    if as_json:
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
                    "counted": ("winners only, one per race, of complete non-handicap "
                                "races where every placed runner carried a first split"),
                    "excluded": ("handicaps, dead heats, races with any missing split "
                                 "(sprints carry none), and any track/distance under "
                                 "min_races timed races"),
                    "measure": ("the winner's rank at the first split: led, second, "
                                "or third or worse, from how many rivals crossed the "
                                "split before it"),
                },
                "races_analysed": total,
                "races_usable": total_all,
                "races_duplicate_skipped": stats["duplicates"],
                "combinations": len(shown),
                "excluded_thin": len(thin),
                "note": ("Winners only. Every track is read against its region's own "
                         "figures in `regions`: vs_region_pp is the gap between this "
                         "track's leader share and the region's. Significance is a "
                         "chi-squared test of independence between this track/distance "
                         "and the rest of its region across the three buckets, reported "
                         "as p_value; `significant` is p < 0.001, and `profile` names "
                         "which way a significant track leans."),
            },
            "regions": base,
            "combinations": shown,
            "excluded": thin,
        }, indent=1))
        return

    if not shown:
        # Say what IS there. "Nothing for AU" alone leaves you guessing between
        # "no AU data", "not enough AU data" and "the tool is broken".
        by_region = {}
        for cell in grid.values():
            by_region[cell["region"]] = by_region.get(cell["region"], 0) + cell["races"]
        near = [cc for cc in grid.values() if cc["region"] == args.region]

        top(BOLD("NOTHING TO SHOW") + GREY(f" · {args.region}"))
        if not near:
            row(f"No {BOLD(args.region)} races in what you have downloaded.")
            row("")
            row(GREY("On disk, timed races:"))
            for rg, cnt in sorted(by_region.items(), key=lambda kv: -kv[1]):
                row(f"  {BOLD(rg)}   {cnt:,} races")
            row("")
            row("Fetch some:")
            row("  " + BOLD(f"python -m trackbias --region {args.region}"))
        else:
            big = max(near, key=lambda cc: cc["races"])
            n_big = big["races"]
            n_big_s = f"{n_big:,}"
            row(f"{BOLD(args.region)} races are here, but no track and distance reaches "
                f"{args.min_races} timed races.")
            row("")
            row(f"Largest: {BOLD(big['track'])} {big['distance_m']}m "
                f"{GREY('·')} {BOLD(n_big_s)} timed of {big['races_all']:,}")
            row("")
            row(GREY("A week is a few hundred races per combination, and only some carry splits."))
            row("")
            row("Fetch a year:")
            row("  " + BOLD(f"python -m trackbias --region {args.region} '1 year ago' yesterday"))
            row("Or lower the bar:")
            row("  " + BOLD(f"python -m trackbias bias --region {args.region} "
                            f"--min-races {max(50, n_big)}"))
        bottom()
        print()
        raise SystemExit(1)

    # ---- headline ------------------------------------------------------
    strong = [r for r in shown if r["significant"]]
    regions_shown = sorted({r["region"] for r in shown})
    title_region = args.region or " + ".join(regions_shown)
    n_shown = f"{len(shown)}"
    n_races = f"{sum(r['races'] for r in shown):,}"
    top(BOLD("TRACK BIAS") + GREY(f" · {title_region}"))
    row(f"{BOLD(n_shown)} track/distance combinations, {BOLD(n_races)} races with a "
        f"split on every runner")
    row(GREY(f"{args.min_races}+ timed races each · {len(strong)} run measurably "
             f"differently from their region"))
    row(GREY("chi-squared against the rest of the region, p < 0.001"))
    rule()

    # ---- the regional baselines ----------------------------------------
    row(BOLD("Region-wide, where the winner was at the split")
        + GREY("  · the baseline"))
    row("")
    for rg in regions_shown:
        b = base.get(rg)
        if not b:
            continue
        led = BOLD(f"{b['led']:.1f}%")
        sec = BOLD(f"{b['second']:.1f}%")
        thr = BOLD(f"{b['third_or_worse']:.1f}%")
        nr = f"{b['races']:,} races"
        row(f"  {BOLD(rg.ljust(3))} led {led}   second {sec}   third or worse {thr}   {GREY(nr)}")
    rule()

    # ---- the most distinctive, with bars --------------------------------
    row(BOLD("Where the track matters most") + GREY("  · furthest from the regional average"))
    row("")
    verdicts = {
        "early_pace": GREEN("early pace wins"),
        "come_from_behind": BLUE("finishers get there"),
        "average": AMBER("not proven"),
    }
    for r in shown[:6]:
        d = r["vs_region_pp"]
        diff = GREEN(f"{d:+.1f}") if d >= 0 else RED(f"{d:+.1f}")
        # Padded BEFORE colouring, or the escape codes count towards the width.
        name = r["track"][:16].ljust(16)
        dist = (str(r["distance_m"]) + "m").ljust(5)
        timed = f"{r['races']:,} timed".ljust(12)
        lead = f"{r['leader_pct']:.1f}%"
        row(f"{BOLD(name)} {GREY(dist)} {GREY(timed)} leader {BOLD(lead)} {diff}  "
            f"{verdicts[r['profile']]}")
        bk = r["buckets"]
        up = max(BUCKETS, key=lambda k: bk[k]["vs_region_pp"])
        down = min(BUCKETS, key=lambda k: bk[k]["vs_region_pp"])
        for k in BUCKETS:
            v = bk[k]
            mark = GREEN("▸") if k == up else (RED("▸") if k == down else " ")
            dd = v["vs_region_pp"]
            vd = GREEN(f"{dd:+5.1f}") if dd >= 0 else RED(f"{dd:+5.1f}")
            pct = f"{v['pct']:5.1f}%"
            row(f"  {mark} {LABELS[k].ljust(20)} {bar(v['pct'], 22, v['region_pct'], scale=80)} "
                f"{BOLD(pct)} {vd}")
        row("")
    rule()

    # ---- the full grid, compact ----------------------------------------
    row(BOLD("Every combination") + GREY("  · green above the regional average, red below"))
    row("")
    # 64 visible characters, because row() prints into a 78-wide box.
    hdr = (f"{'Track':<14}{'Dist':>6}{'Timed':>8}{'Split':>7}  "
           f"{'Led':>6}{'2nd':>6}{'3rd+':>6}  {'vs avg':>7}")
    row(GREY(hdr))
    for r in shown:
        bk = r["buckets"]
        cells = ""
        for k in BUCKETS:
            v = bk[k]
            txt = f"{v['pct']:5.1f}"
            cells += " " + (GREEN(txt) if v["vs_region_pp"] >= 0 else RED(txt))
        sig = GREEN("*") if r["significant"] else " "
        d = f"{r['vs_region_pp']:+6.1f}"
        split = f"{r['split_pct']:.0f}%"
        dist = str(r["distance_m"]) + "m"
        row(f"{r['track'][:14]:<14}{dist:>6}{r['races']:>8,}{split:>7}  {cells}  {BOLD(d)}{sig}")
    row("")
    row(GREY("Split = the share of this track's races that carried a full set of splits."))
    row(GREY("vs avg = leader share against the regional figure.  * = p < 0.001"))

    if thin:
        rule()
        row(AMBER(f"{len(thin)} combination(s) left out")
            + GREY(f"  · under {args.min_races} timed races, a percentage is noise"))
        for t in thin[:4]:
            row(GREY(f"  {t['track']} {t['distance_m']}m: {t['races']:,} timed "
                     f"of {t['races_all']:,}  ({t['reason']})"))
        if len(thin) > 4:
            row(GREY(f"  … and {len(thin) - 4} more"))
        none = [t for t in thin if t["races"] == 0]
        if none:
            row(GREY(f"  {len(none)} of them carry no split at all (sprints never do)"))
    bottom()
    print()

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["track", "region", "distance_m", "races_timed", "races_all",
                        "split_pct", "typical_field", "led_pct", "second_pct",
                        "third_or_worse_pct", "region_led_pct", "vs_region_pp",
                        "chi2", "p_value", "significant", "profile"])
            for tr in shown:
                bk = tr["buckets"]
                w.writerow([tr["track"], tr["region"], tr["distance_m"], tr["races"],
                            tr["races_all"], tr["split_pct"], tr["typical_field"],
                            bk["led"]["pct"], bk["second"]["pct"],
                            bk["third_or_worse"]["pct"], bk["led"]["region_pct"],
                            tr["vs_region_pp"], tr["chi2"], tr["p_value"],
                            tr["significant"], tr["profile"]])
        print(f"\n  written to {args.csv}")
    print()


# ---------------------------------------------------------------------- run

def _racing(client: Client, region: str) -> str:
    """How many tracks of a region race at the moment, as the API has it."""
    if not hasattr(client, "racing"):
        try:
            client.racing = [t.get("region") for t in client.tracks()]
        except ApiError:
            client.racing = []
    n = client.racing.count(region)
    return f"{n} track{'' if n == 1 else 's'} racing now" if n else ""


def cmd_run(args) -> None:
    """Key, region, range, fetch, analyse: one command.

    Three separate steps suit the person writing a tool rather than anyone using
    it: every extra command is another chance to run the wrong one, in the
    wrong order, or to stop after the download and never see the point.

    Anything already cached is not re-fetched, so a second run is instant.
    """
    end_default = date.today() - timedelta(days=1)   # today is still filling up
    start_default = end_default - timedelta(days=364)

    region = args.region
    df = args.date_from
    dt = args.date_to

    client = None
    as_json = getattr(args, "format", "table") == "json"
    if as_json:
        # Nothing but the document reaches stdout.
        set_quiet(True)
        # And it cannot stop to ask: a script piping this has nobody at the
        # keyboard. Say exactly which argument is missing rather than hanging.
        if region is None and not args.both:
            _die("--format json cannot ask questions.\n\n"
                 "  Give it everything on the command line:\n\n"
                 "    python -m trackbias --format json --region GB 2025-09-01 2026-08-31\n"
                 "    python -m trackbias --format json --all '6 months ago' yesterday\n")

    if not as_json and not args.yes and (region is None or df is None):
        top(BOLD("GREYHOUND TRACK BIAS"))
        row("Does early pace win here? Where the winner was at the first split,")
        row("at every track and distance.")
        row(GREY("Counted from real results. Nothing is guessed."))
        bottom()
        # The key first: it is needed anyway, and with it the choices can say what there is.
        client = _connect()
        print()

        if region is None:
            region = ask_choice("Region", [
                ("GB", "Great Britain", _racing(client, "GB")),
                ("AU", "Australia", _racing(client, "AU")),
                ("IE", "Ireland", _racing(client, "IE")),
                (None, "All of them", "everything we hold"),
            ], default=1)
            print()

        if df is None:
            hint = "a date, or how long ago: '30 days ago', '6 months'"
            print(f"  {BOLD('Range')}   {DIM(hint)}")
            d_from = ask_date("From", start_default)
            d_to = ask_date("To", end_default)
            if d_from > d_to:
                d_from, d_to = d_to, d_from
            df, dt = d_from.isoformat(), d_to.isoformat()
            print()

    df = _valid_date(df) if df else start_default.isoformat()
    dt = _valid_date(dt) if dt else end_default.isoformat()
    if df > dt:
        df, dt = dt, df

    # 1. fetch, or notice it is already here
    got = cmd_fetch(argparse.Namespace(
        date_from=df, date_to=dt, region=region, refresh=False, client=client, func=None))

    # 2. straight into the analysis, no second command
    cmd_bias(argparse.Namespace(
        min_races=args.min_races, region=region, csv=args.csv,
        date_from=df, date_to=dt, files=[got],
        format=getattr(args, "format", "table"), func=None))


# ------------------------------------------------------------------- status

def cmd_status(args) -> None:
    key = load_key()
    print(f"  key: {'saved' if key else 'not saved'}"
          + (f" ({key[:14]}…)" if key else ""))
    got = cached_ranges()
    old = old_files()
    if old:
        print(f"  not used: {len(old)} file(s) of an earlier version, which could stop at 2,000 races. They can be deleted.")
    if not got:
        print("  data: nothing downloaded yet\n")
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
        prog="trackbias", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    # Not required: `python -m trackbias` on its own runs the whole thing, which
    # is what someone who has just cloned this actually wants.
    sub = p.add_subparsers(dest="cmd", required=False)

    f = sub.add_parser("fetch", help="download results for a date range")
    f.add_argument("date_from")
    f.add_argument("date_to", nargs="?", default=date.today().isoformat())
    f.add_argument("--region", choices=["GB", "AU", "IE"], default=None)
    f.add_argument("--refresh", action="store_true", help="re-download even if cached")
    f.set_defaults(func=cmd_fetch)

    b = sub.add_parser("bias", help="compute track bias from what you have downloaded")
    b.add_argument("--min-races", type=int, default=MIN_RACES)
    b.add_argument("--region", choices=["GB", "AU", "IE"], default=None)
    b.add_argument("--csv", default=None, help="also write a CSV")
    b.add_argument("--format", choices=["table", "json"], default="table")
    b.set_defaults(func=cmd_bias)

    r = sub.add_parser("run", help="fetch and analyse in one go (the default)")
    r.add_argument("date_from", nargs="?", default=None)
    r.add_argument("date_to", nargs="?", default=None)
    r.add_argument("--region", choices=["GB", "AU", "IE"], default=None)
    r.add_argument("--all", "--both", dest="both", action="store_true", help="every region, no prompt")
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
