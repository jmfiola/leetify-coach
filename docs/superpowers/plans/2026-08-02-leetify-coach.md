# leetify-coach Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a three-command CLI (`fetch`, `stats`, `insights`) that pulls CS2 stats from Leetify's public API, flattens them into `insights.json`, and turns that into AI coaching observations — without ever emitting a confidently wrong number.

**Architecture:** One flat module, `leetify_coach.py` (~700 lines). `fetch` is the only network code and writes bare response bodies into `cache/` keyed by steam64. `stats` is pure computation over the cache: normalize → window → aggregate → atomic-write `insights.json`. `insights` renders `insights.json` to labeled text and pipes it to `claude -p` via `subprocess`. Aggregation functions are pure (dicts in, dicts out) so every verification step can be run from a one-liner against the cache.

**Tech Stack:** Python ≥3.11 (3.14.6 locally), `httpx` as the only runtime dependency, `hatchling` at build time, `uv` for running, the `claude` CLI on `PATH` for `insights` only.

## Global Constraints

Every task's requirements implicitly include this section.

- One flat module `leetify_coach.py`, not a package. No `src/`, no submodules.
- `httpx` is the **only** runtime dependency. No `anthropic` SDK, no API key, no database, no web UI, no framework.
- **Never crash on a missing field or an unreachable API.** Fatal conditions exit 1 with a one-line message, never a traceback.
- **Never emit a confidently wrong number.** Where a number cannot be trusted, omit it and record the omission where the reader can see it.
- `BASE_URL = "https://api-public.cs-prod.leetify.com"`, header `User-Agent: leetify-coach/0.1`, fixed 1.0s delay slept only between requests actually made.
- Non-2xx bodies are **plain text** — never `json.loads()` them. HTTP 200 can carry `{"error": ...}`; the matches endpoint returns a **list**, so guard with `isinstance(data, dict) and "error" in data`.
- All cache writes and the `insights.json` write are atomic: `json.dump` to `<path>.tmp` then `os.replace`.
- Cache filenames carry the steam64: `cache/profile_<steam64>.json`, `cache/matches_<steam64>.json`, `cache/match_<uuid>.json`.
- All datetimes `datetime.now(UTC)`; ISO-8601 UTC with `Z`, no sub-second precision. Never `utcnow()` (deprecated on 3.14).
- Every numeric leaf in `insights.json` is `{"value"|"mean": …, "unit": …}` with unit ∈ `pct`, `ms`, `deg`, `usd`, `adr`, `delta`, `per_round`, `null`.
- `insights.json` uses `adr`, never `dpr`.
- `claude -p` is the only LLM backend, invoked via `subprocess`. `--dry-run` prints the prompt; it is not a fallback.
- No test suite (spec non-goal). Each task ends with a **runnable verification command and its exact expected output** instead — see "Verification instead of tests" below.
- Commit at every task boundary. Commit titles ≤80 chars, bodies brief, no "co-authored by" trailer.
- **Do not push.** Local commits only.

---

## Verification instead of tests

The spec's non-goals say: *"No test suite. Verification is a manual run, specified at the end."* The spec then specifies 11 numbered verification steps against the cached data, several of which encode exact expected numbers. That list is this plan's test suite.

So each task's TDD cycle is inverted into: **write the check first as a shell one-liner with its expected output, run it and watch it fail, implement, run it and watch it pass, commit.** Checks live in the plan, not in a `tests/` tree. They are all of the form:

```bash
uv run python -c 'import leetify_coach as lc; ...'
```

If a number comes out different from the expected value in a step, **the code is wrong, not the spec** — every expected number below was independently recomputed from the cache before this plan was written.

---

## Resolved gaps

The four "Known gaps" from the brief, decided:

**Gap 1 — long-form report.** `insights` gains a `--report` flag that swaps `PROMPT_TEMPLATE` for `REPORT_TEMPLATE`. Same command, same renderer, same `render_prompt(data)` output; only the instruction block above the data changes. No new subcommand, no changes to the existing prompt.

**Gap 2 — rank calibration.** Derived, never hardcoded. `PREMIER_BANDS` maps a Premier rating to a coarse descriptor, and `calibration_line()` handles three cases:
1. `ranks.premier` is a positive number → `"a Premier 12,262 player (<band>)"`.
2. `ranks.premier` is null/0 **but** `recent_matches` contain rated Premier games → the rank has **decayed**, not never existed. Use the most recent rated Premier `rank` and say so. This is real: Ben (`76561198046528924`) has `ranks.premier: null` and 27 rated Premier games at ~19,461 elo — the highest-ranked player of the five friends. Reading only `ranks.premier` would tell him he has no Premier rank.
3. No rated Premier games anywhere → say there is no Premier rating on record, tell the model not to cite a rank, and calibrate to "solid ranked play".

**Gap 3 — no fabricated statistics.** `REPORT_TEMPLATE` bans p-values, correlation coefficients, r values, confidence intervals, "statistically significant", and invented percentiles outright, and names the only three inputs a confidence claim may rest on: (a) the sample counts the tool emits (`window.size`, per-stat `n`, `n_lobbies`, `n_peers`), (b) whether a peer benchmark row exists for that stat, (c) whether the stat cleared the permutation band in `WHAT CHANGED`. A `=== WHAT THIS DATA CAN AND CANNOT SUPPORT ===` block is rendered so the model has those three inputs explicitly rather than inferring them. Note `COACHING.md`'s statistics appendix is exactly what is banned — it came from throwaway scripts, and the Cut list deliberately removed the `correlations` block that would be needed to reproduce it.

**Gap 4 — thin peer pools after teammate exclusion.** Confirmed real: all five friends are mutually each other's `recent_teammates`, and cob is in each of their lists. So the `n_lobbies >= 4` guard is not sufficient on its own — 4 lobbies could contribute 3 peers total. Two extra guards:
- `MIN_PEER_VALUES = 10` pooled peer values per stat, or the stat is omitted.
- The existing `MIN_PEER_DENOM = 20` on ratio denominators.
Every omission is recorded in `peers.omitted` with its reason and rendered as `(omitted for insufficient peer data: …)`. Measured against the one cached lobby: 9 other players → **8 after excluding Eric/skermit** → 3 winners → `n_lobbies = 1 < 4` → **every peer stat omitted**, which is exactly verification step 7.

## Spec deviations

Two places where this plan knowingly differs from the spec. Both are recorded in the README.

**1. Permutation band: 2,000 shuffles with a fixed seed, not 200.** At 200 shuffles the band for `reaction_time` (51–58ms depending on seed) straddles that field's observed delta (+54.1ms) and the verdict flips in 3–4 of 20–30 seeds — the tool would print "your reaction time is getting worse" or not depending on RNG. At 2,000 shuffles the estimate is stable across every seed tried and the delta lands **inside** the band. Consequence: the `changed` block for cob's last-28 window is **empty**, and the summary reads `"16 of 16 tracked stats are flat over this window."` The spec's example line `reaction 592ms -> 651ms (worse, +10.0%, band +/-54ms)` is therefore not reproduced, and neither is its `14 of 15` summary — `COACHING_FIELDS` has **16** entries, not 15. Seed is `PERM_SEED = 20260802`, hardcoded, so runs are reproducible.

**2. Window is sliced, then filtered — not filtered, then sliced.** Spec §1 says "Filter to `rank_type == 11` before anything else," but verification step 2 expects `--last 30` to yield a **28**-match window with 2 Competitive excluded. Filter-first yields 30. Slice-then-filter reproduces 28 and every per-map count in steps 2 and 3, so slice-then-filter is the correct reading of the two.

Also worth stating: the spec's rendered `=== VS PEERS ===` block (72 players, 8 matches) cannot come from the one cached lobby, so it is illustrative. The peer block's acceptance criterion is verification step 7 (everything omitted at `n_lobbies=1`), not those numbers.

## File Structure

```
leetify-coach/
├── .gitignore                    # cache/, insights.json, .venv/, __pycache__/, *.tmp
├── pyproject.toml                # Task 2 — hatchling, httpx, [project.scripts] leetify
├── README.md                     # Task 8 — usage, the two deviations, what it deliberately omits
├── NOTES.md                      # exists — API investigation
├── COACHING.md                   # exists — hand-written quality bar. NEVER MODIFIED.
├── leetify_coach.py              # the whole tool
├── insights.json                 # gitignored output of `stats`
├── cache/                        # gitignored
│   ├── profile_<steam64>.json
│   ├── matches_<steam64>.json
│   └── match_<uuid>.json
├── reports/                      # Task 9 — tracked
│   ├── eric-COACHING.md
│   ├── ben-COACHING.md
│   ├── spencer-COACHING.md
│   ├── taylan-COACHING.md
│   └── danny-COACHING.md
└── docs/superpowers/
    ├── specs/2026-08-02-leetify-coach-design.md
    └── plans/2026-08-02-leetify-coach.md
```

`leetify_coach.py` is one file by explicit spec decision (Cut list: "`src/` + 4 modules → ~400 lines. One flat module."). Internal structure, in source order:

| Region | Responsibility |
|---|---|
| Constants | `BASE_URL`, tables (`MATCH_FIELDS`, `COUNT_FIELDS`, `ROLLING_RENAMES`, `COACHING_FIELDS`, `PEER_FIELDS`, `LABELS`, `PREMIER_BANDS`), thresholds |
| Primitives | `CoachError`, `num`, `mean`, `median`, `unit_for`, `read_json`, `write_json_atomic` |
| Normalization | `normalize_row`, `peer_stat_values`, `match_record`, `winning_team`, `round_score`, the two startup assertions |
| Peers | `peer_benchmarks` |
| Network | `http_get`, `premier_match_ids`, `cmd_fetch` |
| Aggregation | `resolve_steam64`, `load_cache`, `build_window`, `recent_block`, `per_map_block`, `best_worst`, `rank_block`, `rolling_block`, `changed_block`, `aggregate`, `cmd_stats` |
| Rendering | `fmt`, `calibration_line`, `render_prompt`, `PROMPT_TEMPLATE`, `REPORT_TEMPLATE`, `run_claude`, `cmd_insights` |
| CLI | `build_parser`, `main` |

---

### Task 1: Peer-benchmark sampler

First because the spec's headline positioning finding has no baseline until 8 lobbies are sampled — this is the task that can invalidate the most downstream work. It carries the repo scaffolding, the normalization tables, and the primitives, because its verification command needs all three.

**Files:**
- Create: `/Users/jacobfiola/personal/leetify-coach/.gitignore`
- Create: `/Users/jacobfiola/personal/leetify-coach/pyproject.toml`
- Create: `/Users/jacobfiola/personal/leetify-coach/leetify_coach.py`
- Rename: `cache/profile_raw.json` → `cache/profile_76561198046464062.json`, `cache/profile_matches_raw.json` → `cache/matches_76561198046464062.json` (`cache/match_cf703348-….json` already conforms)

