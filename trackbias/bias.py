"""
Turning results into track bias.

Trap bias asks which box wins. Track bias asks which kind of run wins: the dog
that reaches the first split in front, or one that has to come past it. Some
tracks are won from the front and some are not, and the difference is the
character of the track.

The arithmetic is trivial. The care is entirely in refusing to report a number
that cannot carry the weight someone will put on it.
"""

from __future__ import annotations

import math
from collections import defaultdict

# Below this, a percentage is noise wearing a finding's clothes.
#
# The early leader wins somewhere near half of the races it leads, and the
# standard error on a share like that is sqrt(p(1-p)/n): 5 points at 100 races,
# 2.5 at 400, 1.3 at 1,500. The gaps between tracks are a few points wide, so
# 400 is where a difference starts to be readable rather than a fortnight's
# luck. Only TIMED races count towards it, because only they say who led.
#
# The count is printed on every row regardless, so nobody has to take this
# threshold on trust.
MIN_RACES = 400

# The three ways a race can be won, by where the winner was at the split.
BUCKETS = ("led", "second", "third_or_worse")
LABELS = {
    "led": "Led at the split",
    "second": "Second at the split",
    "third_or_worse": "Third or worse",
}


# ---------------------------------------------------------------- significance

def _gamma_q(a: float, x: float) -> float:
    """Regularised upper incomplete gamma Q(a, x).

    Written out because this tool has no dependencies, and a chi-squared p-value
    is not worth pulling in scipy for. Series below the crossover, continued
    fraction above: the standard split, accurate to well past the precision
    anyone needs from a p-value.
    """
    if x < 0 or a <= 0:
        return 1.0
    if x == 0:
        return 1.0
    gln = math.lgamma(a)

    if x < a + 1.0:                       # series
        ap, total, term = a, 1.0 / a, 1.0 / a
        for _ in range(500):
            ap += 1
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-12:
                break
        return 1.0 - total * math.exp(-x + a * math.log(x) - gln)

    # continued fraction
    tiny = 1e-300
    b, c, d = x + 1.0 - a, 1.0 / tiny, 1.0 / (x + 1.0 - a)
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    return math.exp(-x + a * math.log(x) - gln) * h


def chi_square_2xk(cell: list, rest: list) -> tuple:
    """Does this track and distance get won differently from the rest of its region?

    There is no even share to test against here. The early leader wins more
    than its share of races everywhere, so "is this uniform" is the wrong
    question; the honest one is "is this different from everywhere else". That
    is a 2 x k test of independence: one row is this track and distance, the
    other is every other timed race in the same region, and the columns are the
    three buckets.

    The comparison is against the REST of the region, not the whole of it, so a
    big track is never measured against a baseline it makes up a quarter of.

    Returns (chi2, p). Small p means the track is doing something.
    """
    cols = [(a, b) for a, b in zip(cell, rest) if a + b > 0]
    if len(cols) < 2:
        return 0.0, 1.0
    n_cell = sum(a for a, _ in cols)
    n_rest = sum(b for _, b in cols)
    n = n_cell + n_rest
    if n_cell == 0 or n_rest == 0:
        return 0.0, 1.0

    chi2 = 0.0
    for a, b in cols:
        col = a + b
        ea = n_cell * col / n
        eb = n_rest * col / n
        chi2 += (a - ea) ** 2 / ea + (b - eb) ** 2 / eb
    p = _gamma_q((len(cols) - 1) / 2.0, chi2 / 2.0)
    return chi2, p


# ------------------------------------------------------------------- counting

def _split(p: dict):
    """A runner's first split, or None. A null split is the timing gear not
    recording one; a zero or negative split is a placeholder, and is treated
    the same way rather than counted as the fastest dog in the race."""
    s = p.get("sectional_s")
    try:
        s = float(s)
    except (TypeError, ValueError):
        return None
    return s if s > 0 else None


def _buckets(ranks: dict) -> list:
    """Rank 1, rank 2, everything behind that."""
    return [ranks.get(1, 0), ranks.get(2, 0),
            sum(n for r, n in ranks.items() if r >= 3)]


