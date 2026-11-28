#!/usr/bin/env python3
"""Price calculations for the api-call-guardrail skill.

Two billing models are deliberately separate:

* ``per_call_cost`` for ordinary API calls paid once per request.
* ``llm_cost_from_tokens`` / ``llm_cost_from_text`` for token-priced LLM calls.

The dashboard also uses these functions, so the project and the report agree.
Never mix a per-call price with an LLM token price.

For LLM calls, prefer the usage returned by the provider:
``prompt_tokens`` / ``completion_tokens`` (or the provider's equivalent).
When usage is unavailable, estimate from the actual prompt and completion
text. Token estimation is approximate; label the result as estimated.
"""

from __future__ import annotations

import math
from typing import Optional, Union

Number = Union[int, float]


def _non_negative(value: Number, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} must be a finite, non-negative number")
    return number


def _token_count(value: Number, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} must be a finite, non-negative number")
    return number


def per_call_cost(amount: Number, calls: Number) -> float:
    """Cost for ordinary per-request APIs: unit price x actual calls."""
    unit = _non_negative(amount, "amount")
    count = _non_negative(calls, "calls")
    return round(unit * count, 6)


def tokens_to_price(tokens: Number, price_per_million: Number) -> float:
    """Convert a token count and a per-million-token price into cost."""
    count = _token_count(tokens, "tokens")
    price = _non_negative(price_per_million, "price_per_million")
    return round((count / 1_000_000.0) * price, 6)


def llm_cost_from_tokens(
    prompt_tokens: Number,
    completion_tokens: Number,
    input_per_million: Number,
    output_per_million: Number,
) -> float:
    """Cost for token-priced LLM calls using actual or estimated token counts.

    Input and output prices are separate because providers commonly charge
    different rates. Call this function only for LLM-style API types.
    """
    return round(
        tokens_to_price(prompt_tokens, input_per_million)
        + tokens_to_price(completion_tokens, output_per_million),
        6,
    )


def to_per_million(amount: Number, per: str = "1M") -> float:
    """Normalize a user's token price to a price per 1,000,000 tokens.

    Accepts per-token, per-1K, per-1M, and plain numeric token blocks. Example:
    ``to_per_million(0.002, "1K")`` returns 2.0.
    """
    price = _non_negative(amount, "amount")
    label = str(per or "1M").strip().lower().replace(" ", "").replace(",", "")
    if label in {"token", "tokens", "1token", "pertoken", "per1token"}:
        return round(price * 1_000_000, 6)
    if label in {"1k", "1000", "per1k", "1000tokens", "1ktoken", "1ktokens", "per1ktokens"}:
        return round(price * 1_000, 6)
    if label in {"1m", "1000000", "per1m", "1000000tokens", "million", "permillion",
                "1mtoken", "1mtokens", "per1mtokens"}:
        return round(price, 6)
    try:
        block = float(label)
    except ValueError:
        raise ValueError("per must be a token block such as 1K or 1M") from None
    if not math.isfinite(block) or block <= 0:
        raise ValueError("per must be a positive token block")
    return round(price * (1_000_000.0 / block), 6)


def estimate_tokens(text: str, message_overhead: int = 0) -> int:
    """Approximate tokens from text.

    This is a deliberately simple, provider-independent estimate:
    CJK characters count as one token each; other characters count as roughly
    four per token. Prefer provider usage whenever it is available.
    """
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    cjk = 0
    for char in text:
        code = ord(char)
        if (
            0x3400 <= code <= 0x4DBF
            or 0x4E00 <= code <= 0x9FFF
            or 0xF900 <= code <= 0xFAFF
        ):
            cjk += 1
    other = max(0, len(text) - cjk)
    estimated = cjk + math.ceil(other / 4.0)
    if message_overhead:
        estimated += max(0, int(message_overhead))
    return max(1, estimated) if text else 0


def llm_cost_from_text(
    prompt_text: str,
    completion_text: str,
    input_per_million: Number,
    output_per_million: Number,
    message_overhead: int = 0,
) -> float:
    """Estimate LLM cost from prompt and completion text.

    Use this only when the provider did not return token usage. The result is
    an estimate, not a provider-billed amount.
    """
    prompt_tokens = estimate_tokens(prompt_text, message_overhead)
    completion_tokens = estimate_tokens(completion_text)
    return llm_cost_from_tokens(
        prompt_tokens,
        completion_tokens,
        input_per_million,
        output_per_million,
    )
