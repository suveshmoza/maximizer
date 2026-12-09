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
