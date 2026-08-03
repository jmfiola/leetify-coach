# leetify-coach — Design

A CLI that pulls CS2 stats from Leetify's public API, flattens them into a
dataset, and turns that dataset into AI coaching observations.

API investigation is complete — see [NOTES.md](../../../NOTES.md) for endpoints
and schemas.

> **This is the design as specified, not a description of the shipped tool.** It
> is kept for the reasoning behind each guard — the traps, the cuts, and why a
> number is omitted rather than rendered. Where the implementation departed from
> it, the code carries the reason at the point of departure and
> [README.md](../../../README.md) describes current behaviour. Concretely: the
> module is ~2,950 lines rather than ~400; `rank` emits `first_rated` (the
> trajectory spans all rated Premier matches, not the window) plus `window_delta`;
> `trade_chain` carries six counters, not four; `PLAYER_CONTROLLED` bans only
> `traded_deaths_success_percentage`, since trade kills turned out to be the
> player's own duel; and the rank band and pillar-strength lines are derived at
> runtime rather than hardcoded as they appear in the templates below. Verification
> steps 1–11 below ARE current and runnable.

## Goals

- Three commands: `fetch`, `stats`, `insights`.
- One module, one runtime dependency, files on disk. No database, no web UI, no
  framework.
- Never crash on a missing field or an unreachable API.
- **Never emit a confidently wrong number.** A crash is recoverable; a
  plausible-looking wrong stat becomes wrong coaching. Where a number cannot be
  trusted, omit it rather than render it.

## Non-goals

- No pagination or backfill. The API caps at 100 matches and silently ignores
  `limit`/`offset`/`page`.
- No per-stat career history. It does not exist in the API.
- No test suite. Verification is a manual run, specified at the end.

## Data traps

Each of these produced a wrong number during investigation. They are the reason
several guards below exist.

| # | Trap | Consequence if missed |
|---|---|---|
| 1 | `/v3/profile` `stats` is a **~30-match rolling window**, not lifetime (best fit N=30 at 1.38% error vs N=100 at 19.35%; `winrate` 0.4643 = exactly 13/28) | Sending it as "career" alongside a 30-match "recent" block ships the same matches twice under two labels |
| 2 | `accuracy_head` is headshot accuracy **per shot** (10.6%), not HS% of kills (`total_hs_kills/total_kills` = 27.2%) | Off by 2.6×; "10.6% HS" makes a model prescribe headshot-only DM |
| 3 | `shots_hit_foe_head` is **0 for every player, always** (400 rows, 4 profiles). `flash_assist` is 0 only for `cob` — it is nonzero in 35/29/14 of 100 matches on the three other profiles, so it is a real field, not a dead one | A dead-field zero reads as a real weakness; treating a live field as dead silently drops a stat |
| 4 | Field names are inconsistently pluralized and transposed — see below | A wrong key returns `None` silently and the field vanishes |
| 5 | CT/T rating gap is **not significant** (mean diff +0.0055, sd 0.1065, 95% CI [−0.0153, +0.0264]) | A labeled "side split" yields a confident fictional observation |
| 6 | `traded_deaths_success_percentage`'s denominator is **attempts** — not deaths, and not opportunities either (400/400 rows at the API's 4dp; `succeed/opportunities` fits only 290/400) | Read as a share of deaths it overstates the rate 2.9×; read as a share of opportunities it is close enough to pass a small-sample check and still wrong |
| 7 | `utility_on_death_avg` **rises in matches the player wins** | Framed as "biggest weakness" it prescribes the wrong drill |

### Trap 4: the name traps, in full

```
per-match:   counter_strafing_shots_good_ratio     rolling:  counter_strafing_good_shots_ratio
per-match:   reaction_time (seconds)               rolling:  reaction_time_ms
traded_death_opportunities   (singular)            traded_deaths_succeed   (plural)
traded_death_attempts        (singular)            traded_deaths_success_percentage (plural)
```

`num()` cannot catch a typo'd key — a missing field and a null field look
identical through it. So `stats` asserts at startup that **every field name it
reads exists in at least one cached match**, and raises naming the field
otherwise. A field that is present-but-null everywhere is legitimate and handled
by `mean() -> None`.

### Trap 6: the trade chain

