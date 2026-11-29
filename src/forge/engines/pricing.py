"""Cost estimates from a price table. Every figure from here is an estimate."""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any


@cache
def _load(path: str) -> dict[str, dict[str, Any]]:
    if path:
        text = Path(path).expanduser().read_text()
    else:
        text = resources.files("forge.data").joinpath("prices.json").read_text()
    data = json.loads(text)
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def price_of(model: str, prices_path: str = "") -> dict[str, Any] | None:
    table = _load(prices_path)
    if model in table:
        return table[model]
    # "claude-sonnet-5-5[1m]" and dated ids price as their base model.
    base = model.split("[")[0]
    for name, row in table.items():
        if base == name or base.startswith(name + "-"):
            return row
    return None


def estimate(
    model: str,
    *,
    inputs: int = 0,
    cached: int = 0,
    written: int = 0,
    output: int = 0,
    prices_path: str = "",
) -> float | None:
    """Dollars for these token counts, or None when the model has no price."""
    row = price_of(model, prices_path)
    if row is None:
        return None
    per = 1_000_000
    return (
        inputs * float(row.get("input", 0))
        + cached * float(row.get("cached_input", row.get("input", 0)))
        + written * float(row.get("cache_write", row.get("input", 0)))
        + output * float(row.get("output", 0))
    ) / per


def estimate_usage(model_usage: dict[str, dict[str, int]], prices_path: str = "") -> float | None:
    """Price a Claude-style ``modelUsage`` map. Every model in it must have a
    price: a figure that left one out would read as the whole session's."""
    total = 0.0
    if not model_usage:
        return None
    for model, tokens in model_usage.items():
        part = estimate(
            model,
            inputs=tokens.get("inputTokens", 0),
            cached=tokens.get("cacheReadInputTokens", 0),
            written=tokens.get("cacheCreationInputTokens", 0),
            output=tokens.get("outputTokens", 0),
            prices_path=prices_path,
        )
        if part is None:
            return None
        total += part
    return total
