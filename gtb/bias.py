"""
Turning results into trap bias.

The arithmetic is trivial. The care is entirely in refusing to report a number
that cannot carry the weight someone will put on it.
"""

from __future__ import annotations

import math
from collections import defaultdict

# Below this, a percentage is noise wearing a finding's clothes.
#
# In a six-dog field an unbiased trap wins 16.7% of the time. The standard error
# on that is sqrt(p(1-p)/n), so at 100 races it is 3.7 points — a trap showing
# 24% is barely two standard errors from even, which is not a bias, it is a
# fortnight. At 400 races the error is 1.9 points and a 4-point gap is real.
#
# The count is printed on every row regardless, so nobody has to take this
# threshold on trust.
MIN_RACES = 400



# ---------------------------------------------------------------- significance

def _gamma_q(a: float, x: float) -> float:
    """Regularised upper incomplete gamma Q(a, x).

    Written out because this tool has no dependencies, and a chi-squared p-value
    is not worth pulling in scipy for. Series below the crossover, continued
    fraction above — the standard split, accurate to well past the precision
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


def chi_square(wins: dict, races: int, traps: int) -> tuple[float, float]:
    """Is this distribution of winners consistent with the draw meaning nothing?

    THE PREVIOUS VERSION WAS WRONG, and wrong in the direction that flatters the
    tool: it divided the max-minus-min spread across six traps by the standard
    error of ONE proportion. The range of six values is systematically wider
    than a single value's deviation, so the result was inflated — and inflated
    most on small samples, which is why a 402-race combination sat at the top of
    the list claiming 7.2 sigma.

    Tested against generated races with no bias whatsoever, that metric called
    43% of them significant. This one calls about 0.1% of them significant,
    which is what a p < 0.001 threshold is supposed to mean.

    Returns (chi2, p). Small p means the draw is doing something.
    """
    if races <= 0 or traps <= 1:
        return 0.0, 1.0
    expected = races / traps
    chi2 = sum((wins.get(t, 0) - expected) ** 2 / expected for t in range(1, traps + 1))
    p = _gamma_q((traps - 1) / 2.0, chi2 / 2.0)
    return chi2, p


def _field_share(field_size: int) -> float:
    """What one trap wins if the draw means nothing. Usually six dogs, but a
    five-dog race gives each trap 20%, and averaging the two without saying so
    would quietly overstate bias at tracks that run short fields."""
    return 1.0 / max(1, field_size)


def build(races) -> dict:
    """Group results into track / distance / trap counts.

    The winner lives at result.positions[] with a `trap`, and `field_size` is
    given on the race. The first version of this looked for a `runners` list —
    a field name I assumed rather than checked — so it read 47,105 races and
    found nothing. One look at a payload would have saved the whole detour.

    Only WINNERS are counted. In a greyhound result the first past the post is
    observed; beaten distances are a judge's estimate and any run time derived
    from one inherits it. Counting places would build on a number nobody
    measured.
    """
    grid: dict[tuple, dict] = defaultdict(lambda: {
        "track": "", "region": "", "distance_m": 0,
        "races": 0, "wins": defaultdict(int), "fields": defaultdict(int),
    })

    for r in races:
        if r.get("status") != "complete":
            continue
        dist = r.get("distance_m")
        if not dist:
            continue

        positions = ((r.get("result") or {}).get("positions")) or []
        winners = [p for p in positions if p.get("position") == 1 and p.get("trap")]
        if len(winners) != 1:
            continue                    # dead heat, void, or no clean winner

        track = r.get("track") or {}
        key = (track.get("name") or "?", int(dist))
        cell = grid[key]
        cell["track"] = track.get("name") or "?"
        cell["region"] = track.get("region") or r.get("region") or "?"
        cell["distance_m"] = int(dist)
        cell["races"] += 1
        cell["wins"][int(winners[0]["trap"])] += 1
        # field_size is on the race, so the even share is measured not assumed.
        cell["fields"][int(r.get("field_size") or len(positions) or 6)] += 1

    return grid


def rows(grid: dict, min_races: int = MIN_RACES) -> list[dict]:
    """One row per track and distance, biggest bias first."""
    out = []
    for (name, dist), c in grid.items():
        if c["races"] < min_races:
            continue

        # The typical field at this track and distance, so "even" is honest.
        typical = max(c["fields"].items(), key=lambda kv: kv[1])[0] if c["fields"] else 6
        even = _field_share(typical) * 100
        se = math.sqrt((even / 100) * (1 - even / 100) / c["races"]) * 100

        traps = {}
        for t in range(1, max(list(c["wins"]) + [6]) + 1):
            w = c["wins"].get(t, 0)
            traps[t] = {
                "wins": w,
                "pct": round(100 * w / c["races"], 2),
                "vs_even": round(100 * w / c["races"] - even, 2),
            }

        pcts = [v["pct"] for v in traps.values()]
        spread = round(max(pcts) - min(pcts), 2) if pcts else 0.0
        chi2, p = chi_square(c["wins"], c["races"], typical)

        out.append({
            "track": name,
            "region": c["region"],
            "distance_m": dist,
            "races": c["races"],
            "typical_field": typical,
            "even_pct": round(even, 2),
            "std_error_pp": round(se, 2),
            # spread_pp DESCRIBES the gap between best and worst trap. It is not
            # a significance test and no longer pretends to be one.
            "spread_pp": spread,
            # chi-squared against uniform IS the test. p is the chance of seeing
            # a distribution this uneven if the draw meant nothing at all.
            "chi2": round(chi2, 1),
            "p_value": float(f"{p:.2e}"),
            "significant": p < 0.001,
            "traps": traps,
        })

    # Sorted by EFFECT, not by significance: a huge sample makes almost anything
    # significant, so ordering by p would put the busiest tracks on top rather
    # than the most biased ones. Significance decides what is shown as real; the
    # spread decides what is interesting.
    out.sort(key=lambda r: r["spread_pp"], reverse=True)
    return out


def skipped(grid: dict, min_races: int = MIN_RACES) -> list[dict]:
    """What was left out, and why. A tool that silently drops rows is a tool
    you cannot check."""
    return sorted(
        ({"track": n, "distance_m": d, "races": c["races"]}
         for (n, d), c in grid.items() if c["races"] < min_races),
        key=lambda r: -r["races"],
    )
