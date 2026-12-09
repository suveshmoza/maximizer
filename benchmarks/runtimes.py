"""Agent runtimes for the maximizer benchmark.

claude  — Claude Code CLI (`claude -p`)
cursor  — Cursor Agent CLI (`cursor-agent --print`)
grok    — Grok Build / local agent CLI (`agent` or `grok -p`)
codex   — Codex CLI (`codex exec --json`)
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from .cost import cost_units, split_openai_usage, split_usage

NO_RUN = (
    "Write the implementation (include a small test or assert self-check if the "
    "logic has a branch, loop, parser, money, or security). Do not run a server, "
    "install packages, or open a browser — write the code and stop."
)

def _write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def seed_arm_rules(workdir: Path, arm_text: str | None) -> None:
    """Cursor loads project rules from .cursor/rules. Baseline leaves none."""
    rules = workdir / ".cursor" / "rules"
    if rules.exists():
        for p in rules.glob("*.mdc"):
            p.unlink()
    if not arm_text:
        return
    body = (
        "---\n"
        "description: Benchmark arm instructions\n"
        "alwaysApply: true\n"
        "---\n\n"
        f"{arm_text}\n\n"
        f"{NO_RUN}\n"
    )
    _write(rules / "bench-arm.mdc", body)


def seed_agents_md(workdir: Path, arm_text: str | None) -> None:
    """Codex loads AGENTS.md from the workspace root. Baseline leaves none."""
    path = workdir / "AGENTS.md"
    if path.exists():
        path.unlink()
    if not arm_text:
        return
    _write(path, arm_text.rstrip() + "\n\n" + NO_RUN + "\n")


def _load_agent_payload(workdir: Path):
    for name in ("_agent.json", "_claude.json"):
        path = workdir / name
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return {"error": "bad_agent_json"}
    return None


def _is_codex_events(data) -> bool:
    return isinstance(data, list) and any(
        isinstance(x, dict) and x.get("type") in ("thread.started", "turn.completed", "turn.started")
        for x in data
    )


def _reported_models(events: list) -> list[str]:
    models = set()
    for event in events:
        if not isinstance(event, dict):
            continue
        model = event.get("model")
        if isinstance(model, str) and model:
            models.add(model)
        usage = event.get("modelUsage")
        if isinstance(usage, dict):
            models.update(usage)
    return sorted(models)


def _parse_codex_events(events: list) -> dict:
    usage_acc = {
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
    }
    turns = 0
    tool_events = 0
    messages = []
    thread_id = None
    for ev in events:
        if not isinstance(ev, dict):
            continue
        t = ev.get("type")
        if t == "thread.started":
            thread_id = ev.get("thread_id") or thread_id
        elif t == "turn.completed":
            turns += 1
            u = ev.get("usage") or {}
            for k in usage_acc:
                usage_acc[k] += u.get(k, 0) or 0
        elif t == "item.completed":
            item = ev.get("item") or {}
            it = item.get("type")
            if it in ("command_execution", "file_change"):
                tool_events += 1
            elif it == "agent_message" and item.get("text"):
                messages.append(item["text"])
    split = split_openai_usage(usage_acc)
    result_text = "\n".join(messages)
    return {
        "cost_usd": None,
        "duration_ms": None,
        "turns": turns or None,
        "result_text": result_text,
        **{f"tok_{k}": v for k, v in split.items()},
        "cost_units": cost_units(split, provider="openai"),
        "api_calls": max(1, turns or 1),
        "tool_events": tool_events,
        "session_id": thread_id,
        "reply_words": len(result_text.split()),
        "reported_models": _reported_models(events),
        "provider": "openai",
    }


def _parse_cursor_events(data: list) -> dict:
    result = next(
        (x for x in reversed(data) if isinstance(x, dict) and x.get("type") == "result"),
        None,
    )
    if result is None:
        result = data[-1] if data else {}
    usage = result.get("usage") or {}
    split = {
        "input": usage.get("inputTokens") or usage.get("input_tokens") or 0,
        "output": usage.get("outputTokens") or usage.get("output_tokens") or 0,
        "read": usage.get("cacheReadTokens") or usage.get("cache_read_input_tokens") or 0,
        "write_5m": usage.get("cacheWriteTokens")
        or usage.get("cache_creation_input_tokens")
        or 0,
        "write_1h": 0,
    }
    tool_events = sum(
        1
        for x in data
        if isinstance(x, dict)
        and x.get("type") == "tool_call"
        and x.get("subtype") in (None, "started", "completed")
    )
    assistant_events = sum(1 for x in data if isinstance(x, dict) and x.get("type") == "assistant")
    meta = {
        "cost_usd": result.get("total_cost_usd"),
        "duration_ms": result.get("duration_ms"),
        "turns": result.get("num_turns") or assistant_events or None,
        "result_text": result.get("result") or "",
        **{f"tok_{k}": v for k, v in split.items()},
        "cost_units": cost_units(split),
        "api_calls": max(1, assistant_events or 1),
        "tool_events": tool_events,
        "session_id": result.get("session_id"),
        "reported_models": _reported_models(data),
        "provider": "anthropic",
    }
    meta["reply_words"] = len(str(meta["result_text"]).split())
    return meta


def parse_agent_json(workdir: Path) -> dict:
    """Normalize runtime output into the metrics dict score_workspace expects."""
    data = _load_agent_payload(workdir)
    if data is None:
        return {}
    if isinstance(data, dict) and data.get("error") == "bad_agent_json":
        return data

    if _is_codex_events(data):
        return _parse_codex_events(data)

    if isinstance(data, list):
        # Cursor stream-json (or unknown list): prefer result-typed events.
        if any(isinstance(x, dict) and x.get("type") == "result" for x in data):
            return _parse_cursor_events(data)
        # Fall through: maybe a Claude list-wrapped object.
        data = next(
            (x for x in reversed(data) if isinstance(x, dict) and ("usage" in x or "result" in x)),
            data[-1] if data else {},
        )

    if not isinstance(data, dict):
        return {"error": "bad_agent_json"}

    u = data.get("usage") or {}
    split = split_usage(u)
    meta = {
        "cost_usd": data.get("total_cost_usd"),
        "duration_ms": data.get("duration_ms"),
        "turns": data.get("num_turns"),
        "denials": len(data.get("permission_denials") or []),
        "result_text": data.get("result") or "",
        **{f"tok_{k}": v for k, v in split.items()},
        "cost_units": cost_units(split),
        "api_calls": 1,
        "reported_models": _reported_models([data]),
        "provider": "anthropic",
    }
    meta["reply_words"] = len(meta["result_text"].split())
    return meta


def run_claude(prompt: str, arm_text: str | None, model: str | None, workdir: Path, timeout: int) -> None:
    claude = shutil.which("claude")
    if not claude:
        sys.exit("claude CLI not found on PATH (install Claude Code or use --runtime cursor)")
    append = NO_RUN if not arm_text else arm_text + "\n\n" + NO_RUN
    cmd = [
        claude,
        "-p",
        prompt,
        *(("--model", model) if model is not None else ()),
        "--permission-mode",
        "bypassPermissions",
        "--output-format",
        "json",
        "--setting-sources",
        "project",
        "--strict-mcp-config",
        "--disallowedTools",
        "Bash",
        "--append-system-prompt",
        append,
    ]
    out_path, err_path = workdir / "_agent.json", workdir / "_agent.stderr.txt"
    env = {
        **os.environ,
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    }
    _run(cmd, workdir, out_path, err_path, env, timeout)


def run_cursor(prompt: str, arm_text: str | None, model: str | None, workdir: Path, timeout: int) -> None:
    binary = shutil.which("cursor-agent")
    if not binary:
        sys.exit(
            "cursor-agent not found on PATH. Install the Cursor CLI, run "
            "`cursor-agent login` (or set CURSOR_API_KEY), then retry."
        )
    seed_arm_rules(workdir, arm_text)
    full_prompt = f"{prompt}\n\n{NO_RUN}"
    cmd = [
        binary,
        "--print",
        "--force",
        "--workspace",
        str(workdir),
        *(("--model", model) if model is not None else ()),
        "--output-format",
        "stream-json",
        full_prompt,
    ]
    out_path, err_path = workdir / "_agent.stream.jsonl", workdir / "_agent.stderr.txt"
    _run(cmd, workdir, out_path, err_path, {**os.environ}, timeout)
    _collapse_jsonl(out_path, workdir / "_agent.json")


def run_grok(prompt: str, arm_text: str | None, model: str | None, workdir: Path, timeout: int) -> None:
    binary = shutil.which("agent") or shutil.which("grok")
    if not binary:
        sys.exit("agent/grok CLI not found on PATH")
    append = NO_RUN if not arm_text else arm_text + "\n\n" + NO_RUN
    rules_file = workdir / "_arm_rules.txt"
    rules_file.write_text(append, encoding="utf-8")
    cmd = [
        binary,
        "--single",
        prompt,
        "--cwd",
        str(workdir),
        *(("--model", model) if model is not None else ()),
        "--always-approve",
        "--no-memory",
        "--no-alt-screen",
        "--disallowed-tools",
        "Bash",
        "--rules",
        str(rules_file),
        "--output-format",
        "json",
    ]
    out_path, err_path = workdir / "_agent.json", workdir / "_agent.stderr.txt"
    _run(cmd, workdir, out_path, err_path, {**os.environ}, timeout)


def run_codex(prompt: str, arm_text: str | None, model: str | None, workdir: Path, timeout: int) -> None:
    binary = shutil.which("codex")
    if not binary:
        sys.exit("codex CLI not found on PATH (install Codex CLI, then retry)")
    seed_agents_md(workdir, arm_text)
    full_prompt = f"{prompt}\n\n{NO_RUN}"
    effort = os.environ.get("MAXIMIZER_CODEX_EFFORT", "medium")
    cmd = [
        binary,
        "exec",
        "--json",
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "-C",
        str(workdir),
        "-s",
        "workspace-write",
        *(("-m", model) if model is not None else ()),
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-c",
        'approval_policy="never"',
        full_prompt,
    ]
    out_path, err_path = workdir / "_agent.stream.jsonl", workdir / "_agent.stderr.txt"
    _run(cmd, workdir, out_path, err_path, {**os.environ}, timeout)
    _collapse_jsonl(out_path, workdir / "_agent.json")


def _collapse_jsonl(src: Path, dest: Path) -> None:
    events = []
    if src.exists():
        for line in src.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    dest.write_text(json.dumps(events), encoding="utf-8")


def _run(cmd, workdir, out_path, err_path, env, timeout):
    def tree_kill(proc):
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

    try:
        with open(out_path, "wb") as so, open(err_path, "wb") as se:
            proc = subprocess.Popen(
                cmd,
                cwd=str(workdir),
                stdin=subprocess.DEVNULL,
                stdout=so,
                stderr=se,
                env=env,
                start_new_session=(os.name != "nt"),
            )
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                tree_kill(proc)
                try:
                    proc.wait(timeout=15)
                except Exception:
                    pass
                se.write(f"\n[KILLED after {timeout}s timeout]".encode())
    except Exception as e:
        out_path.write_text(json.dumps({"error": str(e)[:300]}), encoding="utf-8")


RUNNERS = {
    "claude": run_claude,
    "cursor": run_cursor,
    "grok": run_grok,
    "codex": run_codex,
}
