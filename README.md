# maximizer

A token-efficiency skill for coding agents. It reduces agent session cost, not just how chatty the reply looks.

## The idea

Session cost is roughly **calls × context size**. The visible answer is a small slice. Most skills chase that slice (shorter prose) or the diff (less code). Maximizer ranks levers by what they actually cost:

1. **Fewer tool round trips**: batch work, stop when checks pass
2. **Smaller context**: search before read, narrow tests, no echoing tool output
3. **Less code**: reuse before inventing, never golf working code into different behavior
4. **Short replies**: answer first, no ceremony between tool calls

Correctness is never on the chopping block. A wrong answer costs a full redo.

## What it does differently

| Typical approach | Maximizer |
|---|---|
| Shorten the reply | Treats reply length as the *last* lever |
| Shrink the diff only | Also cuts calls and what gets pulled into context |
| Large always-on ruleset with levels / hooks | One short skill file: no levels, no per-turn reinforcement |
| Perform a special voice | Normal prose in commits, PRs, issues, and docs |
| Dump the full rules into every subagent | Subagents get a goal and an output shape only |
| "Read everything first" | Search first, read only the lines you need |
| End every turn with a disclosure | Mention a skipped check or risk once, when it is new |

The skill itself stays small on purpose: every API call re-reads the instructions, so a fat ruleset taxes every turn.

## Install

With the [Skills CLI](https://skills.sh/):

```bash
npx skills add https://github.com/suveshmoza/maximizer --skill maximizer
```

Say **maximizer** or **save tokens** to turn it on, and **stop maximizer** (or **normal mode**) to turn it off.

## Benchmark

**Maximizer used 13% fewer tool events and produced 6.4% less code than the baseline.**

```text
Runtime     Codex
Model       gpt-6.2-sol
Shown       Baseline, Maximizer, Caveman, Ponytail
Tasks       9 tasks, 3 repeats per variant on each task
Sessions    27 per variant, all 108 shown passed
API calls   1 recorded per session
```

| Variant | Tool events | Lines of code vs baseline | Estimated cost vs baseline |
|---|---:|---:|---:|
| Baseline | 123 | 0% | 0% |
| **Maximizer** | **107** | −6.4% | +0.7% |
| Caveman | 139 | −2.2% | +13.9% |
| Ponytail | 159 | **−10.9%** | +7.7% |

Among the three skills, Maximizer had the lowest estimated cost and recorded the fewest tool events, with 23% fewer than Caveman and 33% fewer than Ponytail. Ponytail produced the fewest lines of code.

Tool events count completed commands and file changes across each variant’s 27 sessions. Code and cost percentages give each task equal weight using a geometric mean.

**Benchmark limits.** These results come from a single run. Rankings may change with other models, runtimes, or tasks. Estimated cost uses weighted token counts. Actual charges depend on provider pricing and plan.

[Run the benchmark](benchmarks/README.md).