**Interfaces:**
- Consumes: nothing.
- Produces: `CoachError`; `num(d, key) -> float | None`; `mean(vals) -> float | None`; `median(vals) -> float | None`; `read_json(path) -> Any`; `write_json_atomic(path, data) -> None`; `normalize_row(row) -> dict[str, Any]`; `winning_team(doc) -> int | None`; `assert_tables_total() -> None`; `assert_field_names(rows) -> None`; `peer_benchmarks(lobbies, me_id, teammate_ids) -> dict[str, Any]`; and the constants `BASE_URL`, `USER_AGENT`, `REQUEST_DELAY`, `PERM_SEED`, `PERM_SHUFFLES`, `MATCH_FIELDS`, `COUNT_FIELDS`, `RAW_FIELDS`, `ROLLING_RENAMES`, `COACHING_FIELDS`, `PEER_FIELDS`, `OUTCOME_LINKED`, `RATIO_DENOM`, `LOWER_IS_BETTER`, `PLAYER_CONTROLLED`, `DERIVED_FIELDS`, `MIN_MAP_MATCHES`, `MIN_PEER_DENOM`, `MIN_PEER_LOBBIES`, `MIN_PEER_VALUES`.

- [ ] **Step 1: Rename the cached files to the steam64-keyed scheme**

```bash
cd /Users/jacobfiola/personal/leetify-coach/cache
mv profile_raw.json profile_76561198046464062.json
mv profile_matches_raw.json matches_76561198046464062.json
ls
```

Expected: `matches_76561198046464062.json`, `match_cf703348-2b10-419d-9442-5eee408657d9.json`, `profile_76561198046464062.json`.

- [ ] **Step 2: Write `.gitignore`**

```
.venv/
__pycache__/
*.pyc
*.tmp
cache/
insights.json
uv.lock
```

`cache/` is ignored: it is 100 matches of one person's raw API data, it is reproducible with `fetch`, and it holds other players' rows.

- [ ] **Step 3: Write `pyproject.toml` exactly as the spec gives it**

```toml
[project]
name = "leetify-coach"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["httpx>=0.28"]

[project.scripts]
leetify = "leetify_coach:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
only-include = ["leetify_coach.py"]
```

`[build-system]` is mandatory — without it uv treats the project as virtual, never materializes `[project.scripts]`, and fails with ``error: Failed to spawn: `leetify` ``.

- [ ] **Step 4: Write the check, and run it to watch it fail**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import json, leetify_coach as lc
p = json.load(open("cache/profile_76561198046464062.json"))
lobby = json.load(open("cache/match_cf703348-2b10-419d-9442-5eee408657d9.json"))
mates = {str(t["steam64_id"]) for t in p["recent_teammates"]}
b = lc.peer_benchmarks([lobby], str(p["steam64_id"]), mates)
print(b["n_players"], b["n_lobbies"], b["n_peers_winning"], len(b["omitted"]), sorted(b)[:2])
'
```

Expected now: `ModuleNotFoundError: No module named 'leetify_coach'`.

- [ ] **Step 5: Write the module header, constants, and primitives**

```python
"""leetify-coach — CS2 coaching observations from Leetify's public API.

One flat module by design. Aggregation functions are pure (dicts in, dicts out)
so every number can be re-derived from a REPL against the cache.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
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
]

ROLLING_RENAMES = {                      # trap 4: the rolling block spells these differently
    "counter_strafing_good_shots_ratio": "counter_strafing_shots_good_ratio",
    "reaction_time_ms": "reaction_time",
}

DERIVED_FIELDS = {"traded_death_opportunity_rate"}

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
PLAYER_CONTROLLED = {                    # false = depends on teammates
    "traded_deaths_success_percentage": False,
    "trade_kills_success_percentage":   False,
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

# stat -> the raw counter its denominator sums over, for MIN_PEER_DENOM.
RATIO_DENOM = {
    "kd_ratio":                          "total_deaths",
    "rounds_survived_percentage":        "rounds_count",
    "traded_death_opportunity_rate":     "total_deaths",
    "traded_deaths_success_percentage":  "traded_death_opportunities",
    "trade_kills_success_percentage":    "trade_kill_opportunities",
}

MIN_MAP_MATCHES   = 3
MIN_PEER_DENOM    = 20
MIN_PEER_LOBBIES  = 4    # spec: skip a stat if fewer than 4 lobbies contributed
MIN_PEER_VALUES   = 10   # gap 4: 4 lobbies can still contribute only 3 peers


class CoachError(Exception):
    """Fatal but expected: printed as one line, exit 1, never a traceback."""


def num(d: Any, key: str) -> float | None:
    """Safe getter. None for missing, null, or non-numeric -- never 0.

    A fake zero drags an average toward a wrong conclusion. Cannot distinguish a
    typo'd key from a null field; assert_field_names() covers that.
    """
    if not isinstance(d, Mapping):
        return None
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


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
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, path)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
```

- [ ] **Step 6: Write normalization and the two startup assertions**

```python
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
    for f in COUNT_FIELDS + RAW_FIELDS:
        out[f] = num(row, f)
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
    for key, value in (stats or {}).items():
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
```

- [ ] **Step 7: Write the peer sampler**

```python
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
    used_lobbies = 0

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
        for field in PEER_FIELDS:
            value = _peer_value(mine, field)
            if value is not None:
                my_vals[field].append(value)
        if latest is None or (doc.get("finished_at") or "") > (latest[0] or ""):
            latest = (doc.get("finished_at") or "", mine, others)

    out: dict[str, Any] = {
        "source": "/v2/matches/{id} — the other players in the player's own lobbies",
        "n_players": len(peer_ids),
        "n_lobbies": used_lobbies,
        "n_peers_winning": len(winning_peers),
        "teammates_excluded": len(teammate_ids),
        "omitted": {},
    }
    for field in PEER_FIELDS:
        n_lob = len(peer_lobbies[field])
        n_val = len(peer_vals[field])
        n_denom = denom_sums[field] if field in RATIO_DENOM else None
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
        entry: dict[str, Any] = {
            "you": round(you, 4),
            "p50": round(p50, 4),
            "percentile": round(100.0 * beaten / n_val, 1),
            "unit": unit_for(field),
            "n_lobbies": n_lob,
            "n_peers": n_val,
            "lower_is_better": lower,
        }
        if n_denom is not None:
            entry["n_denom"] = int(n_denom)
        if latest is not None:
            entry["your_rank_in_lobby"] = _rank_in_lobby(latest[1], latest[2], field, lower)
        out[field] = entry
    return out


def _peer_value(row: Mapping[str, Any], field: str) -> float | None:
    """Count fields become per-round rates; everything else is already canonical."""
    if field in COUNT_FIELDS:
        rounds = row.get("rounds_count")
        thrown = row.get(field)
        return thrown / rounds if rounds and thrown is not None else None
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
```

- [ ] **Step 8: Run the check from Step 4**

With one lobby every field is omitted, so no stat keys appear at top level and the first two sorted keys are metadata. Expected exactly:

```
8 1 3 17 ['n_lobbies', 'n_peers_winning']
```

Read that as: **8** peers after excluding Eric/skermit (the only one of the 5 teammates in this lobby), **1** lobby used, **3** peers on the winning team, **17** stats omitted (all of `PEER_FIELDS` — 16 coaching fields plus `rounds_survived_percentage`), and the only top-level keys are metadata. That is verification step 7: `peers.traded_deaths_success_percentage` is absent with one cached lobby.

- [ ] **Step 9: Confirm the omission reasons and the teammate exclusion are what they claim**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import json, leetify_coach as lc
p = json.load(open("cache/profile_76561198046464062.json"))
lobby = json.load(open("cache/match_cf703348-2b10-419d-9442-5eee408657d9.json"))
mates = {str(t["steam64_id"]) for t in p["recent_teammates"]}
b = lc.peer_benchmarks([lobby], str(p["steam64_id"]), mates)
print(set(b["omitted"].values()))
b2 = lc.peer_benchmarks([lobby], str(p["steam64_id"]), set())
print(b2["n_players"], b2["n_peers_winning"])
lc.assert_tables_total()
lc.assert_field_names([r for r in lobby["stats"]])
print("assertions pass")
'
```

Expected:
```
{'only 1 lobbies contributed (need 4)'}
9 4
```
then `assertions pass`. Every one of the 17 stats is omitted for the same reason, which is the single-lobby case the spec pins.

The 8-vs-9 and 3-vs-4 differences are the teammate-exclusion guard doing its job on exactly one player: Eric/skermit was on cob's winning team in this 13-0, so excluding him removes a peer *and* a winning peer. That is the guard's whole point — benchmarking a 13-0 stomp against the teammate who was standing next to you is not an independent reference class.

- [ ] **Step 10: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add .gitignore pyproject.toml leetify_coach.py
git commit -m "feat: peer benchmark sampler with teammate and blowout guards"
```

---

### Task 2: `leetify fetch`

**Files:**
- Modify: `leetify_coach.py` (append the network region and a first `main`)

**Interfaces:**
- Consumes: `CoachError`, `read_json`, `write_json_atomic`, `BASE_URL`, `USER_AGENT`, `REQUEST_DELAY`, `PREMIER`.
- Produces: `http_get(client, path, params=None) -> Any`; `cache_paths(cache_dir, steam64) -> tuple[Path, Path]`; `peer_match_ids(profile, matches, limit) -> list[str]`; `cmd_fetch(args) -> int`; `build_parser() -> argparse.ArgumentParser`; `main(argv=None) -> int`.

- [ ] **Step 1: Write the check, run it, watch it fail**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify fetch --steam64-id 76561198046464062
```

Expected now: `error: unrecognized arguments` or a spawn failure — there is no parser yet.

- [ ] **Step 2: Write the HTTP layer**

```python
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
        (m.get("finished_at") or "", str(m.get("id")))
        for m in matches
        if isinstance(m, Mapping) and str(m.get("id")) in premier
    ]
    dated.sort(reverse=True)
    return [mid for _ts, mid in dated[:limit]]
```

- [ ] **Step 3: Write `cmd_fetch`**

```python
def cmd_fetch(args: argparse.Namespace) -> int:
    import httpx

    cache_dir = Path(args.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    steam64 = str(args.steam64_id)
    profile_path, matches_path = cache_paths(cache_dir, steam64)
    made = 0

    def get(path: str, params: Mapping[str, str] | None, dest: Path, expect: type) -> Any:
        """Fetch unless cached. Nothing is written unless the response validated,
        so a failed fetch cannot poison a later `stats`."""
        nonlocal made
        if dest.exists() and not args.force:
            return read_json(dest)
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
```

- [ ] **Step 4: Write the parser and `main`**

```python
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="leetify", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    f = sub.add_parser("fetch", help="download profile, matches, and peer lobbies")
    f.add_argument("--steam64-id", required=True)
    f.add_argument("--cache-dir", default="cache")
    f.add_argument("--peers", type=int, default=8, help="peer lobbies to sample; 0 disables")
    f.add_argument("--force", action="store_true", help="refetch even on a cache hit")
    f.set_defaults(func=cmd_fetch)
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
```

- [ ] **Step 5: Run the warm-cache check**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify fetch --steam64-id 76561198046464062
```

Expected: zero profile/matches requests (both cached), 7 new peer lobbies written (one of the 8 is already cached), then `7 request(s) made`, ~7s wall clock. Run it again: `0 request(s) made`, instant. That is verification step 1.

- [ ] **Step 6: Check `--force` and `--peers 0`**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify fetch --steam64-id 76561198046464062 --peers 0
uv run leetify fetch --steam64-id 76561198046464062 --force | tail -2
```

Expected: `0 request(s) made` for the first (both files cached, no peers requested), and `10 request(s) made` for the second — all 10 files rewritten.

- [ ] **Step 7: Check the error paths against the live API**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify fetch --steam64-id 1 --cache-dir /tmp/lc-bad --peers 0; echo "exit=$?"
uv run python -c '
import httpx, leetify_coach as lc
with httpx.Client(headers={"User-Agent": lc.USER_AGENT}, timeout=10) as c:
    for path in ["/v2/matches/not-a-uuid", "/v3/profile"]:
        try: lc.http_get(c, path)
        except lc.CoachError as e: print(repr(str(e))[:110])
'
```

Expected: the first prints a one-line `error: 404 from …: Not Found` and `exit=1` with **no traceback** and no files under `/tmp/lc-bad`. The second prints a `500 … Internal Server Error` line (bogus UUID → 500, not 404) then an `API error … At least one identifier must be provided` line — the HTTP-200-with-`error` path.

- [ ] **Step 8: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add leetify_coach.py
git commit -m "feat: fetch command with skip-on-cache-hit and plain-text error handling"
```

---

### Task 3: Cache loading and the window

The window is where a silent 50ms error lives, so it gets its own task and its own gate.

**Files:**
- Modify: `leetify_coach.py` (append the aggregation region's front half)

**Interfaces:**
- Consumes: everything from Tasks 1–2.
- Produces: `load_cache(cache_dir, steam64) -> tuple[dict, list, list[dict]]`; `build_window(profile, matches, last) -> dict[str, Any]` returning `{"rows": [...], "matches": [...], "size", "start", "end", "skipped", "excluded_non_premier", "dropped_no_timestamp"}`.

- [ ] **Step 1: Write the check, run it, watch it fail**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import leetify_coach as lc
p, ms, lobbies = lc.load_cache(lc.Path("cache"), "76561198046464062")
w = lc.build_window(p, ms, 30)
print(w["size"], w["excluded_non_premier"], w["start"][:10], w["end"][:10])
print(sum(r["rounds_count"] for r in w["rows"]))
print(len(lobbies))
'
```

Expected now: `AttributeError: module 'leetify_coach' has no attribute 'load_cache'`.

- [ ] **Step 2: Write `resolve_steam64` and `load_cache`**

```python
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


def load_cache(cache_dir: Path, steam64: str) -> tuple[dict[str, Any], list[Any], list[dict[str, Any]]]:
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
```

- [ ] **Step 3: Write `build_window`**

```python
def build_window(
    profile: Mapping[str, Any],
    matches: Sequence[Any],
    last: int,
) -> dict[str, Any]:
    """The last `last` matches, then Premier-only.

    Sliced then filtered, not filtered then sliced -- see "Spec deviations". Sorted
    ascending by finished_at so window[0] is oldest: the array is newest-first, so
    matches[:30] silently gets the OLDEST 30 (preaim 10.60, reaction 661ms) --
    plausible numbers, ~50ms wrong, caught by nothing.
    """
    if last < 1:
        raise CoachError("--last must be at least 1")

    meta = {
        str(m.get("id")): m
        for m in profile.get("recent_matches") or []
        if isinstance(m, Mapping)
    }
    dated: list[Mapping[str, Any]] = []
    dropped_no_timestamp = 0
    for m in matches:
        if not isinstance(m, Mapping):
            dropped_no_timestamp += 1
            continue
        if not m.get("finished_at"):
            dropped_no_timestamp += 1
            continue
        dated.append(m)
    if dropped_no_timestamp:
        print(
            f"warning: dropped {dropped_no_timestamp} match(es) with no finished_at",
            file=sys.stderr,
        )
    # finished_at is the one field never passed through num(); a null raises TypeError.
    dated.sort(key=lambda m: m.get("finished_at") or "")
    sliced = dated[-last:] if last else []

    rows: list[dict[str, Any]] = []
    kept: list[Mapping[str, Any]] = []
    excluded_non_premier = 0
    skipped = 0
    warned = False
    for m in sliced:
        info = meta.get(str(m.get("id"))) or {}
        rank_type = info.get("rank_type")
        if rank_type is not None and rank_type != PREMIER:
            excluded_non_premier += 1
            continue
        stats = m.get("stats")
        if not stats:          # an empty list is an IndexError, and that is the shape
            skipped += 1       # a private profile most plausibly returns
            if not warned:
                print("warning: skipping match(es) with no stats rows", file=sys.stderr)
                warned = True
            continue
        row = normalize_row(stats[0])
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
```

- [ ] **Step 4: Run the check from Step 1**

Expected exactly:
```
28 2 2026-07-17 2026-08-01
592
8
```
28 Premier matches with 2 Competitive excluded over 592 rounds, 2026-07-17 → 2026-08-01, and 8 cached peer lobbies. This is the numeric spine of verification step 2 — if `size` is 30, the filter ran before the slice; if `start` is in April, the sort is missing.

- [ ] **Step 5: Check the window guards**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import leetify_coach as lc
p, ms, _ = lc.load_cache(lc.Path("cache"), "76561198046464062")
for n in (1, 500, 100):
    print(n, lc.build_window(p, ms, n)["size"])
for n in (0, -5):
    try: lc.build_window(p, ms, n)
    except lc.CoachError as e: print(n, "rejected:", e)
'
```

Expected:
```
1 1
500 73
100 73
0 rejected: --last must be at least 1
-5 rejected: --last must be at least 1
```
`--last 500` clamps to the 100 available (73 Premier) rather than crashing, and `--last 0` is rejected rather than silently returning all 100 — `matches[-0:]` is `matches[:]`, which would print all 100 under a header reading "RECENT 0". That is verification step 4.

- [ ] **Step 6: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add leetify_coach.py
git commit -m "feat: cache loading with identity checks and sorted Premier window"
```

---

### Task 4: Aggregation — recent, per-map, best/worst, rank, rolling

**Files:**
- Modify: `leetify_coach.py` (append the rest of the aggregation region)

**Interfaces:**
- Consumes: `build_window`, `normalize_row`, `normalize_rolling`, `mean`, `num`, `winning_team`, the tables.
- Produces: `record_of(rows) -> dict[str,int]`; `recent_block(window) -> dict[str, Any]`; `per_map_block(rows) -> tuple[dict, dict]`; `best_worst(rows) -> tuple[list, list]`; `rank_block(profile, window) -> dict[str, Any]`; `rolling_block(profile) -> dict[str, Any]`; `career_block(profile) -> dict[str, Any]`.

- [ ] **Step 1: Write the check, run it, watch it fail**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import leetify_coach as lc
p, ms, _ = lc.load_cache(lc.Path("cache"), "76561198046464062")
w = lc.build_window(p, ms, 30)
r = lc.recent_block(w)
g = lambda k: round(r["means"][k]["mean"], 4)
print(r["record"])
print(g("preaim"), g("reaction_time"), g("kd_ratio"), g("adr"))
print(g("utility_on_death_avg"), g("head_accuracy_pct"), round(r["hs_pct"]["value"],2))
print(g("spray_accuracy"), g("counter_strafing_shots_good_ratio"), g("leetify_rating"))
print(g("flashbang_thrown"), g("he_thrown"), g("molotov_thrown"), g("smoke_thrown"))
print(r["trade_chain"])
'
```

Expected now: `AttributeError: … 'recent_block'`.

- [ ] **Step 2: Write `record_of` and `recent_block`**

```python
def record_of(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Outcomes from profile.recent_matches[].outcome, joined on id.

    Verified: agrees with the initial_team_number + team_scores derivation on
    100/100 matches. Ties are real (15:15 draws), so this is not binary.
    Unresolvable outcomes count as `unknown` so the record sums to the window size.
    """
    rec = {"wins": 0, "losses": 0, "ties": 0, "unknown": 0}
    for row in rows:
        key = {"win": "wins", "loss": "losses", "tie": "ties"}.get(row.get("outcome"))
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
            total = sum(r.get(field) or 0 for r in rows)
            n = sum(1 for r in rows if r.get(field) is not None)
            value = total / rounds if rounds and n else None
        else:
            vals = [r.get(field) for r in rows]
            value = mean(vals)
            n = sum(1 for v in vals if v is not None)
        if value is None:
            dropped.append(field)      # rendered as "<label> n/a", never silently omitted
            continue
        entry: dict[str, Any] = {"mean": round(value, 4), "n": n, "unit": unit}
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
    }
    kills = sum(r.get("total_kills") or 0 for r in rows)
    hs = sum(r.get("total_hs_kills") or 0 for r in rows)
    out: dict[str, Any] = {
        "record": record_of(rows),
        "rounds": rounds,
        "means": means,
        "trade_chain": chain,
        "dropped_fields": dropped,
    }
    if kills:
        # accuracy_head is headshot accuracy per SHOT (11.0%). This is HS% of kills
        # (27.3%). Off by 2.6x, and the low number makes a model prescribe HS-only DM.
        out["hs_pct"] = {"value": round(100.0 * hs / kills, 2), "unit": "pct"}
    return out