| step | count | share | attributable to |
|---|---|---|---|
| `total_deaths` | 1038 | — | — |
| `traded_death_opportunities` | 358 | 34.5% of deaths | **the player's positioning** |
| `traded_death_attempts` | 323 | 90.2% of opportunities | teammates showing up |
| `traded_deaths_succeed` | 153 | 47.4% of attempts | teammates' aim |

Only the first row is actionable for the player. So `insights.json` carries all
four counts plus a derived `traded_death_opportunity_rate`
(`opportunities / deaths`), and the prompt is told which rows are the player's.

**It is an upper bound, not a measurement.** Deaths as last-man-alive, in a
clutch, or on a save are untradeable *by construction*. With no round timeline,
the tool cannot separate "died without support" from "reached a 1v3." So the
field is annotated `"upper_bound_on_positioning": true` and the prompt must
phrase it as a bound.

## Layout

```
leetify-coach/
├── pyproject.toml
├── README.md
├── NOTES.md
├── leetify_coach.py              # the whole tool, ~400 lines
├── insights.json                 # output of `stats`, input to `insights`
└── cache/
    ├── profile_<steam64>.json
    ├── matches_<steam64>.json
    └── match_<uuid>.json          # one per peer lobby
```

One flat module, not a package. Aggregation functions stay pure (dicts in, dicts
out) so they can be exercised from a REPL against the cache.

**Cache files are the bare response body** so `jq '.[0].map_name'` works. Data
age comes from file mtime. Truncation is prevented by an **atomic write**:
`json.dump` to `<path>.tmp` then `os.replace`. Applies to `insights.json` too.

**Cache files are keyed to the steam64 id in the filename.** Without this,
`fetch` then `fetch --steam64-id B` makes zero requests and reports A's numbers
as B's; worse, a partial cache yields profile=A + matches=B. `stats` refuses to
run if the two files' ids disagree.

```toml
[project]
name = "leetify-coach"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["httpx>=0.28"]

[project.scripts]
leetify = "leetify_coach:main"

[build-system]                    # mandatory
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
only-include = ["leetify_coach.py"]
```

`[build-system]` is **required** — without it uv treats the project as virtual
and never materializes `[project.scripts]`, failing with
``error: Failed to spawn: `leetify` ``.

Dependencies: `httpx` at runtime, `hatchling` at build time, and **the `claude`
CLI on `PATH` for `leetify insights` only**. There is no code path that produces
observations without it; `--dry-run` prints the prompt for a human, it is not a
fallback.

## `leetify fetch`

Requests, each 1s apart, each skipped if its cache file exists:

1. `GET /v3/profile?steam64_id=<id>` → `cache/profile_<id>.json`
2. `GET /v3/profile/matches?steam64_id=<id>` → `cache/matches_<id>.json`
3. `GET /v2/matches/{id}` × 8 → `cache/match_<uuid>.json`

`BASE_URL = "https://api-public.cs-prod.leetify.com"`, header
`User-Agent: leetify-coach/0.1`. Skip-on-cache-hit is the real politeness
mechanism — a repeat `fetch` makes zero requests. `--force` refetches. The delay
is slept only between requests actually made.

Nothing is written unless the response validated, so a failed fetch cannot
poison a later `stats`.

### Peer benchmarks — the load-bearing part

`/v2/matches/{id}` returns all 66 fields for the other **9 players in the same
lobby** — same rank, same map pool, same patch. This is the only benchmark source
that exists.

Without it the model gets `preaim 10.4°` and must decide unaided whether that is
good. From the one cached lobby:

| stat | you | peer median | your rank |
|---|---|---|---|
| `preaim` | 8.54° | 16.05° | 2/10 |
| `spray_accuracy` | 80% | 37% | 1/10 |
| `accuracy_head` | 9.09% | 14.89% | 8/10 |
| `flashbang_thrown` | 0 | 2 | **9/10** |
| `utility_on_death_avg` | $500 | $286 | 8/10 |

A model guessing "pros are ~3°" writes a crosshair-placement observation — the
exact generic failure this tool exists to avoid.

Sampling: the 8 most recent Premier matches in the window. `--peers N` (default
8, 0 disables). Cached forever.

**Exclude the 5 `recent_teammates`** — they appear in 35–74 of 100 matches.
Benchmarking against the same four people is not an independent reference class.

