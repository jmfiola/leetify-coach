# leetify-coach

Turns a Leetify public profile into CS2 coaching observations. It pulls a player's
profile, match list, and a sample of their own recent lobbies from Leetify's public
API, aggregates the matches into a labelled statistics block, and sends that block to
`claude -p` with a prompt built to keep the model inside what the data actually
supports. The design principle throughout is that a missing number is fine and a
confidently wrong number is not: every stat is unit-labelled, every comparison is
against peers from the player's own lobbies, and anything that fails a sample-size or
noise-band guard is omitted with the reason printed rather than quietly dropped.

One flat module, `httpx` as the only runtime dependency. No database, no web UI, no
framework.

## Install

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11+.

```bash
cd leetify-coach
uv sync
```

`leetify insights` additionally needs the `claude` CLI on `PATH`. Each `insights` run
costs **one nested `claude` invocation** — there is no API key and no `anthropic` SDK
in this tool; it shells out to the CLI you are already authenticated with.

## Commands

### `fetch` — download and cache

```bash
uv run leetify fetch --steam64-id 76561198046464062
uv run leetify fetch --steam64-id 76561198046464062 --peers 0      # skip lobby sampling
uv run leetify fetch --steam64-id 76561198046464062 --force        # refetch on a cache hit
```

| Flag | Default | Meaning |
|---|---|---|
| `--steam64-id` | required | the player to fetch |
| `--cache-dir` | `cache` | where the JSON lands |
| `--peers` | `8` | how many of the player's own lobbies to sample for benchmarks; `0` disables |
| `--force` | off | refetch even when the cache already has the file |

Writes `profile_<id>.json`, `matches_<id>.json`, and one `match_<uuid>.json` per
sampled lobby. Requests are spaced by a fixed 1s delay. Every write is atomic (`.tmp`
plus `os.replace`), so an interrupted fetch cannot leave a half-written file that a
later `stats` run would read as truth.

### `stats` — aggregate the cache

```bash
uv run leetify stats
uv run leetify stats --last 100 --out /tmp/i100.json
uv run leetify stats --steam64-id 76561198331750391               # pick one of several cached profiles
```

| Flag | Default | Meaning |
|---|---|---|
| `--last` | `30` | matches to consider for the window |
| `--cache-dir` | `cache` | cache to read |
| `--out` | `insights.json` | where the aggregate goes |
| `--steam64-id` | inferred | required once more than one profile is cached |

With several profiles cached, `stats` refuses to guess and names the candidates. It
never blends two players' caches.

### `insights` — render the prompt and call `claude`

```bash
uv run leetify insights --dry-run                                  # print the prompt, no call
uv run leetify insights                                            # 4 observations to stdout
uv run leetify insights --report --out reports/name-COACHING.md     # long-form Markdown report
uv run leetify insights --discord --out reports/name-COACHING.md    # one Discord message, <2000 chars
```

| Flag | Default | Meaning |
|---|---|---|
| `--insights` | `insights.json` | the aggregate to render |
| `--dry-run` | off | print the prompt and exit; makes no `claude` call |
| `--model` | CLI default | passed through to `claude --model` |
| `--report` | off | long-form written report instead of 4 short observations |
| `--discord` | off | one Discord message, hard-capped at 2,000 characters |
| `--allow-empty` | off | write a no-data report instead of erroring on an empty window |
| `--out` | stdout | write the response here |

Use `--dry-run` freely; it is the only way to inspect exactly what the model sees
without spending a call. `--discord` and `--report` are different formats and are
mutually exclusive.

### The three output formats

They differ in what they are allowed to cite, not just in length.