```

Note the trade-chain shares are **not** stored — the renderer derives them, because `opportunities / deaths` is the one the player controls and hardcoding a single "trade rate" is how trap 6 gets reintroduced.

- [ ] **Step 3: Write `per_map_block` and `best_worst`**

```python
def per_map_block(rows: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], dict[str, int]]:
    """Per-map rating/ADR/record, gated at MIN_MAP_MATCHES. Premier-only by construction."""
    by_map: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        by_map.setdefault(row.get("map_name") or "unknown", []).append(row)
    kept: dict[str, Any] = {}
    excluded: dict[str, int] = {}
    for map_name, group in sorted(by_map.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(group) < MIN_MAP_MATCHES:
            excluded[map_name] = len(group)
            continue
        kept[map_name] = {
            "matches": len(group),
            "mean_rating": _leaf(mean([r.get("leetify_rating") for r in group]), "delta"),
            "mean_adr": _leaf(mean([r.get("adr") for r in group]), "adr"),
            "record": record_of(group),
        }
    return kept, excluded


def _leaf(value: float | None, unit: str | None, digits: int = 4) -> dict[str, Any] | None:
    return None if value is None else {"value": round(value, digits), "unit": unit}


def round_score(row: Mapping[str, Any]) -> str | None:
    scores = row.get("team_scores")
    if not isinstance(scores, list) or len(scores) != 2:
        return None
    vals = [num(s, "score") for s in scores if isinstance(s, Mapping)]
    if len(vals) != 2 or any(v is None for v in vals):
        return None
    return f"{int(max(vals))}-{int(min(vals))}"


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
```

- [ ] **Step 4: Write `rank_block`, `rolling_block`, `career_block`**

```python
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
        dated.append((m.get("finished_at") or "", rank))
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
                "first_in_window": int(dated[0][1]),
                "current": int(dated[-1][1]),
                "peak": int(max(r for _t, r in dated)),
                "delta": int(dated[-1][1] - dated[0][1]),
                "span": [dated[0][0][:10], dated[-1][0][:10]],
                # A null ranks.premier with rated games means DECAYED, not never
                # played. Ben has ranks.premier: null and 27 games at ~19,461.
                "decayed": out["listed_premier"] is None,
            }
        )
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
```

- [ ] **Step 5: Run the check from Step 1**

Expected exactly:
```
{'wins': 12, 'losses': 14, 'ties': 2, 'unknown': 0}
9.798 611.3311 1.3918 81.6979
356.7789 11.0286 27.31
38.0929 86.6664 0.0253
0.0135 0.0997 0.0135 0.2111
{'deaths': 406, 'opportunities': 145, 'attempts': 133, 'succeed': 66}
```
Every figure in verification step 2: preaim ≈ 9.80°, reaction ≈ 611ms, K/D ≈ 1.39, ADR ≈ 81.7, `utility_on_death_avg` ≈ 357, `head_accuracy_pct` ≈ 11.0, `hs_pct` ≈ 27.3, record 12W-14L-2T over 592 rounds. Small tolerances on the 4th decimal are fine; a K/D of **1.1995** is not — that is the sum-based figure (`Σkills/Σdeaths`), and `MATCH_FIELDS` specifies the mean of per-match `kd_ratio`, which is 1.3918.

- [ ] **Step 6: Check per-map, best/worst, and the rank trajectory**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import leetify_coach as lc
p, ms, _ = lc.load_cache(lc.Path("cache"), "76561198046464062")
for n in (30, 100):
    w = lc.build_window(p, ms, n)
    kept, exc = lc.per_map_block(w["rows"])
    print(n, {k: v["matches"] for k, v in kept.items()}, "excluded", exc)
w = lc.build_window(p, ms, 30)
b, x = lc.best_worst(w["rows"])
for e in b + x:
    print(e["map"], e["date"], e["leetify_rating"]["value"], e["round_score"],
          round(e["explaining_stats"]["preaim"]["value"], 1))
print(lc.rank_block(p, w))
print(lc.best_worst(w["rows"][:3])[0][0]["map"], len(lc.best_worst(w["rows"][:3])[1]))
'
```