**Three guards against blowout distortion.** The cached lobby was 13-0, which
poisons every outcome-linked stat:

- All five losers survived **0%** of rounds, so the peer median for
  `rounds_survived_percentage` was 0.00.
- Losing-team opportunity rates were crushed to 0–23% (13 deaths each) against
  34.7% for winners — the pooled median is a *loss artifact*.

So:

1. Sample 8 lobbies, not 1.
2. For outcome-linked stats (`rounds_survived_percentage`, `kd_ratio`,
   `utility_on_death_avg`, `traded_death_opportunity_rate`,
   `traded_deaths_success_percentage`), compute medians **only over peers whose
   team won**. Emit `n_peers_winning`.
3. Skip a stat entirely if fewer than 4 lobbies contributed a usable value, and
   for ratio stats if the **denominator** sums under `MIN_PEER_DENOM`. Emit
   `n_lobbies` and `n_denom` so the omission is visible.

Better to omit a benchmark than to hand the model a median of zero. This also
means the peer table is the *only* benchmark source and the prompt forbids
good/bad claims about unbenchmarked stats.

### Error handling

| Condition | Handling |
|---|---|
| Non-2xx | Body is **plain text** (`Not Found`, `Internal Server Error`). Read as text, surface verbatim with the status. Never `json.loads()` it. |
| HTTP 200 with `{"error": ...}` | A missing identifier returns 200 with an error key. Check `isinstance(data, dict) and "error" in data` — the matches endpoint returns a **list**, so a bare `.get()` raises `AttributeError`. |
| Wrong top-level type | Assert `dict` for profile, `list` for matches. |
| Timeout / connection refused | One-line message, exit 1, no traceback. `httpx.Timeout(10.0, connect=5.0)`. |
| Bogus match UUID | Returns **500**, not 404. Treated as any other non-2xx. |
| `privacy_mode != "public"` | Warn, continue only if the match array is non-empty. |
| A peer lobby fails | Warn, skip it, continue. Benchmarks degrade; they never block `fetch`. |

No rate-limit headers exist (`x-powered-by: express` and nothing else), so a
fixed delay is the only option. A 429 mid-fetch leaves successful files cached
and exits 1; the next run retries only what is missing.

## `leetify stats`

Reads the cache, never the network. Writes `insights.json` atomically.

### 1. Premier-only filter

`rank_type` 11 = Premier, 12 = Competitive (a different 0–9 scale). The 100
matches are 73/27 and the modes are not comparable: mean rating **+0.0293 vs
−0.0011**. Pooling corrupts per-map figures specifically — `de_cache`'s 20
matches are 8 Premier + 12 Competitive, and `de_vertigo`'s 7 are 100%
Competitive.

Filter to `rank_type == 11` before anything else; report the excluded count.

### 2. Normalize on ingest

The same stat is scaled differently **per endpoint**, so the table is keyed by
endpoint, not by bare field name:

| field | per-match | rolling block |
|---|---|---|
| `accuracy_head` | 0.0909 | 10.73 |
| `spray_accuracy` | 0.80 | 39.82 |
| `counter_strafing_shots_good_ratio` | 0.886 | 86.90 |
| `trade_kills_success_percentage` | 0.488 | 51.67 |
| `traded_deaths_success_percentage` | 0.447 | 46.25 |

A single name-keyed table applied to both turns rolling `spray_accuracy` into
3982%. Note the two `*_percentage` fields ship as **fractions** despite their
names — unnormalized, the model sees `counter-strafing 0.89%` next to `86.9%`
and writes a confident observation about total mechanical collapse.

One table, keyed by API name, carrying canonical name + unit + scale together —
the rename and the rescale are the same operation and splitting them across tables
lets `accuracy_head`/`head_accuracy_pct` and `dpr`/`adr` drift apart:

```python
MATCH_FIELDS = {   # api name -> (canonical name, unit, scale)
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
COUNT_FIELDS = [   # summed and divided by rounds, never averaged per match
    "flashbang_thrown", "he_thrown", "molotov_thrown", "smoke_thrown",
]
ROLLING_RENAMES = {                         # trap 4
    "counter_strafing_good_shots_ratio": "counter_strafing_shots_good_ratio",
    "reaction_time_ms": "reaction_time",
}
```

Rolling values arrive already in canonical units (percent, ms), so that block
needs renames only, never scaling.

