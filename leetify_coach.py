"""leetify-coach — CS2 coaching observations from Leetify's public API.

One flat module by design. Aggregation functions are pure (dicts in, dicts out)
so every number can be re-derived from a REPL against the cache.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BASE_URL = "https://api-public.cs-prod.leetify.com"
USER_AGENT = "leetify-coach/0.1"
REQUEST_DELAY = 1.0          # no rate-limit headers exist; a fixed delay is the only option
PREMIER = 11                 # rank_type; 12 is Competitive, a different 0-9 scale

# Permutation band: 2000 shuffles, fixed seed. See "Spec deviations" in the plan --
# at the spec's 200 shuffles the band straddles the reaction_time delta and the
# verdict flips with the seed.
PERM_SHUFFLES = 2000
PERM_SEED = 20260802

# api name -> (canonical name, unit, scale). The rename and the rescale are the
# same operation; splitting them across two tables lets the pairs drift apart.
MATCH_FIELDS: dict[str, tuple[str, str | None, float]] = {
    "leetify_rating":                    ("leetify_rating",  "delta", 1),
    "preaim":                            ("preaim",          "deg",   1),
    "reaction_time":                     ("reaction_time",   "ms",    1000),
    "accuracy":                          ("accuracy",        "pct",   100),
    "accuracy_enemy_spotted":            ("accuracy_enemy_spotted", "pct", 100),
    "accuracy_head":                     ("head_accuracy_pct", "pct", 100),
    "spray_accuracy":                    ("spray_accuracy",  "pct",   100),
    "counter_strafing_shots_good_ratio": ("counter_strafing_shots_good_ratio", "pct", 100),
    "kd_ratio":                          ("kd_ratio",        None,    1),
    "dpr":                               ("adr",             "adr",   1),
    "utility_on_death_avg":              ("utility_on_death_avg", "usd", 1),
    "trade_kills_success_percentage":    ("trade_kills_success_percentage", "pct", 100),
    "traded_deaths_success_percentage":  ("traded_deaths_success_percentage", "pct", 100),
    "rounds_survived_percentage":        ("rounds_survived_percentage", "pct", 100),
}

# Summed and divided by rounds, never averaged per match: rounds_count is 9-30, so
# an unweighted per-match mean lets a 9-round blowout count as much as an overtime.
COUNT_FIELDS = ["flashbang_thrown", "he_thrown", "molotov_thrown", "smoke_thrown"]

# Integer counters carried through verbatim for the trade chain, HS%, and rates.
RAW_FIELDS = [
    "rounds_count", "rounds_won", "rounds_survived",
    "total_kills", "total_deaths", "total_hs_kills",
    "traded_death_opportunities", "traded_death_attempts", "traded_deaths_succeed",
    "trade_kill_opportunities", "trade_kill_attempts", "trade_kills_succeed",
    # Carried only as counter-strafe's RATIO_DENOM denominator. Every key in that
    # table must be present on a normalized row or the zero-denominator guard reads
    # None and drops EVERY row -- which is how this stat briefly rendered "n/a".
    "counter_strafing_shots_all",
]

ROLLING_RENAMES = {                      # trap 4: the rolling block spells these differently
    "counter_strafing_good_shots_ratio": "counter_strafing_shots_good_ratio",
    "reaction_time_ms": "reaction_time",
}

DERIVED_FIELDS = {"traded_death_opportunity_rate"}

# Carried through solely so support_block can state their emptiness from a count
# instead of asserting it. Trap 3 calls these dead, and they are dead for the
# profile the spec was written from -- but flash_assist is nonzero in 14-35 of 100
# matches on three other profiles tested, so the claim cannot be hardcoded.
UNAGGREGATED_FIELDS = ["shots_hit_foe_head", "flash_assist"]

COACHING_FIELDS = [
    "leetify_rating",
    "preaim", "reaction_time", "head_accuracy_pct", "spray_accuracy",
    "counter_strafing_shots_good_ratio",
    "kd_ratio", "adr",
    "flashbang_thrown", "he_thrown", "molotov_thrown", "smoke_thrown",
    "utility_on_death_avg",
    "trade_kills_success_percentage", "traded_deaths_success_percentage",
    "traded_death_opportunity_rate",
]
LOWER_IS_BETTER = {"preaim", "reaction_time", "utility_on_death_avg"}
# false = the SUCCESS depends on teammates, so no recommendation may rest on it.
#
# The two trade families are the two sides of one event, not one stat twice: per team,
# sum(trade_kills_succeed) == sum(traded_deaths_succeed) on 15 of 16 cached lobbies. So
#   traded_deaths_*  is MY death, avenged by a teammate  -> not mine to fix
#   trade_kill_*     is a teammate's death, avenged by ME -> my own duel
# trade_kills_success_percentage was listed False here, which was wrong: the numerator is
# a kill the player got (trade_kills_succeed <= total_kills on 80/80 rows) and the rate is
# succeed/attempts over the player's OWN counters (77/77 at 4dp). Teammates create the
# opportunity; the player converts it, and the rate measures the conversion. Banning it
# discarded the only out-of-band stat in one profile's window as someone else's doing.
PLAYER_CONTROLLED = {
    "traded_deaths_success_percentage": False,
}

# rounds_survived_percentage is not a coaching field (r=+0.84 with kd_ratio -- same
# axis twice) but stays available for peer comparison.
PEER_FIELDS = COACHING_FIELDS + ["rounds_survived_percentage"]

# These rise in matches you win, so their medians must be taken over winning peers
# only. The one cached lobby is 13-0: all five losers survived 0% of rounds, which
# drags a pooled median to a loss artifact.
OUTCOME_LINKED = {
    "rounds_survived_percentage", "kd_ratio", "utility_on_death_avg",
    "traded_death_opportunity_rate", "traded_deaths_success_percentage",
}

# stat -> the raw counter its denominator sums over. Used for the MIN_PEER_DENOM floor
# and, for everything except DERIVED_FIELDS, for the pooled figure alongside the mean.
#
# Every entry was checked row by row over every cached profile, comparing at the
# precision the API actually publishes that rate to -- which is NOT the same for all of
# them, and assuming 4dp for all six makes two correct denominators look broken:
#   kd_ratio                         == total_kills/total_deaths
#       2dp, round-half-up: 280/280. At 4dp only 68/280, because 5/8 ships as 0.63.
#   rounds_survived_percentage       == rounds_survived/rounds_count
#       a FRACTION despite the name (1/13 ships as 0.0769, not 7.69): 280/280.
#       Read as a percent it matches 8/280 -- the NOTES unit trap, for this field too.
#   traded_deaths_success_percentage == traded_deaths_succeed/traded_death_attempts
#   trade_kills_success_percentage   == trade_kills_succeed/trade_kill_attempts
#       both fractions, exact at 2dp through 4dp: 276/276 and 274/274 with 4 and 6
#       zero-denominator rows where the API reports the rate as 0 rather than null.
# The denominator is ATTEMPTS, not opportunities -- succeed/opportunities matches only
# 290/400 and 256/400, so the two are easy to confuse on a small sample. Comparing at
# full float precision instead of 4dp also makes attempts look wrong (266/400), which
# is what a rounded 0.7143 against a true 0.714285... looks like.
#
# This is ONE table on purpose. It was briefly two (a separate POOLABLE_DENOM holding
# exactly these keys minus DERIVED_FIELDS), which means a denominator correction had to
# be made in two places to stay consistent -- and getting one of them would have gated
# the peer floor on one counter while pooling over another: two denominators for one
# stat, the drift this file works hardest to prevent.
RATIO_DENOM = {
    "kd_ratio":                          "total_deaths",
    "rounds_survived_percentage":        "rounds_count",
    "traded_death_opportunity_rate":     "total_deaths",
    "traded_deaths_success_percentage":  "traded_death_attempts",
    "trade_kills_success_percentage":    "trade_kill_attempts",
    # good/all, verified 815/815 at 4dp over the same 820 rows (the 5 remaining rows
    # are the attempts==0 ones this entry exists to exclude). Those 5 report the ratio
    # as a real 0 with 163-585 shots fired, which is undefined and not 0% -- one such
    # row moved a rendered counter-strafe figure 65.9% <- 68.5% and inflated a
    # half-vs-half delta to 5.5x its true size, 84% of the noise band from one row.
    "counter_strafing_shots_good_ratio": "counter_strafing_shots_all",
}

# Pooling a ratio needs its denominator to be a comparable unit across matches.
# counter-strafe's is SHOTS, so pooling weights a 585-shot match 3.6x a 163-shot one --
# defensible, but it would add a second rendered number for a stat the spec pins as a
# per-match average, for no question anyone asked. The fake-zero exclusion above is
# what that entry is for.
NOT_POOLED = DERIVED_FIELDS | {"counter_strafing_shots_good_ratio"}


# The exact integer numerator for a pooled ratio, where the API carries one.
#
# Without this, pooling reconstructed the numerator from the PUBLISHED RATE
# (rate/100 * denominator) -- and the API rounds its rates to 4 decimals, so the
# reconstruction is off by up to half a unit in the last place per row. That is enough
# to flip a rendered digit in 22 of the window/profile combinations tested, and one of
# them printed a self-contradicting equation: "the traded-death rate is 56.3% = 90/160"
# where 90/160 is 56.2%. The renderer shows that equation precisely so a model that
# divides is handed the answer instead of being told not to divide, which only works if
# the two sides agree. Summing counters the API already gives us exactly is both simpler
# and right.
POOLED_NUMER = {
    "kd_ratio":                          "total_kills",
    "rounds_survived_percentage":        "rounds_survived",
    "traded_death_opportunity_rate":     "traded_death_opportunities",
    "traded_deaths_success_percentage":  "traded_deaths_succeed",
    "trade_kills_success_percentage":    "trade_kills_succeed",
}


def pooled_ratio(
    rows: Sequence[Mapping[str, Any]], field: str
) -> tuple[float | None, int, int]:
    """Pooled value, its denominator total, and the row count it rests on.

    Sums the API's own integer counters when POOLED_NUMER has the pair; otherwise
    falls back to the published rate. Rows whose denominator is 0 are excluded --
    the API reports those as a real 0 and they are undefined, not zero.
    """
    dkey = RATIO_DENOM.get(field)
    if dkey is None:
        return None, 0, 0
    usable = [
        r for r in rows if r.get(field) is not None and (r.get(dkey) or 0) > 0
    ]
    den = sum(r[dkey] for r in usable)
    if not den:
        return None, 0, 0
    nkey = POOLED_NUMER.get(field)
    scale = 100.0 if unit_for(field) == "pct" else 1.0
    if nkey is not None and all(r.get(nkey) is not None for r in usable):
        value = scale * sum(r[nkey] for r in usable) / den
    else:
        # The per-unit scale cancels here: sum(v * w) / sum(w) for any scale.
        value = sum(r[field] * r[dkey] for r in usable) / den
    return value, int(den), len(usable)


# A denominator that normalize_row does not carry reads as None on every row, and the
# zero-denominator guards then reject EVERY row rather than the undefined ones -- the
# stat silently becomes "n/a" instead of slightly wrong. Adding the counter-strafe entry
# hit exactly that. Checked here, at import, because it is a fact about these two tables
# and needs no cache to verify.
_missing_denoms = sorted(set(RATIO_DENOM.values()) - set(RAW_FIELDS) - set(MATCH_FIELDS))
assert not _missing_denoms, (
    f"RATIO_DENOM denominators absent from RAW_FIELDS/MATCH_FIELDS: {_missing_denoms}"
)
del _missing_denoms


def poolable_denom(field: str) -> str | None:
    """The counter to pool over, or None if this field is not pooled alongside its mean.

    DERIVED_FIELDS are already pooled as their primary value, so they have no second
    figure to show.
    """
    return None if field in NOT_POOLED else RATIO_DENOM.get(field)

# Stored precision. 4 was too coarse for per-round rates, which are ~0.01 and so kept
# only 2 significant digits: storing 8/592 as 0.0135 and then letting fmt round it to 3
# decimals printed 0.013/round where the true value is 0.014/round -- two roundings, and
# the tie-break lost in the first one. 6 keeps every unit's fmt width (per_round 3,
# delta 3, pct 1) below the stored width, so re-formatting cannot move a digit, while
# still keeping insights.json readable.
STORED_DIGITS = 6


MIN_MAP_MATCHES   = 3
MIN_PEER_DENOM    = 20
MIN_PEER_LOBBIES  = 4    # spec: skip a stat if fewer than 4 lobbies contributed
MIN_PEER_VALUES   = 10   # gap 4: 4 lobbies can still contribute only 3 peers
MIN_MY_WON_LOBBIES = 2   # for OUTCOME_LINKED: the player's own side must also be wins

LABELS = {                          # display names differ from field names
    "leetify_rating": "rating",
    "preaim": "preaim",
    "reaction_time": "reaction",
    "head_accuracy_pct": "head-acc",
    "spray_accuracy": "spray",
    "counter_strafing_shots_good_ratio": "counter-strafe",
    "kd_ratio": "K/D",
    "adr": "ADR",
    "flashbang_thrown": "flashes",
    "he_thrown": "HE",
    "molotov_thrown": "molotov",
    "smoke_thrown": "smokes",
    "utility_on_death_avg": "unthrown-on-death",
    "trade_kills_success_percentage": "trade kills",
    "traded_deaths_success_percentage": "traded-death rate",
    "traded_death_opportunity_rate": "tradeable-death share",
    "rounds_survived_percentage": "survival %",
}

# Gap 2: the calibration line is derived from ranks.premier, never hardcoded.
PREMIER_BANDS = [
    (30000, "top fraction of a percent -- effectively semi-pro"),
    (25000, "roughly top 1% -- a very strong ranked player"),
    (20000, "roughly top 2% -- a very strong ranked player"),
    (15000, "roughly top 4% -- a strong ranked player, not a pro"),
    (10000, "roughly top 10% -- a solid ranked player, not a pro"),
    (5000,  "around the middle of the Premier playerbase"),
    (0,     "in the lower half of the Premier playerbase"),
]


class CoachError(Exception):
    """Fatal but expected: printed as one line, exit 1, never a traceback."""


def num(d: Any, key: str) -> float | None:
    """Safe getter. None for missing, null, or non-numeric -- never 0.

    A fake zero drags an average toward a wrong conclusion. Cannot distinguish a
    typo'd key from a null field; assert_field_names() covers that.

    NaN and +/-inf are floats, so isinstance alone lets them through and every
    guard downstream inherits them: NaN compares False against any threshold, so
    it survives every range check, and `sum()` spreads it across a whole block.
    A cached NaN rendered "rating +0.029 -> +nan (better, +nan%)" -- a claim of
    improvement built on a non-number -- and wrote 13 bare NaN literals into
    insights.json, which is not valid JSON to any non-Python reader. The finite
    bound also stops 1e308 sums from raising OverflowError in int() and fmean().
    """
    if not isinstance(d, Mapping):
        return None
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if -1e15 < v < 1e15 else None


def mean(vals: Iterable[float | None]) -> float | None:
    """None on an empty list -- does not divide.

    Without this, a field null across the window raises ZeroDivisionError, and so
    does a field null across only the older half. The guard lives here, once.
    """
    clean = [v for v in vals if v is not None]
    return statistics.fmean(clean) if clean else None


def median(vals: Iterable[float | None]) -> float | None:
    clean = [v for v in vals if v is not None]
    return statistics.median(clean) if clean else None


def unit_for(field: str) -> str | None:
    for canon, unit, _scale in MATCH_FIELDS.values():
        if canon == field:
            return unit
    if field in COUNT_FIELDS:
        return "per_round"
    if field == "traded_death_opportunity_rate":
        return "pct"
    return None


def read_json(path: Path) -> Any:
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise CoachError(f"cache file {path} not found; run `leetify fetch` first") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise CoachError(
            f"cache file {path} is unreadable; run `leetify fetch --force`"
        ) from None


def write_json_atomic(path: Path, data: Any) -> None:
    """Write via <path>.tmp + os.replace so a killed run cannot truncate a file."""
    if not path.name or path.is_dir():
        raise CoachError(f"cannot write {path}: not a writable file path")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Not with_suffix: for `--out /tmp` that yields the SIBLING path /tmp.tmp, so the
    # scratch file lands outside the directory it is supposed to be replacing into --
    # and os.replace across filesystems is not atomic anyway. Append to the name.
    tmp = path.parent / (path.name + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            # allow_nan=False: json.dump happily emits bare NaN/Infinity, which no
            # other JSON reader accepts. num() screens these out of stats, so this is
            # the backstop for anything that reaches the writer another way.
            json.dump(data, fh, indent=2, sort_keys=False, allow_nan=False)
            fh.write("\n")
    except (OSError, ValueError) as exc:
        tmp.unlink(missing_ok=True)
        raise CoachError(f"cannot write {path}: {exc}") from None
    os.replace(tmp, path)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_ts(value: Any) -> str | None:
    """Validate finished_at. Returns the original string, or None if unusable.

    finished_at is the only field the tool both sorts on and prints, and it is
    never passed through num(). Four shapes reach here and each fails differently
    if trusted:

      - epoch millis (1785000000000): a `str < int` TypeError in the sort.
      - "not-a-date": prints verbatim as the window's end date.
      - "2099-01-01T...": asserts a 73-year window as "solid".
      - "01-08-2026 03:12:38" (DD-MM-YYYY, the same instant): sorts LEXICALLY
        before every ISO string, so the newest match silently falls out of the
        window and an older one takes its place -- K/D 1.39 -> 1.29, record
        12W-14L -> 11W-15L, nothing in the output signalling the swap.

    The last one is why validating beats coercing: a value that is still truthy
    and still sortable is the dangerous case, so the only safe move is to drop
    it and say so. Returning the ORIGINAL string (not a reformatted one) keeps
    the printed dates byte-identical to the API's.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    # A match cannot finish in the future. One day of slack absorbs clock skew
    # between this machine and Leetify's without admitting a 2099 timestamp.
    if parsed > datetime.now(UTC) + timedelta(days=1):
        return None
    return value


