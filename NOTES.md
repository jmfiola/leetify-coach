# Leetify Public API — Investigation Notes

Investigated 2026-08-02 against `https://api-public.cs-prod.leetify.com`
for Steam64 `76561198046464062` (profile name `cob`, public privacy mode).

Endpoint list cross-checked against the unofficial wrapper
[muijf/leetify](https://github.com/muijf/leetify) (`src/client.rs`) — note it's
**Rust**, not the npm `leetify-api` TS package. Its base URL and four routes
match what I probed.

## Endpoints

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/v3/profile` | `steam64_id` or `leetify_id` | object — ratings/stats + 100 match summaries |
| GET | `/v3/profile/matches` | `steam64_id` or `leetify_id` | array[100] — per-match, 66 stat fields, **caller only** |
| GET | `/v2/matches/{leetify_match_id}` | — | object — same match shape, **all 10 players** |
| GET | `/v2/matches/{data_source}/{data_source_match_id}` | — | same as above, keyed by e.g. `matchmaking` + `CSGO-...` code |
| GET | `/api-key/validate` | header `_leetify_key` | 401 `Unauthorized` without a key |

Auth is the `_leetify_key` header. Everything above works unauthenticated.

### Two requests get the caller's whole dataset

`/v3/profile/matches` embeds **all 66 stat fields** per match — a field-by-field
diff against `/v2/matches/{id}` showed zero difference for my own row. So the
caller's data is 2 requests, not 31.

**But fetch `/v2/matches/{id}` anyway.** It returns those 66 fields for the other
9 players in the lobby — same rank, same map pool, same patch — which is the only
benchmark source that exists. Without one the model can't tell whether preaim
10.4° is good (it is: 2/10 in the sampled lobby vs a peer median of 16.0°) and
will confabulate a threshold. 8 lobbies, cached forever.

### Quirks / gotchas

- **No pagination.** `limit`, `offset`, `page`, and `data_source` are all
  silently ignored — always the same 100 matches. 100 is the hard ceiling, so
  "last ~30" means slicing client-side. My 100 matches span 2026-04-21 →
  2026-08-01 (~3.5 months).
- **Errors are plain text, not JSON.** `Not Found`, `Internal Server Error`,
  `Unauthorized`. Never `json.loads()` a non-2xx body.
- **A missing identifier returns HTTP 200** with `{"error": "At least one
  identifier must be provided"}`. Must check for an `error` key even on 200.
- **A bogus match UUID returns 500**, not 404.
- **No rate-limit headers at all** — response headers are just `x-powered-by:
  express`. No `Retry-After` to honor, so use a fixed polite delay.
- Private profiles surface via `privacy_mode`; a nonexistent ID gives 404.
- **No per-round data anywhere.** No round timeline, no kill feed, no in-match
  timestamps, no coordinates. Everything is a per-match total. So "where you die"
  is not observable by any combination of fields.

## Response schemas

### `/v3/profile`

```
privacy_mode      "public"          winrate  0.4643      total_matches 1173
first_match_date  "2020-09-10..."   name     "cob"       bans []
steam64_id, id (leetify uuid)
ranks    { leetify 1.9, premier 12262, faceit, faceit_elo, wingman, renown,
           competitive[{map_name, rank}] }
rating   { aim, positioning, utility, clutch, opening, ct_leetify, t_leetify }
stats    { 21 fields over a ~30-match rolling window — see below }
recent_matches[100]   { id, finished_at, data_source, outcome, rank, rank_type,
                        map_name, leetify_rating, score[2], preaim,
                        reaction_time_ms, accuracy_enemy_spotted, accuracy_head,
                        spray_accuracy }
recent_teammates[5]   { steam64_id, recent_matches_count }
```

`rating` is the headline skill breakdown. Mine: aim 81.06, positioning 62.17,
utility 12.26, clutch 0.13, opening 0.01. **These are not one scale.**
aim/positioning/utility are 0–100 percentiles; clutch/opening/ct_leetify/
t_leetify are small signed deltas like `leetify_rating`, where 0.00 means
average. Rendering them in one list makes `opening 0.01` read as catastrophic
when opening duel success is actually ~45%.

`stats` is a **~30-match rolling window, not lifetime.** Best-fit trailing window
is N=30 at 1.38% error vs N=100 at 19.35%, and `winrate` 0.4643 is exactly 13/28.
Sending it as "career" next to a 30-match "recent" block ships the same matches
twice under two labels. Fields: `accuracy_enemy_spotted`, `accuracy_head`,
`counter_strafing_good_shots_ratio`, `ct_opening_aggression_success_rate`,
`ct_opening_duel_success_percentage`, `t_opening_aggression_success_rate`,
`t_opening_duel_success_percentage`, `flashbang_hit_foe_avg_duration`,
`flashbang_hit_foe_per_flashbang`, `flashbang_hit_friend_per_flashbang`,
`flashbang_leading_to_kill`, `flashbang_thrown`, `he_foes_damage_avg`,
`he_friends_damage_avg`, `preaim`, `reaction_time_ms`, `spray_accuracy`,
`traded_deaths_success_percentage`, `trade_kill_opportunities_per_round`,
`trade_kills_success_percentage`, `utility_on_death_avg`.

The only true career data in the API is `total_matches` (1173) and
`first_match_date`. There is no per-stat history.

### `/v3/profile/matches` (and `/v2/matches/{id}`)

Match level: `id`, `finished_at`, `data_source`, `data_source_match_id`,
`map_name`, `has_banned_player`, `team_scores[{team_number, score}]`, `stats[]`.

`stats[]` holds one entry per player — in `/v3/profile/matches` it's always
exactly 1 and always me (verified across all 100), in `/v2/matches/{id}` it's
all 10. The 66 fields:

- **Rating**: `leetify_rating`, `ct_leetify_rating`, `t_leetify_rating`, `score`, `mvps`
- **Aim mechanics**: `preaim`, `reaction_time`, `accuracy`,
  `accuracy_enemy_spotted`, `accuracy_head`, `spray_accuracy`,
  `shots_fired`, `shots_fired_enemy_spotted`, `shots_hit_enemy_spotted`,
  `shots_hit_foe`, `shots_hit_foe_head`, `shots_hit_friend`,
  `shots_hit_friend_head`, `counter_strafing_shots_all/_bad/_good/_good_ratio`
- **Frags**: `total_kills`, `total_deaths`, `kd_ratio`, `total_assists`,
  `total_damage`, `dpr` (= ADR despite the name), `total_hs_kills`,
  `multi1k`…`multi5k`
- **Utility**: `he_thrown`, `he_foes_damage_avg`, `he_friends_damage_avg`,
  `molotov_thrown`, `smoke_thrown`, `flashbang_thrown`, `flashbang_hit_foe`,
  `flashbang_hit_friend`, `flashbang_hit_foe_avg_duration`,
  `flashbang_leading_to_kill`, `flash_assist`, `utility_on_death_avg`
- **Trading**: `trade_kill_opportunities`, `trade_kill_attempts`,
  `trade_kills_succeed`, `trade_kill_attempts_percentage`,
  `trade_kills_success_percentage`, `trade_kill_opportunities_per_round`, and
  the five mirrored `traded_death_*` fields
- **Survival/context**: `rounds_count`, `rounds_won`, `rounds_lost`,
  `rounds_survived`, `rounds_survived_percentage`, `initial_team_number`,
  `steam64_id`, `name`

**Dead fields — 0 for every player, always.** `shots_hit_foe_head` and
`flash_assist` are 0 across all 100 matches *and* all 10 players in the sampled
`/v2` lobby. Broken upstream. Never aggregate or render them; a 0 from a dead
field reads as a real weakness.

**`accuracy_head` is not HS%.** It is headshot accuracy *per shot fired* (10.6%).
HS% of kills is `total_hs_kills / total_kills` = 27.2%. Off by 2.6×, and the low
number makes a model prescribe headshot-only DM.

**Name traps.** A wrong key returns `None` silently, so these cost real time:

```
per-match:  counter_strafing_shots_good_ratio   rolling:  counter_strafing_good_shots_ratio
per-match:  reaction_time (seconds)             rolling:  reaction_time_ms
traded_death_opportunities  (singular)          traded_deaths_succeed  (plural)
traded_death_attempts       (singular)          traded_deaths_success_percentage (plural)
```

**Unit mismatch per endpoint.** The same stat is scaled differently in each
place, so a normalizer table must be keyed by endpoint, not by field name:
per-match `accuracy_head` is a fraction (`0.0909`), rolling is a percent
(`10.73`); per-match `reaction_time` is seconds (`0.6016`), rolling
`reaction_time_ms` is ms (`614.2`). Note `trade_kills_success_percentage` and
`traded_deaths_success_percentage` ship as **fractions** per-match despite the
name.

**`rank_type` matters.** `profile.recent_matches[].rank_type` is 11 for Premier
and 12 for Competitive (a different 0–9 scale). The 100 matches split 73/27, and
mean rating differs materially: **+0.0293 Premier vs −0.0011 Competitive**.
Pooling corrupts per-map figures — `de_cache`'s 20 matches are 8 Premier + 12
Competitive, and `de_vertigo`'s 7 are 100% Competitive. Filter to `rank_type == 11`.

**`recent_matches[].rank` holds the elo trajectory** — 8231 → 12262 over 56
rated Premier games, peak 13843. The 17 Premier matches with `rank: 0`
(placement/unrated) must be excluded or the delta is nonsense. This is the only
trend in the dataset with a real effect size.

**No opening-duel or clutch data per match.** Those exist only in the
`/v3/profile` rolling block. Per-match trading data is the closest proxy.

### Deriving win/loss

`profile.recent_matches[].outcome` gives it directly; join on match id (the id
sets intersect 100/100). It agrees with the `initial_team_number` +
`team_scores[]` derivation on all 100 matches: **46 W / 51 L / 3 T**. Ties are
real (15:15 overtime draws), so don't assume binary.

## Fields worth using for coaching

Sanity-checked aggregates over my 100 matches:

| Signal | My value | Why it's useful |
|---|---|---|
| `leetify_rating` | avg 0.02 | Headline per-match quality |
| `preaim` | avg 10.36° | Crosshair placement; lower is better |
| `reaction_time` | avg 647 ms | Compare to lobby peers, not a fixed benchmark |
| `accuracy_head` | 10.6% per shot | Aim consistency (HS% of kills is 27.2%, separate stat) |
| `spray_accuracy`, `counter_strafing_shots_good_ratio` | 39.8 / 86.9 | Specific mechanical drills |
| `flashbang_thrown` | 39 in 1520 Premier rounds | Barely flashes; 5 enemies blinded vs 14 teammates |
| `utility_on_death_avg` | avg 349 | Matches the `utility` rating of 12.26/100, but see below |
| `traded_death_opportunities` | 358 of 1038 deaths | The one trade figure the player controls |
| `trade_kills_success_percentage` | 51.7 | Teamplay positioning |
| `rounds_survived_percentage` | — | Over/under-aggression signal (r=+0.84 with K/D — same axis) |
| `multi3k`–`multi5k` | 1 total 5k | Impact rounds |
| per-map `leetify_rating` | — | Map pick/ban guidance |
| rolling `*_opening_duel_success_percentage` | 45.7 CT / 44.0 T | Entry-fragging quality |

Three of these mislead at face value:

- **`utility_on_death_avg` rises in matches you win** (+0.51 with rounds
  survived, +0.44 with K/D, +0.39 with winning) but is **−0.20 with utility
  actually thrown**. So it partly measures round length, not stinginess. Render
  it with that caveat attached or it prescribes the wrong drill.
- **`traded_deaths_success_percentage`'s denominator is opportunities, not
  deaths.** 153/358 = 42.7% of *tradeable* deaths; 153/1038 = 14.7% of all
  deaths. And the chain splits by who's responsible: 358 opportunities is the
  player's positioning, 323 attempts (90.2%) is teammates showing up, 153
  succeeding (47.4%) is teammates' aim.
- **The CT/T rating gap is not real.** Paired over 100 matches: mean diff
  +0.0055, sd 0.1065, 95% CI [−0.0153, +0.0264]. Noise ~20× the signal. A
  labeled side split yields a confident fictional observation.

Per-map sample sizes are very uneven (nuke 25, cache 20 → train 1, mirage 2), so
per-map conclusions need a minimum-match threshold or they're noise.

## Implications for the tool

1. `fetch`: `/v3/profile` + `/v3/profile/matches` + 8 `/v2/matches/{id}` for peer
   benchmarks. Fixed polite delay; skip on cache hit.
2. Treat non-2xx as plain text; check for an `error` key even on HTTP 200.
3. Normalize units on ingest, keyed **by endpoint**.
4. Take win/loss/tie from `recent_matches[].outcome`.
5. Slice "last ~30" client-side, sorting by `finished_at` — the array is
   newest-first, so a naive `[:30]` gets the oldest 30.
6. Gate per-map breakdowns on a minimum match count, Premier only.
7. Rate-normalize count stats **per round**, not per match — `rounds_count`
   ranges 9–30, so an unweighted per-match mean lets a 9-round blowout count as
   much as a 30-round overtime.
8. Assert every field name the tool reads exists in at least one cached match.
   `None` from a typo is indistinguishable from `None` from a null.