**The tables must be total over `COACHING_FIELDS`.** At startup, assert every
coaching field is a canonical name in `MATCH_FIELDS`, or appears in
`COUNT_FIELDS`, or is derived (`traded_death_opportunity_rate`); raise otherwise.
The failure mode here is silence, so it needs a loud guard.

### 3. Window

The raw array is **newest-first**. Do not rely on it: sort ascending by
`finished_at` and take `[-N:]`, so `window[0]` is oldest. Assuming API order and
writing `matches[:30]` silently gets the **oldest** 30 (preaim 10.60, reaction
661ms) — plausible numbers, ~50ms wrong, caught by nothing.

`--last N`, default 30, rejected if `< 1`, clamped to available count.
`matches[-0:]` is `matches[:]`, so `--last 0` would silently return all 100 under
a header reading "RECENT 0".

Sort with `key=lambda m: m.get("finished_at") or ""` — it is the one field never
passed through `num()`, and a null raises `TypeError`. Matches with no timestamp
are dropped with a warning.

### 4. Derive outcome

Use `profile.recent_matches[].outcome` directly, joined on match id. Verified:
id sets intersect 100/100, and the field agrees with the `initial_team_number` +
`team_scores[]` derivation on 100/100 matches (46 W / 51 L / 3 T). Three-outcome
handling comes free because the API already says `"tie"`.

Unresolvable outcomes count as `unknown` so the record always sums to the window
size.

### 5. Aggregate

```
generated_at, data_fetched_at
window   { size, start, end, skipped, excluded_non_premier }
rolling  { pillars_percentile{aim,positioning,utility},
           pillars_delta{clutch,opening,ct_leetify,t_leetify, significant:false},
           opening{ct_duel_pct,t_duel_pct,ct_aggression_pct,t_aggression_pct},
           flashbang_hit_foe_per_flashbang,
           note: "Leetify-computed over ~30 recent matches" }
career   { total_matches, first_match_date }        # the only true career data
rank     { current, peak, first_in_window, delta, rated_matches }
recent   { record{wins,losses,ties,unknown},
           means{ COACHING_FIELDS: {mean, n, unit} },
           hs_pct, trade_chain{deaths,opportunities,attempts,succeed},
           dropped_fields[] }
changed  { only fields outside the noise band }
per_map  { map: {matches, mean_rating, mean_adr, record} }   # >=3, Premier
per_map_excluded { map: matches }
peers    { source, n_players, n_lobbies, n_peers_winning,
           <stat>: {you, p50, your_rank_in_lobby, percentile, n_lobbies, n_denom} }
best[2] / worst[2] { id, map, date, leetify_rating, round_score,
                     explaining_stats{<field>: {value, unit}} }
```

Every numeric leaf is `{"value"|"mean", "unit"}` where unit is one of `pct`,
`ms`, `deg`, `usd`, `adr`, `delta`, `per_round`, or `null`. Timestamps are
ISO-8601 UTC with `Z`, no sub-second precision. `insights.json` uses `adr`, never
`dpr` — the API name invites reading it as deaths-per-round.

```python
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
PLAYER_CONTROLLED = {                       # false = depends on teammates
    "traded_deaths_success_percentage": False,
    "trade_kills_success_percentage":   False,
}
MIN_MAP_MATCHES = 3
MIN_PEER_DENOM  = 20
```

Excluded deliberately: `ct_leetify_rating`/`t_leetify_rating` (r=0.71 with
`leetify_rating`, and trap 5); `rounds_survived_percentage` as a coaching field
(**r=+0.84 with `kd_ratio`** — same axis twice, though it stays available for
peer comparison); `he_foes_damage_avg` (nonzero in 43/100, CV 190%).

**Rates are per round, not per match.** `rounds_count` ranges 9–30, so an
unweighted per-match mean lets a 9-round blowout count as much as a 30-round
overtime.

**Two fields carry mandatory annotations**, because both partly measure playing
*well* and read as weaknesses at face value:

- `utility_on_death_avg` → `(rises in matches you win)`. Measured: +0.51 with
  rounds survived, +0.44 with K/D, +0.39 with winning, but **−0.20 with utility
  actually thrown**. So the real issue is volume never bought, not hoarding —
  different diagnosis, different drill.