def first_stats_row(match: Any) -> Mapping[str, Any] | None:
    """The player's own row out of a match's `stats`, or None.

    `stats` is truthy for a dict and for a non-empty string, and neither is
    indexable the way the code assumes: {'0': {...}} raises KeyError: 0, and
    'oops' yields the character 'o', which reaches normalize_row's one unguarded
    .get() as an AttributeError. peer_benchmarks already type-guards its rows;
    the main match array had no equivalent.
    """
    if not isinstance(match, Mapping):
        return None
    stats = match.get("stats")
    if not isinstance(stats, list) or not stats:
        return None
    return stats[0] if isinstance(stats[0], Mapping) else None


def normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """One player's per-match stats -> canonical names and units.

    Keyed by endpoint, not by bare field name: rolling `spray_accuracy` is already
    39.82 while per-match is 0.80, so one shared name-keyed table would render it
    as 3982%.
    """
    out: dict[str, Any] = {}
    for api_name, (canon, _unit, scale) in MATCH_FIELDS.items():
        v = num(row, api_name)
        out[canon] = None if v is None else v * scale
    # Every field in these three tables is an event counter -- rounds, kills, deaths,
    # grenades thrown -- so a negative one is corrupt, not small, and it is the only
    # corruption in this file that produces a confident wrong number instead of a
    # traceback: a hand-edited rounds_count of -364 printed `'rounds': -364` and
    # subtracted itself out of every per-round denominator, quietly inflating each
    # utility rate. Dropped to None rather than clamped to 0, because a 0 denominator
    # is a real state the guards already exclude while a 0 numerator is a measurement.
    # None is the shape a missing counter already has, so no consumer needs a new branch.
    for f in COUNT_FIELDS + RAW_FIELDS + UNAGGREGATED_FIELDS:
        v = num(row, f)
        out[f] = None if v is not None and v < 0 else v
    out["steam64_id"] = str(row.get("steam64_id") or "")
    out["name"] = row.get("name")
    out["initial_team_number"] = row.get("initial_team_number")

    deaths = out.get("total_deaths")
    opp = out.get("traded_death_opportunities")
    out["traded_death_opportunity_rate"] = (
        100.0 * opp / deaths if deaths and opp is not None else None
    )
    kills, hs = out.get("total_kills"), out.get("total_hs_kills")
    out["hs_pct"] = 100.0 * hs / kills if kills and hs is not None else None
    return out


def normalize_rolling(stats: Mapping[str, Any] | None) -> dict[str, float | None]:
    """Rolling values arrive already in canonical units -- renames only, no scaling."""
    out: dict[str, float | None] = {}
    # `or {}` catches None but not a non-Mapping: a hand-edited profile.stats of the
    # wrong shape reached .items() and died with a raw AttributeError. Every consumer
    # already handles an empty rolling block (the entry lines render "n/a").
    if not isinstance(stats, Mapping):
        return out
    for key, value in stats.items():
        canon = ROLLING_RENAMES.get(key, key)
        out[canon] = num(stats, key) if isinstance(value, (int, float)) else None
    return out


def assert_tables_total() -> None:
    """Every coaching field must be reachable. The failure mode is silence."""
    canon = {c for c, _u, _s in MATCH_FIELDS.values()}
    for field in COACHING_FIELDS:
        if field not in canon and field not in COUNT_FIELDS and field not in DERIVED_FIELDS:
            raise CoachError(
                f"COACHING_FIELDS contains {field!r}, which is not a canonical name in "
                "MATCH_FIELDS, not in COUNT_FIELDS, and not derived"
            )


def assert_field_names(rows: Sequence[Mapping[str, Any]]) -> None:
    """Every API field the tool reads must exist in at least one cached match.

    num() cannot catch a typo: a missing key and a null field look identical. A
    field present-but-null everywhere is legitimate and handled by mean() -> None.
    """
    seen: set[str] = set()
    for row in rows:
        if isinstance(row, Mapping):
            seen.update(row)
    for name in list(MATCH_FIELDS) + COUNT_FIELDS + RAW_FIELDS:
        if name not in seen:
            raise CoachError(
                f"field {name!r} appears in no cached match -- the name is wrong or the "
                "API changed; fix the table rather than emitting a stat built on nulls"
            )


# Read from profile.stats by rolling_block. Trap 4 is that this endpoint spells
# things differently from the match endpoint, and these four were unguarded:
# renaming them all dropped the entry line out of the prompt with no warning and no
# error, which is the same silent-null failure assert_field_names exists to prevent.
ROLLING_READS = [
    "ct_opening_duel_success_percentage", "t_opening_duel_success_percentage",
    "ct_opening_aggression_success_rate", "t_opening_aggression_success_rate",
]


def check_rolling_names(stats: Any) -> list[str]:
    """Rolling keys the tool reads that are absent. Warns; does not raise.

    A missing rolling key costs one informational line, where a missing per-match
    field corrupts an aggregate -- so this degrades loudly instead of halting.
    """
    if not isinstance(stats, Mapping):
        return []
    return [name for name in ROLLING_READS if name not in stats]


def winning_team(doc: Mapping[str, Any]) -> int | None:
    """Team number with the higher score; None on a tie or malformed scores."""
    scores = doc.get("team_scores")
    if not isinstance(scores, list) or len(scores) != 2:
        return None
    pairs = [(num(s, "score"), s.get("team_number")) for s in scores if isinstance(s, Mapping)]
    if len(pairs) != 2 or any(p[0] is None for p in pairs):
        return None
    if pairs[0][0] == pairs[1][0]:
        return None
    return max(pairs)[1]


def peer_benchmarks(
    lobbies: Sequence[Mapping[str, Any]],
    me_id: str,
    teammate_ids: set[str],
) -> dict[str, Any]:
    """Median peer values from the player's own lobbies -- the only benchmark that exists.

    Guards, all three from the spec plus MIN_PEER_VALUES from gap 4:
      * the 5 recent_teammates are excluded (they appear in 35-74 of 100 matches,
        so they are not an independent reference class);
      * outcome-linked stats are median'd over winning-team peers only;
      * a stat is omitted unless >=MIN_PEER_LOBBIES lobbies and >=MIN_PEER_VALUES
        peers contributed, and for ratio stats unless the denominator sums to
        >=MIN_PEER_DENOM. Every omission is recorded with its reason.
    """
    peer_vals: dict[str, list[float]] = {f: [] for f in PEER_FIELDS}
    peer_lobbies: dict[str, set[str]] = {f: set() for f in PEER_FIELDS}
    denom_sums: dict[str, float] = {f: 0.0 for f in PEER_FIELDS}
    my_vals: dict[str, list[float]] = {f: [] for f in PEER_FIELDS}
    peer_ids: set[str] = set()
    winning_peers: set[str] = set()
    latest: tuple[str, dict[str, Any], list[dict[str, Any]]] | None = None
    latest_won: tuple[str, dict[str, Any], list[dict[str, Any]]] | None = None
    used_lobbies = 0
    my_won_lobbies = 0

    for doc in lobbies:
        rows = doc.get("stats")
        if not isinstance(rows, list) or not rows:
            continue
        lobby_id = str(doc.get("id") or "")
        winner = winning_team(doc)
        mine = next(
            (normalize_row(r) for r in rows
             if isinstance(r, Mapping) and str(r.get("steam64_id") or "") == me_id),
            None,
        )
        if mine is None:
            continue
        used_lobbies += 1
        others: list[dict[str, Any]] = []
        for raw in rows:
            if not isinstance(raw, Mapping):
                continue
            pid = str(raw.get("steam64_id") or "")
            if not pid or pid == me_id or pid in teammate_ids:
                continue
            row = normalize_row(raw)
            others.append(row)
            peer_ids.add(pid)
            won = winner is not None and row.get("initial_team_number") == winner
            if won:
                winning_peers.add(pid)
            for field in PEER_FIELDS:
                if field in OUTCOME_LINKED and not won:
                    continue
                value = _peer_value(row, field)
                if value is None:
                    continue
                peer_vals[field].append(value)
                peer_lobbies[field].add(lobby_id)
                dkey = RATIO_DENOM.get(field)
                if dkey:
                    denom_sums[field] += row.get(dkey) or 0.0
        # The spec's winners-only rule covers the PEER median and is silent on the
        # player's own value, so filtering one side only compared a 2W-6L "you"
        # against a 100%-win p50 -- the same blowout distortion the guard exists to
        # remove, relocated to the other operand. It put survival % at 41st (below
        # median) while your_rank_in_lobby said 1/9, best in the lobby, in the same
        # object. Both sides now use wins for OUTCOME_LINKED.
        i_won = winner is not None and mine.get("initial_team_number") == winner
        if i_won:
            my_won_lobbies += 1
        for field in PEER_FIELDS:
            if field in OUTCOME_LINKED and not i_won:
                continue
            value = _peer_value(mine, field)
            if value is not None:
                my_vals[field].append(value)
        lobby_ts = parse_ts(doc.get("finished_at")) or ""
        if latest is None or lobby_ts > latest[0]:
            latest = (lobby_ts, mine, others)
        # An outcome-linked percentile is now wins-vs-wins, so ranking the player
        # inside a LOST lobby would contradict it the same way the asymmetry did.
        if i_won and (latest_won is None or lobby_ts > latest_won[0]):
            latest_won = (lobby_ts, mine, [o for o in others
                                           if o.get("initial_team_number") == winner])

    out: dict[str, Any] = {
        "source": "/v2/matches/{id} - the other players in the player's own lobbies",
        "n_players": len(peer_ids),
        "n_lobbies": used_lobbies,
        "n_peers_winning": len(winning_peers),
        "my_won_lobbies": my_won_lobbies,
        "teammates_excluded": len(teammate_ids),
        "omitted": {},
    }
    for field in PEER_FIELDS:
        n_lob = len(peer_lobbies[field])
        n_val = len(peer_vals[field])
        n_denom = denom_sums[field] if field in RATIO_DENOM else None
        if field in OUTCOME_LINKED and my_won_lobbies < MIN_MY_WON_LOBBIES:
            # Symmetry costs a benchmark when the player won almost nothing. That is
            # the right trade: a 1-match "you" against 34 winning peers is not a
            # comparison, and omitting says so where a percentile would not.
            out["omitted"][field] = (
                f"outcome-linked: the player won only {my_won_lobbies} sampled "
                f"lobby/lobbies (need {MIN_MY_WON_LOBBIES} to compare wins to wins)"
            )
            continue
        if n_lob < MIN_PEER_LOBBIES:
            out["omitted"][field] = f"only {n_lob} lobbies contributed (need {MIN_PEER_LOBBIES})"
            continue
        if n_val < MIN_PEER_VALUES:
            out["omitted"][field] = f"only {n_val} peer values (need {MIN_PEER_VALUES})"
            continue
        if n_denom is not None and n_denom < MIN_PEER_DENOM:
            out["omitted"][field] = (
                f"denominator {RATIO_DENOM[field]} sums to {int(n_denom)} "
                f"(need {MIN_PEER_DENOM})"
            )
            continue
        you = mean(my_vals[field])
        p50 = median(peer_vals[field])
        if you is None or p50 is None:
            out["omitted"][field] = "no value for this player"
            continue
        lower = field in LOWER_IS_BETTER
        beaten = sum(1 for v in peer_vals[field] if ((v > you) if lower else (v < you)))
        # Midrank, so ties split rather than counting fully against the player. With
        # strict counting, a player at exactly 0 flashes/round where 7 of 52 peers are
        # also at 0 scored "0th percentile" while your_rank_in_lobby said 8/9 in the
        # same object -- and 0th tells a model to prioritise the largest gap it sees.
        tied = sum(1 for v in peer_vals[field] if v == you)
        entry: dict[str, Any] = {
            "you": round(you, STORED_DIGITS),
            "p50": round(p50, STORED_DIGITS),
            "percentile": round(100.0 * (beaten + 0.5 * tied) / n_val, 1),
            "unit": unit_for(field),
            "n_lobbies": n_lob,
            "n_peers": n_val,
            # How many of the player's own matches "you" averages. For OUTCOME_LINKED
            # this is won lobbies only, so it differs from n_lobbies and the renderer
            # can say which sample each side of the comparison came from.
            "n_my_matches": len(my_vals[field]),
            "lower_is_better": lower,
        }
        if n_denom is not None:
            entry["n_denom"] = int(n_denom)
        ref = latest_won if field in OUTCOME_LINKED else latest
        if ref is not None:
            entry["your_rank_in_lobby"] = _rank_in_lobby(ref[1], ref[2], field, lower)
            if field in OUTCOME_LINKED:
                entry["rank_scope"] = "winning side of the most recent lobby you won"
        out[field] = entry
    return out


def _peer_value(row: Mapping[str, Any], field: str) -> float | None:
    """Count fields become per-round rates; everything else is already canonical.

    A zero-denominator ratio is excluded here, the same rule recent_block applies to
    the window. It was missing on BOTH peer operands: a lobby where the player took
    no counter-strafe shots or had no trade attempts arrives from the API as a real
    0, so the mean of the player's own `you` column disagreed with the identically
    labelled window figure (trade kills 39.4% against 45.0% for one profile), and
    the peer p50 moved with it. One guard here covers the player's side, the peer
    side and _rank_in_lobby, which all read through this function.
    """
    if field in COUNT_FIELDS:
        rounds = row.get("rounds_count")
        thrown = row.get(field)
        return thrown / rounds if rounds and thrown is not None else None
    dkey = RATIO_DENOM.get(field)
    if dkey is not None and not (row.get(dkey) or 0) > 0:
        return None
    return row.get(field)


def _rank_in_lobby(
    mine: Mapping[str, Any],
    others: Sequence[Mapping[str, Any]],
    field: str,
    lower: bool,
) -> str | None:
    """1-based rank among the players with a value, e.g. '2/10'."""
    you = _peer_value(mine, field)
    if you is None:
        return None
    vals = [v for v in (_peer_value(o, field) for o in others) if v is not None]
    better = sum(1 for v in vals if ((v < you) if lower else (v > you)))
    return f"{better + 1}/{len(vals) + 1}"


