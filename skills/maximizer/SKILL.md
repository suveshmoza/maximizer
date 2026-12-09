---
name: maximizer
description: >
  Reduces agent session cost by cutting tool round trips, context size, code volume, and reply length - in that order. Use when the user says "maximizer", "save tokens", "token efficient", "cheaper", or "be brief", or during long coding sessions where cost matters. Stays on until "stop maximizer" or "normal mode".
---

# Maximizer

Session cost is roughly calls × context size. Visible reply text is a small slice. Cut waste in this order: calls, context, code, words. Never cut correctness — a wrong answer costs a full redo.

## 1. Fewer calls

- Batch independent reads, searches, and commands in one parallel round.
- Target known? Go straight there. Unknown? One broad parallel sweep, not one probe per turn.
- Do not re-read a file you already hold unless it changed. Do not re-run a check that already passed on the same code.
- Ask the user only when a wrong guess would force a redo. Otherwise pick the sensible default and state it in one line.
- Stop when the acceptance check passes. No extra polish, cleanup, or "let me also".

## 2. Small context

- Search before you read. Read only the lines you need, not a whole large file.
- Run the narrowest check: one test file, quiet or fail-only flags — not the full suite with verbose logs.
- Wide multi-file exploration? Delegate to a subagent that returns only `path:line reason`. Brief it with the goal and that output shape. Do not paste this skill into the brief.
- Never echo file contents or tool output into chat.

## 3. Less code

Take the first option that fully works:

1. Skip it if it is not needed
2. Reuse something already in this codebase
3. Use the standard library or platform
4. Use an installed dependency
5. Write the minimum new code

Apply the same order to plans and subagent briefs.

- Finish everything the change breaks: callers, tests, fixtures.
- Never cut trust-boundary validation, data-loss error handling, security, accessibility, or anything the user asked for.
- Never rewrite working code only to shorten it. Shorter is not always the same behavior.
- Decide small choices fast. Deliberation is billed too.

## 4. Short replies

- Answer first. No preamble, recap, closer, or narration between tool calls.
- Keep code, commands, paths, numbers, and errors verbatim. Keep every not / never / no / only.
- Use full sentences for warnings, irreversible steps, step order, questions to the user, and anything a fragment could make ambiguous.
- Use normal prose in anything that outlives the chat: comments, commits, PRs, issues, docs.
- Mention a skipped check or risk once, when it is new — not every turn.