- `traded_death_opportunity_rate` → `(upper bound; clutches are untradeable by
  construction)`.

These are fixed conclusions from the investigation, hardcoded as strings. The
tool does **not** recompute correlations — see Cut list.

#### `changed` — trends, gated by a noise band

Permutation-testing a 15-vs-15 split of the real last-30 window (20,000
reshuffles) gives **1 of 10 fields at p<0.05, which is exactly what chance
gives**, and it does not survive correction for 10 tests. The observed
`leetify_rating` delta was *smaller* than the typical reshuffled delta. A naive
trend block prints that and the model writes "your form is slipping."

So:

1. Compute a ±95% permutation band per field (200 shuffles over 30 numbers).
2. **Omit both half-means entirely for in-band fields.** If the model can see two
   numbers it will compare them regardless of any warning label.
3. For surviving fields emit `delta`, `band`, `pct_change`, `lower_is_better`,
   and `direction` ∈ `better`/`worse` — never a bare sign. `preaim +0.6°` and
   `kd_ratio +0.6` are opposite in meaning and polarity is not derivable from the
   data.
4. Emit `summary: "14 of 15 tracked stats are flat over this window."` That is
   itself useful coaching — it says stable player — and it is the honest read.

Halves are `window[:N//2]` and `window[N//2:]`, each entry carrying `n_first` and
`n_second`. The whole block is omitted when either half has under 3 matches,
otherwise a 1-vs-3 comparison is emitted with the same authority as 15-vs-15.

**The real trend is the rank trajectory:** 8231 → 12262, **+4031 elo over 56
rated Premier games**, peak 13843. That is an effect size, unlike any of the
above. From `recent_matches[].rank`; the 17 Premier matches with `rank: 0`
(placement/unrated) must be excluded or the delta is nonsense.

#### Missing fields

One safe getter, `num(d, key) → float | None` for missing, null, or non-numeric.
Never `0` — a fake zero drags an average toward a wrong conclusion.

**`mean()` returns `None` on an empty list**, it does not divide. Without this, a
field null across the whole window raises `ZeroDivisionError`, and so does a
field null across only the *older* half (plausible: newer stats don't exist on
older matches). The guard lives in the one `mean()` helper, not at call sites.

Dropped fields are listed in `recent.dropped_fields` and render as `<label> n/a`
— never silently omitted.

The player's row is `match["stats"][0]` **guarded by `if match.get("stats")`**.
It is length 1 across all 100 cached matches, but an empty list is an
`IndexError` and that is the shape a private profile most plausibly returns.
Malformed matches are skipped, counted in `window.skipped`, warned about once.

#### Empty and tiny windows

An empty match array has **five independent** failure points, all verified:
`window[0]["finished_at"]` → `IndexError`; `recent.means` → `StatisticsError`;
`changed` → `StatisticsError`; `best`/`worst` and `per_map` silently empty. One
guard is not enough.

So: if the window is empty, write `insights.json` with `window.size: 0` and no
`recent`/`changed`/`per_map`/`best`/`worst` keys, print "no matches in window",
exit 1. The renderer skips absent blocks.

A window of 1 makes `N//2 == 0` and raises. `best`/`worst` are capped at
`min(2, N//2)` so they can never share a match — at N=3 an uncapped best[3] and
worst[3] return all 3 in both, presenting one match as both the best and worst
game of the period. `worst` sorts **ascending** so the true worst is first.

Missing cache file → exit 1, "run `leetify fetch` first". Present but unparseable
or wrong top-level type → exit 1, "cache file <path> is unreadable; run
`leetify fetch --force`".

All datetimes use `datetime.now(UTC)`. `fromisoformat` handles `Z` on 3.11+, but
mixing an aware parsed timestamp with a naive `now()` raises `TypeError`, and
`utcnow()` is deprecated on 3.14.

Flags: `--last N`, `--cache-dir PATH`, `--out PATH` (default `./insights.json`),
`--steam64-id ID`.

## `leetify insights`

Renders `insights.json` to text, sends it to `claude -p`, prints the response.

Rendering: `pct` 1dp + `%`; `ms` 0dp + `ms`; `deg` 2dp + `°`; `usd` 0dp with `$`;
`adr` 1dp; `delta` **3dp with an explicit sign** (without the sign the model
cannot tell above-average from below); ratios 2dp. Labels come from one `LABELS`
dict — display names differ from field names (`reaction` vs `reaction_time`).
`(n=K)` appears only when `K != window.size`.