Expected:
```
30 {'de_nuke': 7, 'de_ancient': 7, 'de_anubis': 4, 'de_cache': 4, 'de_inferno': 3} excluded {'de_mirage': 2, 'de_dust2': 1}
100 {'de_ancient': 21, 'de_nuke': 19, 'de_anubis': 12, 'de_cache': 8, 'de_overpass': 5, 'de_dust2': 3, 'de_inferno': 3} excluded {'de_mirage': 2}
de_nuke 2026-07-21 0.136 13-5 10.1
de_ancient 2026-07-19 0.098 13-1 10.6
de_ancient 2026-07-26 -0.071 13-11 8.8
de_cache 2026-08-01 -0.045 13-10 8.3
```
then a rank block with `'current': 12262, 'peak': 13843, 'first_in_window': 8231, 'delta': 4031, 'rated_matches': 56, 'unrated_premier_excluded': 17, 'decayed': False`, and a final line showing best/worst capped at 1 each on a 3-match window.

That reproduces verification step 3 (per-map is Premier-only at `--last 100`: ancient 21, nuke 19 not 25, cache **8** not 20, vertigo and train absent entirely) and the `preaim` inversion the spec calls out — **lower** preaim in both worst matches (8.8°, 8.3°) than in both best ones (10.1°, 10.6°). Crosshair placement does not explain the bad games, which is exactly what `explaining_stats` exists to expose.

- [ ] **Step 7: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add leetify_coach.py
git commit -m "feat: recent, per-map, best/worst, rank trajectory, and rolling blocks"
```

---

### Task 5: `changed` block and `leetify stats`

**Files:**
- Modify: `leetify_coach.py` (append `changed_block`, `aggregate`, `cmd_stats`; extend `build_parser`)

**Interfaces:**
- Consumes: everything from Tasks 1–4.
- Produces: `changed_block(rows) -> dict[str, Any]`; `aggregate(profile, matches, lobbies, last) -> dict[str, Any]`; `cmd_stats(args) -> int`.

- [ ] **Step 1: Write the check, run it, watch it fail**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import leetify_coach as lc
p, ms, _ = lc.load_cache(lc.Path("cache"), "76561198046464062")
w = lc.build_window(p, ms, 30)
c = lc.changed_block(w["rows"])
print(c["summary"]); print(sorted(c["fields"])); print(c["n_first"], c["n_second"])
print(round(c["bands"]["reaction_time"]["band"],1), round(c["bands"]["reaction_time"]["delta"],1))
'
```

Expected now: `AttributeError: … 'changed_block'`.

- [ ] **Step 2: Write `changed_block`**

```python
def changed_block(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """First half vs second half, gated by a permutation band.

    Permutation-testing a 15-vs-15 split of the real window gives 1 of 10 fields at
    p<0.05 -- exactly what chance gives -- and it does not survive correction. A
    naive trend block prints that and the model writes "your form is slipping".

    Both half-means are omitted for in-band fields: shown two numbers, a model will
    compare them regardless of any warning label.

    PERM_SHUFFLES is 2000, not the spec's 200. At 200 the band for reaction_time
    (51-58ms by seed) straddles its own delta (+54.1ms) and the verdict flips in
    3-4 of 30 seeds. See "Spec deviations".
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
            def half_value(group: Sequence[Mapping[str, Any]], f: str = field) -> float | None:
                rounds = sum(g.get("rounds_count") or 0 for g in group)
                total = sum(g.get(f) or 0 for g in group)
                return total / rounds if rounds else None
            pool = [(r.get(field) or 0.0, r.get("rounds_count") or 0) for r in rows]
        else:
            def half_value(group: Sequence[Mapping[str, Any]], f: str = field) -> float | None:
                return mean([g.get(f) for g in group])
            pool = [(r.get(field), 1) for r in rows if r.get(field) is not None]

        a, b = half_value(first), half_value(second)
        if a is None or b is None or len(pool) < 6:
            continue
        tested += 1
        delta = b - a

        deltas: list[float] = []
        idx = list(range(len(pool)))
        for _ in range(PERM_SHUFFLES):
            rng.shuffle(idx)
            lo, hi = idx[: len(idx) // 2], idx[len(idx) // 2 :]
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
            "first": round(a, 4),
            "second": round(b, 4),
            "delta": round(delta, 4),
            "band": round(band, 4),
            "pct_change": round(100.0 * delta / a, 1) if a else None,
            "unit": unit_for(field),
            "lower_is_better": lower,
            # Never a bare sign: preaim +0.6 deg and kd_ratio +0.6 are opposite in
            # meaning, and polarity is not derivable from the data.
            "direction": "better" if (delta < 0) == lower else "worse",
        }

    return {
        "fields": fields,
        "bands": bands,
        "n_first": len(first),
        "n_second": len(second),
        "shuffles": PERM_SHUFFLES,
        "seed": PERM_SEED,
        "summary": (
            f"{tested - len(fields)} of {tested} tracked stats are flat over this window."
        ),
    }


def _pool_mean(pairs: Sequence[tuple[float | None, float]]) -> float | None:
    """Weighted mean for count fields (weight = rounds), plain mean otherwise."""
    num_sum = sum(v for v, _w in pairs if v is not None)
    den = sum(w for v, w in pairs if v is not None)
    return num_sum / den if den else None
```

- [ ] **Step 3: Write `aggregate` and `cmd_stats`**

```python
def aggregate(
    profile: Mapping[str, Any],
    matches: Sequence[Any],
    lobbies: Sequence[Mapping[str, Any]],
    last: int,
) -> dict[str, Any]:
    """The whole insights.json, assembled. Pure: no I/O, no network."""
    assert_tables_total()
    rows_for_names = [
        m["stats"][0] for m in matches
        if isinstance(m, Mapping) and m.get("stats")
    ]
    assert_field_names(rows_for_names)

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
```

- [ ] **Step 4: Register `stats` in `build_parser`**

Insert before `return parser`:

```python
    s = sub.add_parser("stats", help="aggregate the cache into insights.json")
    s.add_argument("--last", type=int, default=30, help="matches in the window")
    s.add_argument("--cache-dir", default="cache")
    s.add_argument("--out", default="insights.json")
    s.add_argument("--steam64-id", default=None)
    s.set_defaults(func=cmd_stats)
```

- [ ] **Step 5: Run the check from Step 1**

Expected exactly:
```
16 of 16 tracked stats are flat over this window.
[]
14 14
57.6 54.1
```
The `changed` block is empty and the band (±57.6ms) contains the observed `reaction_time` delta (+54.1ms). This is spec deviation 1 in numbers: the spec's example line `reaction 592ms -> 651ms (worse, +10.0%, band +/-54ms)` came from a 200-shuffle band that happened to land under the delta. It is not reproduced, deliberately.

- [ ] **Step 6: Run `stats` end to end and check the trade chain at `--last 100`**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify stats
uv run leetify stats --last 100 --out /tmp/i100.json
uv run python -c '
import json
d = json.load(open("/tmp/i100.json"))
c = d["recent"]["trade_chain"]
print(c)
print("opp_rate", round(100*c["opportunities"]/c["deaths"], 1))
print("succ/opp", round(100*c["succeed"]/c["opportunities"], 1))
print("succ/att", round(100*c["succeed"]/c["attempts"], 1))
print("peers", {k: v for k, v in d["peers"].items() if not isinstance(v, dict)})
print("peer stats emitted:", [k for k, v in d["peers"].items() if isinstance(v, dict) and "p50" in v])
'
```

Expected: `stats` prints `28 Premier matches (2026-07-17 -> 2026-08-01), 12W-14L-2T, 2 Competitive excluded`, then:
```
{'deaths': 1038, 'opportunities': 358, 'attempts': 323, 'succeed': 153}
opp_rate 34.5
succ/opp 42.7
succ/att 47.4
```
That is verification step 5 exactly — 1038/358/323/153 with the opportunity rate at 34.5%. If it comes out near 42% or 15%, the wrong denominator is wired up.

The `peers` line should now show `n_lobbies: 8` and `teammates_excluded: 5`, because Task 2 fetched all 8 lobbies. Record which stats survived the guards and which landed in `omitted` — this is the real gap-4 measurement, and the exclusion of 5 mutual teammates may well push several stats under `MIN_PEER_VALUES`. Whatever it comes out to is correct; what must **not** happen is a `p50` emitted for a stat with `n_lobbies < 4`, `n_peers < 10`, or a ratio denominator under 20. Verification step 7 is already pinned by the single-lobby check in Task 1 Step 8, which is the condition the spec names.

- [ ] **Step 7: Prove the typo guard fires (verification step 6)**

```bash
cd /Users/jacobfiola/personal/leetify-coach
sed -i '' 's/"traded_death_opportunities", "traded_death_attempts"/"traded_deaths_opportunities", "traded_death_attempts"/' leetify_coach.py
uv run leetify stats; echo "exit=$?"
git checkout leetify_coach.py
uv run leetify stats >/dev/null && echo restored
```

Expected: `error: field 'traded_deaths_opportunities' appears in no cached match -- the name is wrong or the API changed; fix the table rather than emitting a stat built on nulls` and `exit=1` — not a rate built on a zero sum. Then `restored`.

- [ ] **Step 8: Prove the three cache-corruption paths (verification step 10)**

```bash
cd /Users/jacobfiola/personal/leetify-coach
cp -r cache /tmp/lc-cache && M=/tmp/lc-cache/matches_76561198046464062.json
head -c 5000 "$M" > "$M.cut" && mv "$M.cut" "$M"
uv run leetify stats --cache-dir /tmp/lc-cache --out /tmp/i.json; echo "exit=$?"
cp cache/matches_76561198046464062.json "$M"
uv run python -c '
import json
p="/tmp/lc-cache/matches_76561198046464062.json"
d=json.load(open(p)); d.sort(key=lambda m: m.get("finished_at") or "")
d[-1]["stats"][0].pop("preaim", None)
json.dump(d, open(p,"w"))
'
uv run leetify stats --cache-dir /tmp/lc-cache --out /tmp/i.json >/dev/null
uv run python -c 'import json; print("preaim n =", json.load(open("/tmp/i.json"))["recent"]["means"]["preaim"]["n"])'
echo '[]' > "$M"
uv run leetify stats --cache-dir /tmp/lc-cache --out /tmp/i.json; echo "exit=$?"
rm -rf /tmp/lc-cache
```

Expected, in order: `error: cache file /tmp/lc-cache/matches_….json is unreadable; run `leetify fetch --force`` with `exit=1` and **no traceback**; then `preaim n = 27` (27 of 28, the deleted field dropped from the mean rather than counted as zero); then `error: the match array is empty` / `no matches in window` with `exit=1`.

- [ ] **Step 9: Prove no cache blending (verification step 11)**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify fetch --steam64-id 76561198331750391 --peers 0 --cache-dir cache
ls cache/profile_*.json cache/matches_*.json
uv run leetify stats --cache-dir cache --out /tmp/i-eric.json 2>&1 | head -1
uv run leetify stats --steam64-id 76561198331750391 --out /tmp/i-eric.json
```

