# CS2 Coaching Read — cob (Premier 12,262)

Last 73 Premier matches, 2026-04-21 → 2026-08-01. (Competitive uses a different
rank scale, so those 27 are excluded.)

---

## The short version

**Your aim is the best thing you have — leave it alone.** 1.47 K/D, and in the one
lobby I could compare you against, best spray control and second-best crosshair
placement of 10 players. You win the gunfights you take, and getting kills is the
single strongest thing separating your wins from your losses.

**Two things to work on instead:**

**1. You throw almost no flashbangs.** 39 in 1,520 rounds — one every other match.
Zero flashes at all in 48 of 73 matches. Meanwhile you've thrown 361 smokes and
never once skipped them. You buy the grenades that protect you and skip the ones
that create openings.

**2. Two out of three of your deaths happen with no trade available.** Of 1,038
deaths, only 358 occurred anywhere a teammate could have avenged you. This is the
more interesting finding and the shakier one — I can't yet prove 34% is unusual,
and §2 explains why.

---

## 1. Leave your aim alone

| | You | Note |
|---|---|---|
| Leetify aim score | **81/100** | ~80th percentile at your rank |
| Crosshair placement | 10.2° | Lobby others: 16.0°. Lower is better. |
| Spray control | 44% | **Best of 10** in the sampled lobby |
| Counter-strafing | 87% | You stop before shooting. Good habit. |
| K/D | **1.47** | — |
| Damage per round | 83 | — |

Two caveats so this isn't pure flattery:

- **Reaction time 640ms is unremarkable** — the lobby averaged 656ms, so you're a
  hair faster than the room, not fast.
- **You hit a lot of bodies.** 11% of your connecting shots are headshots, 8th of
  10 in the lobby. (Separately, 27% of your *kills* are headshots — a different
  stat that gets confused with the first one constantly.) You win by crosshair
  placement and spray control, not by flicking to heads.

**Skip aim_botz.** That hour is better spent on §2 or §3.

---

## 2. You die where nobody can avenge you

A death isn't automatically bad — if a teammate immediately kills whoever killed
you, the round goes on even. That's a trade. An untraded death hands the enemy a
free man advantage.

```
1,038  deaths
  358  a teammate was in position to trade    34%
  680  nobody was in position at all          66%
```

**This isn't a teammate problem.** Of those 358, a teammate *attempted* the trade
323 times — 90% of them. They just lost about half those duels. So the often-quoted
"43% trade success" is 170 whiffed gunfights by other people. Nothing in it is
yours to fix, which is why **34% is the number that matters.**

### Why this is a hypothesis, not a finding

- **No baseline.** I have nothing telling me what 34% should be at 12k Premier.
  Maybe everyone's is 34%. Sampling 8 lobbies settles it; that's the tool's first
  job.
- **"Untradeable" is partly timing, not position.** Dying as last man alive, in a
  1v3, or on a save is untradeable *by definition* — no teammate exists to trade.
  A player who often survives into late rounds racks these up while playing
  correctly. With no round timeline in the API I can't tell "died dry-peeking mid
  alone" from "died in a 1v3." So **34% is an upper bound on the positioning
  problem, not a measurement of it.**
- **The one peer number I have contradicts me.** In the sampled lobby your rate was
  50%, second-best in the room. Only 4 deaths, so it's nearly meaningless — but it
  doesn't support me and I'm not hiding it.
- **The effect is small.** Fragging dominates; this adds a modest amount on top. The
  pitch isn't "this decides your matches," it's "this is the largest lever you
  haven't already maxed out."

Also worth noting: your death *rate* is fine. 0.67 deaths per round is dead average
— in a 5v5 there are 6–7 deaths per round across 10 players.

**Try this for 5 matches:** on T side, don't take first contact unless a teammate
is close enough behind you to shoot back — call it two seconds.

**Judge it on:** share of deaths that were tradeable climbing from 34% toward 45%,
with damage per round staying above 75 so you haven't just gone passive. **Do not
judge it on trade success rate** — that depends on teammates winning duels, so five
matches of them whiffing would read as your experiment failing.

---

## 3. You don't throw flashbangs

