"""Deterministic synthetic transaction generator (ARCHITECTURE.md sections 4.4 and 5).

Reproducibility rules: one ``np.random.default_rng(seed)`` threads through every draw (in a fixed
order), ids come from counters, timestamps are offsets from a fixed ``start`` (never ``now()``),
output is sorted by ``(timestamp, transaction_id)`` and floats are rounded (amount 2 dp, lat/lon
4 dp). The same config therefore produces a byte-identical CSV.

Fraud is injected as *events* (one event = 1..13 fraud rows) until exactly
``round(fraud_rate * n_transactions)`` fraud rows exist; legitimate rows fill the remainder, so the
total is exactly ``n_transactions`` (malformed rows from ``invalid_rate`` are appended on top).

Realism (T13). A generator in which every fraud row is loud and every legit row is quiet yields a
near-perfect model (test ROC-AUC ~ 1.0), which is not credible. Three mechanisms blur the boundary
while keeping every fraud row labelled with one of the five ``FraudPattern`` values:

* **Subtle fraud** (``subtle_fraud_rate`` of fraud events) - each pattern has a quiet variant that
  resembles normal activity: card testing with a few spread-out low-amount probes on a known device;
  account takeover from the home city at normal hours; geo-velocity with a shorter hop and longer
  gap (speeds that overlap real flights); high-risk-merchant fraud at modest amounts and familiar
  merchants; amount spikes of only 3-6x at a preferred merchant.
* **Hard legitimate behaviour** (``hard_legit_rate`` of legit rows) - trips abroad that start a few
  hours after a purchase at home (flight speeds), large one-off purchases, new phones, late-night
  online shopping, small-ticket bursts (transit taps / coffee) and legitimate high-risk-category
  spending (crypto, gambling). Customers also differ: ~10 % are night owls (shifted hour profile)
  and ~10 % are micro-spenders whose usual ticket is under ~15.
* **Camouflaged fraud / label noise** (``label_noise_rate`` of fraud events) - the event is a single
  row that is generated exactly like a legit transaction but carries the fraud label (first-party /
  friendly fraud, late chargebacks). These rows are unlearnable by design.

With the defaults (20k rows, 3 % fraud, seed 42) the sklearn model scores test ROC-AUC in the mid-0.9s
and PR-AUC well below 1 instead of a perfect separation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from fraudintel.data.reference import (
    CATEGORY_CHANNELS,
    CATEGORY_WEIGHTS,
    CITIES,
    HIGH_RISK_CATEGORIES,
    HOME_CITY_INDEXES,
    City,
)
from fraudintel.domain.transaction import Channel, FraudPattern, MerchantCategory
from fraudintel.errors import ValidationError

__all__ = [
    "CSV_COLUMNS",
    "DEFAULT_PATTERN_MIX",
    "INVALID_KINDS",
    "GeneratorConfig",
    "generate",
    "haversine_km",
    "write_csv",
]

CSV_COLUMNS: tuple[str, ...] = (
    "transaction_id",
    "customer_id",
    "merchant_id",
    "merchant_category",
    "amount",
    "currency",
    "timestamp",
    "channel",
    "device_id",
    "country",
    "latitude",
    "longitude",
    "is_fraud",
    "fraud_pattern",
)

DEFAULT_PATTERN_MIX: tuple[tuple[FraudPattern, float], ...] = (
    (FraudPattern.CARD_TESTING, 0.25),
    (FraudPattern.ACCOUNT_TAKEOVER, 0.25),
    (FraudPattern.GEO_VELOCITY, 0.15),
    (FraudPattern.HIGH_RISK_MERCHANT, 0.20),
    (FraudPattern.AMOUNT_SPIKE, 0.15),
)
"""Share of fraud *rows* per pattern (quotas by largest remainder; the last event of a pattern
may be truncated to fit its quota)."""

INVALID_KINDS: tuple[str, ...] = (
    "negative_amount",
    "bad_currency",
    "missing_id",
    "naive_timestamp",
    "bad_latitude",
)
"""Malformed-row kinds appended (round-robin) when ``invalid_rate > 0``."""

_DAY = 86_400
_HOUR = 3_600
# Legit hour-of-day profile (UTC is treated as local time in the synthetic world): quiet at night.
_HOUR_WEIGHTS = np.array(
    [
        0.6,
        0.3,
        0.2,
        0.2,
        0.2,
        0.4,
        1.0,
        2.5,
        4.0,
        4.5,
        5.0,
        5.5,
        6.5,
        6.0,
        5.0,
        5.0,
        5.5,
        6.5,
        7.0,
        6.5,
        5.5,
        4.0,
        2.5,
        1.3,
    ]
)
_HOUR_P = _HOUR_WEIGHTS / _HOUR_WEIGHTS.sum()
# Night owls: activity shifted ~5 h later, so a real share of their spending falls in 00:00-05:59.
_NIGHT_OWL_P = np.roll(_HOUR_WEIGHTS, 5) / _HOUR_WEIGHTS.sum()
_NIGHT_OWL_SHARE = 0.10
_MICRO_SPENDER_SHARE = 0.10
_RISKY_PREFERENCE_SHARE = 0.20
_EVERYDAY_CATEGORIES = tuple(c for c in MerchantCategory if c not in HIGH_RISK_CATEGORIES)
# Ordered view of the high-risk frozenset. Never iterate the frozenset itself: str-enum hashes depend on
# PYTHONHASHSEED, so set iteration order (and therefore RNG consumption) would differ across processes.
_HIGH_RISK_ORDERED = tuple(c for c in MerchantCategory if c in HIGH_RISK_CATEGORIES)


@dataclass(frozen=True)
class GeneratorConfig:
    n_transactions: int = 20_000
    n_customers: int = 500
    n_merchants: int = 200
    fraud_rate: float = 0.03
    seed: int = 42
    start: datetime = datetime(2026, 1, 1, tzinfo=UTC)
    days: int = 90
    invalid_rate: float = 0.0
    """>0 appends ``round(invalid_rate * n_transactions)`` malformed rows (excluded from AC1 counts)."""
    hard_legit_rate: float = 0.08
    """Share of legit rows that look unusual but are genuine (travel, big purchases, new phones...)."""
    subtle_fraud_rate: float = 0.45
    """Share of fraud events generated with the pattern's quiet variant (see module docstring)."""
    label_noise_rate: float = 0.10
    """Share of fraud events that are a single legit-looking row carrying a fraud label."""
    pattern_mix: tuple[tuple[FraudPattern, float], ...] = field(default=DEFAULT_PATTERN_MIX)

    def __post_init__(self) -> None:
        problems = []
        if self.n_transactions < 1:
            problems.append("n_transactions must be >= 1")
        if self.n_transactions > 5_000_000:
            problems.append("n_transactions must be <= 5,000,000")
        if self.n_customers < 1 or self.n_merchants < 20:
            problems.append("need n_customers >= 1 and n_merchants >= 20")
        if not 0.0 <= self.fraud_rate < 0.5:
            problems.append("fraud_rate must be in [0, 0.5)")
        if not 0.0 <= self.invalid_rate <= 1.0:
            problems.append("invalid_rate must be in [0, 1]")
        if not 0.0 <= self.hard_legit_rate <= 0.2:
            problems.append("hard_legit_rate must be in [0, 0.2]")
        if not 0.0 <= self.subtle_fraud_rate <= 1.0:
            problems.append("subtle_fraud_rate must be in [0, 1]")
        if not 0.0 <= self.label_noise_rate <= 0.5:
            problems.append("label_noise_rate must be in [0, 0.5]")
        if self.days < 1:
            problems.append("days must be >= 1")
        if self.seed < 0:
            problems.append("seed must be >= 0")
        if self.start.tzinfo is None:
            problems.append("start must be timezone-aware")
        if (
            not self.pattern_mix
            or any(w < 0 for _, w in self.pattern_mix)
            or sum(w for _, w in self.pattern_mix) <= 0
        ):
            problems.append("pattern_mix weights must be non-negative with a positive sum")
        if problems:
            raise ValidationError("; ".join(problems), context={"problems": problems})

    @property
    def n_fraud(self) -> int:
        return round(self.fraud_rate * self.n_transactions)

    @property
    def n_invalid(self) -> int:
        return round(self.invalid_rate * self.n_transactions)


