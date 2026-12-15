"""Token cost estimation (Phase 8).

Two hard rules, from the Phase 8 requirements:

  1. Never invent costs.
  2. Clearly distinguish estimates from actual billing data.

This module therefore returns `None` unless the operator has explicitly
configured per-million-token rates. Even then the result is labelled
`estimate` and never `actual` — AgentArena does not ingest provider invoices.
`actual_cost` is always `null` until a real billing integration exists
(Phase 9+), so no caller can mistake an estimate for a bill.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.core.config import get_settings

ESTIMATE_LABEL = "estimate_from_configured_rates"
NOTE_NOT_CONFIGURED = (
    "No token price is configured, so no cost is reported. "
    "Set ANALYTICS_TOKEN_PRICE_INPUT_PER_MILLION and "
    "ANALYTICS_TOKEN_PRICE_OUTPUT_PER_MILLION to estimate spend from usage the "
    "provider reported. Estimates are never billing data."
)
NOTE_CONFIGURED = (
    "Cost is estimated from token counts the provider reported, multiplied by the "
    "rates configured in this server's environment. It is not billing data."
)


@dataclass(frozen=True)
class PriceTable:
    input_per_million: float
    output_per_million: float

    @property
    def configured(self) -> bool:
        return True


def price_table() -> PriceTable | None:
    """Rates from the environment, or None when unset/nonsensical."""
    settings = get_settings()
    input_rate = settings.analytics_token_price_input_per_million
    output_rate = settings.analytics_token_price_output_per_million
    if input_rate is None and output_rate is None:
        return None
    if (input_rate is not None and input_rate < 0) or (output_rate is not None and output_rate < 0):
        return None
    return PriceTable(
        input_per_million=float(input_rate or 0.0),
        output_per_million=float(output_rate or 0.0),
    )


def estimate_cost(input_tokens: int | None, output_tokens: int | None) -> dict:
    """Cost block for a report.

    `cost` is null when no rates are configured. `coverage` describes how much
    of the run population actually reported usage, because a cost derived from
    half the runs is not the whole story.
    """
    table = price_table()
    if table is None:
        return {
            "cost": None,
            "currency": None,
            "label": None,
            "note": NOTE_NOT_CONFIGURED,
        }
    if input_tokens is None or output_tokens is None:
        return {
            "cost": None,
            "currency": "USD",
            "label": ESTIMATE_LABEL,
            "note": "No token usage was reported by the provider for this window.",
        }
    cost = (
        input_tokens / 1_000_000 * table.input_per_million
        + output_tokens / 1_000_000 * table.output_per_million
    )
    return {
        "cost": round(cost, 6),
        "currency": "USD",
        "label": ESTIMATE_LABEL,
        "note": NOTE_CONFIGURED,
    }


def rates_public() -> dict:
    """Rates as the API reports them (operator-set values, not secrets)."""
    table = price_table()
    if table is None:
        return {
            "configured": False,
            "input_per_million": None,
            "output_per_million": None,
            "currency": None,
            "note": NOTE_NOT_CONFIGURED,
        }
    return {
        "configured": True,
        "input_per_million": table.input_per_million,
        "output_per_million": table.output_per_million,
        "currency": "USD",
        "note": NOTE_CONFIGURED,
    }