Biggest outlier in your data and the cheapest fix.

| | Thrown | Matches with **zero** |
|---|---|---|
| **Flashbangs** | **39** | **48 of 73** |
| **Molotovs** | **15** | **58 of 73** |
| HE | 169 | 10 of 73 |
| Smokes | 361 | **0** of 73 |

That last row is the tell. Smokes are completely normal — never skipped once. So
this isn't "doesn't buy utility," it's specific to the grenades that create
openings.

And the few you throw aren't working: **14 teammates blinded vs. 5 enemies**, zero
kills from your flashes, and when you do catch someone the blind lasts 0.05s. You
were 9th of 10 in the sampled lobby.

**Try this:** learn exactly **two** pop-flashes on de_nuke — outside and ramp. Not
ten. Two. 20 minutes in a private server until they're automatic.

**Judge it on:** 3 flashes a match minimum, blinding more enemies than teammates.

---

## 4. Ignore the "$349 of unused utility" warning

Leetify scores your utility 12/100 and says you die holding $349 of unthrown
grenades. The score is fair; **the $349 is misleading** — you die holding *more*
unused utility in matches you **win**. Playing well means surviving into late
rounds with a full kit, so the number partly measures round length, not stinginess.

So "stop hoarding grenades" is the wrong lesson. The right one is §3: you aren't
*buying* flashes and mollies in the first place.

---

## 5. Rank: up 4,000, down 1,600 from peak

```
2026-04-21    8,231
2026-07-25   13,843   ← peak
2026-08-01   12,262   ← now
```

The climb is real. The recent 2W-7L dip mostly isn't meaningful — 9 matches is tiny,
and a 2-7 stretch happens by luck often enough to prove nothing. Comparing your
actual stats before and after the peak, nothing moved more than normal noise.

You climbed slightly above your current true level and are settling back. **Don't
change anything drastic.**

---

## 6. Two things Leetify tells you that aren't true

**You don't have a T-side problem.** Your CT rating looks roughly double your T
rating, but the gap is tiny next to how much it bounces match to match —
indistinguishable from random. Don't build practice around a side.

**"Opening 0.01" doesn't mean your entry fragging is broken.** Display trap: aim,
positioning, and utility are scored 0–100, but clutch and opening use a different
scale where **0.00 means average**. So `opening 0.01` next to `aim 81` looks
catastrophic and isn't — you win ~45% of opening duels.

Also, two fields are just **broken**: `shots_hit_foe_head` and `flash_assist` read
zero for you *and* all 10 players in the lobby I checked. Ignore them.

---

## What to do, in order

1. **Throw 3 flashes a match.** Learn two nuke flashes. Cheapest fix, best-supported
   finding.
2. **Buy molotovs.** 15 in 1,520 rounds is a whole grenade going unused.
3. **Stop taking first contact alone.** Biggest potential gain, weakest evidence —
   run it as the 5-match experiment in §2.
4. **Don't practice aim.** It's your strength.

Start with nuke and ancient — 40 of your 73 matches, more than half your playtime.

| Map | Premier matches |
|---|---|
| de_ancient | 21 |
| de_nuke | 19 |
| de_anubis | 12 |
| de_cache | 8 |
| de_overpass | 5 |
| de_inferno | 3 |
| de_dust2 | 3 |

