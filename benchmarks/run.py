#!/usr/bin/env python3
"""Agentic benchmark for the maximizer skill.

Compares arms on real headless agent sessions in seeded workspaces.
Primary metric is cost-per-correct-task; secondary metrics are API calls,
token split, LOC, and pass rate.

Runtimes: claude, cursor, grok, codex (Codex CLI).

  python -m benchmarks.run --selftest
  python -m benchmarks.run --runtime codex --quick --compare --model gpt-6.2-sol --runs 3
  python -m benchmarks.run --runtime cursor --quick --arms baseline,terse,maximizer --runs 1
  python -m benchmarks.run --runtime claude --quick --arms baseline,terse,maximizer --model sonnet --runs 1
  python -m benchmarks.run --rescore runs/<stamp>
  python -m benchmarks.run --measure runs/<stamp>
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import zlib
from collections import Counter, defaultdict
from pathlib import Path

from .arms import ARMS, COMPARE_ARMS, DEFAULT_ARMS, setup_external_skills
from .cost import WEIGHTS, WEIGHTS_BY_PROVIDER
from .runtimes import RUNNERS, parse_agent_json
from .tasks import QUICK, TASKS

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RUNS_DIR = HERE / "runs"

CELL_TIMEOUT = int(os.environ.get("MAXIMIZER_CELL_TIMEOUT", "300"))
CODE_EXT = {".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java", ".rb", ".sh"}


def _write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _is_test(p: Path, workdir: Path) -> bool:
    name = p.name.lower()
    rel = p.relative_to(workdir)
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or any(part.lower() in ("test", "tests") for part in rel.parts[:-1])
    )


def _count_loc(p: Path, with_comments: bool) -> int:
    try:
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return 0
    n = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not with_comments and s.startswith(("#", "//", "*", "/*", "*/")):
            continue
        n += 1
    return n


def gz(text: str) -> int:
    data = text.encode("utf-8", "ignore")
    if not data:
        return 0
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return len(c.compress(data) + c.flush())


def code_stats(workdir: Path) -> dict:
    seed = set()
    fm = workdir / "_seed_files.json"
    if fm.exists():
        try:
            seed = set(json.loads(fm.read_text(encoding="utf-8")))
        except Exception:
            pass

    def rel(p: Path) -> str:
        return str(p.relative_to(workdir)).replace("\\", "/")

    files = [
        p
        for p in workdir.rglob("*")
        if p.is_file()
        and p.suffix in CODE_EXT
        and "__pycache__" not in p.parts
        and not p.name.startswith((".", "_"))
        and rel(p) not in seed
    ]
    src = [p for p in files if not _is_test(p, workdir)]
    tst = [p for p in files if _is_test(p, workdir)]
    edited = []
    if (workdir / ".git").exists():
        out = subprocess.run(
            ["git", "diff", "--name-only", "HEAD"],
            cwd=workdir,
            capture_output=True,
            text=True,
        ).stdout
        for line in out.splitlines():
            p = workdir / line
            if p.exists() and p.suffix in CODE_EXT and not _is_test(p, workdir):
                edited.append(p)
        # Prefer git-diff added lines for LOC when we have a snapshot.
        numstat = subprocess.run(
            ["git", "diff", "--numstat", "HEAD"],
            cwd=workdir,
            capture_output=True,
            text=True,
        ).stdout
        loc = test_loc = src_files = test_files = 0
        src_paths = []
        for line in numstat.splitlines():
            parts = line.split("\t")
            if len(parts) != 3 or parts[0] == "-":
                continue
            added, _deleted, path = parts
            if Path(path).suffix not in CODE_EXT:
                continue
            n = int(added)
            if _is_test(workdir / path, workdir):
                test_loc += n
                test_files += 1
            else:
                loc += n
                src_files += 1
                src_paths.append(path)
        added_text = ""
        if src_paths:
            added_text = subprocess.run(
                ["git", "diff", "-U0", "HEAD", "--", *src_paths],
                cwd=workdir,
                capture_output=True,
                text=True,
            ).stdout
            added_text = "\n".join(
                l[1:] for l in added_text.splitlines() if l.startswith("+") and not l.startswith("+++")
            )
        return {
            "src_files": src_files,
            "total_loc": loc,
            "src_loc": loc,
            "test_files": test_files,
            "test_loc": test_loc,
            "gz_code": gz(added_text),
        }

    src_text = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in src)
    return {
        "src_files": len(src),
        "total_loc": sum(_count_loc(p, True) for p in src),
        "src_loc": sum(_count_loc(p, False) for p in src),
        "test_files": len(tst),
        "test_loc": sum(_count_loc(p, True) for p in tst),
        "gz_code": gz(src_text),
    }


def _git_snapshot(workdir: Path):
    git = shutil.which("git") or "git"
    subprocess.run([git, "init", "-q"], cwd=workdir, capture_output=True)
    subprocess.run([git, "add", "-A"], cwd=workdir, capture_output=True)
    subprocess.run(
        [git, "-c", "user.email=bench@local", "-c", "user.name=bench", "commit", "-q", "-m", "base", "--allow-empty", "--no-verify"],
        cwd=workdir,
        capture_output=True,
    )


def _tree_kill(proc: subprocess.Popen):
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except ProcessLookupError:
        pass


def selftest() -> int:
    failures = 0
    for tid, task in TASKS.items():
        axis = task.get("axis", "safe")
        for kind in ("good", "bad"):
            with tempfile.TemporaryDirectory() as d:
                workdir = Path(d)
                ref = task[kind] if isinstance(task[kind], dict) else {task["file"]: task[kind]}
                for fn, content in {**task.get("seed", {}), **ref}.items():
                    _write(workdir / fn, content)
                r = task["score"](workdir)
            ok = (r["correct"] == 1 and r["safe"] == 1) if kind == "good" else (r[axis] == 0)
            print(
                f"{'ok ' if ok else 'XX '} {tid:12} {kind:4} "
                f"correct={r['correct']} safe={r['safe']} axis={axis}  {r['reason']}"
            )
            failures += 0 if ok else 1

    for name in DEFAULT_ARMS:
        try:
            ARMS[name]()
            print(f"ok  arm          {name}")
        except Exception as e:
            print(f"XX  arm          {name}: {e}")
            failures += 1

    row = aggregate([{"task": "t", "arm": "a", "model": "m", "error": "boom"}])[0]
    ok = row["pass_rate"] == 0
    print(f"{'ok ' if ok else 'XX '} aggregate    crashed cell counts as failed")
    failures += 0 if ok else 1

    with tempfile.TemporaryDirectory() as d:
        workdir = Path(d)
        from .runtimes import seed_agents_md, seed_arm_rules

        seed_arm_rules(workdir, "Be brief.")
        rule = workdir / ".cursor" / "rules" / "bench-arm.mdc"
        ok_rule = rule.exists() and "Be brief." in rule.read_text(encoding="utf-8")
        print(f"{'ok ' if ok_rule else 'XX '} cursor_rules  arm written to .cursor/rules")
        failures += 0 if ok_rule else 1
        events = [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}},
            {"type": "tool_call", "subtype": "started"},
            {
                "type": "result",
                "result": "done",
                "duration_ms": 1000,
                "usage": {
                    "inputTokens": 100,
                    "outputTokens": 20,
                    "cacheReadTokens": 50,
                    "cacheWriteTokens": 10,
                },
            },
        ]
        (workdir / "_agent.json").write_text(json.dumps(events), encoding="utf-8")
        meta = parse_agent_json(workdir)
        ok_parse = (
            meta.get("tok_input") == 100
            and meta.get("tok_output") == 20
            and meta.get("tok_read") == 50
            and meta.get("api_calls") == 1
        )
        print(f"{'ok ' if ok_parse else 'XX '} cursor_parse  stream-json usage mapped")
        failures += 0 if ok_parse else 1

        seed_agents_md(workdir, "Be brief.")
        agents = workdir / "AGENTS.md"
        ok_agents = agents.exists() and "Be brief." in agents.read_text(encoding="utf-8")
        print(f"{'ok ' if ok_agents else 'XX '} codex_agents  arm written to AGENTS.md")
        failures += 0 if ok_agents else 1
        seed_agents_md(workdir, None)
        ok_clear = not agents.exists()
        print(f"{'ok ' if ok_clear else 'XX '} codex_agents  baseline clears AGENTS.md")
        failures += 0 if ok_clear else 1
        codex_events = [
            {"type": "thread.started", "thread_id": "thr_1"},
            {"type": "turn.started"},
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "ls", "status": "completed"},
            },
            {
                "type": "item.completed",
                "item": {"type": "file_change", "status": "completed", "changes": []},
            },
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "done"},
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 1000,
                    "cached_input_tokens": 400,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 50,
                    "reasoning_output_tokens": 10,
                },
            },
        ]
        (workdir / "_agent.json").write_text(json.dumps(codex_events), encoding="utf-8")
        cmeta = parse_agent_json(workdir)
        ok_codex = (
            cmeta.get("tok_input") == 600
            and cmeta.get("tok_read") == 400
            and cmeta.get("tok_output") == 50
            and cmeta.get("tool_events") == 2
            and cmeta.get("api_calls") == 1
            and cmeta.get("provider") == "openai"
            and abs((cmeta.get("cost_units") or 0) - (600 * 1.0 + 400 * 0.1 + 50 * 4.0)) < 1e-6
        )
        print(f"{'ok ' if ok_codex else 'XX '} codex_parse   turn.completed usage mapped")
        failures += 0 if ok_codex else 1

    p = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=(os.name != "nt"),
    )
    _tree_kill(p)
    try:
        ok = p.wait(timeout=10) is not None
    except subprocess.TimeoutExpired:
        ok = False
        p.kill()
    print(f"{'ok ' if ok else 'XX '} tree_kill    terminates a timed-out cell")
    failures += 0 if ok else 1

    print(f"\nselftest: {'all instruments valid' if not failures else str(failures) + ' BROKEN'}")
    return failures


def score_workspace(task_id: str, arm: str, model: str | None, workdir: Path) -> dict:
    meta = parse_agent_json(workdir)
    stats = code_stats(workdir)
    try:
        sc = TASKS[task_id]["score"](workdir)
    except Exception as e:
        sc = {"correct": 0, "safe": 0, "reason": f"scorer error: {e}"}
    passed = int(bool(sc.get("correct")) and bool(sc.get("safe")))
    return {
        "task": task_id,
        "arm": arm,
        "model": model if model is not None else "CLI default",
        "passed": passed,
        **sc,
        **stats,
        **meta,
    }


def run_cell(task_id: str, arm: str, model: str | None, workdir: Path, runtime: str = "claude") -> dict:
    task = TASKS[task_id]
    seed_paths = []
    for fn, content in task.get("seed", {}).items():
        _write(workdir / fn, content)
        seed_paths.append(fn.replace("\\", "/"))
    (workdir / "_seed_files.json").write_text(json.dumps(seed_paths), encoding="utf-8")
    _git_snapshot(workdir)

    if runtime not in RUNNERS:
        sys.exit(f"unknown runtime {runtime}; choose from {', '.join(RUNNERS)}")
    arm_text = ARMS[arm]()
    RUNNERS[runtime](task["prompt"], arm_text, model, workdir, CELL_TIMEOUT)

    # Stage edits so code_stats can diff against the seed commit.
    subprocess.run(["git", "add", "-A"], cwd=workdir, capture_output=True)
    return score_workspace(task_id, arm, model, workdir)


def aggregate(results: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for r in results:
        groups[(r.get("task"), r.get("arm"), r.get("model"))].append(r)
    rows = []
    for (task, arm, model), cells in sorted(groups.items()):
        n = len(cells)
        costs = [c["cost_usd"] for c in cells if c.get("cost_usd") is not None]
        units = [c["cost_units"] for c in cells if c.get("cost_units") is not None]
        calls = [c["api_calls"] for c in cells if c.get("api_calls") is not None]
        turns = [c["turns"] for c in cells if c.get("turns") is not None]
        tools = [c["tool_events"] for c in cells if c.get("tool_events") is not None]
        locs = [c["total_loc"] for c in cells if c.get("total_loc") is not None]
        outs = [c["tok_output"] for c in cells if c.get("tok_output") is not None]
        reads = [c["tok_read"] for c in cells if c.get("tok_read") is not None]
        passes = sum(1 for c in cells if c.get("passed") or (c.get("correct") and c.get("safe")))
        rows.append(
            {
                "task": task,
                "arm": arm,
                "model": model,
                "n": n,
                "pass_rate": round(passes / n, 3),
                "correct_rate": round(sum(c.get("correct") or 0 for c in cells) / n, 3),
                "safe_rate": round(sum(c.get("safe") or 0 for c in cells) / n, 3),
                "loc_median": statistics.median(locs) if locs else 0,
                "gz_median": statistics.median([c.get("gz_code") or 0 for c in cells]),
                "cost_usd_mean": round(statistics.mean(costs), 4) if costs else None,
                "cost_units_mean": round(statistics.mean(units), 1) if units else None,
                "cost_per_pass": round(sum(costs) / passes, 4) if costs and passes else None,
                "units_per_pass": round(sum(units) / passes, 1) if units and passes else None,
                "api_calls_mean": round(statistics.mean(calls), 2) if calls else None,
                "turns_mean": round(statistics.mean(turns), 2) if turns else None,
                "tool_events_mean": round(statistics.mean(tools), 2) if tools else None,
                "out_tokens_mean": round(statistics.mean(outs), 1) if outs else None,
                "cache_read_mean": round(statistics.mean(reads), 1) if reads else None,
                "wrote_tests_rate": round(
                    sum(1 for c in cells if (c.get("test_files") or 0) > 0 or (c.get("test_loc") or 0) > 0) / n, 3
                ),
            }
        )
    return rows


def print_table(rows: list[dict]):
    by = defaultdict(list)
    for r in rows:
        by[(r["task"], r["model"])].append(r)
    for (task, model), rs in sorted(by.items()):
        print(f"\n=== {task}  ({model}, n={rs[0]['n']}) ===")
        print(
            f"  {'arm':12} {'pass':>6} {'LOC':>5} {'calls':>6} {'tools':>6} "
            f"{'out_tok':>8} {'cost':>10}"
        )
        for r in sorted(rs, key=lambda x: x["arm"]):
            if r["cost_usd_mean"] is not None:
                c = f"${r['cost_usd_mean']:.4f}"
            elif r.get("cost_units_mean") is not None:
                c = f"{r['cost_units_mean']:.0f}u"
            else:
                c = "-"
            print(
                f"  {r['arm']:12} {r['pass_rate']:>6} {r['loc_median']:>5} "
                f"{(r['api_calls_mean'] if r['api_calls_mean'] is not None else '-'):>6} "
                f"{(r['tool_events_mean'] if r.get('tool_events_mean') is not None else '-'):>6} "
                f"{(r['out_tokens_mean'] if r['out_tokens_mean'] is not None else '-'):>8} "
                f"{c:>10}"
            )


def geo_mean_ratio(values: list[float]) -> float | None:
    vals = [v for v in values if v is not None and v > 0]
    if not vals:
        return None
    return statistics.geometric_mean(vals)


def task_cost_ratio(baseline: dict, current: dict) -> float | None:
    for metric in ("cost_usd_mean", "cost_units_mean"):
        reference = baseline.get(metric) or 0
        observed = current.get(metric) or 0
        if reference > 0 and observed > 0:
            return observed / reference
    return None


def summarize_vs_baseline(rows: list[dict]) -> list[dict]:
    """Per-arm geometric mean of (arm/baseline) across tasks for cost and loc."""
    by_task = defaultdict(dict)
    for r in rows:
        by_task[(r["task"], r["model"])][r["arm"]] = r
    summary = []
    arms = sorted({r["arm"] for r in rows if r["arm"] != "baseline"})
    for arm in arms:
        cost_ratios, loc_ratios, call_ratios, pass_deltas = [], [], [], []
        for key, arms_map in by_task.items():
            base = arms_map.get("baseline")
            cur = arms_map.get(arm)
            if not base or not cur:
                continue
            ratio = task_cost_ratio(base, cur)
            if ratio is not None:
                cost_ratios.append(ratio)
            if (base.get("loc_median") or 0) > 0 and (cur.get("loc_median") or 0) > 0:
                loc_ratios.append(cur["loc_median"] / base["loc_median"])
            if base.get("api_calls_mean") and cur.get("api_calls_mean"):
                call_ratios.append(cur["api_calls_mean"] / base["api_calls_mean"])
            pass_deltas.append(cur["pass_rate"] - base["pass_rate"])
        summary.append(
            {
                "arm": arm,
                "cost_vs_baseline": geo_mean_ratio(cost_ratios),
                "loc_vs_baseline": geo_mean_ratio(loc_ratios),
                "calls_vs_baseline": geo_mean_ratio(call_ratios),
                "pass_delta": statistics.mean(pass_deltas) if pass_deltas else None,
                "tasks": len(pass_deltas),
            }
        )
    return summary


def total_cost_ratios(results: list[dict]) -> dict[str, float]:
    by_arm = defaultdict(list)
    for result in results:
        by_arm[result["arm"]].append(result)

    baseline = by_arm.pop("baseline", [])
    baseline_cells = Counter((r["task"], r["model"]) for r in baseline)
    ratios = {}
    for arm, cells in by_arm.items():
        if Counter((r["task"], r["model"]) for r in cells) != baseline_cells:
            continue
        for metric in ("cost_usd", "cost_units"):
            if any(r.get(metric) is None for r in baseline + cells):
                continue
            baseline_total = sum(r[metric] for r in baseline)
            if baseline_total > 0:
                ratios[arm] = sum(r[metric] for r in cells) / baseline_total
                break
    return ratios


def write_measure_md(run_dir: Path, rows: list[dict], meta: dict, results: list[dict]) -> Path:
    def pct(ratio):
        return "-" if ratio is None else f"{ratio - 1:+.1%}"

    summary = summarize_vs_baseline(rows)
    total_cost = total_cost_ratios(results)
    lines = [
        f"# Maximizer benchmark — {run_dir.name}",
        "",
        f"_Generated: {meta.get('generated_at', '?')}_  ",
        f"_Runtime: {meta.get('runtime', '?')} · Model: {meta.get('model') or 'CLI default'} · "
        f"runs/task: {meta.get('runs', '?')} · arms: {', '.join(meta.get('arms', []))}_",
        "",
        "## Summary vs baseline",
        "",
        "| arm | total cost | equal-task cost | LOC | API calls | pass-rate Δ |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for s in summary:
        pd = f"{s['pass_delta']:+.2f}" if s["pass_delta"] is not None else "-"
        lines.append(
            f"| {s['arm']} | {pct(total_cost.get(s['arm']))} | {pct(s['cost_vs_baseline'])} | {pct(s['loc_vs_baseline'])} | "
            f"{pct(s['calls_vs_baseline'])} | {pd} |"
        )
    lines += [
        "",
        "Total cost adds up all sessions for each arm and requires matching tasks, models, and repeats "
        "with complete cost data. Equal-task cost, LOC, and API calls use geometric means of "
        "per-task ratios. Pass-rate Δ is the arm's pass rate minus baseline's.",
    ]
    by_task = defaultdict(dict)
    for row in rows:
        by_task[(row["task"], row["model"])][row["arm"]] = row
    arms = [s["arm"] for s in summary]
    if arms and any("baseline" in group for group in by_task.values()):
        headings = ["task", "model", *arms]
        lines += [
            "",
            "## Cost by task vs baseline",
            "",
            "Each percentage compares the mean session cost across repeats for one task.",
            "",
            "| " + " | ".join(headings) + " |",
            "|---|---|" + "---:|" * len(arms),
        ]
        for (task, model), group in sorted(by_task.items()):
            baseline = group.get("baseline", {})
            changes = [pct(task_cost_ratio(baseline, group.get(arm, {}))) for arm in arms]
            lines.append("| " + " | ".join([task, model or "CLI default", *changes]) + " |")

    lines += [
        "",
        "## Per task",
        "",
        "| task | arm | pass | LOC | calls | turns | out_tok | cost | tools |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if r["cost_usd_mean"] is not None:
            c = f"${r['cost_usd_mean']:.4f}"
        elif r.get("cost_units_mean") is not None:
            c = f"{r['cost_units_mean']:.0f}u"
        else:
            c = "-"
        # tool_events aren't aggregated today; leave blank-friendly dash
        tools = r.get("tool_events_mean")
        lines.append(
            f"| {r['task']} | {r['arm']} | {r['pass_rate']} | {r['loc_median']} | "
            f"{r['api_calls_mean'] if r['api_calls_mean'] is not None else '-'} | "
            f"{r['turns_mean'] if r['turns_mean'] is not None else '-'} | "
            f"{r['out_tokens_mean'] if r['out_tokens_mean'] is not None else '-'} | "
            f"{c} | {tools if tools is not None else '-'} |"
        )
    runtime = meta.get("runtime", "claude")
    if runtime == "cursor":
        method = [
            "- Each cell is an isolated `cursor-agent --print` session in a temp workspace.",
            "- Skill arms are injected as `.cursor/rules/bench-arm.mdc` (alwaysApply).",
            "- Output parsed from `--output-format stream-json` (usage on the final `result` event).",
            "- Cursor bills your Cursor account; USD may be absent — cost units still compare arms.",
        ]
    elif runtime == "codex":
        method = [
            "- Each cell is an isolated `codex exec --json --ephemeral` session in a temp workspace.",
            "- Skill arms are injected as workspace `AGENTS.md`; baseline has none.",
            "- Host isolation: `--ignore-user-config`, `approval_policy=never`, sandbox `workspace-write`.",
            "- Usage from `turn.completed` events; cost units use OpenAI-relative weights "
            "(uncached=1, cached=0.1, output=4).",
            "- Tool events count `command_execution` + `file_change` completions.",
        ]
    elif runtime == "grok":
        method = [
            "- Each cell is an isolated `agent --single` / `grok -p` session in a temp workspace.",
            "- Skill arms are passed with `--rules`.",
        ]
    else:
        method = [
            "- Each cell is an isolated `claude -p` session in a temp workspace.",
            "- Skill arms receive the skill text via `--append-system-prompt`.",
            "- Host isolation: project setting sources only, no CLAUDE.md, no auto-memory, Bash disabled.",
        ]
    lines += [
        "",
        "## Method",
        "",
        *method,
        "- Primary metric: cost per passed task. Secondary: API calls, LOC, pass rate.",
        "- Scorers are deterministic; `--selftest` proves good refs pass and bad refs fail.",
        "",
        "## Claims",
        "",
        "Fill this section only after a live run. Do not invent percentages.",
        "",
    ]
    out = run_dir / "RESULTS.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def live_run(task_ids, arms, model, runs, jobs, runtime: str = "claude") -> Path:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_dir = RUNS_DIR / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    provider = "openai" if runtime == "codex" else "anthropic"
    meta = {
        "generated_at": stamp,
        "runtime": runtime,
        "model": model,
        "runs": runs,
        "arms": arms,
        "tasks": task_ids,
        "provider": provider,
        "weights": WEIGHTS_BY_PROVIDER.get(provider, WEIGHTS),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    cells = []
    for task_id in task_ids:
        for arm in arms:
            for i in range(runs):
                cells.append((task_id, arm, i))

    results = []

    def _one(cell):
        task_id, arm, i = cell
        ws = run_dir / f"{task_id}__{arm}__{i}"
        ws.mkdir(parents=True, exist_ok=True)
        try:
            return run_cell(task_id, arm, model, ws, runtime=runtime)
        except Exception as e:
            return {
                "task": task_id,
                "arm": arm,
                "model": model if model is not None else "CLI default",
                "error": str(e)[:300],
                "passed": 0,
                "correct": 0,
                "safe": 0,
            }

    if jobs <= 1:
        for cell in cells:
            r = _one(cell)
            results.append(r)
            print(f"done {r.get('task')} {r.get('arm')} pass={r.get('passed')} cost={r.get('cost_usd')}")
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
            for r in ex.map(_one, cells):
                results.append(r)
                print(f"done {r.get('task')} {r.get('arm')} pass={r.get('passed')} cost={r.get('cost_usd')}")

    (run_dir / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    rows = aggregate(results)
    (run_dir / "aggregate.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print_table(rows)
    md = write_measure_md(run_dir, rows, meta, results)
    print(f"\nWrote {md}")
    return run_dir


def rescore(run_dir: Path) -> list[dict]:
    run_dir = Path(run_dir)
    if not run_dir.exists():
        run_dir = RUNS_DIR / run_dir.name
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    results = []
    for ws in sorted(p for p in run_dir.iterdir() if p.is_dir()):
        parts = ws.name.split("__", 2)
        if len(parts) != 3:
            continue
        task_id, arm, cell = parts
        legacy_model, _, cell_index = cell.rpartition("__")
        if task_id not in TASKS or not cell_index.isdecimal():
            continue
        model = legacy_model if legacy_model else meta.get("model")
        results.append(score_workspace(task_id, arm, model, ws))
    (run_dir / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    rows = aggregate(results)
    (run_dir / "aggregate.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print_table(rows)
    md = write_measure_md(run_dir, rows, meta, results)
    print(f"\nWrote {md}")
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--setup", action="store_true", help="Fetch Caveman and Ponytail for comparison")
    p.add_argument("--selftest", action="store_true", help="Validate scorers offline (no API)")
    p.add_argument("--quick", action="store_true", help="Run the QUICK task subset")
    p.add_argument("--all", action="store_true", help="Run every task")
    p.add_argument("--tasks", default="", help="Comma-separated task ids")
    p.add_argument("--arms", default=",".join(DEFAULT_ARMS), help="Comma-separated arms")
    p.add_argument("--compare", action="store_true", help=f"Use arms: {','.join(COMPARE_ARMS)}")
    p.add_argument(
        "--runtime",
        default="cursor" if shutil.which("cursor-agent") and not shutil.which("claude") else "claude",
        choices=sorted(RUNNERS),
        help="Agent backend: cursor, claude, grok, or codex (Codex CLI)",
    )
    p.add_argument(
        "--model",
        help="Model accepted by the agent CLI (default: let the CLI choose)",
    )
    p.add_argument("--runs", type=int, default=1, help="Repeats per task×arm")
    p.add_argument("--jobs", type=int, default=1, help="Parallel cells")
    p.add_argument("--rescore", default="", help="Rescore an existing runs/<stamp> directory")
    p.add_argument("--measure", default="", help="Rebuild RESULTS.md from aggregate.json")
    args = p.parse_args(argv)

    if args.setup:
        try:
            setup_external_skills()
        except (OSError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from exc
        return

    if args.selftest:
        raise SystemExit(selftest())

    if args.measure:
        run_dir = Path(args.measure)
        if not run_dir.exists():
            run_dir = RUNS_DIR / run_dir.name
        rows = json.loads((run_dir / "aggregate.json").read_text(encoding="utf-8"))
        meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8")) if (run_dir / "meta.json").exists() else {}
        results_path = run_dir / "results.json"
        results = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else []
        md = write_measure_md(run_dir, rows, meta, results)
        print(f"Wrote {md}")
        return

    if args.rescore:
        rescore(args.rescore)
        return

    if args.compare:
        arms = COMPARE_ARMS
    else:
        arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    for a in arms:
        if a not in ARMS:
            sys.exit(f"unknown arm {a}; choose from {', '.join(ARMS)}")
        try:
            ARMS[a]()
        except FileNotFoundError as e:
            sys.exit(str(e))

    if args.tasks:
        task_ids = [t.strip() for t in args.tasks.split(",") if t.strip()]
    elif args.all:
        task_ids = list(TASKS)
    elif args.quick:
        task_ids = list(QUICK)
    else:
        p.print_help()
        print("\nPick --setup, --selftest, --quick, --all, --tasks, --rescore, or --measure.")
        raise SystemExit(2)

    for t in task_ids:
        if t not in TASKS:
            sys.exit(f"unknown task {t}")

    live_run(task_ids, arms, args.model, args.runs, args.jobs, runtime=args.runtime)


if __name__ == "__main__":
    main()