def http_get(client: Any, path: str, params: Mapping[str, str] | None = None) -> Any:
    """GET and validate. Every branch here was a real failure during investigation."""
    import httpx

    url = f"{BASE_URL}{path}"
    try:
        resp = client.get(url, params=params)
    except httpx.TimeoutException:
        raise CoachError(f"timed out talking to {url}") from None
    except httpx.HTTPError as exc:
        raise CoachError(f"could not reach {url}: {exc}") from None

    if resp.status_code >= 400:
        # Bodies are plain text (`Not Found`, `Internal Server Error`). Never
        # json.loads() one. A bogus match UUID returns 500, not 404.
        raise CoachError(f"{resp.status_code} from {url}: {resp.text.strip()[:200]}")
    try:
        data = resp.json()
    except ValueError:
        raise CoachError(f"non-JSON 200 from {url}: {resp.text.strip()[:200]}") from None
    # A missing identifier returns HTTP 200 with {"error": ...}. The matches
    # endpoint returns a list, so a bare .get() would raise AttributeError.
    if isinstance(data, dict) and "error" in data:
        raise CoachError(f"API error from {url}: {data['error']}")
    return data


def cache_paths(cache_dir: Path, steam64: str) -> tuple[Path, Path]:
    return (cache_dir / f"profile_{steam64}.json", cache_dir / f"matches_{steam64}.json")


def peer_match_ids(
    profile: Mapping[str, Any],
    matches: Sequence[Mapping[str, Any]],
    limit: int,
) -> list[str]:
    """The `limit` most recent Premier match ids, newest first.

    rank_type lives only on profile.recent_matches, so the Premier set is taken
    from there and intersected with the match array by id.
    """
    if limit <= 0:
        return []
    premier = {
        str(m.get("id"))
        for m in profile.get("recent_matches") or []
        if isinstance(m, Mapping) and m.get("rank_type") == PREMIER
    }
    dated = [
        (ts, str(m.get("id")))
        for m in matches
        if isinstance(m, Mapping) and str(m.get("id")) in premier
        and (ts := parse_ts(m.get("finished_at"))) is not None
    ]
    dated.sort(reverse=True)
    return [mid for _ts, mid in dated[:limit]]


def cmd_fetch(args: argparse.Namespace) -> int:
    import httpx

    cache_dir = Path(args.cache_dir)
    if cache_dir.exists() and not cache_dir.is_dir():
        # mkdir(exist_ok=True) still raises FileExistsError when the path is a FILE,
        # so `--cache-dir` pointed at one died with a raw traceback.
        raise CoachError(f"--cache-dir {cache_dir} exists and is not a directory")
    cache_dir.mkdir(parents=True, exist_ok=True)
    steam64 = str(args.steam64_id)
    profile_path, matches_path = cache_paths(cache_dir, steam64)
    made = 0

    def get(path: str, params: Mapping[str, str] | None, dest: Path, expect: type) -> Any:
        """Fetch unless cached. Nothing is written unless the response validated,
        so a failed fetch cannot poison a later `stats`."""
        nonlocal made
        if dest.exists() and not args.force:
            cached = read_json(dest)
            # The isinstance check below guarded fresh responses only, so a cache HIT
            # skipped it and a truncated or hand-edited file reached the caller as the
            # wrong type -- `profile.get` on a list, AttributeError, raw traceback.
            if not isinstance(cached, expect):
                raise CoachError(
                    f"cached {dest} holds {type(cached).__name__}, expected "
                    f"{expect.__name__}; delete it or pass --force"
                )
            return cached
        if made:
            time.sleep(REQUEST_DELAY)   # slept only between requests actually made
        with httpx.Client(
            timeout=httpx.Timeout(10.0, connect=5.0),
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        ) as client:
            data = http_get(client, path, params)
        made += 1
        if not isinstance(data, expect):
            raise CoachError(
                f"{path} returned {type(data).__name__}, expected {expect.__name__}"
            )
        write_json_atomic(dest, data)
        print(f"wrote {dest}")
        return data

    profile = get("/v3/profile", {"steam64_id": steam64}, profile_path, dict)
    if profile.get("privacy_mode") != "public":
        print(
            f"warning: privacy_mode is {profile.get('privacy_mode')!r}; "
            "stats may be incomplete",
            file=sys.stderr,
        )
    matches = get("/v3/profile/matches", {"steam64_id": steam64}, matches_path, list)
    if not matches:
        raise CoachError("the match array is empty; nothing to coach on")

    for mid in peer_match_ids(profile, matches, args.peers):
        dest = cache_dir / f"match_{mid}.json"
        try:
            get(f"/v2/matches/{mid}", None, dest, dict)
        except CoachError as exc:
            # A peer lobby failing degrades benchmarks; it never blocks fetch.
            print(f"warning: skipping peer lobby {mid}: {exc}", file=sys.stderr)
    print(f"{made} request(s) made")
    return 0


def resolve_steam64(cache_dir: Path, given: str | None) -> str:
    """Infer the id from the cache when not given; refuse if ambiguous."""
    if given:
        return str(given)
    ids = sorted(p.stem.removeprefix("profile_") for p in cache_dir.glob("profile_*.json"))
    if not ids:
        raise CoachError(f"no profile_*.json in {cache_dir}; run `leetify fetch` first")
    if len(ids) > 1:
        raise CoachError(
            f"{len(ids)} profiles cached ({', '.join(ids)}); pass --steam64-id to pick one"
        )
    return ids[0]


def load_cache(
    cache_dir: Path, steam64: str
) -> tuple[dict[str, Any], list[Any], list[dict[str, Any]]]:
    """Read the three cache shapes, validating types and cross-file identity."""
    profile_path, matches_path = cache_paths(cache_dir, steam64)
    profile = read_json(profile_path)
    matches = read_json(matches_path)
    if not isinstance(profile, dict):
        raise CoachError(f"cache file {profile_path} is unreadable; run `leetify fetch --force`")
    if not isinstance(matches, list):
        raise CoachError(f"cache file {matches_path} is unreadable; run `leetify fetch --force`")

    # Without the filename key, `fetch A` then `fetch --steam64-id B` makes zero
    # requests and reports A's numbers as B's. Worse, a partial cache blends them.
    prof_id = str(profile.get("steam64_id") or "")
    if prof_id and prof_id != steam64:
        raise CoachError(
            f"{profile_path} holds steam64 {prof_id}, not {steam64}; "
            "the cache is blended -- run `leetify fetch --force`"
        )
    match_ids = {
        str(r.get("steam64_id"))
        for m in matches if isinstance(m, Mapping)
        for r in (m.get("stats") or []) if isinstance(r, Mapping)
    }
    if match_ids and match_ids != {steam64}:
        raise CoachError(
            f"{matches_path} holds rows for {sorted(match_ids)}, not just {steam64}; "
            "run `leetify fetch --force`"
        )

    lobbies: list[dict[str, Any]] = []
    for path in sorted(cache_dir.glob("match_*.json")):
        doc = read_json(path)
        if isinstance(doc, dict) and isinstance(doc.get("stats"), list):
            lobbies.append(doc)
        else:
            print(f"warning: ignoring malformed peer lobby {path}", file=sys.stderr)
    return profile, matches, lobbies


def build_window(
    profile: Mapping[str, Any],
    matches: Sequence[Any],
    last: int,
) -> dict[str, Any]:
    """The last `last` matches, then Premier-only.

    Sliced then filtered, not filtered then sliced -- see "Spec deviations".

    Sorted ascending by finished_at, then sliced from the END. Both halves of that
    matter, and either one alone is a silent ~50ms error:
      - The API returns matches NEWEST-first (matches[0] is 2026-08-01, matches[-1]
        is 2026-04-21), so trusting the array order and taking matches[-30:] gets the
        OLDEST 30 -- preaim 10.60 / reaction 661ms against the correct 9.86 / 612ms.
      - After sorting ascending, dated[:30] gets that same oldest window.
    Nothing in the output distinguishes either from the right answer: both are
    plausible numbers under a heading that says "recent".
    """
    if last < 1:
        raise CoachError("--last must be at least 1")

    meta = {
        str(m.get("id")): m
        for m in profile.get("recent_matches") or []
        if isinstance(m, Mapping)
    }
    dated: list[tuple[str, Mapping[str, Any]]] = []
    dropped_no_timestamp = 0
    for m in matches:
        ts = parse_ts(m.get("finished_at")) if isinstance(m, Mapping) else None
        if ts is None:
            dropped_no_timestamp += 1
            continue
        dated.append((ts, m))
    if dropped_no_timestamp:
        print(
            f"warning: dropped {dropped_no_timestamp} match(es) with no usable "
            "finished_at (missing, malformed, or in the future)",
            file=sys.stderr,
        )
    # Sorting the validated string, not the raw field: see parse_ts. An unusable
    # timestamp is dropped and counted rather than sorted, because the failure it
    # causes -- a different match in the window -- is invisible in the output.
    dated.sort(key=lambda pair: pair[0])
    sliced = [m for _ts, m in dated[-last:]]

    rows: list[dict[str, Any]] = []
    kept: list[Mapping[str, Any]] = []
    excluded_non_premier = 0
    skipped = 0
    warned = False
    for m in sliced:
        info = meta.get(str(m.get("id"))) or {}
        rank_type = info.get("rank_type")
        if rank_type != PREMIER:
            # Excluding on `is not None and != PREMIER` failed open: a match absent
            # from profile.recent_matches has no rank_type, and keeping it labels a
            # Competitive game as Premier in a block headed "LAST N PREMIER MATCHES".
            # Both endpoints join 100/100 on every profile tested, so this costs
            # nothing real and removes the one path to a mislabelled window.
            excluded_non_premier += 1
            continue
        stats_row = first_stats_row(m)
        if stats_row is None:  # an empty list is an IndexError, and that is the shape
            skipped += 1       # a private profile most plausibly returns
            if not warned:
                print("warning: skipping match(es) with no usable stats row", file=sys.stderr)
                warned = True
            continue
        row = normalize_row(stats_row)
        row["match_id"] = str(m.get("id"))
        row["finished_at"] = m.get("finished_at")
        row["map_name"] = m.get("map_name")
        row["outcome"] = info.get("outcome")
        row["rank"] = num(info, "rank")
        row["team_scores"] = m.get("team_scores")
        rows.append(row)
        kept.append(m)

    return {
        "rows": rows,
        "matches": kept,
        "size": len(rows),
        "start": rows[0]["finished_at"] if rows else None,
        "end": rows[-1]["finished_at"] if rows else None,
        "skipped": skipped,
        "excluded_non_premier": excluded_non_premier,
        "dropped_no_timestamp": dropped_no_timestamp,
    }