(vertigo and train are Competitive-only in this window; mirage you've played twice.)

---

## How much to trust this

**Solid:** the utility counts (that's arithmetic, not statistics), your aim being
strong (three measurements agree), your death rate being normal.

**Plausible but unverified:** the positioning thesis in §2. I cannot actually see
where you die — the API gives per-match totals only, no kill feed, no timeline, no
coordinates. It's an inference from a count, it has no baseline yet, and it's an
upper bound rather than a measurement. Run the experiment; don't treat it as fact.

**Don't act on:** anything from the last 9 matches (too small), the CT/T split (not
real), any map under ~8 matches, or the lobby comparisons as precise figures — they
come from **one** match, a 13-0 stomp. They agree with your overall numbers, so I
trust the direction, but the tool will sample 8.

---

## Appendix: statistics

All arithmetic was done in Python against cached API responses — nothing here was
estimated. Note these came from throwaway scripts, not from the `leetify` tool,
which doesn't exist yet; making it reproduce them is a build task.

**Trade chain** (73 Premier matches, 1,520 rounds):

```
1,038  deaths
  358  had a trade opportunity          34.5% of deaths        <- your positioning
  323  a teammate attempted             90.2% of opportunities <- teammates showed up
  153  the teammate won the duel        47.4% of attempts      <- teammates' aim
```

Leetify's "42.7% traded death rate" is 153/358 — of *tradeable* deaths. Of all
deaths, 14.7% got avenged.

**Correlation with round-win rate**, 95% bootstrap CIs over 10,000 resamples:

```
                                 r        95% CI
rounds_survived_percentage    +0.786   [+0.684, +0.863]
kd_ratio                      +0.684   [+0.573, +0.785]
traded_death_opportunity_rate +0.121   [-0.159, +0.375]   <- includes zero
```

That third interval is why §2 is hedged: at n=73 the direct relationship between the
opportunity rate and winning is indistinguishable from nothing. It only appears
after controlling for K/D (+0.371), which is weaker evidence than a direct one.

Note also that survival and K/D correlate with **each other** at +0.840 — they're
largely the same measurement. Controlling one for the other collapses it
arithmetically and says nothing about CS, which is a trap worth avoiding when
reading the first two rows.

**Timing confound test** — do untradeable deaths just mean surviving into clutches?

```
r(opportunity_rate, rounds_survived_pct) = -0.054   [-0.315, +0.217]
r(opportunity_rate, kd_ratio)            = -0.209   [-0.461, +0.104]
```

Both include zero. Weak evidence against the confound dominating; not a resolution.
Separating clutch deaths from bad-position deaths needs a round timeline the API
doesn't have.

**Why unthrown utility is misleading:**

```
vs. rounds survived   +0.51
vs. K/D               +0.44
vs. winning           +0.39
vs. utility thrown    -0.20
```

It rises when you play well. The negative row shows the real issue is throwing
volume.

**Why the slump isn't meaningful.** 20,000 permutations per stat, 64 matches before
the peak vs. 9 after. All 16 stats tested:

| Stat | Before | After | p |
|---|---|---|---|
| Flashes/match | 0.61 | 0.00 | 0.043 |
| Molotovs/match | 0.17 | 0.44 | 0.080 |
| Trade kill success | 51.9% | 41.3% | 0.19 |
| Headshot accuracy | 11.7% | 9.4% | 0.26 |
| Preaim | 10.23° | 9.29° | 0.29 |
| Unthrown utility | $359 | $319 | 0.29 |
| Survival % | 33.4% | 28.1% | 0.35 |
| Leetify rating | +0.031 | +0.014 | 0.38 |
| Smokes/match | 5.03 | 4.33 | 0.47 |
| Traded death % | 42.5% | 39.2% | 0.73 |
| Reaction time | 640ms | 629ms | 0.77 |
| ADR | 83.3 | 85.0 | 0.80 |
| Counter-strafing | 88.0% | 88.6% | 0.82 |
| K/D | 1.47 | 1.40 | 0.85 |
| Spray accuracy | 44.0% | 45.1% | 0.89 |
| HE/match | 2.33 | 2.22 | 0.91 |

16 tests, one under 0.05, and 0.8 is what chance produces at that threshold — so
this is a null result, not a finding. Correcting for 16 tests puts the bar at 0.003.
Molotovs went *up* at a comparable p-value; believing the flash result means
believing that one too. And a 2W-7L record has a 9% chance on coin flips alone.

**Why the CT/T split isn't real:** mean difference +0.0055 against a match-to-match
spread of 0.107 — noise ~20× the signal, plausible range −0.015 to +0.026.

**Field-name traps** (for whoever builds the tool): `traded_death_opportunities` is
singular while `traded_deaths_succeed` is plural, and the rolling-window block spells
counter-strafing `counter_strafing_good_shots_ratio` where per-match data says
`counter_strafing_shots_good_ratio`. Reading the wrong spelling returns nothing
silently.