**The pillar-scale trap.** The pillars are on two incompatible scales, and unit
labels do not save you — `opening 0.01` has no unit, which is exactly the trap. A
model shown `aim 81.06  positioning 62.17  utility 12.26  clutch 0.13
opening 0.01` will rank them and conclude opening is the worst attribute by
1000×. It is not: opening duel success is 45.7% CT / 44.0% T. So the two families
render as separate labeled blocks with their scales stated.

### Rendered prompt

Every number below was computed from the cache at the time of writing, but this
block is **no longer the renderer's acceptance criterion** — the guards added
since changed roughly a dozen of these figures, all in the direction of the
corrections documented in NOTES.md. The trade chain shown here is the 100-match
one under a 28-match heading; the peer table predates teammate exclusion and the
`*` marks; scores are now player-first. `uv run leetify insights --dry-run` is
the current output, and `/tmp/pins/verify.py`'s 20 pinned numbers are what a
change is checked against. Read this block for the SHAPE, not the values.

```
=== YOU ===
Premier 12,262 (peak 13,843) — +4,031 over the last 56 rated games
1,173 matches since 2020-09. No per-stat career data exists in the API.

=== SKILL PILLARS (percentile 0-100 vs players near your rank, higher better) ===
aim 81  positioning 62  utility 12

=== SKILL PILLARS (signed rating delta, 0.000 = average) ===
clutch +0.132  opening +0.010  (CT +0.025 / T +0.014 — not distinguishable, n=30)

=== LAST 28 PREMIER MATCHES (2026-07-17 -> 2026-08-01, 592 rounds, 12W-14L-2T) ===
(2 Competitive matches excluded — different rank scale)
rating   +0.025
aim      preaim 9.80° (lower better)   reaction 611ms (lower better)
         head-acc 11.0%   HS% of kills 27.3%   spray 38.1%   counter-strafe 86.7%
frags    K/D 1.39   ADR 81.7
utility  flashes 0.014/round   HE 0.100/round   molotov 0.014/round   smokes 0.211/round
         unthrown-on-death $357 (lower better; rises in matches you win)
trading  of 1,038 deaths, 358 were tradeable (34.5%) <- YOUR positioning
         of those 358, teammates attempted 323 (90.2%) and won 153 (42.7%) <- THEIR duels
         (34.5% is an upper bound: clutch and last-man deaths are untradeable by construction)
         trade kills 51.4%
entry    CT opening duels 45.7%   T opening duels 44.0%
         CT aggression 37.6%   T aggression 40.8%   (rolling ~30, Leetify-computed)

=== VS PEERS IN YOUR OWN LOBBIES (72 players, 8 Premier matches, teammates excluded) ===
                     you    peer p50   your percentile
preaim              9.86°     15.60°        82nd
reaction            612ms      637ms        71st
spray               41.2%      37.7%        58th
flashes/round       0.023      0.110         4th
HE/round            0.100      0.190       12th
unthrown-on-death    $353       $358       50th
(omitted for insufficient peer data: tradeable-death share, survival %)

=== WHAT CHANGED (only stats outside the 95% noise band) ===
14 of 15 tracked stats are flat over this window.
reaction 592ms -> 651ms (worse, +10.0%, band +/-54ms)

=== PER-MAP, PREMIER, >=3 MATCHES ===
de_nuke     7   rating +0.044   ADR 88.5   4W-3L
de_ancient  7   rating +0.035   ADR 80.8   2W-4L-1T
de_anubis   4   rating +0.009   ADR 84.8   3W-1L
de_cache    4   rating -0.022   ADR 68.5   0W-3L-1T
de_inferno  3   rating +0.027   ADR 82.1   1W-2L
(excluded <3 matches: mirage 2, dust2 1)

=== BEST / WORST RECENT ===
best   de_nuke    2026-07-21  +0.136  13-5   K/D 3.57  ADR 126  preaim 10.1°  unthrown $243
best   de_ancient 2026-07-19  +0.098  13-1   K/D 1.56  ADR 78   preaim 10.6°  unthrown $378
worst  de_ancient 2026-07-26  -0.071  13-11  K/D 0.71  ADR 65   preaim 8.8°   unthrown $252
worst  de_cache   2026-08-01  -0.045  13-10  K/D 0.75  ADR 73   preaim 8.3°   unthrown $280
```

