"""Relative cost units for comparing agent sessions without a price table.

Anthropic weights match list-price ratios (fresh input = 1).
OpenAI weights treat uncached input = 1, cached input ≈ 0.1×, output ≈ 4×,
and ignore cache writes (usually zero on OpenAI).
"""
WEIGHTS = {
    "input": 1.0,
    "write_5m": 1.25,
    "write_1h": 2.0,
    "read": 0.1,
    "output": 5.0,
}

WEIGHTS_OPENAI = {
    "input": 1.0,
    "write_5m": 0.0,
    "write_1h": 0.0,
    "read": 0.1,
    "output": 4.0,
}

WEIGHTS_BY_PROVIDER = {
    "anthropic": WEIGHTS,
    "openai": WEIGHTS_OPENAI,
}


def cost_units(usage: dict, provider: str = "anthropic") -> float:
    """usage keys: input, write_5m, write_1h, read, output (token counts)."""
    weights = WEIGHTS_BY_PROVIDER.get(provider, WEIGHTS)
    return sum(usage.get(k, 0) * w for k, w in weights.items())


def split_usage(u: dict) -> dict:
    """Map a Claude Code / Anthropic usage block into the keys above."""
    split = u.get("cache_creation") or {}
    write_1h = split.get("ephemeral_1h_input_tokens", 0) or 0
    write_total = u.get("cache_creation_input_tokens", 0) or 0
    return {
        "input": u.get("input_tokens", 0) or 0,
        "write_1h": write_1h,
        "write_5m": max(0, write_total - write_1h),
        "read": u.get("cache_read_input_tokens", 0) or 0,
        "output": u.get("output_tokens", 0) or 0,
    }


def split_openai_usage(u: dict) -> dict:
    """Map a Codex / OpenAI usage block.

    Codex reports input_tokens that already include cached_input_tokens.
    We split into uncached (input) and cached (read).
    """
    total_in = u.get("input_tokens", 0) or 0
    cached = u.get("cached_input_tokens", 0) or 0
    write = u.get("cache_write_input_tokens", 0) or 0
    output = u.get("output_tokens", 0) or 0
    return {
        "input": max(0, total_in - cached),
        "write_1h": 0,
        "write_5m": write,
        "read": cached,
        "output": output,
    }