# ----------------------------------------------------------------------------- helpers


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))


def _device_id(k: int) -> str:
    # Odd multiplier => bijection on 32-bit ints: unique, deterministic, random-looking hex ids.
    return f"DEV-{(k * 2654435761 + 0x9E3779B9) % 2**32:08x}"


@dataclass
class _Merchant:
    merchant_id: str
    category: MerchantCategory


@dataclass
class _Customer:
    customer_id: str
    city: City
    home_lat: float
    home_lon: float
    devices: list[str]
    mu: float
    sigma: float
    preferred: list[int]
    hour_p: np.ndarray = field(default_factory=lambda: _HOUR_P)

    @property
    def typical_amount(self) -> float:
        return math.exp(self.mu)

    @property
    def mean_amount(self) -> float:
        return math.exp(self.mu + self.sigma**2 / 2)


class _Builder:
    """Holds the RNG and the entity tables; emits raw row dicts with ``_ts`` (seconds from start)."""

    def __init__(self, cfg: GeneratorConfig) -> None:
        self.cfg = cfg
        self.rng = np.random.default_rng(cfg.seed)
        self._device_counter = 0
        self._seq = 0
        self.merchants = self._make_merchants()
        self.by_category: dict[MerchantCategory, list[int]] = {c: [] for c in MerchantCategory}
        for i, m in enumerate(self.merchants):
            self.by_category[m.category].append(i)
        self.customers = self._make_customers()

    # -- entities -------------------------------------------------------------
    def new_device(self) -> str:
        self._device_counter += 1
        return _device_id(self._device_counter)

    def _make_merchants(self) -> list[_Merchant]:
        cats = list(CATEGORY_WEIGHTS)
        w = np.array([CATEGORY_WEIGHTS[c] for c in cats], dtype=float)
        w = w / w.sum()
        n = self.cfg.n_merchants
        # Guarantee every category exists (first len(cats) merchants), then draw the rest by weight.
        drawn = [cats[i] for i in self.rng.choice(len(cats), size=max(0, n - len(cats)), p=w)]
        categories = cats[: min(n, len(cats))] + drawn
        return [_Merchant(f"MER-{i + 1:05d}", c) for i, c in enumerate(categories)]

    def _make_customers(self) -> list[_Customer]:
        rng = self.rng
        everyday = [i for c in _EVERYDAY_CATEGORIES for i in self.by_category[c]]
        risky = [i for c in _HIGH_RISK_ORDERED for i in sorted(self.by_category[c])]
        customers = []
        for i in range(self.cfg.n_customers):
            city = CITIES[HOME_CITY_INDEXES[int(rng.integers(len(HOME_CITY_INDEXES)))]]
            n_dev = int(rng.integers(1, 3))
            n_pref = int(rng.integers(3, 9))
            preferred = [everyday[j] for j in rng.choice(len(everyday), size=n_pref, replace=False)]
            if rng.random() < _RISKY_PREFERENCE_SHARE and risky:  # legit users of high-risk merchants
                preferred.append(risky[int(rng.integers(len(risky)))])
            micro = rng.random() < _MICRO_SPENDER_SHARE
            night_owl = rng.random() < _NIGHT_OWL_SHARE
            customers.append(
                _Customer(
                    customer_id=f"CUST-{i + 1:06d}",
                    city=city,
                    home_lat=city.latitude + float(rng.uniform(-0.05, 0.05)),
                    home_lon=city.longitude + float(rng.uniform(-0.05, 0.05)),
                    devices=[self.new_device() for _ in range(n_dev)],
                    mu=float(rng.uniform(1.6, 2.6) if micro else rng.uniform(3.0, 4.5)),
                    sigma=float(rng.uniform(0.5, 0.9)),
                    preferred=preferred,
                    hour_p=_NIGHT_OWL_P if night_owl else _HOUR_P,
                )
            )
        return customers

    # -- primitives -----------------------------------------------------------
    def pick(self, seq: list[Any] | tuple[Any, ...]) -> Any:
        return seq[int(self.rng.integers(len(seq)))]

    def merchant_from(self, categories: tuple[MerchantCategory, ...], exclude: list[int]) -> int:
        pool = [i for c in categories for i in self.by_category[c] if i not in exclude]
        if not pool:
            pool = [i for c in categories for i in self.by_category[c]] or list(range(len(self.merchants)))
        return self.pick(pool)

    def channel_for(self, merchant_idx: int) -> Channel:
        return self.pick(CATEGORY_CHANNELS[self.merchants[merchant_idx].category])

    def legit_ts(self, c: _Customer | None = None) -> int:
        day = int(self.rng.integers(self.cfg.days))
        hour = int(self.rng.choice(24, p=_HOUR_P if c is None else c.hour_p))
        return day * _DAY + hour * _HOUR + int(self.rng.integers(_HOUR))

    def event_ts(self) -> int:
        lo = min(3, self.cfg.days - 1)
        return int(self.rng.integers(lo, self.cfg.days)) * _DAY + int(self.rng.integers(_DAY))

    def daytime_event_ts(self, c: _Customer) -> int:
        """Like ``event_ts`` but at an hour drawn from the customer's own activity profile."""
        lo = min(3, self.cfg.days - 1)
        day = int(self.rng.integers(lo, self.cfg.days))
        return day * _DAY + int(self.rng.choice(24, p=c.hour_p)) * _HOUR + int(self.rng.integers(_HOUR))

    def far_city(self, c: _Customer, min_km: float) -> City:
        far = [
            city
            for city in CITIES
            if haversine_km(c.home_lat, c.home_lon, city.latitude, city.longitude) > min_km
        ]
        return self.pick(far)

    def foreign_city(self, c: _Customer) -> City:
        return self.pick([city for city in CITIES if city.country != c.city.country])

    def row(
        self,
        c: _Customer,
        ts: int,
        merchant_idx: int,
        amount: float,
        *,
        device: str,
        lat: float,
        lon: float,
        country: str,
        channel: Channel | None = None,
        pattern: FraudPattern | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        m = self.merchants[merchant_idx]
        return {
            "_ts": ts,
            "_seq": self._seq,
            "customer_id": c.customer_id,
            "merchant_id": m.merchant_id,
            "merchant_category": m.category.value,
            "amount": max(0.01, round(amount, 2)),
            "currency": c.city.currency,
            "channel": (channel or self.channel_for(merchant_idx)).value,
            "device_id": device,
            "country": country,
            "latitude": round(lat, 4),
            "longitude": round(lon, 4),
            "is_fraud": 1 if pattern else 0,
            "fraud_pattern": pattern.value if pattern else "",
        }

    def at_home(self, c: _Customer) -> tuple[float, float]:
        return (
            c.home_lat + float(self.rng.normal(0, 0.02)),
            c.home_lon + float(self.rng.normal(0, 0.02)),
        )

    def in_city(self, city: City) -> tuple[float, float]:
        return (
            city.latitude + float(self.rng.normal(0, 0.03)),
            city.longitude + float(self.rng.normal(0, 0.03)),
        )

    # -- legitimate -------------------------------------------------------------
    def legit(self, c: _Customer, ts: int | None = None) -> dict[str, Any]:
        rng = self.rng
        ts = self.legit_ts(c) if ts is None else ts
        if rng.random() < 0.88:
            m = self.pick(c.preferred)
        else:
            m = self.merchant_from(_EVERYDAY_CATEGORIES, exclude=[])
        device = c.devices[0] if (len(c.devices) == 1 or rng.random() < 0.8) else c.devices[1]
        lat, lon = self.at_home(c)
        amount = float(rng.lognormal(c.mu, c.sigma))
        return self.row(c, ts, m, amount, device=device, lat=lat, lon=lon, country=c.city.country)

    def hard_legit(self, c: _Customer) -> list[dict[str, Any]]:
        """Genuine but unusual activity that shares signals with fraud (not trivially separable).

        Kinds: 0 trip abroad starting hours after a purchase at home (flight speeds), 1 big one-off
        purchase, 2 new phone, 3 late-night online purchase, 4 small-ticket burst (transit/coffee),
        5 legitimate high-risk-category spend, 6 online gift at a new merchant from a second device.
        """
        rng = self.rng
        kind = int(rng.integers(7))
        ts = self.legit_ts(c)
        if kind == 0:
            rows = [self.legit(c, ts=ts)]
            city = self.foreign_city(c)
            t = ts + int(rng.integers(2 * _HOUR, 14 * _HOUR))
            cats = (
                MerchantCategory.RESTAURANT,
                MerchantCategory.RETAIL,
                MerchantCategory.TRAVEL,
                MerchantCategory.FUEL,
                MerchantCategory.GROCERY,
            )
            for _ in range(int(rng.integers(1, 5))):
                m = self.merchant_from(cats, [])
                lat, lon = self.in_city(city)
                rows.append(
                    self.row(
                        c,
                        t,
                        m,
                        float(rng.lognormal(c.mu, c.sigma)) * float(rng.uniform(1.0, 2.0)),
                        device=c.devices[0],
                        lat=lat,
                        lon=lon,
                        country=city.country,
                    )
                )
                t += int(rng.integers(_HOUR, 10 * _HOUR))
            return rows
        lat, lon = self.at_home(c)
        home = c.city.country
        if kind == 1:
            m = self.merchant_from(
                (MerchantCategory.ELECTRONICS, MerchantCategory.TRAVEL, MerchantCategory.RETAIL), []
            )
            amount = c.mean_amount * float(rng.uniform(3, 12))
            return [self.row(c, ts, m, amount, device=c.devices[0], lat=lat, lon=lon, country=home)]
        if kind == 2:
            new_dev = self.new_device()
            c.devices.append(new_dev)
            rows, t = [], ts
            for _ in range(int(rng.integers(1, 4))):
                m = (
                    self.pick(c.preferred)
                    if rng.random() < 0.6
                    else self.merchant_from(_EVERYDAY_CATEGORIES, [])
                )
                rows.append(
                    self.row(
                        c,
                        t,
                        m,
                        float(rng.lognormal(c.mu, c.sigma)) * float(rng.uniform(1.0, 2.5)),
                        device=new_dev,
                        lat=lat,
                        lon=lon,
                        country=home,
                    )
                )
                t += int(rng.integers(10 * 60, 6 * _HOUR))
            return rows
        if kind == 3:
            night = (ts // _DAY) * _DAY + int(rng.integers(0, 6 * _HOUR))
            m = self.merchant_from(
                (MerchantCategory.DIGITAL_GOODS, MerchantCategory.RETAIL, MerchantCategory.ELECTRONICS),
                c.preferred,
            )
            amount = float(rng.lognormal(c.mu, c.sigma)) * float(rng.uniform(1.0, 3.0))
            return [
                self.row(
                    c,
                    night,
                    m,
                    amount,
                    device=c.devices[-1],
                    lat=lat,
                    lon=lon,
                    country=home,
                    channel=Channel.ECOMMERCE,
                )
            ]
        if kind == 4:
            rows, t = [], ts
            cats = (MerchantCategory.RESTAURANT, MerchantCategory.GROCERY, MerchantCategory.RETAIL)
            for _ in range(int(rng.integers(3, 7))):
                m = self.merchant_from(cats, [])
                rows.append(
                    self.row(
                        c,
                        t,
                        m,
                        float(rng.uniform(1.5, 6.0)),
                        device=c.devices[0],
                        lat=lat,
                        lon=lon,
                        country=home,
                        channel=self.pick((Channel.CARD_PRESENT, Channel.MOBILE_APP)),
                    )
                )
                t += int(rng.integers(3 * 60, 15 * 60))
            return rows
        if kind == 5:
            m = self.merchant_from(_HIGH_RISK_ORDERED, [])
            amount = c.typical_amount * float(rng.uniform(1.0, 6.0))
            return [self.row(c, ts, m, amount, device=c.devices[0], lat=lat, lon=lon, country=home)]
        m = self.merchant_from(
            (MerchantCategory.GIFT_CARDS, MerchantCategory.ELECTRONICS, MerchantCategory.DIGITAL_GOODS),
            c.preferred,
        )
        amount = c.typical_amount * float(rng.uniform(2.0, 6.0))
        return [
            self.row(
                c,
                ts,
                m,
                amount,
                device=c.devices[-1],
                lat=lat,
                lon=lon,
                country=home,
                channel=Channel.ECOMMERCE,
            )
        ]

    def camouflaged_fraud(self, pattern: FraudPattern, c: _Customer) -> dict[str, Any]:
        """A row indistinguishable from the customer's normal activity, labelled as fraud (label noise)."""
        r = self.legit(c)
        r["is_fraud"] = 1
        r["fraud_pattern"] = pattern.value
        return r

    # -- fraud events -----------------------------------------------------------
    def fraud_event(
        self, pattern: FraudPattern, c: _Customer
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Returns ``(fraud_rows, legit_anchor_rows)``; the quiet variant is used with ``subtle_fraud_rate``."""
        if self.rng.random() < self.cfg.subtle_fraud_rate:
            return self._subtle_fraud_event(pattern, c)
        return self._loud_fraud_event(pattern, c)

    def _subtle_fraud_event(
        self, pattern: FraudPattern, c: _Customer
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Quiet variants that resemble normal activity (home location, customer's usual hours)."""
        rng = self.rng
        t0 = self.daytime_event_ts(c)
        lat, lon = self.at_home(c)
        home = c.city.country
        if pattern is FraudPattern.CARD_TESTING:
            # A few spread-out low-amount probes (no tight burst), often via a compromised known device.
            device = c.devices[0] if rng.random() < 0.5 else self.new_device()
            cats = (
                MerchantCategory.DIGITAL_GOODS,
                MerchantCategory.RETAIL,
                MerchantCategory.RESTAURANT,
                MerchantCategory.GROCERY,
            )
            rows, ts = [], t0
            for _ in range(int(rng.integers(2, 5))):
                m = self.merchant_from(cats, [])
                rows.append(
                    self.row(
                        c,
                        ts,
                        m,
                        float(rng.uniform(1.0, 12.0)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=home,
                        channel=self.pick((Channel.ECOMMERCE, Channel.MOBILE_APP)),
                        pattern=pattern,
                    )
                )
                ts += int(rng.integers(20 * 60, 3 * _HOUR))
            if rng.random() < 0.4:
                m = self.merchant_from((MerchantCategory.RETAIL, MerchantCategory.ELECTRONICS), [])
                rows.append(
                    self.row(
                        c,
                        ts,
                        m,
                        c.typical_amount * float(rng.uniform(1.5, 4.0)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=home,
                        channel=Channel.ECOMMERCE,
                        pattern=pattern,
                    )
                )
            return rows, []
        if pattern is FraudPattern.ACCOUNT_TAKEOVER:
            # Home-city takeover (SIM swap / phished credentials) at normal hours on a new device.
            device = self.new_device()
            rows, ts = [], t0
            for _ in range(int(rng.integers(1, 3))):
                if rng.random() < 0.5:
                    m = self.pick(c.preferred)
                else:
                    m = self.merchant_from(
                        (
                            MerchantCategory.RETAIL,
                            MerchantCategory.ELECTRONICS,
                            MerchantCategory.RESTAURANT,
                            MerchantCategory.GROCERY,
                        ),
                        [],
                    )
                rows.append(
                    self.row(
                        c,
                        ts,
                        m,
                        c.typical_amount * float(rng.uniform(1.2, 4.0)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=home,
                        channel=self.pick((Channel.ECOMMERCE, Channel.MOBILE_APP)),
                        pattern=pattern,
                    )
                )
                ts += int(rng.integers(10 * 60, 3 * _HOUR))
            return rows, []
        if pattern is FraudPattern.GEO_VELOCITY:
            # Cloned card used a medium distance away after a longer gap: speeds overlap real flights.
            anchor = self.legit(c, ts=t0)
            city = self.far_city(c, 800.0)
            ts = t0 + int(rng.integers(2 * _HOUR, 8 * _HOUR))
            device = c.devices[0] if rng.random() < 0.5 else self.new_device()
            cats = (
                MerchantCategory.RETAIL,
                MerchantCategory.FUEL,
                MerchantCategory.RESTAURANT,
                MerchantCategory.GROCERY,
            )
            m = self.merchant_from(cats, [])
            glat, glon = self.in_city(city)
            row = self.row(
                c,
                ts,
                m,
                c.typical_amount * float(rng.uniform(0.7, 2.0)),
                device=device,
                lat=glat,
                lon=glon,
                country=city.country,
                channel=Channel.CARD_PRESENT,
                pattern=pattern,
            )
            return [row], [anchor]
        if pattern is FraudPattern.HIGH_RISK_MERCHANT:
            # Modest amounts, known device, possibly a high-risk merchant the customer already uses.
            risky_cats = (
                MerchantCategory.CRYPTO,
                MerchantCategory.GAMBLING,
                MerchantCategory.GIFT_CARDS,
                MerchantCategory.MONEY_TRANSFER,
            )
            known = [i for i in c.preferred if self.merchants[i].category in risky_cats]
            m = self.pick(known) if known and rng.random() < 0.6 else self.merchant_from(risky_cats, [])
            return [
                self.row(
                    c,
                    t0,
                    m,
                    c.typical_amount * float(rng.uniform(1.5, 4.0)),
                    device=c.devices[0],
                    lat=lat,
                    lon=lon,
                    country=home,
                    pattern=pattern,
                )
            ], []
        # AMOUNT_SPIKE: a moderate spike at a familiar merchant.
        m = self.pick(c.preferred)
        return [
            self.row(
                c,
                t0,
                m,
                c.mean_amount * float(rng.uniform(3.0, 6.0)),
                device=c.devices[0],
                lat=lat,
                lon=lon,
                country=home,
                pattern=pattern,
            )
        ], []

    def _loud_fraud_event(
        self, pattern: FraudPattern, c: _Customer
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Textbook variants (ARCHITECTURE.md section 5.2 table)."""
        rng = self.rng
        t0 = self.event_ts()
        if pattern is FraudPattern.CARD_TESTING:
            device = self.new_device()
            if rng.random() < 0.5:
                lat, lon, country = *self.at_home(c), c.city.country
            else:
                city = self.foreign_city(c)
                lat, lon, country = *self.in_city(city), city.country
            rows, ts = [], t0
            cats = (MerchantCategory.DIGITAL_GOODS, MerchantCategory.GIFT_CARDS, MerchantCategory.RETAIL)
            for _ in range(int(rng.integers(5, 13))):
                m = self.merchant_from(cats, c.preferred)
                rows.append(
                    self.row(
                        c,
                        ts,
                        m,
                        float(rng.uniform(0.5, 5.0)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=country,
                        channel=Channel.ECOMMERCE,
                        pattern=pattern,
                    )
                )
                ts += int(rng.integers(15, 90))
            if rng.random() < 0.6:
                m = self.merchant_from(
                    (MerchantCategory.ELECTRONICS, MerchantCategory.GIFT_CARDS), c.preferred
                )
                rows.append(
                    self.row(
                        c,
                        ts + int(rng.integers(60, 600)),
                        m,
                        float(rng.uniform(50, 500)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=country,
                        channel=Channel.ECOMMERCE,
                        pattern=pattern,
                    )
                )
            return rows, []
        if pattern is FraudPattern.ACCOUNT_TAKEOVER:
            device = self.new_device()
            city = self.foreign_city(c)
            ts = (t0 // _DAY) * _DAY + int(rng.integers(0, 6 * _HOUR))
            rows = []
            cats = (
                MerchantCategory.ELECTRONICS,
                MerchantCategory.GIFT_CARDS,
                MerchantCategory.MONEY_TRANSFER,
                MerchantCategory.RETAIL,
            )
            for _ in range(int(rng.integers(1, 4))):
                m = self.merchant_from(cats, c.preferred)
                lat, lon = self.in_city(city)
                rows.append(
                    self.row(
                        c,
                        ts,
                        m,
                        c.typical_amount * float(rng.uniform(3, 10)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=city.country,
                        channel=self.pick((Channel.ECOMMERCE, Channel.MOBILE_APP)),
                        pattern=pattern,
                    )
                )
                ts += int(rng.integers(120, 1800))
            return rows, []
        if pattern is FraudPattern.GEO_VELOCITY:
            anchor = self.legit(c, ts=t0)
            city = self.far_city(c, 2000.0)
            ts = t0 + int(rng.integers(_HOUR, 3 * _HOUR))
            device = self.new_device()
            rows = []
            cats = (
                MerchantCategory.RETAIL,
                MerchantCategory.ELECTRONICS,
                MerchantCategory.FUEL,
                MerchantCategory.RESTAURANT,
            )
            for _ in range(int(rng.integers(1, 3))):
                m = self.merchant_from(cats, c.preferred)
                lat, lon = self.in_city(city)
                rows.append(
                    self.row(
                        c,
                        ts,
                        m,
                        c.typical_amount * float(rng.uniform(1, 4)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=city.country,
                        channel=Channel.CARD_PRESENT,
                        pattern=pattern,
                    )
                )
                ts += int(rng.integers(300, 3600))
            return rows, [anchor]
        if pattern is FraudPattern.HIGH_RISK_MERCHANT:
            cats = (
                MerchantCategory.CRYPTO,
                MerchantCategory.GAMBLING,
                MerchantCategory.GIFT_CARDS,
                MerchantCategory.MONEY_TRANSFER,
            )
            device = c.devices[0] if rng.random() < 0.6 else self.new_device()
            rows, ts = [], t0
            for _ in range(int(rng.integers(1, 3))):
                m = self.merchant_from(cats, c.preferred)
                lat, lon = self.at_home(c)
                rows.append(
                    self.row(
                        c,
                        ts,
                        m,
                        c.typical_amount * float(rng.uniform(5, 15)),
                        device=device,
                        lat=lat,
                        lon=lon,
                        country=c.city.country,
                        pattern=pattern,
                    )
                )
                ts += int(rng.integers(300, 7200))
            return rows, []
        # AMOUNT_SPIKE
        cats = (MerchantCategory.ELECTRONICS, MerchantCategory.TRAVEL, MerchantCategory.RETAIL)
        m = self.pick(c.preferred) if rng.random() < 0.3 else self.merchant_from(cats, c.preferred)
        lat, lon = self.at_home(c)
        return [
            self.row(
                c,
                t0,
                m,
                c.mean_amount * float(rng.uniform(8, 25)),
                device=c.devices[0],
                lat=lat,
                lon=lon,
                country=c.city.country,
                pattern=pattern,
            )
        ], []


def _row_quotas(weights: list[float], total: int) -> list[int]:
    """Split ``total`` fraud rows across patterns by weight (largest remainder, deterministic)."""
    s = sum(weights)
    exact = [w / s * total for w in weights]
    quotas = [math.floor(x) for x in exact]
    order = sorted(range(len(weights)), key=lambda i: (-(exact[i] - quotas[i]), i))
    for i in order[: total - sum(quotas)]:
        quotas[i] += 1
    return quotas


def _invalid_rows(
    b: _Builder, valid: list[dict[str, Any]], n_invalid: int, first_id: int
) -> list[dict[str, Any]]:
    out = []
    for j in range(n_invalid):
        base = dict(valid[int(b.rng.integers(len(valid)))]) if valid else {}
        base["transaction_id"] = f"TXN-{first_id + j:08d}"
        kind = INVALID_KINDS[j % len(INVALID_KINDS)]
        if kind == "negative_amount":
            base["amount"] = "-" + str(base.get("amount", "10.00")).lstrip("-")
        elif kind == "bad_currency":
            base["currency"] = "XXX"
        elif kind == "missing_id":
            base["transaction_id"] = ""
        elif kind == "naive_timestamp":
            base["timestamp"] = str(base.get("timestamp", "2026-01-01T00:00:00+00:00")).replace("+00:00", "")
        elif kind == "bad_latitude":
            base["latitude"] = 123.4567
        base["is_fraud"] = ""
        base["fraud_pattern"] = ""
        out.append(base)
    return out


def generate(cfg: GeneratorConfig | None = None) -> pd.DataFrame:
    """Generate the synthetic dataset as a DataFrame with ``CSV_COLUMNS`` (string amounts/timestamps).

    Exactly ``cfg.n_transactions`` valid rows, ``cfg.n_fraud`` of them fraudulent, sorted by
    ``(timestamp, transaction_id)``; then ``cfg.n_invalid`` malformed rows (if any).
    """
    cfg = cfg or GeneratorConfig()
    b = _Builder(cfg)
    rng = b.rng
    n = cfg.n_transactions
    n_fraud = cfg.n_fraud
    legit_budget = n - n_fraud

    patterns = [p for p, _ in cfg.pattern_mix]
    quotas = _row_quotas([w for _, w in cfg.pattern_mix], n_fraud)

    fraud_rows: list[dict[str, Any]] = []
    legit_rows: list[dict[str, Any]] = []
    while sum(quotas) > 0:
        q = np.array(quotas, dtype=float)
        k = int(rng.choice(len(patterns), p=q / q.sum()))
        victim = b.pick(b.customers)
        if rng.random() < cfg.label_noise_rate:
            rows, anchors = [b.camouflaged_fraud(patterns[k], victim)], []
        else:
            rows, anchors = b.fraud_event(patterns[k], victim)
        rows = rows[: quotas[k]]
        quotas[k] -= len(rows)
        fraud_rows.extend(rows)
        if len(legit_rows) + len(anchors) <= legit_budget:
            legit_rows.extend(anchors)

    n_hard_target = round(cfg.hard_legit_rate * legit_budget)
    hard: list[dict[str, Any]] = []
    while len(hard) < n_hard_target:
        hard.extend(b.hard_legit(b.pick(b.customers)))
    legit_rows.extend(hard[: max(0, min(n_hard_target, legit_budget - len(legit_rows)))])

    remaining = legit_budget - len(legit_rows)
    if remaining > 0:
        activity = rng.gamma(2.0, 1.0, size=len(b.customers))
        owners = rng.choice(len(b.customers), size=remaining, p=activity / activity.sum())
        legit_rows.extend(b.legit(b.customers[int(i)]) for i in owners)

    rows = sorted(fraud_rows + legit_rows, key=lambda r: (r["_ts"], r["_seq"]))
    assert len(rows) == n, (len(rows), n)
    valid: list[dict[str, Any]] = []
    for i, r in enumerate(rows, start=1):
        out = {
            "transaction_id": f"TXN-{i:08d}",
            **{k: v for k, v in r.items() if not k.startswith("_")},
            "timestamp": (cfg.start + timedelta(seconds=r["_ts"])).astimezone(UTC).isoformat(),
        }
        out["amount"] = f"{out['amount']:.2f}"
        valid.append({c: out[c] for c in CSV_COLUMNS})

    invalid = _invalid_rows(b, valid, cfg.n_invalid, first_id=n + 1)
    return pd.DataFrame(valid + invalid, columns=list(CSV_COLUMNS))


def write_csv(df: pd.DataFrame, path: Path | str) -> Path:
    """Write ``df`` as UTF-8 CSV with ``\\n`` line endings (byte-stable); creates parent dirs."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, lineterminator="\n")
    return path