Note `preaim` is *lower* in both worst matches (8.8°, 8.3°) than in both best
ones (10.1°, 10.6°) — crosshair placement does not explain bad games here, which
is what `explaining_stats` exists to expose and why the model is told not to
infer causes the data doesn't support.

The `(omitted for insufficient peer data: ...)` line is required. A silently
missing benchmark row is indistinguishable from a stat nobody measured.

### The prompt

An instruction like "3–5 observations, each citing a named stat, prioritize the
largest gaps" fails four ways: "citing a stat" is satisfied by restating it;
"largest gaps" is undefined across incompatible scales and resolves to
"smallest-looking number," i.e. the `opening 0.01` artifact; no output schema
means advice regresses to the mean of Reddit; and no rank calibration means
pro-level prescriptions.

`PROMPT_TEMPLATE`, a module-level string:

```
You are a CS2 coach. Below are match statistics for a Premier 12,262 player
(roughly top 5% of the playerbase — a strong ranked player, not a pro).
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
  which role to take, which duels to seek. This player's aim percentile is
  high; do not recommend aim training.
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
```

"Exactly 4" beats "3–5" — a range invites the floor. The banned-words list is the
highest-leverage line: it makes "work on your crosshair placement" literally
unwriteable. The strength requirement breaks the doom-loop and puts the
81st-percentile aim to use instead of leaving it as decoration.

Expected top observation is utility volume: 0.023 flashes/round, **67/100
matches with zero flashbangs**, 81/100 with zero molotovs, and **20 teammates
flashed vs 8 enemies**. That is a large, cheap lever, and it rests on counting
rather than inference — unlike the positioning finding.

### Invocation

```python
argv = ["claude", "-p"] + (["--model", model] if model else [])
subprocess.run(argv, input=prompt, text=True, capture_output=True, timeout=300)
```

Presence checked with `shutil.which("claude")` before the prompt is built.

| Condition | Handling |
|---|---|
| `claude` not on PATH | "claude not found on PATH; use `--dry-run` to print the prompt", exit 1 |
| `TimeoutExpired` | "claude did not respond within 300s", exit 1. Without `timeout=` this hangs forever with no output, since `capture_output` hides even the auth prompt. |
| Non-zero exit | Print stderr **or stdout, whichever is non-empty**. A bad `--model` puts the explanation on **stdout** with empty stderr. |
| Exit 0, empty stdout | Treated as failure — otherwise indistinguishable from success. |
| Prompt under 200 chars | Refuse to invoke; the data is empty and `claude` would return its own "Input must be provided" error for what is a leetify problem. |
| `insights.json` unparseable | Exit 1 with the regenerate hint. |

Flags: `--dry-run`, `--model NAME`, `--insights PATH`.

## Known gap: no positional or round-level data

The API returns **per-match totals only**. `rounds_count`, `rounds_won`,
`rounds_survived`, `total_deaths` are counts; there is no round timeline, no kill
feed, no in-match timestamps, no coordinates. Nothing in `/v3/profile`,
`/v3/profile/matches`, or `/v2/matches/{id}` exposes them.

So **"where you die" is not observable.** Trade-opportunity rate is the closest
proxy, but it is an inference from a count, not a location — and it cannot be
corrected for clutch deaths, because that would require knowing how many
teammates were alive at the moment of death. `rounds_survived` says how *often*
the player lived, never *when* they died.

This is the binding constraint on the tool's most interesting finding, and no
cleverness with the available fields removes it. Hence the prompt rule above.

## Cuts (YAGNI)

