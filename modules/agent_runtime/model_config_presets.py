"""Built-in official r2/r3 model presets derived from frozen price tables."""

from __future__ import annotations

import json
from pathlib import Path

from packages.contracts.agent.model_configs import CustomModelPricing, CustomModelSpec, ModelRateTier

_PRICE_DIR = Path(__file__).resolve().parents[2] / "packages/contracts/data/model_prices"
_OFFICIAL_R2 = json.loads((_PRICE_DIR / "official-model-prices-r2.json").read_text(encoding="utf-8"))
_OFFICIAL_R3 = json.loads((_PRICE_DIR / "official-model-prices-r3.json").read_text(encoding="utf-8"))
_OFFICIAL_PRESETS_CACHE: tuple[CustomModelSpec, ...] | None = None


def official_model_presets() -> tuple[CustomModelSpec, ...]:
    """Build reusable UI/API model presets from the frozen official r2/r3 price tables."""
    global _OFFICIAL_PRESETS_CACHE
    if _OFFICIAL_PRESETS_CACHE is not None:
        return _OFFICIAL_PRESETS_CACHE
    items: list[CustomModelSpec] = []
    for model_id, spec in _OFFICIAL_R2["models"].items():
        short_rates = spec["rates_usd_per_million_tokens"]["short"]
        long_rates = spec["rates_usd_per_million_tokens"]["long"]
        tier_multipliers: dict[str, str] = {_OFFICIAL_R2["service_tier"]: "1"}
        if model_id in _OFFICIAL_R3["models"]:
            tier_multipliers[_OFFICIAL_R3["service_tier"]] = "3"
        items.append(CustomModelSpec(
            model_id=model_id,
            display_name=f"{model_id} (官方 r2)",
            context_window_tokens=spec["context_window_tokens"],
            max_output_tokens=spec["maximum_output_tokens"],
            response_model_match="exact",
            pricing=CustomModelPricing(
                basis="official_snapshot",
                currency=_OFFICIAL_R2["currency"],
                token_unit=_OFFICIAL_R2["token_unit"],
                short=ModelRateTier(
                    input_rate=short_rates["uncached_input"],
                    output_rate=short_rates["output"],
                    cached_input_rate=short_rates["cached_input"],
                    cache_write_rate=short_rates["cache_write"],
                ),
                long_context_threshold_tokens=spec["long_context_threshold_tokens"],
                long=ModelRateTier(
                    input_rate=long_rates["uncached_input"],
                    output_rate=long_rates["output"],
                    cached_input_rate=long_rates["cached_input"],
                    cache_write_rate=long_rates["cache_write"],
                ),
                missing_cache_policy="strict",
                service_tier_multipliers=tier_multipliers,
            ),
        ))
    _OFFICIAL_PRESETS_CACHE = tuple(items)
    return _OFFICIAL_PRESETS_CACHE
