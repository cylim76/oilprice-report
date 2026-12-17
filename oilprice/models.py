from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


BENCHMARKS = ("BRENT", "WTI", "DUBAI")
BENCHMARK_COLUMNS = {
    "BRENT": "brent",
    "WTI": "wti",
    "DUBAI": "dubai",
}
BENCHMARK_SOURCES = {
    "BRENT": "EIA_RBRTE_D",
    "WTI": "EIA_RWTC_D",
    "DUBAI": "OPINET_DUBAI_SPOT",
}
SOURCE_BENCHMARKS = {
    "EIA_SPOT": ("BRENT", "WTI"),
    "OPINET_DUBAI": ("DUBAI",),
}


@dataclass(frozen=True)
class DailyPrice:
    price_date: date
    benchmark: str
    value: Decimal
    source_code: str

    def __post_init__(self) -> None:
        if self.benchmark not in BENCHMARKS:
            raise ValueError(f"Unsupported benchmark: {self.benchmark}")
        if not self.value.is_finite():
            raise ValueError("Price must be finite")


@dataclass(frozen=True)
class FetchResult:
    source_code: str
    records: tuple[DailyPrice, ...]
    raw_bytes: bytes
    raw_extension: str
    http_status: int = 200
    release_date: date | None = None

    @property
    def latest_date(self) -> date | None:
        return max((row.price_date for row in self.records), default=None)


@dataclass(frozen=True)
class DieselPriceEvent:
    effective_date: date
    price_cny_l: Decimal
    change_cny_l: Decimal | None

    def __post_init__(self) -> None:
        if not self.price_cny_l.is_finite() or self.price_cny_l <= 0:
            raise ValueError("Diesel price must be a positive finite number")
        if self.change_cny_l is not None and not self.change_cny_l.is_finite():
            raise ValueError("Diesel price change must be finite")


@dataclass(frozen=True)
class DieselFetchResult:
    source_code: str
    records: tuple[DieselPriceEvent, ...]
    raw_bytes: bytes
    raw_extension: str
    http_status: int = 200
    release_date: date | None = None

    @property
    def latest_date(self) -> date | None:
        return max((row.effective_date for row in self.records), default=None)