| Cut | Why |
|---|---|
| `src/` + 4 modules | ~400 lines. One flat module. |
| `_meta` cache wrapper | Violated "cache raw responses"; truncation detection is what atomic writes are for. |
| Anthropic SDK | `claude -p` needs no API key. Verified. |
| `--delay` tuning | No rate-limit headers to tune against. Module constant. |
| Naive 15v15 `trend` block | 1/10 fields at p<0.05 is chance. Replaced by band-gated `changed` + rank trajectory. |
| `best[3]`/`worst[3]` | → 2+2, capped so they cannot overlap. |
| **A `correlations` block** | The two conclusions correlations were needed for (`utility_on_death_avg` is confounded; survival and K/D are collinear) are **fixed findings**, hardcoded as annotation strings. Recomputing them every run — with pre-registered pairs, bootstrap CIs, and collinearity flags — is a statistics package inside a coaching CLI. Revisit only if a future finding depends on a correlation that changes run to run. |
| **A `since`/report-history block** | Diffing this run against the last is the obvious v2 feature, but it needs a v1 that has run twice. Deferred with the design noted below so it isn't redesigned from scratch. |

**Deferred `since` design, for when v1 exists:** copy `insights.json` to
`cache/history/<generated_at>.json` before overwriting; diff `recent.means`
against the newest history entry; gate each field on the same permutation band as
`changed`; omit the block entirely when zero new matches have arrived (otherwise
a re-run diffs a window against itself and the model narrates a change that
didn't happen); and never judge an experiment on a `PLAYER_CONTROLLED: False`
field.

## Verification

1. `uv run leetify fetch` on the renamed cache → 0 profile/matches requests, 8
   peer requests. Re-run → 0 requests. `--force` → all 10 rewritten.
2. `uv run leetify stats` → spot-check the **last-28 Premier** window against the
   rendered example: preaim ≈ 9.80°, reaction ≈ 611ms, `utility_on_death_avg`
   ≈ 357, `hs_pct` ≈ 27.3, `head_accuracy_pct` ≈ 11.0, K/D ≈ 1.39, ADR ≈ 81.7,
   record 12W-14L-2T over 592 rounds, rank delta +4031. Per-map: nuke 7,
   ancient 7, anubis 4, cache 4, inferno 3; mirage 2 and dust2 1 excluded.
   NOTES.md's 100-match figures (preaim 10.36°, reaction 647ms) reproduce only
   under `--last 100` *before* the Premier filter — do not expect them by default.
3. `--last 100` → per-map is Premier-only: ancient 21, nuke 19 (not 25), anubis
   12, cache **8** (not 20), overpass 5, inferno 3, dust2 3; vertigo and train
   absent entirely.
4. `--last 0`, `-5`, `1`, `500` → all rejected or clamped, none crash, none
   silently widen the window.
5. Trade chain at `--last 100` reproduces exactly: deaths 1038, opportunities
   358, attempts 323, succeed 153, plus the mirror counters `kill_attempts` 464
   and `kill_succeed` 246. `traded_death_opportunity_rate` is 34.5%. If the
   opportunity rate comes out near 42% or 15%, the wrong denominator is wired up.
   There is no `traded_death_rate` field — the success rate is
   `traded_deaths_success_percentage` over **attempts** (43.3% per-match mean,
   47.4% pooled). `153/358` = 42.7% is succeed/*opportunities*, the wrong
   denominator this very step warns about, so do not pin it.
6. Rename `traded_death_opportunities` → `traded_deaths_opportunities` in the
   source → startup raises naming that field, rather than emitting a rate built
   on a zero sum.
7. `peers.traded_deaths_success_percentage` is **absent** with one cached lobby,
   and the omission is listed in the rendered prompt. The reason is the
   outcome-linked gate, not the lobby floor: it reads "outcome-linked: the player
   won only 0 sampled lobby/lobbies (need 2 to compare wins to wins)". The
   unmarked stats are the ones that hit `MIN_PEER_LOBBIES` ("only 1 lobbies
   contributed (need 4)").
8. `uv run leetify insights --dry-run` → prompt matches the rendered example;
   every number carries a unit; pillars are in two separate blocks.
9. `uv run leetify insights` → exactly 4 observations, each with WHAT/WHY/DO, at
   least one about a strength, none containing "work on" or "focus on", none
   basing a recommendation on trade success rate.
10. Truncate `cache/matches_<id>.json` mid-array → exit 1 with the
    unreadable-cache message, no traceback. Delete `preaim` from one match →
    `recent.means.preaim.n` is 27 while `window.size` stays 28; the per-field `n`
    IS the disclosure, so no warning is printed (one per missing field across 16
    fields would bury the ones that matter, like a dropped timestamp). Replace the
    array with `[]` → "no matches in window", exit 1.
11. `fetch --steam64-id <other>` → separate cache files, no blending.
