"""Token-based cost estimates using deployment-supplied pricing."""

from __future__ import annotations


def estimate_model_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    pricing: dict[str, dict[str, float]],
) -> float | None:
    """Estimate one model call group from USD-per-million-token rates."""
    if input_tokens == 0 and output_tokens == 0:
        return 0.0
    rates = pricing.get(model)
    if not rates:
        return None
    input_rate = rates.get("input_per_1m_tokens")
    output_rate = rates.get("output_per_1m_tokens")
    if input_rate is None or output_rate is None:
        return None
    return round(
        (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000,
        6,
    )


def estimate_pipeline_cost_usd(
    phases: list[tuple[str, int, int]],
    pricing: dict[str, dict[str, float]],
) -> float | None:
    """Estimate combined phases, returning None rather than a partial estimate."""
    total = 0.0
    for model, input_tokens, output_tokens in phases:
        estimate = estimate_model_cost_usd(
            model,
            input_tokens,
            output_tokens,
            pricing,
        )
        if estimate is None:
            return None
        total += estimate
    return round(total, 6)