def record_of(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Outcomes from profile.recent_matches[].outcome, joined on id.

    Verified: agrees with the initial_team_number + team_scores derivation on
    100/100 matches. Ties are real (15:15 draws), so this is not binary.
    Unresolvable outcomes count as `unknown` so the record sums to the window size.
    """
    rec = {"wins": 0, "losses": 0, "ties": 0, "unknown": 0}
    for row in rows:
        # .get() on an unhashable outcome (a list, from a malformed or hand-edited
        # cache) raises TypeError, not a miss. Anything that is not a string is not
        # one of the three outcomes, so it is `unknown` by the same rule as a typo.
        # A row that is not a Mapping has no outcome at all, which is the same verdict:
        # counting it `unknown` keeps the record summing to the window size, where
        # skipping it would make wins+losses+ties+unknown quietly disagree with `size`.
        outcome = row.get("outcome") if isinstance(row, Mapping) else None
        key = {"win": "wins", "loss": "losses", "tie": "ties"}.get(
            outcome if isinstance(outcome, str) else ""
        )
        rec[key or "unknown"] += 1
    return rec


def recent_block(window: Mapping[str, Any]) -> dict[str, Any]:
    """Per-field means over the window, plus the trade chain and HS%."""
    rows = window["rows"]
    rounds = sum(r.get("rounds_count") or 0 for r in rows)
    means: dict[str, Any] = {}
    dropped: list[str] = []

    for field in COACHING_FIELDS:
        unit = unit_for(field)
        if field in COUNT_FIELDS:
            # Per round, not per match: rounds_count is 9-30, so an unweighted
            # per-match mean lets a 9-round blowout count as much as an overtime.
            # Numerator and denominator must cover the SAME matches. Summing counts
            # over all rows while dividing by rounds from only the rows that have a
            # rounds_count inflates every rate (a 0-round row added 13% to the
            # utility rates in testing) and still reports n as the full window.
            contributing = [
                r for r in rows
                if r.get(field) is not None and (r.get("rounds_count") or 0) > 0
            ]
            denom = sum(r["rounds_count"] for r in contributing)
            total = sum(r[field] for r in contributing)
            n = len(contributing)
            value = total / denom if denom else None
        elif field in DERIVED_FIELDS:
            # Pooled over the denominator, not a mean of per-match ratios. The spec
            # defines tradeable-death share as opportunities/deaths and pins 34.5% at
            # --last 100; the mean-of-ratios gave 34.38 there and 36.28 at --last 28
            # while render_prompt printed 35.7 from the chain sums -- two numbers for
            # one stat in one file. Pooling also stops a 9-round blowout with 5 deaths
            # from weighting as heavily as a 30-round game with 25.
            value, _den, n = pooled_ratio(rows, field)
        else:
            # An undefined per-match ratio arrives from the API as a real 0, and num()'s
            # "never a fake zero" rule cannot catch it because the API supplied the zero.
            # One of cob's 28 matches has 0 traded_death_opportunities and reports
            # traded_deaths_success_percentage: 0, dragging the mean 45.30 <- 46.98.
            dkey = RATIO_DENOM.get(field)
            vals = [
                r.get(field) for r in rows
                if dkey is None or (r.get(dkey) or 0) > 0
            ]
            value = mean(vals)
            n = sum(1 for v in vals if v is not None)
        if value is None:
            dropped.append(field)      # rendered as "<label> n/a", never silently omitted
            continue
        entry: dict[str, Any] = {"mean": round(value, STORED_DIGITS), "n": n, "unit": unit}
        # This branch averages per-match ratios, which the spec pins (K/D 1.39, trade
        # kills 51.4%) while its own "rates are per round, not per match" rule points
        # the other way -- a 13-round 15/4 stomp weighs as much as a 24-round 15/21
        # loss. The spec's pinned values are authoritative, so they ship; the pooled
        # figure ships alongside so the two cannot be confused, and the renderer states
        # which is which. Pooling silently instead would contradict verification step 2.
        dk = poolable_denom(field)
        if dk:
            pooled, den, _n = pooled_ratio(rows, field)
            if pooled is not None:
                entry["mean_is_per_match_average"] = True
                entry["pooled"] = round(pooled, STORED_DIGITS)
                entry["pooled_denominator"] = dk
                entry["pooled_denominator_total"] = den
        if field in LOWER_IS_BETTER:
            entry["lower_is_better"] = True
        if field in PLAYER_CONTROLLED:
            entry["player_controlled"] = PLAYER_CONTROLLED[field]
        if field == "utility_on_death_avg":
            entry["annotation"] = "rises in matches you win"
        if field == "traded_death_opportunity_rate":
            entry["annotation"] = "upper bound; clutches are untradeable by construction"
            entry["upper_bound_on_positioning"] = True
        means[field] = entry

    chain = {
        "deaths":        int(sum(r.get("total_deaths") or 0 for r in rows)),
        "opportunities": int(sum(r.get("traded_death_opportunities") or 0 for r in rows)),
        "attempts":      int(sum(r.get("traded_death_attempts") or 0 for r in rows)),
        "succeed":       int(sum(r.get("traded_deaths_succeed") or 0 for r in rows)),
        # The mirror event: a teammate's death this player answered. Carried so the
        # renderer can print trade kills' OWN denominator -- it appears nowhere else,
        # so the only attempts count on screen used to be the traded-death one, and
        # multiplying the trade-kill rate by it lands a third low.
        "kill_attempts": int(sum(r.get("trade_kill_attempts") or 0 for r in rows)),
        "kill_succeed":  int(sum(r.get("trade_kills_succeed") or 0 for r in rows)),
    }
    kills = sum(r.get("total_kills") or 0 for r in rows)
    hs = sum(r.get("total_hs_kills") or 0 for r in rows)
    out: dict[str, Any] = {
        "record": record_of(rows),
        "rounds": int(rounds),
        "means": means,
        "trade_chain": chain,
        "dropped_fields": dropped,
        # Counted, not inferred: the renderer states this so the spray mean is not read
        # as clean. See the note beside the spray line for why it cannot be excluded.
        "spray_zero_matches": sum(1 for r in rows if r.get("spray_accuracy") == 0),
    }
    if kills:
        # accuracy_head is headshot accuracy per SHOT (11.0%). This is HS% of kills
        # (27.3%). Off by 2.6x, and the low number makes a model prescribe HS-only DM.
        out["hs_pct"] = {"value": round(100.0 * hs / kills, 2), "unit": "pct"}
    return out


def _leaf(
    value: float | None, unit: str | None, digits: int = STORED_DIGITS
) -> dict[str, Any] | None:
    return None if value is None else {"value": round(value, digits), "unit": unit}


def per_map_block(rows: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], dict[str, int]]:
    """Per-map rating/ADR/record, gated at MIN_MAP_MATCHES. Premier-only by construction."""
    by_map: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        # A non-string map_name would be used as a dict key and raise TypeError if
        # unhashable; group it under the same "unknown" bucket as a missing one.
        name = row.get("map_name")
        by_map.setdefault(name if isinstance(name, str) and name else "unknown", []).append(row)
    kept: dict[str, Any] = {}
    excluded: dict[str, int] = {}
    for map_name, group in sorted(by_map.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(group) < MIN_MAP_MATCHES:
            excluded[map_name] = len(group)
            continue
        entry: dict[str, Any] = {"matches": len(group), "record": record_of(group)}
        # MIN_MAP_MATCHES gated on row count, so a map with 3 rows and 1 non-null
        # rating rendered a 1-sample mean under the label "3". Gating each mean on
        # its OWN value count is the same discipline recent_block applies, and the
        # count is stored so the renderer can show it when it differs.
        for key, field, unit in (("rating", "leetify_rating", "delta"), ("adr", "adr", "adr")):
            vals = [r.get(field) for r in group if r.get(field) is not None]
            entry[f"mean_{key}"] = (
                _leaf(mean(vals), unit) if len(vals) >= MIN_MAP_MATCHES else None
            )
            entry[f"n_{key}"] = len(vals)
        kept[map_name] = entry
    return kept, excluded


def round_score(row: Mapping[str, Any]) -> str | None:
    """Player's score first, e.g. '11-13' for a loss.

    max-min printed every one of the 14 losses in cob's window backwards: the two
    `worst` rows rendered as 13-11 and 13-10, which read as wins next to a negative
    rating, and invite "your rating dips aren't costing you matches" from two losses.
    initial_team_number is already on the row, so orientation is recoverable; when it
    is missing the score is dropped rather than guessed.
    """
    scores = row.get("team_scores")
    if not isinstance(scores, list) or len(scores) != 2:
        return None
    pairs = [
        (num(s, "team_number"), num(s, "score"))
        for s in scores if isinstance(s, Mapping)
    ]
    if len(pairs) != 2 or any(t is None or v is None for t, v in pairs):
        return None
    mine = num(row, "initial_team_number")
    if mine is None:
        return None
    ours = [v for t, v in pairs if t == mine]
    theirs = [v for t, v in pairs if t != mine]
    if len(ours) != 1 or len(theirs) != 1:
        return None
    return f"{int(ours[0])}-{int(theirs[0])}"


def best_worst(rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict], list[dict]]:
    """Top and bottom matches by rating, capped at min(2, N//2) so they cannot overlap.

    At N=3 an uncapped best[3]/worst[3] returns all 3 in both, presenting one match
    as both the best and the worst game of the period. `worst` sorts ascending so
    the true worst is first.
    """
    rated = [r for r in rows if r.get("leetify_rating") is not None]
    cap = min(2, len(rated) // 2)
    if cap < 1:
        return [], []
    ordered = sorted(rated, key=lambda r: r["leetify_rating"])
    explain = ["kd_ratio", "adr", "preaim", "utility_on_death_avg"]

    def entry(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row.get("match_id"),
            "map": row.get("map_name"),
            "date": (row.get("finished_at") or "")[:10],
            "leetify_rating": _leaf(row.get("leetify_rating"), "delta"),
            "round_score": round_score(row),
            "explaining_stats": {
                f: _leaf(row.get(f), unit_for(f))
                for f in explain if row.get(f) is not None
            },
        }

    return [entry(r) for r in reversed(ordered[-cap:])], [entry(r) for r in ordered[:cap]]


def rank_block(profile: Mapping[str, Any], window: Mapping[str, Any]) -> dict[str, Any]:
    """The elo trajectory -- the only trend in the dataset with a real effect size.

    From profile.recent_matches[].rank. The Premier matches with rank: 0
    (placement/unrated) must be excluded or the delta is nonsense.
    """
    dated: list[tuple[str, float]] = []
    for m in profile.get("recent_matches") or []:
        if not isinstance(m, Mapping) or m.get("rank_type") != PREMIER:
            continue
        rank = num(m, "rank")
        if not rank:                      # 0 and None are both unrated
            continue
        ts = parse_ts(m.get("finished_at"))
        if ts is None:                    # would sort wrong and mis-order the trajectory
            continue
        dated.append((ts, rank))
    dated.sort()
    ranks = profile.get("ranks") if isinstance(profile.get("ranks"), Mapping) else {}
    listed = num(ranks, "premier")
    out: dict[str, Any] = {
        "listed_premier": None if listed in (None, 0) else int(listed),
        "rated_matches": len(dated),
        "unrated_premier_excluded": sum(
            1 for m in profile.get("recent_matches") or []
            if isinstance(m, Mapping) and m.get("rank_type") == PREMIER and not num(m, "rank")
        ),
    }
    if dated:
        out.update(
            {
                # The spec calls this first_in_window, but the trajectory is over every
                # rated Premier match in profile.recent_matches (56 games back to
                # 2026-04-21), not the match window (28 games from 2026-07-17). The
                # value is the spec's; only the name was wrong. `span` states the dates.
                "first_rated": int(dated[0][1]),
                "current": int(dated[-1][1]),
                "peak": int(max(r for _t, r in dated)),
                "delta": int(dated[-1][1] - dated[0][1]),
                "span": [dated[0][0][:10], dated[-1][0][:10]],
                # A null ranks.premier with rated games means DECAYED, not never
                # played. Ben has ranks.premier: null and 27 games at ~19,461.
                "decayed": out["listed_premier"] is None,
            }
        )
        # The trajectory spans 3.5 months; every stat it is set against spans the last
        # two weeks. Calling +4,031 "the one movement with a real effect size" and then
        # "trust it over any per-stat comparison" points the reader at a climb that
        # mostly predates the window -- inside which cob is -464 over 21 rated games and
        # Eric -120 over 26. Both directions are real; they are different questions, so
        # the block states both rather than picking one.
        in_window = [
            r["rank"] for r in window.get("rows") or []
            if isinstance(r, Mapping) and r.get("rank")
        ]
        if len(in_window) >= 2:
            out["window_delta"] = int(in_window[-1] - in_window[0])
            out["window_rated_matches"] = len(in_window)
    return out


def rolling_block(profile: Mapping[str, Any]) -> dict[str, Any]:
    """Leetify's own ~30-match rolling block. Not career -- trap 1.

    Best fit N=30 at 1.38% error vs N=100 at 19.35%; winrate 0.4643 is exactly
    13/28. Labelling it "career" next to a 30-match "recent" block ships the same
    matches twice.
    """
    stats = normalize_rolling(profile.get("stats"))
    rating = profile.get("rating") if isinstance(profile.get("rating"), Mapping) else {}
    return {
        # Two incompatible scales, deliberately in two dicts. aim/positioning/utility
        # are 0-100 percentiles; the rest are signed deltas where 0.000 = average.
        "pillars_percentile": {
            k: _leaf(num(rating, k), "pct", 2)
            for k in ("aim", "positioning", "utility")
        },
        "pillars_delta": {
            **{k: _leaf(num(rating, k), "delta") for k in
               ("clutch", "opening", "ct_leetify", "t_leetify")},
            # Trap 5: mean diff +0.0055 against sd 0.1065, 95% CI [-0.0153, +0.0264].
            "significant": False,
            "note": "CT/T gap is noise ~20x the signal; do not build practice around a side",
        },
        "opening": {
            "ct_duel_pct": _leaf(stats.get("ct_opening_duel_success_percentage"), "pct", 2),
            "t_duel_pct": _leaf(stats.get("t_opening_duel_success_percentage"), "pct", 2),
            "ct_aggression_pct": _leaf(stats.get("ct_opening_aggression_success_rate"), "pct", 2),
            "t_aggression_pct": _leaf(stats.get("t_opening_aggression_success_rate"), "pct", 2),
        },
        "flashbang_hit_foe_per_flashbang": _leaf(
            stats.get("flashbang_hit_foe_per_flashbang"), None, 3
        ),
        "note": "Leetify-computed over ~30 recent matches, not career",
    }


def career_block(profile: Mapping[str, Any]) -> dict[str, Any]:
    """The only true career data in the API. There is no per-stat history."""
    return {
        "total_matches": int(num(profile, "total_matches") or 0) or None,
        "first_match_date": profile.get("first_match_date"),
    }


def _pool_mean(pairs: Sequence[tuple[float | None, float]]) -> float | None:
    """Sum of numerators over sum of weights, for whatever the caller pairs up.

    Weight is rounds for count fields and the ratio's own denominator for pooled
    ratios; only the plain per-match-mean path passes weight 1. So this is a pooled
    ratio, not an average of ratios -- the caller decides which by what it pairs.
    """
    num_sum = sum(v for v, _w in pairs if v is not None)
    den = sum(w for v, w in pairs if v is not None)
    return num_sum / den if den else None


def changed_block(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """First half vs second half, gated by a permutation band.

    Permutation-testing a 15-vs-15 split of the real window gives 1 of 10 fields at
    p<0.05 -- exactly what chance gives -- and it does not survive correction. A
    naive trend block prints that and the model writes "your form is slipping".

    Both half-means are omitted for in-band fields: shown two numbers, a model will
    compare them regardless of any warning label.

    PERM_SHUFFLES is 2000, not the spec's 200. At 200 the band for reaction_time
    lands anywhere in 48.5-64.1ms depending on the seed, straddling that field's own
    delta (+54.1ms), and the verdict flips in 8 of 30 seeds. At 2000 the band is
    55.2-59.7ms and the verdict is the same in 30 of 30. See "Spec deviations".
    """
    n = len(rows)
    half = n // 2
    if half < 3:
        # Otherwise a 1-vs-3 comparison is emitted with the same authority as 15-vs-15.
        return {
            "omitted": f"window of {n} is too small to split (need 3 per half)",
            "fields": {},
            "bands": {},
            "summary": None,
        }

    first, second = rows[:half], rows[half:]
    rng = random.Random(PERM_SEED)     # fixed seed: the verdict must not depend on RNG
    fields: dict[str, Any] = {}
    bands: dict[str, Any] = {}
    tested = 0

    for field in COACHING_FIELDS:
        if field in COUNT_FIELDS:
            # Same rule as recent_block: numerator and denominator must cover the same
            # matches. Counting utility from rows whose rounds are excluded inflated
            # one half against the other and manufactured three "real trends" of +96%
            # to +243% -- with a whole-window rate below BOTH halves it split into.
            def half_value(group: Sequence[Mapping[str, Any]], f: str = field) -> float | None:
                usable = [
                    g for g in group
                    if g.get(f) is not None and (g.get("rounds_count") or 0) > 0
                ]
                rounds = sum(g["rounds_count"] for g in usable)
                return sum(g[f] for g in usable) / rounds if rounds else None

            def pool_of(group: Sequence[Mapping[str, Any]], f: str = field
                        ) -> list[tuple[float, float]]:
                return [
                    (g[f], g["rounds_count"]) for g in group
                    if g.get(f) is not None and (g.get("rounds_count") or 0) > 0
                ]
        elif field in DERIVED_FIELDS:
            # recent_block pools this one over its denominator, so testing the
            # unweighted per-match ratio here tested a quantity the file never
            # reports: halves 36.75 -> 35.81 (delta -0.94) against the pooled
            # 36.76 -> 34.84 (delta -1.92), twice the magnitude. The band has to
            # be computed on the number the prompt actually shows.
            dkey = RATIO_DENOM[field]
            nkey = POOLED_NUMER[field]

            def half_value(group: Sequence[Mapping[str, Any]], f: str = field) -> float | None:
                return pooled_ratio(group, f)[0]

            # _pool_mean sums numerators over weights, so the numerator must be the
            # field's own numerator -- the API's exact integer counter, matching
            # pooled_ratio, so the band describes the number the prompt shows.
            def pool_of(group: Sequence[Mapping[str, Any]], f: str = field,
                        dk: str = dkey, nk: str = nkey) -> list[tuple[float, float]]:
                return [
                    (100.0 * g[nk], g[dk]) for g in group
                    if g.get(f) is not None and (g.get(dk) or 0) > 0
                    and g.get(nk) is not None
                ]
        else:
            # A ratio whose denominator is 0 arrives as a real 0 from the API; excluding
            # those rows here matches recent_block, so the band and the reported value
            # describe the same sample.
            dkey_opt = RATIO_DENOM.get(field)

            def half_value(group: Sequence[Mapping[str, Any]], f: str = field,
                           dk: str | None = dkey_opt) -> float | None:
                return mean([
                    g.get(f) for g in group
                    if dk is None or (g.get(dk) or 0) > 0
                ])

            def pool_of(group: Sequence[Mapping[str, Any]], f: str = field,
                        dk: str | None = dkey_opt) -> list[tuple[float, float]]:
                return [
                    (g[f], 1) for g in group
                    if g.get(f) is not None and (dk is None or (g.get(dk) or 0) > 0)
                ]

        # Built per half, not over the whole window, so the shuffle can split where the
        # data actually splits. The pool was one flat list and the permutation always cut
        # it 50/50: with exclusions landing unevenly -- 5 zero-denominator rows in the
        # first half gives a real 9-vs-14 comparison -- the band described an 11-vs-12
        # split that does not exist. Across 80 skewed scenarios the band came out up to
        # 17.7% wrong, always in the direction of a band computed on a more balanced (so
        # tighter) split than the one being tested. No verdict flipped in those 80, but a
        # band that describes a different comparison than the delta is the same class of
        # error as two numbers for one stat.
        pool_first, pool_second = pool_of(first), pool_of(second)
        pool = pool_first + pool_second
        split_at = len(pool_first)

        a, b = half_value(first), half_value(second)
        if a is None or b is None or len(pool) < 6 or split_at < 1 or split_at >= len(pool):
            continue
        tested += 1
        delta = b - a

        deltas: list[float] = []
        idx = list(range(len(pool)))
        for _ in range(PERM_SHUFFLES):
            rng.shuffle(idx)
            lo, hi = idx[:split_at], idx[split_at:]
            va = _pool_mean([pool[i] for i in lo])
            vb = _pool_mean([pool[i] for i in hi])
            if va is not None and vb is not None:
                deltas.append(abs(vb - va))
        if not deltas:
            continue
        band = statistics.quantiles(deltas, n=20)[18] if len(deltas) >= 20 else max(deltas)
        bands[field] = {"delta": delta, "band": band}
        if abs(delta) <= band:
            continue        # in band: both half-means omitted entirely

        lower = field in LOWER_IS_BETTER
        fields[field] = {
            "first": round(a, STORED_DIGITS),
            "second": round(b, STORED_DIGITS),
            "delta": round(delta, STORED_DIGITS),
            "band": round(band, STORED_DIGITS),
            # Not for `delta` units. leetify_rating is an interval scale where 0.000
            # is the league average, not zero quantity, so a percentage of it measures
            # how close the baseline sat to average rather than the size of the move:
            # the same +0.048 renders +240% from a +0.020 base, +4800% from +0.001, and
            # -480% from -0.010 -- a sign that contradicts the "better" label beside it.
            # +238.6% was the largest number in one profile's whole prompt, on a stat
            # labelled a real trend. The absolute pair and the band carry the claim.
            "pct_change": (
                round(100.0 * delta / a, 1) if a and unit_for(field) != "delta" else None
            ),
            "unit": unit_for(field),
            "lower_is_better": lower,
            # Never a bare sign: preaim +0.6 deg and kd_ratio +0.6 are opposite in
            # meaning, and polarity is not derivable from the data.
            "direction": "better" if (delta < 0) == lower else "worse",
        }
        if field in COUNT_FIELDS:
            # The raw counts behind a per-round rate, so a large percentage change on
            # a tiny base cannot read as a large change in behaviour.
            def totals(group: Sequence[Mapping[str, Any]], f: str = field) -> tuple[int, int]:
                usable = [
                    g for g in group
                    if g.get(f) is not None and (g.get("rounds_count") or 0) > 0
                ]
                return (
                    int(sum(g[f] for g in usable)),
                    int(sum(g["rounds_count"] for g in usable)),
                )
            f_n, f_r = totals(first)
            s_n, s_r = totals(second)
            fields[field]["counts"] = {
                "first": f_n, "second": s_n,
                "first_rounds": f_r, "second_rounds": s_r,
            }

    # Multiple comparisons. A 95% band applied to `tested` fields is expected to
    # throw up tested*0.05 out-of-band fields on pure chance. If the count found is
    # no more than that ceiling, the honest read is "nothing here", not a finding --
    # this is precisely the reasoning that dismissed the flashbang result in the
    # hand-written analysis (16 tests, 1 hit, 0.8 expected by chance).
    expected_by_chance = round(tested * 0.05, 1)
    out: dict[str, Any] = {
        "fields": fields,
        "bands": bands,
        "n_first": len(first),
        "n_second": len(second),
        "shuffles": PERM_SHUFFLES,
        "seed": PERM_SEED,
        "tested": tested,
        "expected_by_chance": expected_by_chance,
        "summary": (
            # "flat" overstates "in band". cob's reaction time moved +54.1ms against a
            # +/-55.25ms band -- a ratio of 0.98, reported as flat. In-band means the
            # window cannot distinguish the move from noise, not that nothing moved,
            # and the difference matters because REPORT_TEMPLATE turns this count into
            # a sentence about the player.
            f"{tested - len(fields)} of {tested} tracked stats did not clear their "
            "noise band (in band means not distinguishable from noise in this window, "
            "not that the stat held still)."
        ),
    }
    if fields and len(fields) <= expected_by_chance + 1:
        # "throws up 0.8 by chance alone" put a bare 0.8 among a 16 and a 95%, and
        # 0.8 reads as a probability -- inviting "a 4-in-5 chance this is noise", a
        # posterior nothing here computes. It is an expected COUNT OF STATS, so the
        # unit is now attached to the number and the misreading is named.
        out["multiple_comparisons_warning"] = (
            f"{len(fields)} of {tested} stats fell outside the band. Testing "
            f"{tested} stats at a 95% band is expected to throw up "
            f"{expected_by_chance} out-of-band stats by chance alone, so finding "
            f"{len(fields)} is what chance looks like. "
            f"({expected_by_chance} is a count of stats, not a probability and not "
            "a p-value; no probability that this trend is real can be computed from "
            "this data.) Treat this as a null result, not a trend: mention it only "
            "as something to watch, never as evidence of a decline."
        )
    return out


def aggregate(
    profile: Mapping[str, Any],
    matches: Sequence[Any],
    lobbies: Sequence[Mapping[str, Any]],
    last: int,
) -> dict[str, Any]:
    """The whole insights.json, assembled. Pure: no I/O, no network."""
    assert_tables_total()
    rows_for_names = [
        row for m in matches
        if (row := first_stats_row(m)) is not None
    ]
    # Only meaningful with data to check against. On an empty cache every field is
    # trivially "missing", and reporting that as a naming bug hides the real problem.
    if rows_for_names:
        assert_field_names(rows_for_names)
    missing_rolling = check_rolling_names(profile.get("stats"))
    if missing_rolling:
        print(
            "warning: rolling field(s) absent from profile.stats, so the entry block "
            f"is omitted: {', '.join(missing_rolling)}",
            file=sys.stderr,
        )

    window = build_window(profile, matches, last)
    me = str(profile.get("steam64_id") or "")
    teammates = {
        str(t.get("steam64_id"))
        for t in profile.get("recent_teammates") or []
        if isinstance(t, Mapping) and t.get("steam64_id")
    }

    out: dict[str, Any] = {
        "generated_at": iso(datetime.now(UTC)),
        "steam64_id": me,
        "name": profile.get("name"),
        "privacy_mode": profile.get("privacy_mode"),
        "window": {
            "size": window["size"],
            "start": window["start"],
            "end": window["end"],
            "requested": last,
            "skipped": window["skipped"],
            "excluded_non_premier": window["excluded_non_premier"],
            "dropped_no_timestamp": window["dropped_no_timestamp"],
        },
        "rolling": rolling_block(profile),
        "career": career_block(profile),
        "rank": rank_block(profile, window),
    }
    if window["size"] == 0:
        # An empty window has five independent failure points, all verified. The
        # renderer skips absent blocks; one guard is not enough.
        return out

    # Counted, not assumed: see support_block. Over the window's rows only, so the
    # numbers match the sample every other block describes.
    out["unaggregated_fields"] = {
        f: {
            "n": len(window["rows"]),
            "nonzero": sum(1 for r in window["rows"] if num(r, f)),
        }
        for f in UNAGGREGATED_FIELDS
    }
    out["recent"] = recent_block(window)
    out["changed"] = changed_block(window["rows"])
    per_map, excluded = per_map_block(window["rows"])
    out["per_map"] = per_map
    out["per_map_excluded"] = excluded
    best, worst = best_worst(window["rows"])
    out["best"] = best
    out["worst"] = worst
    out["peers"] = peer_benchmarks(lobbies, me, teammates)
    return out


def cmd_stats(args: argparse.Namespace) -> int:
    cache_dir = Path(args.cache_dir)
    steam64 = resolve_steam64(cache_dir, args.steam64_id)
    profile, matches, lobbies = load_cache(cache_dir, steam64)
    if profile.get("privacy_mode") != "public" and not matches:
        raise CoachError(
            f"privacy_mode is {profile.get('privacy_mode')!r} and no matches are visible"
        )
    data = aggregate(profile, matches, lobbies, args.last)
    profile_path, _ = cache_paths(cache_dir, steam64)
    data["data_fetched_at"] = iso(
        datetime.fromtimestamp(profile_path.stat().st_mtime, UTC)
    )
    out_path = Path(args.out)
    write_json_atomic(out_path, data)

    if data["window"]["size"] == 0:
        print(f"wrote {out_path}")
        print("no matches in window", file=sys.stderr)
        return 1
    w = data["window"]
    rec = data["recent"]["record"]
    print(
        f"wrote {out_path}: {w['size']} Premier matches "
        f"({w['start'][:10]} -> {w['end'][:10]}), "
        f"{rec['wins']}W-{rec['losses']}L-{rec['ties']}T, "
        f"{w['excluded_non_premier']} Competitive excluded"
    )
    return 0


def fmt(value: float | None, unit: str | None, digits: int | None = None) -> str:
    """One number, one unit, always labelled. `delta` carries an explicit sign --
    without it the model cannot tell above-average from below."""
    # Not just None: a string reached the format spec and raised ValueError: Unknown
    # format code 'f'. Every value here has passed num() or _leaf(), so this is only
    # reachable from a hand-edited insights.json -- but `render_prompt` reads that file
    # as given, and "n/a" is the honest rendering of a value that is not a number.
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "n/a"
    if unit == "pct":
        return f"{value:.{1 if digits is None else digits}f}%"
    if unit == "ms":
        return f"{value:.0f}ms"
    if unit == "deg":
        return f"{value:.2f}°"
    if unit == "usd":
        return f"${value:.0f}"
    if unit == "adr":
        return f"{value:.1f}"
    if unit == "delta":
        return f"{value:+.3f}"
    if unit == "per_round":
        return f"{value:.3f}/round"
    return f"{value:.{2 if digits is None else digits}f}"


def _ordinal(n: float) -> str:
    """69th, 71st, 83rd. `f"{n:.0f}th"` yields "71th", which reads as a typo and
    invites the model to treat the whole table as sloppy."""
    # round() on a str raises TypeError: type str doesn't define __round__. Same
    # reasoning as fmt() -- unreachable from a fetched cache, reachable from an edited
    # insights.json, and "n/a" is the only honest rendering of a non-number.
    if not isinstance(n, (int, float)) or isinstance(n, bool):
        return "n/a"
    i = int(round(n))
    suffix = "th" if i % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(i % 10, "th")
    return f"{i}{suffix}"


def _band_for(rating: int) -> str:
    for floor, label in PREMIER_BANDS:
        if rating >= floor:
            return label
    return PREMIER_BANDS[-1][1]


def calibration_line(data: Mapping[str, Any]) -> str:
    """Gap 2. Three cases, because ranks.premier being null does not mean unranked.

    Ben (76561198046528924) has ranks.premier: null and 27 rated Premier games at
    ~19,461 elo -- the highest-ranked of the five friends. Reading only
    ranks.premier would tell him he has no Premier rank.
    """
    rank = data.get("rank") or {}
    listed = rank.get("listed_premier")
    current = rank.get("current")
    if listed:
        return f"a Premier {listed:,} player ({_band_for(int(listed))})"
    if current:
        return (
            f"a player whose Premier rating has decayed off their profile; their most "
            f"recent rated Premier game was at {int(current):,} "
            f"({_band_for(int(current))}). Treat {int(current):,} as their level"
        )
    return (
        "a player with no Premier rating on record (they play mostly Competitive, "
        "which uses a different 0-9 scale). Do not cite a rank number. Calibrate to "
        "solid ranked play"
    )


def render_prompt(data: Mapping[str, Any]) -> str:
    """insights.json -> the labelled data block. Absent blocks are skipped."""
    out: list[str] = []
    add = out.append
    rank = data.get("rank") or {}
    career = data.get("career") or {}
    window = data.get("window") or {}
    size = window.get("size") or 0

    add("=== YOU ===")
    name = data.get("name") or "this player"
    if rank.get("current"):
        line = f"{name}: Premier {int(rank['current']):,}"
        if rank.get("peak"):
            line += f" (peak {int(rank['peak']):,})"
        if rank.get("delta") is not None and rank.get("rated_matches"):
            line += (
                f" — {int(rank['delta']):+,} over the last "
                f"{rank['rated_matches']} rated games"
            )
        if rank.get("decayed"):
            line += " [rating has decayed off the profile; this is from their match history]"
        add(line)
    else:
        add(f"{name}: no Premier rating on record (Competitive uses a different 0-9 scale)")
    if career.get("total_matches"):
        add(
            f"{int(career['total_matches']):,} matches since "
            f"{(career.get('first_match_date') or '')[:7]}. "
            "No per-stat career data exists in the API."
        )

    rolling = data.get("rolling") or {}
    pct = rolling.get("pillars_percentile") or {}
    if any(pct.values()):
        add("")
        add("=== SKILL PILLARS (percentile 0-100 vs players near your rank, higher better) ===")
        add("  ".join(f"{k} {fmt(v['value'], None, 0)}" for k, v in pct.items() if v))
    delta = rolling.get("pillars_delta") or {}
    if any(isinstance(v, dict) for v in delta.values()):
        add("")
        # Two incompatible scales, two blocks. Shown one list, a model ranks them and
        # concludes `opening 0.01` is the worst attribute by 1000x. It is not.
        add("=== SKILL PILLARS (signed rating delta, 0.000 = average — a DIFFERENT scale) ===")
        parts = [
            f"{k} {fmt(v['value'], 'delta')}"
            for k in ("clutch", "opening") if isinstance((v := delta.get(k)), dict)
        ]
        side = [
            f"{k.split('_')[0].upper()} {fmt(v['value'], 'delta')}"
            for k in ("ct_leetify", "t_leetify") if isinstance((v := delta.get(k)), dict)
        ]
        if side:
            parts.append(f"({' / '.join(side)} — not distinguishable, n=~30)")
        add("  ".join(parts))
        # These deltas arrive from the API with no band of their own, so nothing here
        # says which of them are movement and which are zero. The permutation band the
        # tool measured on this player's own per-match rating is the one honest yardstick
        # available: a pillar delta smaller than it is inside the noise this very window
        # produces. Without this, `opening +0.009` reads as "slightly above average" and
        # gets an observation written about it.
        band = ((data.get("changed") or {}).get("bands") or {}).get("leetify_rating") or {}
        anchor = band.get("band")
        if isinstance(anchor, (int, float)) and anchor > 0:
            small = [
                k for k in ("clutch", "opening")
                if isinstance((v := delta.get(k)), dict) and abs(v["value"]) < anchor
            ]
            add(
                f"(scale anchor: the noise band measured on this player's own per-match "
                f"rating is +/-{anchor:.3f}"
                + (
                    f", so {', '.join(small)} "
                    + ("is" if len(small) == 1 else "are")
                    + " inside it and not distinguishable from average"
                    if small else " — every delta above clears it"
                )
                + ")"
            )

    recent = data.get("recent")
    if recent and size:
        rec = recent["record"]
        add("")
        add(
            f"=== LAST {size} PREMIER MATCHES ("
            f"{(window.get('start') or '')[:10]} -> {(window.get('end') or '')[:10]}, "
            f"{recent.get('rounds', 0)} rounds, "
            f"{rec['wins']}W-{rec['losses']}L-{rec['ties']}T) ==="
        )
        if window.get("excluded_non_premier"):
            add(
                f"({window['excluded_non_premier']} Competitive match(es) excluded "
                "— different rank scale)"
            )
        if window.get("skipped"):
            add(f"({window['skipped']} match(es) skipped — no stats rows)")
        if rec.get("unknown"):
            # record_of counts these so the record sums to the window size, but a
            # header reading "10W-11L-2T" over a 28-match window silently loses 5
            # games and invites the model to compute a 43% winrate from 23.
            add(
                f"({rec['unknown']} match(es) have no recorded outcome; the W-L-T above "
                "covers the rest. Do not compute a winrate from it.)"
            )
        m = recent["means"]

        def g(field: str, digits: int | None = None) -> str:
            e = m.get(field)
            return "n/a" if not e else fmt(e["mean"], e["unit"], digits)

        add(f"rating   {g('leetify_rating')}")
        add(
            f"aim      preaim {g('preaim')} (lower better)   "
            f"reaction {g('reaction_time')} (lower better)"
        )
        hs = recent.get("hs_pct")
        add(
            f"         head-acc {g('head_accuracy_pct')}   "
            f"HS% of kills {fmt(hs['value'], 'pct') if hs else 'n/a'}   "
            f"spray {g('spray_accuracy')}   "
            f"counter-strafe {g('counter_strafing_shots_good_ratio')}"
        )
        # The API reports spray_accuracy as a real 0 and never as null, and it ships no
        # spray-shot counter, so a 0 is either "sprayed and hit nothing" or "the field is
        # missing" and nothing in the data distinguishes them. Every other zero-
        # denominator ratio here is excluded by RATIO_DENOM; this one cannot be, so the
        # count is stated instead. Both readings are visible across the caches: some
        # zero rows are 55-100 shots at 32-40% accuracy (a tap-only game is plausible),
        # others are 163-268 shots at 9-20% (a missing field is likelier).
        spray_zeros = recent.get("spray_zero_matches") or 0
        if spray_zeros:
            add(
                f"         ({spray_zeros} of {size} matches report spray 0.0%, which the "
                "API does not distinguish from a missing value — it publishes no spray "
                "shot count. The spray mean above includes them; treat it as a floor.)"
            )
        kd = m.get("kd_ratio") or {}
        add(f"frags    K/D {g('kd_ratio')}   ADR {g('adr')}")
        if kd.get("pooled") is not None:
            # Two defensible K/D values exist and the prompt shows deaths a few lines
            # below, so a model can divide 487 kills by 1.39 and get 350 deaths -- 56
            # short of the 406 printed. Naming both stops that subtraction.
            add(
                f"         (K/D {fmt(kd['mean'], kd['unit'])} averages the {kd['n']} "
                "per-match ratios, so a short blowout counts as much as a long loss. "
                f"Pooled over all {kd['pooled_denominator_total']} deaths it is "
                f"{fmt(kd['pooled'], kd['unit'])}. Cite one consistently; do not "
                "derive kills or deaths from either.)"
            )
        add(
            f"utility  flashes {g('flashbang_thrown')}   HE {g('he_thrown')}   "
            f"molotov {g('molotov_thrown')}   smokes {g('smoke_thrown')}"
        )
        add(
            f"         unthrown-on-death {g('utility_on_death_avg')} "
            "(lower better; rises in matches you win)"
        )
        chain = recent.get("trade_chain") or {}
        d_, o_, a_, s_ = (
            chain.get(k) or 0 for k in ("deaths", "opportunities", "attempts", "succeed")
        )
        # succeed <= attempts <= opportunities <= deaths holds by construction. When it
        # does not, the source data is broken and every ratio over it is meaningless:
        # a deaths total of 4 against 145 opportunities rendered "3625.0%" and then
        # called it an upper bound on a share that cannot exceed 100%.
        if d_ and o_ and s_ <= a_ <= o_ <= d_:
            add(
                f"trading  of {d_:,} deaths, {o_:,} were tradeable "
                f"({100.0 * o_ / d_:.1f}%) <- YOUR positioning"
            )
            add(
                f"         of those {o_:,}, teammates attempted {a_:,} "
                f"({100.0 * a_ / o_:.1f}%) and won {s_:,} "
                f"({100.0 * s_ / o_:.1f}%) <- THEIR duels"
            )
            add(
                f"         ({100.0 * o_ / d_:.1f}% is an upper bound: clutch and last-man "
                "deaths are untradeable by construction)"
            )
        elif d_ or o_ or a_ or s_:
            add(
                f"trading  the trade chain is inconsistent (deaths {d_:,}, tradeable "
                f"{o_:,}, attempted {a_:,}, won {s_:,}); no trade rate can be computed "
                "from it. Say nothing about trading or positioning."
            )
        # Both trade percentages are succeed/attempts (verified exact on every cached
        # row -- see RATIO_DENOM), but they are attempts at DIFFERENT events and only
        # the traded-death one appears in the chain above. Saying "both are over
        # attempts" with a single attempts count on screen invited multiplying the
        # trade-kill rate by it: 51.4% x 133 = 68 where the true count is 102, off by
        # a third. So each rate now carries its own denominator.
        add(
            f"         trade kills {g('trade_kills_success_percentage')}   "
            f"traded-death rate {g('traded_deaths_success_percentage')}"
        )
        td = m.get("traded_deaths_success_percentage") or {}
        tk_a = int(chain.get("kill_attempts") or 0)
        tk_s = int(chain.get("kill_succeed") or 0)
        note = (
            "         (each is a per-match average of a rate over trades ATTEMPTED at "
            "that event, not over deaths and not over tradeable deaths. The two "
            "denominators are different and only the traded-death one is in the chain "
            "above."
        )
        if td.get("pooled") is not None and s_ and a_:
            # The chain prints won/tradeable; this rate is won/attempted. Pooled, it is
            # exactly the chain's own succeed/attempts, so a model that divides can be
            # shown the answer instead of being told not to divide.
            note += (
                f" Pooled: traded-death rate {fmt(td['pooled'], td['unit'])} = "
                f"{s_:,}/{a_:,}, the chain's won over attempted"
            )
            if tk_a and tk_s:
                # Trade kills' denominator appears nowhere else in the prompt, so
                # without printing it the only attempts count on screen is the wrong one.
                note += (
                    f"; trade kills {100.0 * tk_s / tk_a:.1f}% = {tk_s:,}/{tk_a:,}, "
                    "a separate count of duels this player answered"
                )
            note += (
                ". Each average differs from its pooled value because a match counts "
                "once regardless of length."
            )
        add(note + ")")
        op = rolling.get("opening") or {}
        if any(op.values()):
            add(
                f"entry    CT opening duels "
                f"{fmt((op.get('ct_duel_pct') or {}).get('value'), 'pct')}   "
                f"T opening duels "
                f"{fmt((op.get('t_duel_pct') or {}).get('value'), 'pct')}"
            )
            # The API field is ct_opening_aggression_SUCCESS_RATE. Labelled "CT
            # aggression 37.6%" it reads as how often the player plays aggressively --
            # and 37.6% then invites "you are passive on CT, take more duels", which is
            # a recommendation built on a misread field. It is the share of aggressive
            # opening actions that WORKED. Nothing here measures how often they happen.
            add(
                f"         opening-aggression success rate: CT "
                f"{fmt((op.get('ct_aggression_pct') or {}).get('value'), 'pct')}   T "
                f"{fmt((op.get('t_aggression_pct') or {}).get('value'), 'pct')}   "
                "(rolling ~30, Leetify-computed)"
            )
            add(
                "         (both entry lines are success rates -- how often these actions "
                "worked, NOT how often the player took them. Nothing in this data "
                "measures how aggressively they play or how many opening duels they "
                "entered, so do not infer passivity or over-aggression from them.)"
            )
        # A stat with a short n is not the same as a stat over the whole window; the
        # count is printed so the model cannot read a 3-match mean as a 28-match one.
        short = {
            f: e["n"] for f, e in m.items()
            if e.get("n") is not None and e["n"] < size
        }
        if short:
            add(
                "fewer matches than the window: "
                + ", ".join(f"{LABELS.get(f, f)} n={n}" for f, n in short.items())
            )
        if recent.get("dropped_fields"):
            add(
                "not available: "
                + ", ".join(LABELS.get(f, f) for f in recent["dropped_fields"])
            )

    peers = data.get("peers") or {}
    stats = {k: v for k, v in peers.items() if isinstance(v, dict) and "p50" in v}
    if peers:
        add("")
        add(
            f"=== VS PEERS IN YOUR OWN LOBBIES ({peers.get('n_players', 0)} distinct "
            f"players over {peers.get('n_lobbies', 0)} Premier matches, "
            f"{peers.get('teammates_excluded', 0)} regular teammates excluded) ==="
        )
        # A player met in two lobbies contributes two observations, so the value count
        # per stat exceeds the distinct-player count. Saying only "50 players" invites
        # reading every median as a 50-value sample.
        if stats:
            counts = {e.get("n_peers") for e in stats.values() if e.get("n_peers")}
            if counts:
                lo, hi = min(counts), max(counts)
                span = f"{lo}" if lo == hi else f"{lo}-{hi}"
                add(
                    f"(each median is over {span} peer values; a peer met in two "
                    "lobbies contributes two)"
                )
        if stats:
            # Width 13, not 9: "0.224/round" is 11 chars and at 9 the you/p50 columns
            # run together as "0.000/round0.224/round" -- two numbers read as one.
            # "you" here is a mean over the sampled LOBBIES, not the match window, and
            # the two differ enough to look like a contradiction: flashes read
            # 0.013/round in the window block and 0.000/round here. Without this line a
            # model either writes "you threw zero flashbangs" (false, it was 8) or burns
            # its budget flagging a contradiction that is really two samples.
            add(
                f"(the 'you' column is a mean over these {peers.get('n_lobbies', 0)} "
                "sampled lobbies, NOT the match window above; where the two differ it "
                "is two samples, not a contradiction)"
            )
            add(f"{'':<22}{'you':>13}{'peer p50':>13}{'your pctile':>13}")
            winners_only = False
            for field, e in stats.items():
                # Outcome-linked rows compare wins to wins (see peer_benchmarks), a
                # different and much smaller sample than the all-matches rows beside
                # them. Marking them is the only way a percentile of 94th on 2 matches
                # cannot be read as a percentile on all 8.
                mark = "*" if field in OUTCOME_LINKED else ""
                winners_only = winners_only or bool(mark)
                # The percentile already accounts for polarity, but the two raw columns
                # do not, and unthrown-on-death carries its "rises in matches you win"
                # caveat 20 lines earlier in the window block and nothing here -- the
                # row where the below-median verdict actually is.
                note = ""
                if e.get("lower_is_better"):
                    note = "  (lower better)"
                if field == "utility_on_death_avg":
                    note += "; rises in matches you win, so this gap is partly an artifact"
                add(
                    f"{LABELS.get(field, field) + mark:<22}"
                    f"{fmt(e['you'], e['unit']):>13}"
                    f"{fmt(e['p50'], e['unit']):>13}"
                    f"{_ordinal(e['percentile']):>13}"
                    + note
                )
            if winners_only:
                won = peers.get("my_won_lobbies", 0)
                add(
                    f"* these stats rise in matches you win, so both sides of the "
                    f"comparison use WON matches only: your {won} won lobby/lobbies "
                    "against winning peers. A far smaller sample than the unmarked "
                    "rows — do not treat these percentiles as equally well supported."
                )
        else:
            add("(no peer stat cleared the sample-size guards — no benchmark is available)")
        # A silently missing benchmark row is indistinguishable from a stat nobody
        # measured, so the omissions are always printed.
        omitted = peers.get("omitted") or {}
        if omitted:
            add(
                "(omitted for insufficient peer data: "
                + ", ".join(LABELS.get(f, f) for f in omitted)
                + ")"
            )

    if not (recent and size):
        # Never let an absent window read as a measured null result. Without this the
        # no-data path prints "no stat moved outside its noise band", which asserts
        # stability from zero matches.
        add("")
        add(
            f"=== NO MATCH DATA ({size} matches in the window"
            + (
                f"; {window['excluded_non_premier']} Competitive excluded"
                if window.get("excluded_non_premier") else ""
            )
            + ") ==="
        )
        add(
            "No per-match stats are available for this player. Do not infer anything "
            "about their play from the absence of data."
        )
        return "\n".join(out)

    changed = data.get("changed") or {}
    add("")
    add("=== WHAT CHANGED (only stats outside the 95% noise band) ===")
    if changed.get("omitted"):
        add(f"(not computed: {changed['omitted']})")
    else:
        if changed.get("summary"):
            add(changed["summary"])
        for field, e in (changed.get("fields") or {}).items():
            pctc = "" if e.get("pct_change") is None else f", {e['pct_change']:+.1f}%"
            add(
                f"{LABELS.get(field, field)} {fmt(e['first'], e['unit'])} -> "
                f"{fmt(e['second'], e['unit'])} ({e['direction']}{pctc}, "
                f"band +/-{fmt(e['band'], e['unit'])})"
            )
            # A -86.8% on a per-round rate of 0.025 is 7 flashes against 1. The
            # percentage alone reads as a collapse in behaviour; the counts are the
            # only thing that shows the magnitude is a rounding error in absolute
            # terms, and they are what a player can actually check.
            if e.get("counts"):
                c = e["counts"]
                add(
                    f"         (in absolute terms {c['first']} -> {c['second']} over "
                    f"{c['first_rounds']} and {c['second_rounds']} rounds — a "
                    "percentage change on a near-zero base is not a large change)"
                )
        if changed.get("multiple_comparisons_warning"):
            add(f"NOTE: {changed['multiple_comparisons_warning']}")
        if not changed.get("fields"):
            add("(no stat moved outside its noise band — nothing here is a trend)")

    per_map = data.get("per_map") or {}
    if per_map:
        add("")
        add(f"=== PER-MAP, PREMIER, >={MIN_MAP_MATCHES} MATCHES ===")
        # No band is computed per map. The permutation band the tool does compute needs
        # two halves of ~14 matches each; a 4-match mean's band would be wider still, so
        # the +0.044-to-(-0.022) spread across these rows cannot be called a difference.
        # Unlabelled, the rows read as a ranking, and "de_cache is your worst map" is the
        # first thing written off a 4-match sample.
        # The range is derived: cob's rows are 3-7 matches, Eric's are 5-10, and a
        # hardcoded "3-7" would be a false statement about the table directly beneath it.
        m_counts = [e["matches"] for e in per_map.values() if e.get("matches")]
        span = (
            f"{min(m_counts)}-{max(m_counts)}" if m_counts and min(m_counts) != max(m_counts)
            else str(m_counts[0]) if m_counts else "small"
        )
        add(
            f"(no noise band is computed per map; these are {span} match samples and "
            "the spread between them is not established as a real difference. Use them "
            "to pick where to play or practise, never as evidence a map is a weakness.)"
        )
        thin: list[str] = []
        for map_name, e in per_map.items():
            r = e["record"]
            tie = f"-{r['ties']}T" if r["ties"] else ""
            add(
                f"{map_name:<12}{e['matches']:<4}"
                f"rating {fmt((e.get('mean_rating') or {}).get('value'), 'delta')}   "
                f"ADR {fmt((e.get('mean_adr') or {}).get('value'), 'adr')}   "
                f"{r['wins']}W-{r['losses']}L{tie}"
            )
            # The match count is the row count; a mean over fewer values must say so,
            # or a 1-sample mean reads as an N-match average.
            for key, label in (("rating", "rating"), ("adr", "ADR")):
                n = e.get(f"n_{key}")
                if n is not None and n < e["matches"]:
                    thin.append(f"{map_name} {label} over {n} of {e['matches']}")
        if thin:
            add("(fewer matches than the count shown: " + ", ".join(thin) + ")")
        excluded = data.get("per_map_excluded") or {}
        if excluded:
            add(
                f"(excluded <{MIN_MAP_MATCHES} matches: "
                + ", ".join(f"{k.removeprefix('de_')} {v}" for k, v in excluded.items())
                + ")"
            )

    best, worst = data.get("best") or [], data.get("worst") or []
    if best or worst:
        add("")
        add("=== BEST / WORST RECENT ===")
        add("(scores are player-first: 11-13 is a loss. preaim and unthrown-on-death "
            "are lower-better here as everywhere)")
        for tag, group in (("best", best), ("worst", worst)):
            for e in group:
                ex = e.get("explaining_stats") or {}
                bits = "  ".join(
                    f"{LABELS.get(f, f)} {fmt(v['value'], v['unit'])}"
                    for f, v in ex.items()
                )
                add(
                    f"{tag:<6}{(e.get('map') or ''):<12}{e.get('date') or ''}  "
                    f"{fmt((e.get('leetify_rating') or {}).get('value'), 'delta')}  "
                    f"{e.get('round_score') or '?'}   {bits}"
                )
        # preaim is 10.15/10.59 in the best matches and 8.78/8.33 in the worst -- LOWER,
        # i.e. better crosshair placement in the worst games. The (lower better) note is
        # 46 lines up, and a model reading this block alone concludes "aim collapses in
        # your worst games" with the sign inverted. Stated where it can be checked.
        preaims = [
            (tag, e["explaining_stats"]["preaim"]["value"])
            for tag, group in (("best", best), ("worst", worst)) for e in group
            if (e.get("explaining_stats") or {}).get("preaim")
        ]
        b_vals = [v for t, v in preaims if t == "best"]
        w_vals = [v for t, v in preaims if t == "worst"]
        if b_vals and w_vals and min(w_vals) < min(b_vals):
            add(
                "NOTE: preaim is LOWER (better) in the worst matches than the best "
                "ones here. Crosshair placement did not cause these losses; do not "
                "write that it collapsed."
            )
    return "\n".join(out)


PROMPT_TEMPLATE = """\
You are a CS2 coach. Below are match statistics for {calibration}.
Calibrate every recommendation to that level: assume solid mechanics and map
knowledge, no dedicated practice routine, and 5-stack ranked play rather than
scrimmed team CS.

Write exactly 4 observations. Order them by how well the data supports them —
biggest gap against a stated benchmark first, weakest evidence last. Do NOT
order them by expected rating gain: the size of that gain is not in this data,
and the rule below that bans invented quantities bans it here too.

Each observation has exactly three parts:

  WHAT — one sentence naming the stat, its value, and its benchmark. A benchmark
  is either a peer-table row or a pillar percentile; both are listed below. If
  the stat has neither, do not claim the value is good or bad; describe only how
  it has changed.
  WHY  — one sentence on the in-game behavior producing this number. Prefer a
  concrete round situation. You cannot see rounds, so if the situation is not
  derivable from a number below, write it as the likely mechanism and mark it
  with "probably" or "most likely" — an invented certainty is worse than a
  hedged guess.
  DO   — one action specific enough to start today without further decisions:
  name the map, the mode (aim_botz / retake / DM / workshop / live match), the
  duration or rep count, and the success criterion. For the STRENGTH observation
  the action is a live-match usage instruction (which role to take, which duels
  to seek, which side to call), not a practice drill.

Hard rules:
- At most 2 observations from the same skill area (aim, positioning, utility,
  trading).
- Exactly one observation must be about a STRENGTH and how to leverage it —
  which role to take, which duels to seek. Its DO is a live-match instruction;
  do not prescribe a drill for a strength.
- Do not use the words "improve", "work on", "focus on", or "be more aware".
  Every DO must be a countable action.
- Do not state whether a number is good or bad unless a benchmark for it
  appears above.
- Only the WHAT CHANGED block contains real trends. Do not infer a trend from
  any other number.
- The traded-death rate and the trade attempt rates measure whether TEAMMATES
  avenged this player's death. Never base a recommendation on them and never use
  one as a success criterion, whatever the table calls them. Trade kills is the
  opposite direction and IS the player's own duel — teammates create the
  opportunity, the player converts it — so you may use it, as a duel-winning
  stat and never as evidence about the team.
- You cannot see where the player dies. The API has no round timeline, no kill
  feed, and no coordinates. Tradeable-death share is the only positioning signal
  present, and it is an upper bound on a positioning problem rather than a
  measurement of one — say so wherever you use it. Note a HIGHER share is better
  (dying where a teammate can answer), so do not read a high one as a weakness.
  You may never claim to know which angles they hold or that they over-peek.
- Never write a p-value, a correlation coefficient, an r value, a confidence
  interval, a standard deviation, or the phrase "statistically significant".
  None are computed and none can be derived from this data. A count of stats
  expected by chance is not a probability -- do not convert it into one. This
  bans the QUANTITIES, not just those words: any invented measurement of how
  strongly two things relate, how likely something is, or what share of one
  number falls into a category breaks this rule however it is phrased.
- Every number you REPORT must appear in the data block below. Do not compute new
  ones, do not round differently, do not extrapolate a per-match figure to a
  season, and do not form a ratio between two of them. The one exception is a DO
  success criterion, which is a target to hit rather than a measurement: write it
  as "get X above <target>", pick the target off the stat's own current value or
  its peer median, and never present it as something the data already says.
- If the data contradicts itself, say so in one line rather than picking a side.

{data}
"""

REPORT_TEMPLATE = """\
You are a CS2 coach writing a written coaching report for {calibration}.
Calibrate every recommendation to that level: assume solid mechanics and map
knowledge, no dedicated practice routine, and 5-stack ranked play rather than
scrimmed team CS.

Write the report in GitHub-flavored Markdown with exactly these sections, in
this order:

# CS2 Coaching Read — <name> (<rank, or "no Premier rating on record">)
One line naming the window: match count, date range, and that Competitive
matches are excluded because they use a different rank scale.

## The short version
The single strongest thing in their data, then the two things to change, each
one bold sentence followed by the numbers that carry it. No more than 200 words.

## 1..N — one numbered section per finding, 3 to 5 sections
Each section: a heading naming the behavior (not the stat), the numbers in a
small table or fenced block, what produces the number in-game, and a bolded
"Try this:" action plus a bolded "Judge it on:" success criterion. The success
criterion must be a number they can check themselves in Leetify.
At least one section must be about a strength and how to use it; that section's
"Try this:" is a live-match usage instruction (role, duels, side), not a drill.
One section must be titled so it is clear it corrects something Leetify's own
UI shows them that is misleading, IF the data block contains such a case.
Where you explain what produces a number in-game, you are inferring: the data
has no rounds, no kill feed and no positions. Write the mechanism as likely, not
as observed.

## What to do, in order
A numbered list, cheapest-and-best-supported first, weakest-evidence last.
If the per-map table is present, name maps to practice on — but each row carries
its own match count and none has a noise band, so rank them as a preference and
say plainly that map-to-map differences over that few games are not established.
If the table is absent, say no map has enough matches to prefer rather than
picking one.
End the list with one bolded line naming the single thing NOT to practise and
what to spend that time on instead — the drill their weakest-looking number
would wrongly suggest (a low headshot-accuracy figure invites aim_botz when the
data says crosshair placement is already carrying them). A list of things to add
with nothing removed does not survive contact with someone who has an hour.

## How much to trust this
Three labelled groups: what is solid, what is plausible but unverified, and
what not to act on. Derive these ONLY from the "WHAT THIS DATA CAN AND CANNOT
SUPPORT" block below.

Hard rules — the report is worthless if it breaks these:
- NEVER write a p-value, a correlation coefficient, an r value, a confidence
  interval, a standard deviation, "statistically significant", or a percentile
  that does not appear verbatim in the data block. None of them are computed by
  this tool. Inventing one is the worst failure available to you. The ban is on
  the QUANTITY, not the wording: "X explains most of Y", "roughly 3 in 10 of
  these deaths", "about a 70% chance" and "this accounts for N rating" are all
  the same violation written without the banned words. If a number is not below,
  there is no honest way to phrase it.
- Confidence claims may rest on exactly three things: the sample counts shown,
  whether a peer benchmark row exists for that stat, and whether the stat
  cleared the permutation noise band. Nothing else.
- Do not state whether a number is good or bad unless a benchmark for it
  appears in the data block.
- Only the WHAT CHANGED block contains real trends. If nothing cleared its noise
  band, say no stat cleared its band over this window — do not narrate a decline,
  and do not upgrade it to "stable" or "consistent" either. A move the window
  cannot distinguish from noise is not the same as a move that did not happen.
- The traded-death rate and the trade attempt rates measure whether TEAMMATES
  avenged this player's death, whatever the table calls them. Never base a
  recommendation on them and never use one as a success criterion. Trade kills is
  the mirror and IS the player's own duel — a teammate dies, this player answers
  it — so you may use it, as a duel-winning stat and never as team evidence.
- You cannot see where the player dies: no round timeline, no kill feed, no
  coordinates. Tradeable-death share is an upper bound on a positioning
  problem, not a measurement of one. Say so wherever you use it.
- Do not use the words "improve", "work on", "focus on", or "be more aware".
  Every action must be countable.
- Every number you REPORT must appear in the data block below. Do not compute
  new ones, do not round differently, do not extrapolate a per-match figure to
  a season. A "Judge it on:" target is the exception — it is a goal, not a
  measurement — so anchor it to that stat's own current value or peer median and
  never write it as something the data already shows.
- If the data contradicts itself, say so in one line rather than picking a side.
- If a section has too little data to say anything honest, say that in one line
  and move on. A short honest report beats a padded one.

{data}
"""


DISCORD_LIMIT = 2000     # one Discord message; the API rejects 2001

DISCORD_TEMPLATE = """\
You are a CS2 coach. Below are match statistics for {calibration}.
Assume solid mechanics and map knowledge, no dedicated practice routine, and
5-stack ranked play rather than scrimmed team CS.

Write a coaching read that fits in ONE Discord message. This is a hard technical
limit, not a style preference: **your entire reply must be under {limit}
characters** including markdown, or it cannot be sent. Aim for {target}.

Format (Discord markdown — bold and dashes render, tables do NOT):

**<name> — <rank>** · <N> Premier matches, <date range> · <if you mention
stability at all, one clause here — never as the opening sentence>
**Strength:** one sentence, one stat, its benchmark.
**Fix 1:** one sentence: the stat, its value, its peer median or pillar
percentile, and the habit that probably produces it.
→ one countable action on the same line — name the venue (aim_botz / DM / retake
/ workshop / a live round) and the rep count — then "check: <number to beat>".
**Fix 2:** the same three parts, in a different sentence shape from Fix 1 — do
not reuse "against a ... peer median". OMIT this line entirely unless a second
stat is genuinely below its benchmark; see the selection rule below.
_<one closing line: which fix is a plain count or rate the player can verify
themselves, and which rests on the thinner sample. Not a general disclaimer
about the API.>_

Because there is no room here for the caveat a number needs, this format is
restricted to the numbers that need none. This is the whole point of the short
format — a stat cited without its caveat is worse than a stat omitted:

- Cite ONLY: a peer-table row with NO `*` beside it, or a skill-pillar
  percentile. Nothing else has a benchmark that survives being quoted alone.
- Do NOT cite any `*` row. They compare won matches to won matches on a small
  sample and the footnote explaining that will not fit.
- Do NOT cite trade kills, traded-death rate, or trade attempt rates in any
  form. The traded-death and attempt rates measure whether TEAMMATES avenged this
  player. Trade kills is the player's own duel and IS citable in the longer formats
  — the ban here is length, not validity: the data block carries four trade numbers
  with two different denominators, and naming one without the clause that separates
  it from the other three is how a reader ends up crediting the player's conversion
  rate to their teammates. That clause does not fit in {limit} characters.
- Do NOT cite anything from WHAT CHANGED if the block says the result is not an
  established trend. "Nothing here is a trend" is the honest reading and it is
  not worth characters.
- Do NOT name a best or worst map — those rows have no noise band and the
  sentence saying so does not fit. You MAY name the one or two maps with the most
  matches, by count, as where to spend the reps: that is a playtime fact, not a
  performance claim.
- Never write a p-value, correlation, r value, confidence interval, standard
  deviation, or "statistically significant". None are computed. The ban is on
  the quantity, not the wording: "explains most of", "roughly 3 in 10", "about a
  70% chance" are the same violation.
- Every number you report must appear in the data block below, at the same
  rounding. The one exception is the "check:" target, which is a goal rather
  than a measurement — anchor it to that stat's own value or its peer median.
- Do not use the words "improve", "work on", "focus on", or "be more aware".
- Pick a venue where that stat is actually produced: preaim and head-accuracy
  move in deathmatch or while walking a map, because both depend on where the
  crosshair already is when someone appears — a stationary bot-range rep never
  rehearses that. Counter-strafe and spray move in aim_botz. Utility volume
  moves in live buy rounds.
- The strength's action is ONE live-match instruction the player can follow in
  the next round — a role to claim, a duel to take, a call to make. One, not
  three, and do not add a sentence restating why it is a strength.
- Never mention the `*`, the table, a row, a percentile column, or a "noise
  band". The reader has seen none of them — cite the number and its benchmark as
  plain prose.
- You cannot see where they die: no round timeline, no kill feed, no
  coordinates. Do not claim to know which angles they hold.
- If you mention stability at all, use the data block's own count verbatim ("15
  of 16 did not clear their noise band"). Do NOT round it up to all of them — one
  stat being out of band and not established as a trend is not the same claim as
  every stat holding still, and the second one is a number the block contradicts.
- If the rank line says the rating has decayed off the profile, say "decayed"
  when you cite the rank. Presenting it as a live rating is wrong.

Output the message and nothing else: no preamble, no character count, no
"here is your report", no horizontal rule, no closing note about the format.
The reply is pasted straight into Discord, so anything that is not the message
is a defect.

Pick the two lowest-percentile rows you are allowed to cite. Never write a fix
for a stat that is at or above its peer median: if only one row is clearly below
its benchmark, write ONE fix, say in a line that nothing else in this player's
table sits below their own lobbies, and give the freed characters to the
strength. A manufactured second fix is the worst thing this format can do -- it
tells someone to work on something they are already winning at.

At most two fixes. Under {limit} characters. Count before you answer.

{data}
"""


def support_block(data: Mapping[str, Any]) -> str:
    """The only three things a confidence claim may rest on.

    Gap 3: without this the model reaches for p-values and correlation
    coefficients it has no way to compute, because COACHING.md's appendix (written
    from throwaway scripts) has them and the Cut list deliberately removed the
    correlations block that would reproduce them.
    """
    lines = ["=== WHAT THIS DATA CAN AND CANNOT SUPPORT ==="]
    window = data.get("window") or {}
    size = window.get("size") or 0
    lines.append(
        f"Sample: {size} Premier matches"
        + (
            f" ({(window.get('start') or '')[:10]} to {(window.get('end') or '')[:10]})"
            if size else ""
        )
        + ". Counts and sums over this window are arithmetic and are solid."
    )
    # Surface privacy_mode in the prompt. cmd_stats only errors when the mode is
    # non-public AND no matches came back, so the realistic case -- matches visible but
    # silently incomplete -- would otherwise reach the model with no marker at all, and
    # the fetch-time warning goes to a terminal nobody re-reads.
    privacy = data.get("privacy_mode")
    if privacy is not None and privacy != "public":
        lines.append(
            f"INCOMPLETE SAMPLE: this profile's privacy_mode is {privacy!r}, not "
            "'public'. Matches Leetify is hiding are absent from every number above, "
            "and there is no way to tell how many. Do not describe this window as "
            "the player's recent form or as a complete picture, and do not treat a "
            "low count as evidence they play rarely."
        )
    dropped = (window.get("dropped_no_timestamp") or 0) + (window.get("skipped") or 0)
    if dropped:
        lines.append(
            f"{dropped} match(es) in range were unusable (no valid timestamp or no "
            "stats row) and are in none of the numbers above."
        )

    peers = data.get("peers") or {}
    benched = [k for k, v in peers.items() if isinstance(v, dict) and "p50" in v]
    if benched:
        lines.append(
            f"Benchmarked against {peers.get('n_players', 0)} peers in "
            f"{peers.get('n_lobbies', 0)} of the player's own lobbies: "
            + ", ".join(LABELS.get(f, f) for f in benched)
            + ". Only these stats have a reference point."
        )
    else:
        lines.append(
            "No peer benchmark cleared the sample-size guards. NOTHING here can be "
            "called good or bad by comparison — describe values, do not rank them."
        )
    omitted = peers.get("omitted") or {}
    if omitted:
        lines.append(
            "Not benchmarked (insufficient peer sample): "
            + ", ".join(LABELS.get(f, f) for f in omitted)
            + "."
        )

    changed = data.get("changed") or {}
    if changed.get("omitted"):
        lines.append(f"No trend was testable: {changed['omitted']}")
    elif changed.get("fields"):
        moved = list(changed["fields"])
        names = ", ".join(LABELS.get(f, f) for f in moved)
        # "these are the ONLY real trends" is a flat declarative that a hedge on the
        # next line cannot walk back -- on precedence a model keeps the declarative and
        # headlines the "one real trend" the very next sentence calls a null result.
        # When the multiple-comparisons warning fires, the list must not assert.
        if changed.get("multiple_comparisons_warning"):
            lines.append(
                f"Outside the noise band, but NOT established as a trend: {names}. "
                f"Band from {changed.get('shuffles')} permutations. No stat in this "
                "window is a confirmed trend -- see the next line before writing "
                "anything about change over time."
            )
        else:
            lines.append(
                "Cleared the noise band (these are the ONLY real trends): "
                + names
                + f". Band from {changed.get('shuffles')} permutations."
            )
        # A teammate-dependent stat can clear the band and then read as the one solid
        # finding in the window, which collides with the hard rule against grounding
        # any recommendation in trade rates. Eric's only out-of-band stat is trade
        # kills; without this line the model's single "real trend" is unusable.
        not_theirs = [f for f in moved if PLAYER_CONTROLLED.get(f) is False]
        if not_theirs:
            lines.append(
                "Of those, "
                + ", ".join(LABELS.get(f, f) for f in not_theirs)
                + (" measures" if len(not_theirs) == 1 else " measure")
                + " what TEAMMATES did, not this player. That moved, but no "
                "recommendation may rest on them and they cannot be a success "
                "criterion. If they are the only movement here, say the player is "
                "stable and act on the benchmarked gaps instead."
            )
        if changed.get("multiple_comparisons_warning"):
            lines.append(changed["multiple_comparisons_warning"])
    else:
        lines.append(
            f"No stat cleared the {changed.get('shuffles', 0)}-permutation noise band. "
            "There is NO trend in this window. A stable player is a real finding; "
            "do not manufacture a decline."
        )

    rank = data.get("rank") or {}
    if rank.get("delta") is not None and rank.get("rated_matches"):
        span = rank.get("span") or ["", ""]
        line = (
            f"The rank trajectory ({int(rank['delta']):+,} elo over "
            f"{rank['rated_matches']} rated games, {span[0]} to {span[1]}) is the "
            "largest movement in the data. It is also the widest: it spans months, "
            "while every stat below spans only the match window."
        )
        # A decayed rating makes every window match unrated (rank: 0), so there is no
        # within-window figure at all -- and the trajectory can then END BEFORE the
        # window begins: Ben's runs to 2026-07-04 against a window starting 2026-07-10,
        # zero overlap. Saying only "it spans months" invites -883 to be read as this
        # window's decline when the window contains none of it.
        if (
            rank.get("window_delta") is None
            and span[1] and (data.get("window") or {}).get("start")
            and span[1] < (data["window"]["start"] or "")[:10]
        ):
            line += (
                f" It ends on {span[1]}, BEFORE the window opens on "
                f"{data['window']['start'][:10]} — none of that movement happened in "
                "the matches below, and the window's own matches are unrated, so there "
                "is no current-form elo figure. Do not present the trajectory as this "
                "window's direction."
            )
        # Naming the within-window figure is what stops "trust the trajectory over any
        # per-stat comparison" from reading as "the player is climbing right now" when
        # the window itself is flat or down.
        elif rank.get("window_delta") is not None:
            wd = int(rank["window_delta"])
            line += (
                f" Inside the window it is {wd:+,} over "
                f"{rank['window_rated_matches']} rated games. Use the long trajectory "
                "for where they have got to and the window figure for current form; do "
                "not cite one as evidence for the other."
            )
        lines.append(line)

    pillars = (data.get("rolling") or {}).get("pillars_percentile") or {}
    if any(pillars.values()):
        # Derived, not hardcoded. The spec's template asserts "this player's aim
        # percentile is high; do not recommend aim training" -- true of cob, false
        # for Eric at aim 34, and a false premise in a hard rule is worse than none.
        strong = [k for k, v in pillars.items() if v and v["value"] >= 60]
        weak = [k for k, v in pillars.items() if v and v["value"] < 40]
        if strong:
            # The percentile IS the benchmark for a pillar. Saying only "take the
            # STRENGTH from here" while another rule demands a peer-table row left the
            # requirement unsatisfiable -- there is no peer row named "aim", and a
            # writer resolving that conflict either breaks a rule or invents a row.
            lines.append(
                "Strongest pillar(s) by percentile: "
                + ", ".join(f"{k} {_ordinal(pillars[k]['value'])}" for k in strong)
                + " — take the required STRENGTH observation from here. The percentile "
                "shown here IS that pillar's benchmark, so cite it as the benchmark; "
                "there is no peer-table row for a pillar. Do not prescribe practice "
                "for a strength — say how to use it in live matches instead."
            )
        if weak:
            lines.append(
                "Weakest pillar(s) by percentile: "
                + ", ".join(f"{k} {_ordinal(pillars[k]['value'])}" for k in weak) + "."
            )
    # A player can have no pillar at or above 60 -- Taylan is aim 44 / positioning 48 /
    # utility 59 -- and then the STRENGTH observation the templates REQUIRE has no
    # source, so the writer picks a stat at random or invents a strength. The peer table
    # is the other place a benchmark exists, so name the best-benchmarked rows instead.
    if not [k for k, v in pillars.items() if v and v["value"] >= 60]:
        peers = data.get("peers") or {}
        rows = [
            (v["percentile"], LABELS.get(k, k), k in OUTCOME_LINKED)
            for k, v in peers.items()
            if isinstance(v, dict) and "percentile" in v
            # Teammate-dependent rows measure other people, so a "strength" built on one
            # is a claim about the player's friends. The templates ban them outright.
            and PLAYER_CONTROLLED.get(k) is not False
        ]
        # Winners-only rows were nominated unmarked, and --discord bans them outright 30
        # lines later -- so two of cob's three nominated strengths were uncitable there,
        # and the writer had to break one rule or the other. Every cached profile does
        # have an unmarked citable row, so the requirement is satisfiable; the list just
        # has to say which is which. Marked rather than filtered because support_block
        # does not know the output format and the rows are legitimate in the other two.
        top = sorted(rows, reverse=True)[:3]
        if top:
            unmarked = [f"{lab} {_ordinal(p)}" for p, lab, star in top if not star]
            lines.append(
                "No skill pillar reaches the 60th percentile, so the required STRENGTH "
                "observation has to come from the peer table. Best-benchmarked rows: "
                + ", ".join(
                    f"{lab} {_ordinal(p)}" + (" (winners-only)" if star else "")
                    for p, lab, star in top
                )
                + ". Do not prescribe practice for whichever you pick."
                + (
                    " A winners-only row carries a smaller sample and some formats "
                    "forbid citing one; where yours does, take "
                    + (unmarked[0] if unmarked else "no strength from this list")
                    + " instead."
                    if any(star for _, _, star in top) else ""
                )
            )
        else:
            lines.append(
                "No skill pillar reaches the 60th percentile and no peer row is "
                "available, so nothing here supports a STRENGTH claim. Say in one line "
                "that the data shows no benchmarked strength rather than inventing one."
            )

    # This was hardcoded as "dead fields (always 0 for every player):
    # shots_hit_foe_head, flash_assist". It is true for the profile the tool was
    # built against and FALSE for three of the four other profiles tested
    # (flash_assist nonzero in 14-35 of 100 matches) and for 9 peer rows in the
    # cached lobbies. An unconditional claim in the block the model grounds every
    # confidence claim in has to be derived, not asserted -- so the counts come
    # from aggregate() and the sentence adapts.
    lines.append(
        "The API has per-match totals only: no round timeline, no kill feed, no "
        "coordinates, no positions."
    )
    unused = data.get("unaggregated_fields") or {}
    if unused:
        parts = [
            f"{f} (0 in all {c['n']} matches)" if not c["nonzero"]
            else f"{f} (nonzero in {c['nonzero']} of {c['n']} matches)"
            for f, c in unused.items()
        ]
        lines.append(
            "Present in the API but aggregated nowhere above, so no conclusion may "
            "rest on them: " + ", ".join(parts) + "."
        )
    return "\n".join(lines)


def build_full_prompt(
    data: Mapping[str, Any], report: bool, discord: bool = False
) -> str:
    body = f"{support_block(data)}\n\n{render_prompt(data)}"
    calibration = calibration_line(data)
    if discord:
        return DISCORD_TEMPLATE.format(
            calibration=calibration, data=body,
            limit=DISCORD_LIMIT, target=f"{DISCORD_LIMIT - 250}-{DISCORD_LIMIT - 50}",
        )
    template = REPORT_TEMPLATE if report else PROMPT_TEMPLATE
    return template.format(calibration=calibration, data=body)


_META_LINE = re.compile(
    # The three \s* runs this used to have were adjacent and separated only by
    # optional groups, so a non-matching tail backtracked exponentially: 1,600
    # leading spaces took 6.3s and 5,000 never returned. strip_meta runs this on
    # the first AND last line and fit_discord calls strip_meta twice, so one
    # indented continuation line in a reply hung the CLI with no error at all.
    # Binding the optional word to its own trailing \s* keeps every real meta
    # line matching (verified on 7) at 50,000 spaces in 0.002s.
    #
    # The tail is [^A-Za-z]* and not .*, so the line must be ONLY the count. `.*`
    # matched two things it should not: it dropped a legitimate action line ending in
    # a count ("300 character bursts on aim_botz until 30 kills" -- and DISCORD_TEMPLATE
    # requires a rep count in that line, so a numbered action is exactly what sits
    # last). Meanwhile `(?:\*|_)*` before the digits had no closing counterpart, so
    # `_1747 characters_` and `__1,850 characters__` did NOT match and survived into
    # the message, while the bold form did -- italic being the likelier markdown for a
    # meta aside.
    # (?![A-Za-z0-9]) rather than \b after `characters`: `_` is a WORD character, so \b
    # requires a non-word char next and `characters_` never matched -- which is why the
    # italic form leaked into the message while the bold form was caught. Excluding only
    # letters and digits still refuses `characters of text follow` and `charactersXY`.
    r"^\s*[*_]*\(?(?:(?:approx\.?|about|~)\s*)?[\d,]{3,6}\s*characters?"
    r"(?![A-Za-z0-9])[^A-Za-z]*$",
    re.IGNORECASE,
)


def strip_meta(text: str) -> str:
    """Drop a self-reported character count or leading rule from the top and tail.

    Every one of the first three real replies opened with its own character count
    ("1747 characters — inside the limit.") or closed with one. Pasted into Discord
    that is visible noise, and it also makes the length check wrong: the count
    includes characters that are not part of the message. Only lines that match the
    pattern are dropped, and only at the ends, so no coaching content can be lost.
    """
    lines = text.strip().split("\n")
    while lines and (
        not lines[0].strip()
        or _META_LINE.match(lines[0])
        or lines[0].strip() in ("---", "***")
    ):
        lines.pop(0)
    while lines and (
        not lines[-1].strip() or _META_LINE.match(lines[-1]) or lines[-1].strip() == "---"
    ):
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(lines)


def _nonempty(text: str) -> str:
    if not text:
        raise CoachError(
            "claude returned only a character count or a horizontal rule, no message"
        )
    return text


def fit_discord(text: str, prompt: str, model: str | None) -> str:
    """Enforce the 2,000-character limit without ever cutting a line in half.

    A model asked for "under 2000 characters" overshoots often enough that this has
    to be checked rather than trusted. The obvious repair -- slice to text[:2000] --
    is the one thing this tool must not do: the caveats live at the ENDS of
    sentences ("...though this is an upper bound", "...on won matches only"), so a
    mid-sentence cut is precisely how a hedged number becomes a confidently wrong
    one. So: ask once for a shorter version, and if that still overshoots, drop
    whole trailing lines and say on stderr which were dropped.
    """
    # run_claude rejects an empty reply because it is indistinguishable from
    # success; strip_meta can recreate exactly that state by removing everything
    # (a reply of just "---" or just a character count), and then "wrote <file>"
    # asserts success over an empty file. Guard both strip_meta calls.
    text = _nonempty(strip_meta(text))
    if len(text) <= DISCORD_LIMIT:
        return text
    over = len(text) - DISCORD_LIMIT
    print(
        f"warning: reply was {len(text)} characters, {over} over the "
        f"{DISCORD_LIMIT}-character Discord limit; asking for a shorter one",
        file=sys.stderr,
    )
    retry = (
        f"{prompt}\n\nYour previous reply was {len(text)} characters, {over} over the "
        f"{DISCORD_LIMIT}-character limit. Rewrite it under {DISCORD_LIMIT - 150} "
        "characters. Cut whole sentences, not the qualifiers inside them: a number "
        "without its caveat is worse than no number, so drop the observation entirely "
        "rather than keeping it unqualified. Keep the strength and both fixes."
    )
    second = _nonempty(strip_meta(run_claude(retry, model)))
    if len(second) <= DISCORD_LIMIT:
        return second
    # Both attempts overshot. Drop trailing LINES until it fits -- a line is a whole
    # claim in this format, so losing one loses a claim rather than mangling it.
    best = second if len(second) < len(text) else text
    lines = best.split("\n")
    while lines and len("\n".join(lines)) > DISCORD_LIMIT:
        dropped = lines.pop()
        if dropped.strip():
            print(f"warning: dropped a trailing line to fit: {dropped[:60]}", file=sys.stderr)
    if not lines:
        raise CoachError(
            f"claude returned {len(best)} characters twice and no prefix of it fits "
            f"in {DISCORD_LIMIT}; not truncating mid-sentence"
        )
    return "\n".join(lines)


def run_claude(prompt: str, model: str | None) -> str:
    if shutil.which("claude") is None:
        raise CoachError("claude not found on PATH; use `--dry-run` to print the prompt")
    argv = ["claude", "-p"] + (["--model", model] if model else [])
    try:
        proc = subprocess.run(
            argv, input=prompt, text=True, capture_output=True, timeout=300, check=False
        )
    except subprocess.TimeoutExpired:
        # Without timeout= this hangs forever with no output, since capture_output
        # hides even the auth prompt.
        raise CoachError("claude did not respond within 300s") from None
    if proc.returncode != 0:
        # A bad --model puts the explanation on stdout with empty stderr.
        detail = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        raise CoachError(f"claude exited {proc.returncode}: {detail[:400]}")
    text = (proc.stdout or "").strip()
    if not text:
        # Otherwise indistinguishable from success.
        raise CoachError("claude exited 0 but returned nothing")
    return text


def cmd_insights(args: argparse.Namespace) -> int:
    path = Path(args.insights)
    # Not read_json: its message names `leetify fetch --force`, which is the remedy for
    # a bad CACHE file. This path is an insights file, and re-fetching would not
    # rewrite it -- `leetify stats` would.
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise CoachError(f"{path} not found; run `leetify stats` first") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise CoachError(f"{path} is unreadable; re-run `leetify stats`") from None
    if not isinstance(data, dict):
        raise CoachError(f"{path} is unparseable; re-run `leetify stats`")
    if not data.get("window", {}).get("size"):
        # render_prompt has a NO MATCH DATA branch for exactly this, but raising here
        # made it unreachable, so a profile with no visible matches produced an error
        # instead of an honest "no data" report. --allow-empty asks for that report; the
        # default still refuses, because an accidental empty window should not silently
        # spend a claude call on a prompt with nothing in it.
        if not args.allow_empty:
            raise CoachError(
                f"{path} has an empty window; re-run `leetify stats` with a wider "
                "--last, or pass --allow-empty to write a no-data report"
            )
        print(
            "warning: window is empty; rendering a no-data report",
            file=sys.stderr,
        )
    if args.discord and args.report:
        raise CoachError("--discord and --report are different formats; pass one")
    prompt = build_full_prompt(data, args.report, args.discord)
    if len(prompt) < 200:
        # claude would return its own "Input must be provided" error for what is a
        # leetify problem.
        raise CoachError("the rendered prompt is nearly empty; re-run `leetify stats`")
    if args.dry_run:
        print(prompt)
        return 0
    # Check the destination BEFORE spending a claude call. Writing afterwards means an
    # unwritable --out costs a nested invocation and then throws the reply away, which
    # is worse than either failure alone.
    # `args.out is not None`, not truthiness: --out "" is a mistake worth reporting, and
    # treating it as "no --out" silently prints to stdout after paying for a call.
    out_path = Path(args.out) if args.out is not None else None
    if out_path is not None and (not out_path.name or out_path.is_dir()):
        raise CoachError(f"cannot write {args.out!r}: not a writable file path")
    text = run_claude(prompt, args.model)
    if args.discord:
        text = fit_discord(text, prompt, args.model)
    if out_path is not None:
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            # The reply cost a call and is not recoverable from the exception, so print
            # it rather than losing it to a failed write.
            print(text)
            raise CoachError(f"cannot write {out_path}: {exc}") from None
        print(f"wrote {args.out}")
    else:
        print(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="leetify", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    f = sub.add_parser("fetch", help="download profile, matches, and peer lobbies")
    f.add_argument("--steam64-id", required=True)
    f.add_argument("--cache-dir", default="cache")
    f.add_argument("--peers", type=int, default=8, help="peer lobbies to sample; 0 disables")
    f.add_argument("--force", action="store_true", help="refetch even on a cache hit")
    f.set_defaults(func=cmd_fetch)

    s = sub.add_parser("stats", help="aggregate the cache into insights.json")
    s.add_argument("--last", type=int, default=30, help="matches in the window")
    s.add_argument("--cache-dir", default="cache")
    s.add_argument("--out", default="insights.json")
    s.add_argument("--steam64-id", default=None)
    s.set_defaults(func=cmd_stats)

    i = sub.add_parser("insights", help="render insights.json and send it to claude -p")
    i.add_argument("--insights", default="insights.json")
    i.add_argument("--dry-run", action="store_true", help="print the prompt, do not call claude")
    i.add_argument("--model", default=None)
    i.add_argument("--report", action="store_true", help="long-form written report")
    i.add_argument(
        "--discord", action="store_true",
        help=f"one Discord message, hard-capped at {DISCORD_LIMIT} characters",
    )
    i.add_argument("--out", default=None, help="write the response here instead of stdout")
    i.add_argument(
        "--allow-empty", action="store_true",
        help="render a no-data report when the window is empty instead of erroring",
    )
    i.set_defaults(func=cmd_insights)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except CoachError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