| | default | `--report` | `--discord` |
|---|---|---|---|
| Length | 4 observations | 3–5 sections, no cap | **under 2,000 chars** |
| Winners-only (`*`) peer rows | may cite, marked | may cite, marked | **banned** |
| Traded-death rate (teammate-dependent) | banned as a recommendation | banned as a recommendation | **banned entirely** |
| Trade kills (the player's own duel) | allowed | allowed | **banned** — its denominator is not printed there |
| Out-of-band stat that is not a trend | may mention as one to watch | may mention as one to watch | **banned** |
| Best/worst map | allowed with the no-band caveat | required, as a preference | **banned**, but the most-played maps may be named as a playtime fact |

`--discord` bans more than the others because a 2,000-character message has no room
for the caveat a number needs, and a stat quoted without its caveat is worse than a
stat omitted. So the short format is restricted to the numbers that need none: an
unmarked peer row or a pillar percentile.

The limit is enforced in code, not just requested in the prompt. If the reply
overshoots, `fit_discord` asks once for a shorter version and then drops whole
trailing lines, printing which ones. It never slices to `text[:2000]` — the
qualifiers live at the ends of sentences ("…though this is an upper bound", "…on
won matches only"), so a mid-sentence cut is exactly how a hedged number becomes a
confidently wrong one. A self-reported character count in the reply is stripped, since
a model asked for a length limit tends to narrate its own compliance.

## Two choices worth knowing about

**The noise band uses 2,000 permutation shuffles at a fixed seed.** At 200 the band for
`reaction_time` lands anywhere in 48.5–64.1ms depending on the seed, which straddles that
field's own observed delta of +54.1ms — so whether the tool reports "your reaction time
got worse" flips in 8 of 30 seeds. At 2,000 the band tightens to 55.2–59.7ms and the
verdict holds in 30 of 30, and the seed (`20260802`) is fixed so the same cache always
yields the same answer.

**Windowing slices, then filters.** `--last 30` means "take the 30 most recent matches,
then keep the Premier ones," so the actual Premier window can be smaller than 30 (cob's
is 28, with 2 Competitive matches excluded). Filtering first would silently reach
further back in time to fill the window, mixing a stale month into what is presented as
recent form. The count and the exclusions are both printed.

## How the guards work

- **Rank calibration is derived, never hardcoded.** Either a listed Premier rating, a
  *decayed* rating recovered from match history (`ranks.premier: null` alongside rated
  games means decayed, not unranked), or no Premier rating at all — in which case the
  prompt forbids citing a rank number.
- **Confidence rests on three stated things.** A `WHAT THIS DATA CAN AND CANNOT SUPPORT`
  block gives the sample counts, which stats have a peer benchmark, and which cleared
  the noise band. Nothing else may be used to justify a confidence claim.
- **Thin peer pools are omitted, not stretched.** Regular teammates are excluded from
  benchmarks (they are the same five people every lobby), and each stat must clear a
  lobby count, a peer value count, and where it is a ratio, a denominator floor. Stats
  that fail are listed under `omitted` with the reason, so a missing benchmark row is
  never mistaken for a stat nobody measured.
- **Outcome-linked stats compare wins to wins on both sides.** `utility_on_death_avg`,
  K/D, survival % and the trade rates all rise in matches you win, so filtering only the
  peer median would relocate the distortion rather than remove it. Rows compared this
  way are marked `*` and the smaller sample is stated.
- **Noise band before any claim about change.** Halves of the window are compared
  against a band from 2,000 permutations, and the count of out-of-band stats is set
  against how many that many comparisons throws up by chance, so a null result reads as
  a null result. Each shuffle is cut where the data actually splits rather than 50/50 —
  a stat whose zero-denominator rows land unevenly gives a real 9-vs-14 comparison, and
  a band computed on a fictional 11-vs-12 came out up to 17.7% too tight in testing.
- **Both elo figures, never one.** The trajectory spans months while every stat it sits
  beside spans the match window, so the block states the long delta and the within-window
  delta together. cob is `+4,031` over 56 rated games and `-464` over the 21 inside the
  window; printing only the first reads as "climbing right now."
- **A negative counter is corrupt, not small.** Every rounds/kills/deaths/grenade field
  is an event counter, so a negative one is dropped to `None` at normalization. This was
  the only corruption that produced a confident wrong number instead of a traceback: a
  `rounds_count` of `-364` printed as `'rounds': -364` and subtracted itself out of every
  per-round denominator.

## What this deliberately does not do

- **No pagination.** One page of matches per profile, capped at what the API returns.
- **No per-stat career history.** The API has none. The rolling block is Leetify's own
  ~30-match window, labelled as such — calling it "career" next to a 30-match recent
  block would ship the same matches twice.
- **No correlations block.** Computing a correlation over ~28 matches produces a
  coefficient the sample cannot support, and having one in context is what leads a model
  to write "r = 0.62" in a coaching report.
- **No `--since` flag and no history diff.** There is no stored series to diff against;
  the noise band over a single window is the honest version of "what changed."
- **No test suite.** Verification is a fixed sequence of commands run against a real
  cache with 20 pinned expected numbers (preaim 9.80°, K/D 1.39, the 1038/358/323/153
  trade chain, and the rest). A unit test over mocked data would not have caught the
  unit-normalization and windowing traps that this catches.
- **No fabricated statistics.** No p-values, correlation coefficients, confidence
  intervals, or standard deviations are computed, so none may appear in output. The
  prompt bans them explicitly and the support block gives the model the three things it
  is allowed to reason about instead. The ban is on the quantity rather than the
  wording — "roughly 3 in 10 of these deaths" is the same violation, so it is a concept
  ban and not a token blocklist.
- **No pooled figure over an unverified denominator.** Pooling is restricted to
  `RATIO_DENOM`, whose entries were each checked row by row against every cached profile
  — at the precision that rate is actually published to, which differs per field. Both
  trade rates are `succeed/attempts`, exact at 2–4dp; counter-strafe is `good/all`,
  815/815 over 820 rows; `kd_ratio` is published to 2 decimals with round-half-up
  (`5/8` ships as `0.63`, so a 4dp check fails it); and `rounds_survived_percentage`
  ships as a *fraction* despite the name. Assuming one precision for all six makes two
  correct denominators look broken. A stat whose denominator cannot be reproduced this
  way gets the API's per-match average and no pooled number at all.

  Pooled values are summed from the API's own integer counters, never reconstructed from
  its published rates: those are rounded to 4 decimals, and reconstructing a numerator
  from one printed `56.3% = 90/160` where 90/160 is 56.2%. The prompt shows that equation
  precisely so a model that divides is handed the answer instead of a prohibition, which
  only works if both sides agree.
- **No zero passed off as a measurement.** A ratio whose denominator is 0 comes back from
  the API as a real `0`, not `null`, so it cannot be caught by a null check. Every stat
  with a denominator excludes those rows on both sides of every comparison. `spray_accuracy`
  is the one that cannot be — the API publishes no spray-shot count — so the number of
  such matches is stated in the prompt and the mean is labelled a floor.
- **No Discord posting.** `--discord` writes a message that fits in one; sending it is
  yours to do. No webhook, no bot token, no network write of any kind.

## Reports

`reports/` holds one Discord-length read per person. Three are tool output
(`--discord`); Spencer's and Danny's are hand-written, because Leetify 404s both
steam64 ids and the tool cannot produce a report from no profile — those two state the
404, list what the cached lobbies do contain, and say why four peer rows cannot support
a coaching read.

The root `COACHING.md` is hand-written from throwaway scripts and is **not** tool
output. It is the quality bar, not a sample.
