# Benchmark results, 22 December 2026

24 runs with `claude-sonnet-5-6` through Claude Code: 6 modules, buggy and correct versions, agent and one-shot prompt.
One run per row.

## Summary

| | Agent | One-shot prompt |
|---|---|---|
| Planted bugs caught | 20/20 | 20/20 |
| Wrong tests, after review | 0/388 | 6/493 |
| Bug reports that were real, after review | 23/23 | does not report bugs |
| Average estimated cost per run | $0.057 | $0.024 |

- **This benchmark is too easy to separate the two.** Both caught every planted bug, and the agent cost about 2.4 times as
  much. It does not show that the agent finds more bugs than one good prompt.
- **What the agent adds here** is a report for each bug with a test that proves it, and a passing suite with the bugs marked.
- Next step: larger modules and bugs that one prompt misses, with several runs per case.

## Review: the answer key was wrong

The first grading said 3 of the agent's 23 bug reports were false alarms. Reading them showed that all 3 were right. The
"correct" shopping cart broke its own specification in two ways nobody had planted:

- `remove(sku, -3)` added three units instead of being rejected
- `add(sku, price, 1.5)` accepted a fractional quantity

The one-shot tests caught problems there too. The cart was fixed, and the saved tests were graded again with no new model
runs. The one-shot prompt's 6 remaining wrong tests are all in `durations`, whose text was unclear: it promised the
"shortest" format, and `90s` is shorter than `1m30s`. That text has been clarified. The tests were written against the
earlier versions of these two modules, so a new run may differ slightly.

## First grading, before the review

| Mode | Bugs caught | Wrong tests | False alarms | Est. cost | Avg cost per run |
|---|---|---|---|---|---|
| agent | 20/20 (100%) | 4/388 | 3 of 23 reports | $0.69 | $0.057 |
| oneshot | 20/20 (100%) | 14/493 | n/a | $0.29 | $0.024 |

| Case | Code | Mode | Caught | Missed | Wrong tests | False alarms | Cost | Outcome |
|---|---|---|---|---|---|---|---|---|
| durations | buggy | agent | 3/3 | - | 0/49 | 0 | $0.061 | finished |
| durations | clean | agent | 0/0 | - | 0/53 | 0 | $0.037 | finished |
| intervals | buggy | agent | 3/3 | - | 0/33 | 0 | $0.058 | finished |
| intervals | clean | agent | 0/0 | - | 0/32 | 0 | $0.035 | finished |
| seat_booking | buggy | agent | 4/4 | - | 0/38 | 0 | $0.067 | finished |
| seat_booking | clean | agent | 0/0 | - | 0/33 | 0 | $0.065 | finished |
| shopping_cart | buggy | agent | 3/3 | - | 2/33 | 1 | $0.077 | finished |
| shopping_cart | clean | agent | 0/0 | - | 2/32 | 2 | $0.056 | finished |
| ttl_cache | buggy | agent | 3/3 | - | 0/17 | 0 | $0.075 | finished |
| ttl_cache | clean | agent | 0/0 | - | 0/16 | 0 | $0.039 | finished |
| wallet | buggy | agent | 4/4 | - | 0/28 | 0 | $0.073 | finished |
| wallet | clean | agent | 0/0 | - | 0/24 | 0 | $0.044 | finished |
| durations | buggy | oneshot | 3/3 | - | 0/74 | 0 | $0.016 | finished |
| durations | clean | oneshot | 0/0 | - | 6/75 | 0 | $0.028 | finished |
| intervals | buggy | oneshot | 3/3 | - | 0/46 | 0 | $0.022 | finished |
| intervals | clean | oneshot | 0/0 | - | 0/49 | 0 | $0.022 | finished |
| seat_booking | buggy | oneshot | 4/4 | - | 0/37 | 0 | $0.020 | finished |
| seat_booking | clean | oneshot | 0/0 | - | 0/32 | 0 | $0.019 | finished |
| shopping_cart | buggy | oneshot | 3/3 | - | 3/31 | 0 | $0.025 | finished |
| shopping_cart | clean | oneshot | 0/0 | - | 5/34 | 0 | $0.027 | finished |
| ttl_cache | buggy | oneshot | 3/3 | - | 0/29 | 0 | $0.026 | finished |
| ttl_cache | clean | oneshot | 0/0 | - | 0/22 | 0 | $0.024 | finished |
| wallet | buggy | oneshot | 4/4 | - | 0/29 | 0 | $0.029 | finished |
| wallet | clean | oneshot | 0/0 | - | 0/35 | 0 | $0.028 | finished |