Expected: two profile files and two matches files, one pair per steam64; the bare `stats` refuses with `error: 2 profiles cached (…); pass --steam64-id to pick one` rather than guessing; and the explicit call succeeds with Eric's own window. No blending is possible because the filename carries the id.

- [ ] **Step 10: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add leetify_coach.py
git commit -m "feat: band-gated changed block and stats command writing insights.json"
```

---

### Task 6: Rendering and the rank calibration line

**Files:**
- Modify: `leetify_coach.py` (append the rendering region)

**Interfaces:**
- Consumes: `insights.json` as written by Task 5, `LABELS`, `PREMIER_BANDS`.
- Produces: `fmt(value, unit, digits=None) -> str`; `calibration_line(data) -> str`; `render_prompt(data) -> str`.

- [ ] **Step 1: Write the check, run it, watch it fail**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify stats >/dev/null
uv run python -c '
import json, leetify_coach as lc
print(lc.render_prompt(json.load(open("insights.json"))))
'
```

Expected now: `AttributeError: … 'render_prompt'`.

- [ ] **Step 2: Add the label and band tables to the constants region**

```python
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
```

- [ ] **Step 3: Write `fmt` and `calibration_line`**

```python
def fmt(value: float | None, unit: str | None, digits: int | None = None) -> str:
    """One number, one unit, always labelled. `delta` carries an explicit sign --
    without it the model cannot tell above-average from below."""
    if value is None:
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
```

- [ ] **Step 4: Write `render_prompt`**

```python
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
            line += f" — {int(rank['delta']):+,} over the last {rank['rated_matches']} rated games"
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
        add("  ".join(
            f"{k} {fmt(v['value'], None, 0)}" for k, v in pct.items() if v
        ))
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
            f"{k.upper()[:2]} {fmt(v['value'], 'delta')}"
            for k in ("ct_leetify", "t_leetify") if isinstance((v := delta.get(k)), dict)
        ]
        if side:
            parts.append(f"({' / '.join(side)} — not distinguishable, n=~30)")
        add("  ".join(parts))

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
        m = recent["means"]

        def g(field: str, digits: int | None = None) -> str:
            e = m.get(field)
            return "n/a" if not e else fmt(e["mean"], e["unit"], digits)

        def n_note(field: str) -> str:
            e = m.get(field)
            return "" if not e or e.get("n") == size else f" (n={e['n']})" if e else ""

        add(f"rating   {g('leetify_rating')}{n_note('leetify_rating')}")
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
        add(f"frags    K/D {g('kd_ratio')}   ADR {g('adr')}")
        add(
            f"utility  flashes {g('flashbang_thrown')}   HE {g('he_thrown')}   "
            f"molotov {g('molotov_thrown')}   smokes {g('smoke_thrown')}"
        )
        add(
            f"         unthrown-on-death {g('utility_on_death_avg')} "
            "(lower better; rises in matches you win)"
        )
        chain = recent.get("trade_chain") or {}
        d_, o_, a_, s_ = (chain.get(k) or 0 for k in ("deaths", "opportunities", "attempts", "succeed"))
        if d_ and o_:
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
        add(f"         trade kills {g('trade_kills_success_percentage')}")
        op = rolling.get("opening") or {}
        if any(op.values()):
            add(
                f"entry    CT opening duels {fmt((op.get('ct_duel_pct') or {}).get('value'), 'pct')}   "
                f"T opening duels {fmt((op.get('t_duel_pct') or {}).get('value'), 'pct')}"
            )
            add(
                f"         CT aggression {fmt((op.get('ct_aggression_pct') or {}).get('value'), 'pct')}   "
                f"T aggression {fmt((op.get('t_aggression_pct') or {}).get('value'), 'pct')}   "
                "(rolling ~30, Leetify-computed)"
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
            f"=== VS PEERS IN YOUR OWN LOBBIES ({peers.get('n_players', 0)} players, "
            f"{peers.get('n_lobbies', 0)} Premier matches, "
            f"{peers.get('teammates_excluded', 0)} regular teammates excluded) ==="
        )
        if stats:
            add(f"{'':<22}{'you':>9}{'peer p50':>11}{'your pctile':>13}")
            for field, e in stats.items():
                add(
                    f"{LABELS.get(field, field):<22}"
                    f"{fmt(e['you'], e['unit']):>9}"
                    f"{fmt(e['p50'], e['unit']):>11}"
                    f"{e['percentile']:>12.0f}th"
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
        if not changed.get("fields"):
            add("(no stat moved outside its noise band — nothing here is a trend)")

    per_map = data.get("per_map") or {}
    if per_map:
        add("")
        add(f"=== PER-MAP, PREMIER, >={MIN_MAP_MATCHES} MATCHES ===")
        for map_name, e in per_map.items():
            r = e["record"]
            tie = f"-{r['ties']}T" if r["ties"] else ""
            add(
                f"{map_name:<12}{e['matches']:<4}"
                f"rating {fmt((e.get('mean_rating') or {}).get('value'), 'delta')}   "
                f"ADR {fmt((e.get('mean_adr') or {}).get('value'), 'adr')}   "
                f"{r['wins']}W-{r['losses']}L{tie}"
            )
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
    return "\n".join(out)
```

- [ ] **Step 5: Run the check from Step 1 and read the output against the spec's block**

Expected: a block matching the spec's rendered example in structure and in every number that Tasks 3–5 already pinned — the `LAST 28 PREMIER MATCHES` header with `592 rounds, 12W-14L-2T`, `preaim 9.80°`, `reaction 611ms`, `K/D 1.39`, `ADR 81.7`, `unthrown-on-death $357`, the trade chain reading `of 1,038 deaths, 358 were tradeable (34.5%)` at `--last 100` or `of 406 deaths, 145 were tradeable (35.7%)` at the default 28, the five per-map rows, and the four best/worst rows.

Two documented differences from the spec's example: the `WHAT CHANGED` block says `16 of 16 tracked stats are flat over this window.` with no `reaction` row (deviation 1), and the peer block reflects the real cache rather than the spec's illustrative 72-players/8-matches figures.

- [ ] **Step 6: Audit every line for unit-free numbers (verification step 8)**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import json, re, leetify_coach as lc
text = lc.render_prompt(json.load(open("insights.json")))
assert "PERCENTILE 0-100" in text.upper() and "SIGNED RATING DELTA" in text.upper(), "pillars not split"
bad = [l for l in text.splitlines() if re.search(r"(?<![\w.])\d+\.\d+(?![\w.%/°])", l)
       and not l.startswith(("rating", "frags", "de_", "best", "worst"))]
print("unlabelled-number lines:", bad or "none")
print("pillar blocks separated: yes")
'
```

Expected: `unlabelled-number lines: none` (or only lines whose numbers are `delta`-formatted with an explicit sign, which is the labelled form) and `pillar blocks separated: yes`. Any bare `0.01`-style number in the pillar area is the exact trap the two-block split exists to prevent, and must be fixed rather than accepted.

- [ ] **Step 7: Check the calibration line on all three gap-2 cases**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run python -c '
import leetify_coach as lc
print(lc.calibration_line({"rank": {"listed_premier": 12262, "current": 12262}}))
print(lc.calibration_line({"rank": {"listed_premier": None, "current": 19461}}))
print(lc.calibration_line({"rank": {}}))
'
```

Expected three distinct lines: `a Premier 12,262 player (roughly top 10% …)`; a decayed line naming **19,461** and telling the model to treat that as the level; and a no-Premier line that forbids citing a rank. None of them contains a hardcoded 12,262 when the input says otherwise.

- [ ] **Step 8: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add leetify_coach.py
git commit -m "feat: prompt renderer with split pillar scales and derived rank calibration"
```

---

### Task 7: `leetify insights`, both prompt templates, and `claude -p`

**Files:**
- Modify: `leetify_coach.py` (append `PROMPT_TEMPLATE`, `REPORT_TEMPLATE`, `support_block`, `run_claude`, `cmd_insights`; extend `build_parser`)

**Interfaces:**
- Consumes: `render_prompt`, `calibration_line`.
- Produces: `PROMPT_TEMPLATE`; `REPORT_TEMPLATE`; `support_block(data) -> str`; `build_full_prompt(data, report) -> str`; `run_claude(prompt, model) -> str`; `cmd_insights(args) -> int`.

- [ ] **Step 1: Write the check, run it, watch it fail**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify insights --dry-run | head -5
```

Expected now: `error: argument command: invalid choice: 'insights'`.

- [ ] **Step 2: Write `PROMPT_TEMPLATE` verbatim from the spec, with `{calibration}` substituted for the hardcoded rank**

```python
PROMPT_TEMPLATE = """\
You are a CS2 coach. Below are match statistics for {calibration}.
Calibrate every recommendation to that level: assume solid mechanics and map
knowledge, no dedicated practice routine, and 5-stack ranked play rather than
scrimmed team CS.

Write exactly 4 observations, ordered by how much rating you expect each to
gain if acted on, largest first.

Each observation has exactly three parts:

  WHAT — one sentence naming the stat, its value, and its peer benchmark. If no
  benchmark is listed for that stat, do not claim the value is good or bad;
  describe only how it has changed.
  WHY  — one sentence on the in-game behavior producing this number. Name a
  concrete round situation, not a category.
  DO   — one practice action specific enough to start today without further
  decisions: name the map, the mode (aim_botz / retake / DM / workshop /
  live match), the duration or rep count, and the success criterion.

Hard rules:
- At most 2 observations from the same skill area (aim, positioning, utility,
  trading).
- Exactly one observation must be about a STRENGTH and how to leverage it —
  which role to take, which duels to seek.
- Do not use the words "improve", "work on", "focus on", or "be more aware".
  Every DO must be a countable action.
- Do not state whether a number is good or bad unless a benchmark for it
  appears above.
- Only the WHAT CHANGED block contains real trends. Do not infer a trend from
  any other number.
- Trade success and attempt rates depend on teammates. Never base a
  recommendation on them, and never use them as a success criterion.
- You cannot see where the player dies. The API has no round timeline, no kill
  feed, and no coordinates. You may say a benchmarked gap exists in tradeable-
  death share; you may not claim to know which angles they hold or that they
  over-peek.
- If the data contradicts itself, say so in one line rather than picking a side.

{data}
"""
```

