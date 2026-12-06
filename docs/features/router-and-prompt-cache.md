# Pilot Router and the Prompt Cache

Pilot Router picks a model tier for every turn. Providers cache the prompt
prefix (system prompt, tools, the conversation so far) **per model**, so
changing tier inside a session can throw that cache away. This page explains
when that happens, how the router keeps it from happening needlessly, and how
to tune it.

For the router itself (tiers, strategies, the full order of routing steps), see
[Pilot Router](agentos-router.md). For how AgentOS keeps the prompt
cache-friendly within one model, see
[Prompt Cache Continuity](compaction-and-cache.md#prompt-cache-continuity).

![Routing and the prompt cache: on the left, the six steps that decide a turn's tier, with the cache hold as step 4. On the right, one session of five turns across the c0, c1 and c2 lanes. Turn 1 runs on c1 and writes the cache. Turn 2 is scored c2, moves up and rebuilds the cache on the c2 model. Turn 3 is scored c1 but is held on c2, so it reuses the cache. Turn 4 is a translation and drops to c0 despite the hold. Turn 5 arrives after more than 600 seconds idle and routes on its own score. A panel below explains the window setting](../assets/router-cache/router-cache-dark.png)

```mermaid
flowchart TD
  S[Classifier score for this turn] --> G[Confidence gate, complaint upgrade]
  G --> P{Previous routed turn<br/>within the window<br/>and on a higher tier?}
  P -- yes --> H[Hold the previous tier<br/>same model, cache stays warm]
  P -- no --> K[Keep the scored tier]
  H --> T{Translation request?}
  K --> T
  T -- yes --> C[Cap at translate_ceiling_tier<br/>overrides the hold]
  T -- no --> F[Large-context floor]
  C --> F
  F --> M[Model for this turn]
  M --> X{Same model as<br/>the previous turn?}
  X -- yes --> R[Reads the cached prefix]
  X -- no --> W[Reads the full context uncached<br/>and writes a new cache]
```

## Why Switching Tier Costs Money

Each tier points at a model. When the previous turn ran on one model and this
turn runs on another, the new model has nothing cached for this session: it
reads the whole context at the uncached input price and writes a fresh cache
entry. On a short chat that is cheap. On a long session with many tool results,
one cold turn on a larger model can cost more than routing saved over the
previous several turns.

Two tiers that point at the same model share the cache, so moving between
them costs nothing extra.

## What the Router Does

### Downgrades are held

If the most recent routed turn in the session finished on a higher tier, and it
happened within `kv_cache_anti_downgrade_window_seconds`, the current turn stays
on that tier even when the classifier scored it lower.

Without the hold, a session whose turns are scored `c2`, `c1`, `c2` would switch
model twice and pay for a cold cache twice. With it, the session stays on `c2`
and every turn after the first reads the warm cache.

### Upgrades are not held back

A turn the classifier scores higher moves up right away, and so do a complaint
upgrade and the large-context floor. The router assumes a harder turn needs the
stronger model more than it needs the cache. That turn pays one cache rebuild
on the new model; from then on the hold keeps the session there, so the cost is
paid once per step up, not on every turn.

A complaint upgrade starts from the held tier, not from the classifier's lower
score, so a "that was wrong" follow-up always goes up from where the session
actually is.

### The hold expires

The window is measured from the previous routed turn. When a session has been
idle for longer than the window, the next turn routes on its own score again.
Routing history is kept in memory, so restarting the gateway also clears every
hold.

### Translation turns ignore the hold

A translation request is self-contained work, and dropping it to
`translate_ceiling_tier` saves more than one cache miss costs. The translation
cap therefore wins over the hold. See
[Translation Requests](agentos-router.md#translation-requests).

## Configuration

```toml
[agentos_router]
kv_cache_anti_downgrade_enabled = true
kv_cache_anti_downgrade_window_seconds = 600
```

| Key | Default | Meaning |
| --- | --- | --- |
| `kv_cache_anti_downgrade_enabled` | `true` | Hold a recent higher tier instead of downgrading. |
| `kv_cache_anti_downgrade_window_seconds` | `600` | How long after a turn its tier is held. |

### Choosing the window

The hold only pays off while the provider still has the cache. Many providers
drop an idle cached prefix after about five minutes. With the default 600
seconds, a turn that arrives 5–10 minutes after the last one can stay on the
expensive tier with nothing left to reuse.

- **Your provider's cache lifetime is shorter than the window:** set the window
  to match it.
- **You come back to sessions after long gaps:** the hold rarely helps; turning
  it off lets every turn route on its own score.
- **Your sessions are long and turns come quickly:** keep the hold on. This is
  the case it was built for.

## Checking a Turn

Turn on diagnostics as described in
[What the Router Can Affect](agentos-router.md#what-the-router-can-affect). Each
routing decision carries:

| Field | Meaning |
| --- | --- |
| `base_tier` | The tier the classifier scored. |
| `previous_tier` | The tier of the previous routed turn inside the window, if any. |
| `anti_downgrade_applied` | `true` when the hold kept this turn on `previous_tier`. |
| `kv_cache_window_seconds` | The window in effect. |
| `task_type_overrode_anti_downgrade` | `true` when a translation cap overrode the hold. |
| `final_tier` | The tier the turn ran on. |

If `final_tier` is higher than `base_tier` and `anti_downgrade_applied` is
`true`, the turn was held for the cache.

## Troubleshooting

**A session stays on an expensive tier for simple questions.** That is the
hold at work. Check `anti_downgrade_applied`; if the gap between turns is longer
than your provider keeps the cache, shorten the window. To drop to a cheaper
tier for one stretch of work, pin it with `/c0` … `/c3` and return with `/auto`.

**Costs jump on one turn in a long session.** Look for a turn whose
`final_tier` is higher than the one before: that turn rebuilt the cache on a
new model. It is expected once per step up.

**The hold never applies.** Check that `kv_cache_anti_downgrade_enabled` is
`true`, that turns arrive within the window, and that the gateway was not
restarted between them.
