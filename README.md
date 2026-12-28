# Greyhound Racing Track Bias

Does early pace win here?

A command-line tool that downloads greyhound results from
[greyhoundapi.com](https://greyhoundapi.com), caches them locally, and works out,
for every track and distance, how often the dog in front at the first split goes
on to win, how often the race is won from second, and how often from further
back. That is the character of a track: some are won from the front and some
are not, and the gap between them is wider than most people assume.

Its sister, [greyhound-racing-trap-bias](https://github.com/GreyhoundAPI/greyhound-racing-trap-bias),
asks which box wins. This one asks which kind of run wins.

```
  TRACK BIAS · GB
  19 track/distance combinations, 29,211 races with a split on every runner
  400+ timed races each · 6 run measurably differently from their region

  GB  led 48.4%   second 22.6%   third or worse 29.0%   31,320 races

  Track           Dist   Timed  Split     Led   2nd  3rd+   vs avg
  Romford         575m     417    96%    64.0  21.6  14.4   +15.7*
  Star Pelaw      435m     953    97%    55.1  22.1  22.8    +6.7*
  Dunstall Park   480m   1,487    96%    41.8  22.9  35.4    -6.6*
  Romford         400m   3,198   100%    53.4  23.1  23.6    +5.0*
  Oxford          450m     667    62%    52.9  23.8  23.2    +4.5
  Newcastle       480m   2,535    86%    43.9  23.2  32.9    -4.5*
  ...

  Led / 2nd / 3rd+ = where the winner was at the first split.  Split = the
  share of that track's races carrying a full set of splits.  vs avg = the
  leader share against the regional figure.  * = p < 0.001
```

One year of British racing, September 2025 to September 2026. Romford's 575m
trip is won from the front nearly two times in three; Dunstall Park, new in
2025 and built with wide bends, is the track most often won from behind. Oxford
sits at +4.5 without a star: 667 races cannot carry a gap that size, and the
tool says so rather than rounding it up to a finding.

## Install

Python 3.9 or newer. No dependencies: it uses the standard library only, so
there is nothing to install and nothing to keep patched. Linux, macOS and
Windows.

```bash
git clone https://github.com/GreyhoundAPI/greyhoundracing-track-bias
cd greyhoundracing-track-bias
python -m trackbias
```

## Use

```bash
# everything in one command: it asks for the key, the region and the range
python -m trackbias

# a region, a range, a CSV: still one command
python -m trackbias --region GB
python -m trackbias 2024-01-01 2026-09-01 --region GB --csv track-bias.csv

# Ireland, or everything there is
python -m trackbias --region IE
python -m trackbias --all

# skip the prompts (for scripts and cron)
python -m trackbias -y --region GB
```

Dates can be relative: `30 days ago`, `6 months`, `2 years`, `yesterday`, or a
plain `2026-04-15`. Typing a full ISO date to mean "last week" is a small tax
charged on every run.

Anything already downloaded is not downloaded again, so running it twice is
instant and costs nothing.

## JSON

`--format json` prints the whole result to stdout: every combination, every
bucket, the regional baselines each one is read against, the counts the
threshold was applied to, and what was excluded and why.

```bash
python -m trackbias --format json --region GB 2025-09-01 2026-08-31 > track-bias.json
python -m trackbias --format json --all '6 months ago' yesterday | jq '.combinations[0]'
```

Two things follow from asking for JSON:

**It will not ask you anything.** A script has nobody at the keyboard, so the
prompts are off and every argument has to be on the command line. If something
is missing it says which, rather than hanging on a question nobody will answer.

**It prints nothing but the document.** No stages, no progress, no summary:
stdout is the JSON and stderr is empty.

The `meta.criteria` block states the range, region, threshold and the measure
the file was built with, so a document found six months later explains itself
without anyone having to remember the command that produced it.

The steps are available separately if you want them:

```bash
python -m trackbias fetch 2024-01-01 2026-09-01   # download only
python -m trackbias bias --region GB              # analyse what is on disk
python -m trackbias bias --format json            # analyse, as JSON
python -m trackbias status                        # what is saved locally
python -m trackbias forget-key                    # remove the saved key
```

## The key

A **free key** takes an email and nothing else:
[greyhoundapi.com/account](https://greyhoundapi.com/account). It reads yesterday's
racing, which is enough to watch the tool work but not enough to measure anything: the
tool will tell you that a day is too few races.

A **live key** reaches the full archive, which is where the numbers start
meaning something.

The key is stored in `~/.greyhoundapi/key`, mode 0600, outside the repo so it
cannot end up in a commit. `GAPI_KEY` in the environment overrides it. Remove it
with `python -m trackbias forget-key`.

## What it does that most API clients do not

**Checks the key before doing any work.** `/v1/usage` does not count against
your rate limit, so validating costs nothing. A bad key fails on the first call
with a reason and a link, rather than on request four hundred of an export.

**Paces itself from your own limit.** It reads `X-RateLimit-Limit` from the
response rather than assuming a number, and leaves a 10% margin so it never
sees a 429. If it does get one, it waits for `X-RateLimit-Reset` instead of
retrying blindly. A server error or a lost connection is tried three more times.

**Never downloads the same range twice.** Settled results do not change, so a
range already in `data/` is read from disk. A range that includes today is never
reused, because today is still filling up and a half day cached as complete is a
wrong answer that looks right.

**Counts every race once.** Two cached ranges that overlap (a year, then the
same year plus a month) hold the same races twice on disk. Counting them twice
would double the sample and halve every p-value without moving a single
percentage, which is the worst kind of wrong because it looks right. The
analysis keys on `race_id`, skips the second copy, and says how many it skipped.

**Reads every race, however many there are.** The API gives 50 races a page and
counts no further than 2,000, so a tool that goes by the number of pages stops
there. This one follows the API's cursor until there is no more. A year of
British racing is some 46,000 races and 930 calls. While it runs you see the day
it has reached and the time left.

**Goes on where it was cut off.** What has come is kept, so a lost connection or
Ctrl-C costs nothing: the same command goes on from there. Files of versions
before 1.1 are not used, since they can stop at 2,000 races without saying so.

**Streams to disk, and cannot corrupt what is already there.** Races are written
one per line as they arrive, so memory stays flat whether you fetch a month or a
decade. The file is written under `.part` and renamed only when the fetch
finishes, so an interrupted run never replaces a good cache with a broken one.

**Fetches the track list rather than hard-coding it.** Tracks close. Crayford
has gone. A list baked into a tool goes wrong silently, which is the worst way
for a list to be wrong.

## The statistics

### What is measured

Every runner in a result carries a **first split**: the time to a fixed point
on the track, usually around the first bend. It is timed to a point, not to a
distance, so a 400m split and a 575m split at the same course measure journeys
that end in different places and cannot be compared. That does not matter here,
because nothing is compared across races. Within one race, the runner with the
fastest split was in front at that point, and that is all that is used.

Each **winner** is placed by how many rivals crossed the split before it: none
(it led), one (it was second), or two or more (third or worse). That is a
count, not a time, on purpose. A winner that shared the fastest split led.

Only **winners** are counted. In a greyhound result the first past the post is
observed; beaten distances are a judge's estimate, and any placing built on one
inherits that estimate.

### What is left out

**Races with a missing split.** About two thirds of British runs carry a split
and about half of Australian ones; where the timing gear did not record one the
field is `null`. Half a field with splits cannot say who led, so the race is set
aside rather than guessed at. It is still counted, and the `Split` column shows
what share of each track's races made it through, so a thin row is visibly thin
for the right reason.

**Sprints.** They carry no split at all, so a track's sprint trip appears in the
excluded list as "no split data" rather than looking broken.

**Handicaps.** Runners start from different marks, so the first dog to the
split is the one with the shortest run, not the fastest away.

**Dead heats and voids.** No single winner, nothing to place.

Excluded combinations are listed rather than dropped silently, and the two
reasons are kept apart: no split data at all, and not enough of it yet. They
call for different fixes.

### Why every track is read against its region

The early leader wins more than its share of races at every track there is.
Asking whether a track's figures are "even" would flag all of them and tell you
nothing. The useful question is whether a track is different from the others,
so every combination is compared with the **rest of its own region**: British
tracks against British racing, Australian against Australian. The two are kept
apart because they are different measurements (a British split is timed near
4.8s, an Australian one near 7.2s) run over different fields (six dogs against
eight), and a leader facing five rivals is not in the same race as one facing
seven.

`vs_region_pp` is the gap between a track's leader share and its region's. It
describes the size of the effect and says nothing about whether it is chance.

### Is the bias real?

Significance is a **chi-squared test of independence**: one row is this track
and distance, the other is every other timed race in the same region, and the
columns are the three buckets. It is reported as `p_value`, with `significant`
set when `p < 0.001`, and `profile` naming which way a significant track leans:
`early_pace`, `come_from_behind`, or `average` when nothing is proven.

The comparison is against the rest of the region, not the whole of it, so a
big track is never measured against a baseline it makes up a quarter of.

Tested against generated tracks that all ran identically, the test flagged
3 of 3,000 as significant. That is 0.1%, which is what a `p < 0.001` threshold
is supposed to mean. If a row here says a track runs differently, the
distribution of where its winners were at the split is one you would see less
than once in a thousand times if the track ran like the rest.

Rows are sorted by the size of the effect, not by the p-value. A huge sample
makes almost anything significant, so ordering by p would put the busiest
tracks on top rather than the most distinctive ones.

### The race floor

A track and distance needs **400 timed races** to appear. The leader wins
somewhere near half the time, and the standard error on a share like that is
`sqrt(p(1-p)/n)`:

| Timed races | Standard error | A difference must exceed |
| ----------- | -------------- | ------------------------ |
| 100         | 5.0pp          | 10.0pp                   |
| 400         | 2.5pp          | 5.0pp                    |
| 1,500       | 1.3pp          | 2.6pp                    |
| 4,000       | 0.8pp          | 1.6pp                    |

At 100 races a track showing the leader winning 55% is barely two standard
errors from the average: that is not a character, it is a fortnight. The floor
keeps those rows out; the chi-squared test then decides which of the rest are
real. Lower the bar with `--min-races` if you want to see the noise; the race
count is printed on every row either way, so you never have to take the
threshold on trust.

**Field size is measured, not assumed.** `typical_field` is on every row, so
you know how many dogs "third or worse" was drawn from.

## Layout

```
trackbias/
  api.py      the HTTP client: pacing, backoff, error shapes
  store.py    key storage and the download cache
  bias.py     the counting and the significance test
  prompt.py   the prompts: relative dates, arrow-key menus
  ui.py       boxes, bars and colour
  __main__.py the CLI
data/         downloaded results, JSON Lines, one file per range
tests/        the download against a small API of our own: python -m unittest
```

The download cache is the same shape as the trap-bias tool's, so a `data/`
folder filled by one can be dropped into the other and analysed without
fetching anything again.

See the [API documentation](https://greyhoundapi.com/documentation) for every field, or ask at [support](https://greyhoundapi.com/support).

## Licence

MIT. The data is not: it comes from the API under its own terms.