The spec's template hardcodes "This player's aim percentile is high; do not recommend aim training" into the strength rule. That is true of cob and false in general — Eric's aim percentile is 34. It is replaced by a derived line in `support_block`, so the rule stays and the false premise goes.

- [ ] **Step 3: Write `support_block` — gap 3's honest-confidence inputs**

```python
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
        + (f" ({(window.get('start') or '')[:10]} to {(window.get('end') or '')[:10]})" if size else "")
        + ". Counts and sums over this window are arithmetic and are solid."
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
        lines.append(
            "Cleared the noise band (these are the ONLY real trends): "
            + ", ".join(LABELS.get(f, f) for f in changed["fields"])
            + f". Band from {changed.get('shuffles')} permutations."
        )
    else:
        lines.append(
            f"No stat cleared the {changed.get('shuffles', 0)}-permutation noise band. "
            "There is NO trend in this window. A stable player is a real finding; "
            "do not manufacture a decline."
        )

    rank = data.get("rank") or {}
    if rank.get("delta") is not None and rank.get("rated_matches"):
        lines.append(
            f"The rank trajectory ({int(rank['delta']):+,} elo over "
            f"{rank['rated_matches']} rated games) is the one movement with a real "
            "effect size. Trust it over any per-stat comparison."
        )

    pillars = (data.get("rolling") or {}).get("pillars_percentile") or {}
    aim = (pillars.get("aim") or {}).get("value")
    if aim is not None:
        strong = [k for k, v in pillars.items() if v and v["value"] >= 60]
        weak = [k for k, v in pillars.items() if v and v["value"] < 40]
        if strong:
            lines.append(
                "Strongest pillar(s) by percentile: " + ", ".join(strong)
                + " — the required STRENGTH observation should come from here, and do "
                "not prescribe practice for these."
            )
        if weak:
            lines.append("Weakest pillar(s) by percentile: " + ", ".join(weak) + ".")

    lines.append(
        "The API has per-match totals only: no round timeline, no kill feed, no "
        "coordinates, no positions. Dead fields (always 0 for every player): "
        "shots_hit_foe_head, flash_assist."
    )
    return "\n".join(lines)
```

- [ ] **Step 4: Write `REPORT_TEMPLATE` — gap 1**

```python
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
At least one section must be about a strength and how to use it.
One section must be titled so it is clear it corrects something Leetify's own
UI shows them that is misleading, IF the data block contains such a case.

## What to do, in order
A numbered list, cheapest-and-best-supported first, weakest-evidence last.
Say which maps to practice on and why, using the per-map table.

## How much to trust this
Three labelled groups: what is solid, what is plausible but unverified, and
what not to act on. Derive these ONLY from the "WHAT THIS DATA CAN AND CANNOT
SUPPORT" block below.

Hard rules — the report is worthless if it breaks these:
- NEVER write a p-value, a correlation coefficient, an r value, a confidence
  interval, a standard deviation, "statistically significant", or a percentile
  that does not appear verbatim in the data block. None of them are computed by
  this tool. Inventing one is the worst failure available to you.
- Confidence claims may rest on exactly three things: the sample counts shown,
  whether a peer benchmark row exists for that stat, and whether the stat
  cleared the permutation noise band. Nothing else.
- Do not state whether a number is good or bad unless a benchmark for it
  appears in the data block.
- Only the WHAT CHANGED block contains real trends. If it says the stats are
  flat, say the player is stable — do not narrate a decline.
- Trade success and attempt rates depend on teammates. Never base a
  recommendation on them and never use them as a success criterion.
- You cannot see where the player dies: no round timeline, no kill feed, no
  coordinates. Tradeable-death share is an upper bound on a positioning
  problem, not a measurement of one. Say so wherever you use it.
- Do not use the words "improve", "work on", "focus on", or "be more aware".
  Every action must be countable.
- Every number you write must appear in the data block below. Do not compute
  new ones, do not round differently, do not extrapolate a per-match figure to
  a season.
- If the data contradicts itself, say so in one line rather than picking a side.
- If a section has too little data to say anything honest, say that in one line
  and move on. A short honest report beats a padded one.

{data}
"""


def build_full_prompt(data: Mapping[str, Any], report: bool) -> str:
    template = REPORT_TEMPLATE if report else PROMPT_TEMPLATE
    body = f"{support_block(data)}\n\n{render_prompt(data)}"
    return template.format(calibration=calibration_line(data), data=body)
```

- [ ] **Step 5: Write `run_claude` and `cmd_insights`**

```python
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
    data = read_json(path)
    if not isinstance(data, dict):
        raise CoachError(f"{path} is unparseable; re-run `leetify stats`")
    if not data.get("window", {}).get("size"):
        raise CoachError(
            f"{path} has an empty window; re-run `leetify stats` with a wider --last"
        )
    prompt = build_full_prompt(data, args.report)
    if len(prompt) < 200:
        # claude would return its own "Input must be provided" error for what is a
        # leetify problem.
        raise CoachError("the rendered prompt is nearly empty; re-run `leetify stats`")
    if args.dry_run:
        print(prompt)
        return 0
    text = run_claude(prompt, args.model)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text)
    return 0
```

- [ ] **Step 6: Register `insights` in `build_parser`**

```python
    i = sub.add_parser("insights", help="render insights.json and send it to claude -p")
    i.add_argument("--insights", default="insights.json")
    i.add_argument("--dry-run", action="store_true", help="print the prompt, do not call claude")
    i.add_argument("--model", default=None)
    i.add_argument("--report", action="store_true", help="long-form written report")
    i.add_argument("--out", default=None, help="write the response here instead of stdout")
    i.set_defaults(func=cmd_insights)
```

- [ ] **Step 7: Run both dry-run paths (verification step 8)**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify insights --dry-run | head -40
uv run leetify insights --dry-run --report | head -12
uv run leetify insights --dry-run | grep -c "12,262"
uv run leetify insights --dry-run --report | grep -ciE "p-value|correlation|confidence interval"
```

Expected: the short prompt begins `You are a CS2 coach. Below are match statistics for a Premier 12,262 player (roughly top 10% — a solid ranked player, not a pro).` and ends with the rendered data; the report prompt begins with the report instructions and the same data; `12,262` appears (derived, not hardcoded — Task 6 Step 7 already proved it moves); and the count of banned statistical terms in the report prompt is **0** except inside the ban list itself, so expect the grep count to be small and every hit to be a prohibition. Read them and confirm.

- [ ] **Step 8: Check the `claude`-backend failure paths without burning a real call**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify insights --model definitely-not-a-model; echo "exit=$?"
uv run python -c '
import leetify_coach as lc
lc.shutil.which = lambda _n: None
try: lc.run_claude("x" * 300, None)
except lc.CoachError as e: print("PATH guard:", e)
'
uv run leetify insights --insights /tmp/nope.json; echo "exit=$?"
```

Expected: a one-line `error: claude exited …` naming the bad model with `exit=1`, no traceback; `PATH guard: claude not found on PATH; use --dry-run to print the prompt`; and `error: cache file /tmp/nope.json not found…` with `exit=1`.

- [ ] **Step 9: Make one real call (verification step 9)**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify insights | tee /tmp/obs.txt
grep -ciE "work on|focus on|be more aware|improve" /tmp/obs.txt
grep -c "WHAT" /tmp/obs.txt
```

Expected: exactly 4 observations, each with WHAT/WHY/DO, at least one about a strength, `0` banned phrases, and no recommendation resting on trade success rate. Read the output and check the last two by eye — a grep cannot.

- [ ] **Step 10: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add leetify_coach.py
git commit -m "feat: insights command with observation and report prompts"
```

---

### Task 8: README

**Files:**
- Create: `/Users/jacobfiola/personal/leetify-coach/README.md`

**Interfaces:** none.

- [ ] **Step 1: Write the README**

It must contain: a one-paragraph description; install/run via `uv run leetify …`; the three commands with their flags; the note that `insights` needs the `claude` CLI on `PATH` and that each run costs one nested `claude` invocation; **both spec deviations** (2,000-shuffle seeded band, and slice-then-filter windowing) with their one-line reasons; the four resolved gaps in one line each; and a "What this deliberately does not do" list — no pagination, no per-stat career history, no correlations block, no `since`/history diff, no test suite, no fabricated statistics.

- [ ] **Step 2: Verify every command in it actually runs**

```bash
cd /Users/jacobfiola/personal/leetify-coach
grep -oE 'uv run leetify [a-z-]+[^`]*' README.md
```

Expected: every extracted command has already been run in Tasks 2, 5, or 7. Run any that has not.

- [ ] **Step 3: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add README.md
git commit -m "docs: README with usage, spec deviations, and deliberate omissions"
```

---

### Task 9: Parallel subagent review

**Files:** none modified. Findings are recorded, not fixed — Task 10 fixes them.

**Interfaces:** none.

- [ ] **Step 1: Dispatch five reviewers in one message so they run concurrently**

Each gets a distinct lens, the spec path, the plan path, and this instruction: *report concrete failure scenarios (input → wrong output), not style opinions; every finding must name a file, a line, and a command that demonstrates it.*

1. **Spec conformance** — walk every normative statement in the spec and point to the code implementing it. Flag anything specified-but-not-implemented and anything implemented-but-not-specified.
2. **The trap table** — all 7 traps. Plus specifically: is the trade denominator `traded_death_opportunities` and not `total_deaths`? Are units normalized per *endpoint* (per-match `spray_accuracy` 0.80 vs rolling 39.82)? Is the window sorted by `finished_at` before slicing?
3. **Failure modes** — empty match array, window of 1, a field null across the whole window, truncated cache, missing cache, private profile, `claude` not on `PATH`, non-2xx plain-text body, HTTP 200 with an `error` key. Each must produce a one-line message and exit 1, never a traceback.
4. **Prompt integrity** — read the rendered prompt as the model would. Can it mislead? Is any number unlabeled or unit-free? Are the pillar scales in separate blocks? Can the report template's rules be satisfied while fabricating a statistic?
5. **Adversarial numeric check** — recompute `recent.means`, `trade_chain`, `hs_pct`, per-map counts, the rank delta, and the peer medians independently from the raw cache with fresh code, then diff against `insights.json`. Report every disagreement past the 4th decimal.

- [ ] **Step 2: Verify each finding personally before acting on it**

Subagents report plausible-sounding non-issues. For each finding, run the reproduction command. If it does not reproduce, it is dismissed with a reason.

- [ ] **Step 3: Write the findings table into the plan**

Append a table to this file: finding, lens, reproduced (yes/no), decision (fix / dismiss + why). This is the input to Task 10 and to the final report.