def build(races) -> tuple:
    """Group results into track / distance / winner's-rank-at-the-split counts.

    Each winner is placed by how many rivals crossed the split before it. That
    is a count, not a time, on purpose: splits are timed to a fixed point on the
    track, so they only compare within one race, and within one race a rank is
    all that is needed. Where two dogs share the fastest split neither is
    counted as ahead of the other, so a winner that tied for the lead led.

    A race counts when every placed runner carries a split. Half a field with
    splits cannot say who led, so the race is set aside rather than guessed at,
    and it is still counted so the coverage can be printed beside the result.

    Handicaps are out: runners start from different marks, so the first dog to
    the split is the one with the shortest run, not the fastest away.

    Only WINNERS are counted. The first past the post is observed; beaten
    distances are a judge's estimate and any placing built on one inherits it.

    Every race counts ONCE. Two cached ranges that overlap (a year, then the
    same year plus a month) hold the same races twice on disk, and counting
    them twice doubles the sample and halves the p-value without changing a
    single percentage, which is the worst kind of wrong: it looks right. The
    first file to hold a race_id wins and the copies are counted and reported.

    Returns (grid, pools, stats): the per track/distance cells, the per-region
    totals the cells are compared against, and what was skipped on the way.
    """
    grid = defaultdict(lambda: {
        "track": "", "region": "", "distance_m": 0,
        "races_all": 0, "races": 0,
        "ranks": defaultdict(int), "fields": defaultdict(int),
    })
    pools = defaultdict(lambda: {"races": 0, "ranks": defaultdict(int)})
    stats = {"duplicates": 0}
    seen = set()

    for r in races:
        rid = r.get("race_id")
        if rid is not None:
            if rid in seen:
                stats["duplicates"] += 1
                continue
            seen.add(rid)
        if r.get("status") != "complete":
            continue
        dist = r.get("distance_m")
        if not dist:
            continue
        if r.get("is_handicap"):
            continue

        positions = ((r.get("result") or {}).get("positions")) or []
        winners = [p for p in positions if p.get("position") == 1]
        if len(winners) != 1:
            continue                    # dead heat, void, or no clean winner

        track = r.get("track") or {}
        name = track.get("name") or "?"
        region = track.get("region") or r.get("region") or "?"
        cell = grid[(name, int(dist))]
        cell["track"] = name
        cell["region"] = region
        cell["distance_m"] = int(dist)
        cell["races_all"] += 1

        splits = [_split(p) for p in positions]
        if any(s is None for s in splits):
            continue                    # usable race, but nobody knows who led

        w = _split(winners[0])
        rank = 1 + sum(1 for s in splits if s < w)
        cell["races"] += 1
        cell["ranks"][rank] += 1
        # field_size is on the race, so the field is measured not assumed.
        cell["fields"][int(r.get("field_size") or len(positions) or 6)] += 1

        pool = pools[region]
        pool["races"] += 1
        pool["ranks"][rank] += 1

    return grid, pools, stats


def baselines(pools: dict) -> dict:
    """Where the winner was at the split, region-wide. The figure every track is
    read against, and the reason a leader share on its own means little."""
    out = {}
    for region, p in pools.items():
        n = p["races"]
        b = _buckets(p["ranks"])
        out[region] = {"races": n}
        for k, v in zip(BUCKETS, b):
            out[region][k] = round(100 * v / n, 2) if n else 0.0
    return out


def rows(grid: dict, pools: dict, min_races: int = MIN_RACES) -> list:
    """One row per track and distance, furthest from its region's average first."""
    out = []
    for (name, dist), c in grid.items():
        n = c["races"]
        if n < min_races:
            continue

        pool = pools.get(c["region"]) or {"races": 0, "ranks": {}}
        cell_b = _buckets(c["ranks"])
        pool_b = _buckets(pool["ranks"])
        rest_b = [p - a for p, a in zip(pool_b, cell_b)]
        chi2, p = chi_square_2xk(cell_b, rest_b)

        # The typical field at this track and distance, so the reader knows how
        # many dogs "third or worse" is drawn from.
        typical = max(c["fields"].items(), key=lambda kv: kv[1])[0] if c["fields"] else 6

        buckets = {}
        for k, wins, pool_wins in zip(BUCKETS, cell_b, pool_b):
            pct = 100 * wins / n
            region_pct = 100 * pool_wins / pool["races"] if pool["races"] else 0.0
            buckets[k] = {
                "wins": wins,
                "pct": round(pct, 2),
                "region_pct": round(region_pct, 2),
                "vs_region_pp": round(pct - region_pct, 2),
            }

        vs = buckets["led"]["vs_region_pp"]
        significant = p < 0.001
        if significant and vs > 0:
            profile = "early_pace"
        elif significant and vs < 0:
            profile = "come_from_behind"
        else:
            profile = "average"

        out.append({
            "track": name,
            "region": c["region"],
            "distance_m": dist,
            "races": n,
            "races_all": c["races_all"],
            "split_pct": round(100 * n / c["races_all"], 1) if c["races_all"] else 0.0,
            "typical_field": typical,
            # leader_pct is the headline: how often the dog in front at the
            # split went on to win. vs_region_pp is that against the region.
            "leader_pct": buckets["led"]["pct"],
            "vs_region_pp": vs,
            "buckets": buckets,
            # The full picture, for anyone who wants finer than three buckets.
            "winner_split_rank": {str(k): c["ranks"][k] for k in sorted(c["ranks"])},
            # chi-squared against the rest of the region IS the test. p is the
            # chance of a difference this large if the track ran like the rest.
            "chi2": round(chi2, 1),
            "p_value": float(f"{p:.2e}"),
            "significant": significant,
            "profile": profile,
        })

    # Sorted by EFFECT, not by significance: a huge sample makes almost anything
    # significant, so ordering by p would put the busiest tracks on top rather
    # than the most distinctive ones. Significance decides what is shown as
    # real; the distance from the average decides what is interesting.
    out.sort(key=lambda r: abs(r["vs_region_pp"]), reverse=True)
    return out


def skipped(grid: dict, min_races: int = MIN_RACES) -> list:
    """What was left out, and why. A tool that silently drops rows is a tool
    you cannot check. Two reasons are kept apart, because they call for
    different fixes: no split data at all (sprints carry none, and some tracks
    do not publish them) and simply not enough of it yet."""
    out = []
    for (name, dist), c in grid.items():
        if c["races"] >= min_races:
            continue
        out.append({
            "track": name,
            "region": c["region"],
            "distance_m": dist,
            "races": c["races"],
            "races_all": c["races_all"],
            "reason": "no split data" if c["races"] == 0
                      else f"under {min_races} timed races",
        })
    out.sort(key=lambda r: (-r["races"], -r["races_all"]))
    return out
