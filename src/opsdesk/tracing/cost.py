"""Token cost from a price table. Prices are data, never hardcoded in logic."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel

_MILLION = Decimal(1_000_000)
_DEFAULT_FILE = Path(__file__).with_name("default_prices.yaml")


class ModelPrice(BaseModel):
    input: Decimal
    output: Decimal
    cache_read: Decimal | None = None  # None -> input * table.cache_read_multiplier
    cache_write: Decimal | None = None  # None -> input * table.cache_write_multiplier


class PriceTable(BaseModel):
    as_of: str = "unknown"
    cache_read_multiplier: Decimal = Decimal("0.1")
    cache_write_multiplier: Decimal = Decimal("1.25")
    models: dict[str, ModelPrice] = {}

    @classmethod
    def load(cls, path: Path | str | None = None) -> PriceTable:
        """Load a price file; with no path, the table shipped with the package."""
        raw = yaml.safe_load(Path(path or _DEFAULT_FILE).read_text(encoding="utf-8"))
        return cls(**raw)

    def cost(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> Decimal | None:
        """USD for one call, or None when the model has no price (never guessed).

        The API reports input, cache-read and cache-write tokens separately and additively, so
        each is priced at its own rate.
        """
        price = self.models.get(model)
        if price is None:
            return None
        read = (
            price.cache_read
            if price.cache_read is not None
            else (price.input * self.cache_read_multiplier)
        )
        write = (
            price.cache_write
            if price.cache_write is not None
            else (price.input * self.cache_write_multiplier)
        )
        total = (
            input_tokens * price.input
            + output_tokens * price.output
            + cache_read_tokens * read
            + cache_write_tokens * write
        ) / _MILLION
        return total.quantize(Decimal("0.000001"))