- [ ] **Step 4: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add docs/superpowers/plans/2026-08-02-leetify-coach.md
git commit -m "docs: record subagent review findings"
```

---

### Task 10: Fix confirmed findings and re-verify

**Files:**
- Modify: `leetify_coach.py` (and `README.md` if a deviation changes)

**Interfaces:** unchanged unless a finding requires it; if one does, update the Interfaces block of the affected task.

- [ ] **Step 1: Fix each reproduced finding, smallest change first**

One commit per finding, titled `fix: <what was wrong>`. Do not refactor while fixing — a targeted fix, not a rewrite.

- [ ] **Step 2: Re-run the whole verification sequence**

```bash
cd /Users/jacobfiola/personal/leetify-coach
uv run leetify fetch --steam64-id 76561198046464062
uv run leetify stats
uv run python -c '
import json, leetify_coach as lc
d = json.load(open("insights.json"))
m = d["recent"]["means"]; g = lambda k: round(m[k]["mean"], 2)
assert d["window"]["size"] == 28, d["window"]
assert d["window"]["excluded_non_premier"] == 2
assert d["recent"]["rounds"] == 592
assert d["recent"]["record"] == {"wins": 12, "losses": 14, "ties": 2, "unknown": 0}
assert g("preaim") == 9.80, g("preaim")
assert round(m["reaction_time"]["mean"]) == 611
assert g("kd_ratio") == 1.39, g("kd_ratio")
assert g("adr") == 81.70, g("adr")
assert round(m["utility_on_death_avg"]["mean"]) == 357
assert g("head_accuracy_pct") == 11.03
assert round(d["recent"]["hs_pct"]["value"], 1) == 27.3
assert d["rank"]["delta"] == 4031 and d["rank"]["peak"] == 13843
assert {k: v["matches"] for k, v in d["per_map"].items()} == {
    "de_nuke": 7, "de_ancient": 7, "de_anubis": 4, "de_cache": 4, "de_inferno": 3}
assert d["per_map_excluded"] == {"de_mirage": 2, "de_dust2": 1}
assert [e["date"] for e in d["best"]] == ["2026-07-21", "2026-07-19"]
assert [e["date"] for e in d["worst"]] == ["2026-07-26", "2026-08-01"]
print("last-28 window: all assertions pass")
'
uv run leetify stats --last 100 --out /tmp/i100.json
uv run python -c '
import json
d = json.load(open("/tmp/i100.json"))
assert d["recent"]["trade_chain"] == {
    "deaths": 1038, "opportunities": 358, "attempts": 323, "succeed": 153}
assert {k: v["matches"] for k, v in d["per_map"].items()} == {
    "de_ancient": 21, "de_nuke": 19, "de_anubis": 12, "de_cache": 8,
    "de_overpass": 5, "de_dust2": 3, "de_inferno": 3}
print("last-100 window: all assertions pass")
'
uv run leetify insights --dry-run > /tmp/prompt.txt && wc -l /tmp/prompt.txt
```

Expected: both `all assertions pass` lines. Any `AssertionError` here means a Task-10 fix broke a pinned number — the fix is wrong, not the expectation.

- [ ] **Step 3: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add -A && git commit -m "test: re-verify all pinned numbers after review fixes"
```

---

### Task 11: Reports for five friends

Five steam64 ids, already probed live: Eric `76561198331750391`, Ben `76561198046528924`, Spencer `76561198046791283`, Taylan `76561198042979842`, Danny `76561198053674244`.

What the probe found, so the implementer is not surprised:

| Name | id | Result |
|---|---|---|
| Eric | 76561198331750391 | public, **Premier 4,879**, 71 Prem / 29 Comp, 1,268 total, name `skermit`, 53 rated 3,833→4,879 (+1,046), pillars aim 34 / pos 48 / util 71 |
| Ben | 76561198046528924 | public, **`ranks.premier: null`** but 27 rated Premier games 20,000→19,461, peak 20,344 — **decayed, not unranked**; 43 Prem / 57 Comp, name `Big Dubya`, pillars aim 82 / pos 66 / util 69 |
| Spencer | 76561198046791283 | **404 Not Found** on both `/v3/profile` and `/v3/profile/matches` |
| Taylan | 76561198042979842 | public, **Premier 13,608**, 81 Prem / 19 Comp, 1,501 total, name `Peach`, 65 rated 5,383→13,608 peak 14,999 (+8,225), pillars aim 44 / pos 48 / util 59 |
| Danny | 76561198053674244 | **404 Not Found** on both endpoints |

So: three real reports, two honest no-data reports. All five are mutually each other's `recent_teammates` and each has cob in their list, which is gap 4 — expect thin peer pools and check `peers.omitted` in each.

**Files:**
- Create: `reports/eric-COACHING.md`, `reports/ben-COACHING.md`, `reports/spencer-COACHING.md`, `reports/taylan-COACHING.md`, `reports/danny-COACHING.md`
- **Never modify:** `COACHING.md` at the repo root. It is the hand-written quality bar, not tool output.

- [ ] **Step 1: Fetch all five, tolerating the two 404s**

```bash
cd /Users/jacobfiola/personal/leetify-coach
for id in 76561198331750391 76561198046528924 76561198046791283 76561198042979842 76561198053674244; do
  echo "=== $id"
  uv run leetify fetch --steam64-id "$id" || echo "no data for $id"
done
ls cache/profile_*.json | wc -l
```

Expected: three succeed (~10 requests each, 1s apart), two print `error: 404 from https://…/v3/profile?steam64_id=…: Not Found` followed by `no data for …` and write nothing. Four profile files total (cob plus three friends). ~34 requests at 1s spacing; re-runs cost nothing because the cache is keyed by steam64.

- [ ] **Step 2: Generate the three real reports**

```bash
cd /Users/jacobfiola/personal/leetify-coach
mkdir -p reports
gen() {  # $1 = name, $2 = steam64
  uv run leetify stats --steam64-id "$2" --out "/tmp/insights-$1.json" || return 1
  uv run leetify insights --insights "/tmp/insights-$1.json" --report --out "reports/$1-COACHING.md"
}
gen eric   76561198331750391
gen ben    76561198046528924
gen taylan 76561198042979842
```

Expected: three files under `reports/`. Each is one nested `claude` invocation, so this is three of them.

- [ ] **Step 3: Check the derived rank line landed correctly in each**

```bash
cd /Users/jacobfiola/personal/leetify-coach
head -3 reports/eric-COACHING.md reports/ben-COACHING.md reports/taylan-COACHING.md
grep -ciE "p-value|correlation|\br = |confidence interval|statistically significant" reports/*-COACHING.md
grep -ciE "work on|focus on|be more aware" reports/*-COACHING.md
grep -c "12,262" reports/*-COACHING.md
```

Expected: Eric's heading names **4,879**, Taylan's **13,608**, and Ben's says his rating has **decayed** and names ~**19,461** — not "no Premier rank", which is the gap-2 failure this guard exists to prevent. Zero hits for the banned statistical terms (gap 3) and zero for the banned phrases. Zero occurrences of `12,262` in anyone else's report — that number is cob's and its presence would mean the calibration line went stale.

- [ ] **Step 4: Read each report against the quality bar**

Compare structure to `COACHING.md`: short version → numbered sections → what to do in order → how much to trust this. Check each report's numbers against its own `insights.json` — spot-check five figures per report. If a number is not in the data block, that is a fabrication and the report is regenerated after tightening the rule that allowed it.

Also confirm each report is honest about its own thinness: Eric is Premier 4,879 with aim percentile 34, so a report that opens "your aim is your strength" would be wrong for him; Ben is 57% Competitive, so his Premier window is small; Taylan's leetify rating is negative. Each of those is something the report should say plainly.

- [ ] **Step 5: Write the two no-data reports by hand**

These are not tool output — there is no data to render, so `claude` is not invoked. Each is short and states: the steam64 queried, that both `/v3/profile` and `/v3/profile/matches` returned **404 Not Found** (not a private profile — a private profile returns 200 with `privacy_mode` set, so 404 means the id is not in Leetify's database at all), that no CS2 stats exist to analyze, and what they would need to do (sign in at leetify.com with Steam, which backfills recent matchmaking history, then re-run `leetify fetch --steam64-id <id>`). No coaching content, no speculation, no padding.

- [ ] **Step 6: Confirm `COACHING.md` is untouched**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git status --porcelain COACHING.md
git log --oneline -- COACHING.md | head -3
```

Expected: `?? COACHING.md` and nothing else — it was never modified, only committed as-is.

- [ ] **Step 7: Commit**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add reports/
git commit -m "docs: coaching reports for five friends, two with no available data"
```

- [ ] **Step 8: Commit the untracked docs, and do not push**

```bash
cd /Users/jacobfiola/personal/leetify-coach
git add NOTES.md COACHING.md docs/
git commit -m "docs: API investigation notes, design spec, and implementation plan"
git log --oneline
git status
```

Expected: a clean tree with `cache/` and `insights.json` ignored. **Do not push** — the brief says to ask first.

---

## Self-review

Run against the spec with fresh eyes.

**1. Spec coverage.** Every section mapped to a task:

| Spec section | Task |
|---|---|
| Goals / never-crash / never-wrong-number | Global Constraints; enforced in 1, 3, 5, 7 |
| Data traps 1–7 | 1 (units, names, tables), 4 (traps 1, 2, 6, 7), 6 (pillar scales, trap 5), 9 lens 2 |
| Trap 4 name assertions | 1 Step 6; proven in 5 Step 7 |
| Layout, atomic writes, steam64 keying | 1 Steps 1–5; 3 Step 2; proven in 5 Step 9 |
| `pyproject.toml` incl. `[build-system]` | 1 Step 3 |
| `fetch` skip-on-cache-hit, `--force`, `--peers` | 2 Steps 3, 5, 6 |
| Peer benchmarks + all three guards | 1 Step 7; proven in 1 Steps 8–9 |
| Error-handling table | 2 Steps 2, 7; 5 Step 8; 7 Step 8 |
| `stats` §1 Premier filter | 3 Step 3 (sliced-then-filtered — deviation 2) |
| `stats` §2 normalize on ingest | 1 Step 6 |
| `stats` §3 window + `--last` guards | 3 Steps 3, 5 |
| `stats` §4 outcome | 4 Step 2 (`record_of`) |
| `stats` §5 aggregate + full schema | 4, 5 |
| `changed` + noise band | 5 Step 2 (2,000 shuffles — deviation 1) |
| Rank trajectory | 4 Step 4 |
| Missing fields / `num` / `mean` | 1 Step 5 |
| Empty and tiny windows | 5 Step 3 (`aggregate` early return); 4 Step 3 (`best_worst` cap) |
| `insights` rendering + units + labels | 6 |
| Pillar-scale trap | 6 Step 4; audited 6 Step 6 |
| `PROMPT_TEMPLATE` | 7 Step 2 |
| `claude -p` invocation table | 7 Step 5; proven 7 Step 8 |
| Known gap: no positional data | Stated in `support_block` (7 Step 3) and both templates |
| Cuts (YAGNI) | Honored: no `correlations`, no `since`, no `_meta`, no `--delay`, no SDK, no `src/` |
| Verification 1–11 | 2 Steps 5–7 (1); 4 Step 5 + 10 Step 2 (2); 4 Step 6 (3); 3 Step 5 (4); 5 Step 6 (5); 5 Step 7 (6); 1 Step 8 (7); 6 Step 6 + 7 Step 7 (8); 7 Step 9 (9); 5 Step 8 (10); 5 Step 9 (11) |
| Known gaps 1–4 (the brief's) | "Resolved gaps": 1 → 7 Step 4; 2 → 6 Step 3; 3 → 7 Steps 3–4; 4 → 1 Step 7 |

No gaps found. Two spec statements are deliberately not implemented, both documented under "Spec deviations": the 200-shuffle band and the filter-before-slice ordering. One spec string is altered: the hardcoded "This player's aim percentile is high; do not recommend aim training" in `PROMPT_TEMPLATE`, replaced by a derived strongest-pillar line, because it is false for Eric (aim 34).

**2. Placeholder scan.** No "TBD", no "handle edge cases", no "similar to Task N", no reference to an undefined function. Every code step is complete code. Task 8's README and Task 11's two no-data reports are prose deliverables with their required contents enumerated rather than pre-written — that is content, not a placeholder, and the checks that follow them are concrete.

**3. Type consistency.** Checked across tasks: `peer_benchmarks(lobbies, me_id, teammate_ids)` is called with exactly that signature in `aggregate`; `cache_paths` returns the 2-tuple used in both `cmd_fetch` and `load_cache`; `_leaf` returns `{"value", "unit"}` and every consumer reads `["value"]`; `recent_block` writes `"mean"` while `_leaf` writes `"value"` — the renderer reads `["mean"]` from `recent.means` and `["value"]` everywhere else, matching the spec's `{"value"|"mean", "unit"}`; `_peer_value` and `recent_block` both rate-normalize `COUNT_FIELDS` by `rounds_count`, so `you` and `p50` are the same quantity; `unit_for("traded_death_opportunity_rate")` returns `"pct"` and the field is stored as a 0–100 number in `normalize_row`, so the renderer's `%` is correct; `changed_block` returns `fields`/`bands`/`summary` and the renderer reads exactly those. `LABELS` covers every entry in `PEER_FIELDS`.

---

## Review findings (Task 9 Step 3)

Five reviewers ran in parallel, each with one lens. Every finding below was
reproduced or refuted by me personally before any code changed — a reviewer's
reproduction command was never taken on trust. Ordered by lens.

Column meanings: **Reproduced** is whether I made the wrong output appear myself.
**Decision** is what shipped.

### Lens: the trap table

| # | Finding | Reproduced | Decision |
|---|---|---|---|
| T1 | `finished_at` was trusted to be an ISO string. A non-string (`null`, a number) crashed the window sort with `TypeError`; `"01-08-2026 03:12:38"` (DD-MM-YYYY, the same instant) is truthy and sortable but sorts lexically before every ISO string, so the newest match silently fell out of the window. | yes — traceback for the first, silent window corruption for the second | fix (8db1e63): `parse_ts` validates and returns the original string or `None`; unusable timestamps are dropped with a warning naming "missing, malformed, or in the future" |
| T2 | `match["stats"][0]` was indexed without checking that `stats` is a non-empty list of mappings. A match with `"stats": []` or `"stats": null` crashed. | yes — `IndexError` / `TypeError` | fix (8db1e63): `first_stats_row` returns `None`; those matches are counted in `window.skipped` and the count is printed |
| T3 | Per-map means were gated on the row count, not on how many rows actually had the field, so a map with 7 matches and 1 non-null ADR printed a 1-sample mean as a 7-match average. | yes | fix (77bb739): each mean carries `n_rating`/`n_adr` and the renderer prints "fewer matches than the count shown" |
| T4 | Outcome-linked stats (survival %, K/D, traded-death rate, tradeable-death share, unthrown-on-death) filtered the **peer** side to winners but not the player's own side, comparing the player's all-matches value against winners-only medians. The smoking gun: `percentile: 41.2` sitting beside `your_rank_in_lobby: "1/9"` in one object. | yes — the two keys disagree in the shipped `insights.json` | fix (05c4c83): the win filter applies to both operands; rows are marked `*`, the footnote names the won-lobby count, and the row is omitted entirely below `MIN_MY_WON_LOBBIES = 2` |
| T5 | Round scores were rendered from the raw team fields, so a 13-11 win printed as 11-13. | yes | fix (05c4c83): `round_score` orients on `initial_team_number` and returns `None` when orientation is unrecoverable |
| T6 | The support block asserted "dead fields (always 0 for every player): shots_hit_foe_head, flash_assist". True for the profile the tool was built against; `flash_assist` is nonzero in 29/100 of Eric's matches, 14/100 of Ben's, 35/100 of Taylan's. A false premise in the block every confidence claim is grounded in. | yes — counted across all cached profiles | fix (05c4c83): counted per profile in `aggregate` and rendered adaptively ("0 in all 28 matches" vs "nonzero in 8 of 22 matches") |
| T7 | Rate fields whose per-match value is a ratio were averaged per match only; a short blowout counted as much as a long loss, and the printed deaths total let a model derive a kills figure 56 short of the truth. | yes — 487/1.39 = 350 vs 406 deaths printed | fix (a84476c): `POOLABLE_DENOM` pools over a **verified** denominator (only `kd_ratio` and `rounds_survived_percentage` qualify) and both values are printed with instructions to cite one |
| T8 | Leetify sends `0` rather than omitting a stat it did not compute, so fake zeros entered means. | yes | fix (a84476c): excluded where the companion counter proves the zero is not real |
| T9 | `rolling_block` would read a renamed rolling field as `None` and silently omit the entry block. | **latent, not shipping** — `rolling_block` never reads `flashbang_thrown`, the only field the rename table covers | dismissed as a live bug; `check_rolling_names` added anyway (f996674) so a future rename prints which field vanished instead of silently dropping the block |

### Lens: failure modes

| # | Finding | Reproduced | Decision |
|---|---|---|---|
| F1–F3 | Malformed-cache crashes (see T1, T2). | yes, all six mutated caches | fixed; all six now exit 0 with a warning |
| F4 | See T4 — the same defect found independently from the failure lens. | yes | fixed |
| F7 | A `finished_at` in the future sorted to the top of the window. | yes | fix (8db1e63): rejected by `parse_ts` |
| F8 | A window of matches all missing `stats` produced an empty-window traceback rather than the no-data path. | yes | fix (f996674): `--allow-empty` reaches the `NO MATCH DATA` branch |
| F11 | `insights` printed a generic error for a missing insights file. | yes | fix (f996674): insights-specific messages |

### Lens: prompt integrity

Read as the model would read it. All 18 findings; the numbers a model would
write are the failure output.

| # | Finding | Reproduced | Decision |
|---|---|---|---|
| P2 | A **hard rule** licensed "a benchmarked gap exists in tradeable-death share" for a stat the peer table puts at the 59th percentile — above the median. A false premise inside the ruleset. | yes, in the rendered prompt | fix (e2f2a23): conditioned — "only where the peer table puts it below the median" |
| P3 | The short template had none of the report template's anti-fabrication rules, so a fabricated p-value broke no rule. | yes | fix (e2f2a23): the ban plus "every number you write must appear in the data block" added |
| P1 | A bare `0.8` between a `16` and a `95%` reads as a probability. | yes | fix (e2f2a23): unit-labelled as a count of stats, explicitly not a probability or p-value |
| P15 | "Cleared the noise band (these are the ONLY real trends)" asserted flatly one line above the hedge calling the same result null. | yes | fix (e2f2a23): becomes "Outside the noise band, but NOT established as a trend" when the multiple-comparisons warning fires |
| P6/P7 | The peer "you" column is a different sample from the match window (flashes 0.000/round vs 0.013/round) and five rows are winners-only; neither was stated. | yes | fix (e2f2a23): sample disclaimer plus `*` marks and a footnote |
| P8/P13 | Polarity was missing from the peer table and from BEST/WORST — where preaim is *better* in the worst matches, inverting the obvious reading. | yes | fix (e2f2a23): `(lower better)` in the table, a player-first scoreline note, and a data-driven NOTE when the inversion is present |
| P5 | `-86.8%` on flashes had no absolute counts. | yes | fix (e2f2a23): "in absolute terms 7 -> 1 over 284 and 308 rounds" |
| P10 | The STRENGTH requirement was unsatisfiable three ways: the strength must come from the pillars, no pillar has a peer-table row, yet WHAT demanded a peer benchmark and DO demanded practice for stats the same block forbids practising. | yes — no resolution existed that broke no rule | fix (edd70d3): the pillar percentile is named as its own benchmark, and the strength's action is a live-match instruction, not a drill |
| P4 | R21 (name a success criterion) and R54 (every number must appear in the data block) are mutually unsatisfiable — a target is necessarily a new number. | yes | fix (edd70d3): carved out as a target rather than a measurement, anchored to the stat's own value or peer median |
| P11 | WHY mandated "a concrete round situation" the same prompt says is unknowable. | yes | fix (edd70d3): asks for the likely mechanism, hedged |
| P14 | A map recommendation was mandated from 3–7 match samples with no band. | yes | fix (edd70d3): per-map block states no band is computed; the template ranks maps as a preference and says the differences are not established |
| P16 | `CT aggression 37.6%` is `ct_opening_aggression_success_rate` — a success rate rendered as a frequency, which invites "you are too passive". | yes — the API field name proves it | fix (edd70d3): relabelled "opening-aggression success rate" with a note that nothing here measures how often the actions were taken |
| P17 | Pillar rating deltas had no scale anchor, so `opening +0.009` read as above average. | yes | fix (edd70d3): anchored to the noise band this window measured (±0.034), which it is inside |
| P18 | The fabrication ban listed tokens, not quantities: "roughly 3 in 10 of these deaths" broke no rule as written. | yes | fix (edd70d3): the ban now covers the quantity however phrased, with examples |
| P9/P12 | Trade rates were labelled as the player's own. | yes | fix (earlier): the chain is split into YOUR positioning vs THEIR duels, and both Leetify percentages are labelled un-reconcilable |

### Lens: adversarial numeric check

| # | Finding | Reproduced | Decision |
|---|---|---|---|
| N1 | Pooled trade-kill percentage (53.01%) disagreed with the raw counters (47.66%). | yes — and investigating showed **both** were wrong: the API's percentage fields are `succeed/attempts`, and neither counter reproduces them consistently (49/100 and 62/100 match at best) | fix (a84476c): pooling restricted to `POOLABLE_DENOM`, the two verified-exact ratios. The trade percentages are **deliberately not pooled** — their true denominator is unknown and any pooled figure would be invented. Labelled "do not recompute or reconcile" |
| N2 | `traded_death_opportunity_rate` half-window means appeared inconsistent with the whole-window value. | **no — my own check was wrong.** It excluded 0-opportunity rows, which are real zeros for that rate. Corrected filter gives 36.7568 → 34.8416, delta −1.9151, matching the code and the reviewer's independent figure exactly | dismissed; no code change |
| N3 | All other recomputed quantities (means, trade chain, hs_pct, per-map counts, rank delta, peer medians) agree to the 4th decimal. | n/a | no change |

### Dismissed, with reasons

- **T9** — real defect, not a live one: `rolling_block` never reads any field in the rename table. A guard was added rather than a fix, so a future rename cannot regress silently.
- **N2** — my verification filter was wrong, not the code. Documented above because the wrong number was mine.
- **Pooled trade percentages** — cannot be computed honestly. The API does not publish the denominator and no counter reproduces the published rate, so the tool omits the pooled figure instead of inventing one. This is the "never emit a confidently wrong number" rule choosing omission.
