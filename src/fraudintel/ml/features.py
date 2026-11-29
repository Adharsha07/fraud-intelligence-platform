"""Feature engineering shared by training and serving (ARCHITECTURE.md section 5.3, ADR-011).

Every feature of a transaction is computed from the transaction itself plus the customer's
transactions **strictly before** its timestamp (no look-ahead). ``build_features`` (online, one
transaction) and ``build_feature_frame`` (batch, training / score-all) call the same core function
on the same inputs, so they produce identical values (no training/serving skew; tested).

Synthetic-world conventions: timestamps are UTC and UTC is treated as local time (``hour_of_day``,
``is_night``); amounts are used raw (each customer transacts in one home currency).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC
from statistics import median

import pandas as pd

from fraudintel.data.reference import category_risk
from fraudintel.domain.transaction import Channel, Transaction

__all__ = [
    "FEATURE_COLUMNS",
    "FEATURE_LABELS",
    "HISTORY_LIMIT",
    "build_feature_frame",
    "build_features",
    "describe_feature",
    "haversine_km",
]

FEATURE_COLUMNS: list[str] = [
    "amount_log",
    "amount_zscore_customer",
    "amount_ratio_customer_median",
    "txn_count_1h",
    "txn_count_24h",
    "amount_sum_24h",
    "small_txn_count_1h",
    "secs_since_last_txn",
    "geo_distance_km_from_last",
    "geo_speed_kmh",
    "distance_from_home_km",
    "is_foreign_country",
    "is_new_device",
    "is_new_merchant",
    "merchant_category_risk",
    "hour_of_day",
    "is_night",
    "day_of_week",
    "channel_card_present",
    "channel_ecommerce",
    "channel_mobile_app",
    "channel_atm",
    "channel_transfer",
    "n_prior_txns",
]
"""Model input columns, fixed order. Never reorder without retraining (registry checks it)."""

FEATURE_LABELS: dict[str, str] = {
    "amount_log": "Transaction amount (log)",
    "amount_zscore_customer": "Amount vs customer's usual (z-score)",
    "amount_ratio_customer_median": "Amount / customer's median amount",
    "txn_count_1h": "Transactions in previous hour",
    "txn_count_24h": "Transactions in previous 24 h",
    "amount_sum_24h": "Amount spent in previous 24 h",
    "small_txn_count_1h": "Small (<5) transactions in previous hour",
    "secs_since_last_txn": "Time since previous transaction",
    "geo_distance_km_from_last": "Distance from previous transaction",
    "geo_speed_kmh": "Implied travel speed from previous transaction",
    "distance_from_home_km": "Distance from customer's home location",
    "is_foreign_country": "Foreign country",
    "is_new_device": "New device",
    "is_new_merchant": "New merchant",
    "merchant_category_risk": "Merchant category risk",
    "hour_of_day": "Hour of day (UTC)",
    "is_night": "Night-time (00:00-05:59)",
    "day_of_week": "Day of week",
    "channel_card_present": "Channel: card present",
    "channel_ecommerce": "Channel: e-commerce",
    "channel_mobile_app": "Channel: mobile app",
    "channel_atm": "Channel: ATM",
    "channel_transfer": "Channel: transfer",
    "n_prior_txns": "Number of prior transactions",
}
"""Human-readable feature names (for UI / reports)."""

HISTORY_LIMIT = 500
"""Max prior transactions considered - matches ``TransactionsRepo.history(limit=500)``."""

SECS_CAP = 30 * 86_400.0
MIN_HISTORY_FOR_ZSCORE = 3
SMALL_AMOUNT = 5.0
_ZSCORE_CAP = 100.0
_CHANNELS = [c.value for c in Channel]
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))


@dataclass(frozen=True, slots=True)
class _View:
    """Minimal, float-converted view of a transaction (computed once per transaction)."""

    ts: float
    amount: float
    lat: float
    lon: float
    country: str
    device: str
    merchant: str
    category: str
    channel: str
    hour: int
    weekday: int

    @classmethod
    def of(cls, t: Transaction) -> _View:
        ts = t.timestamp.astimezone(UTC)
        return cls(
            ts=ts.timestamp(),
            amount=float(t.amount),
            lat=float(t.latitude),
            lon=float(t.longitude),
            country=t.country,
            device=t.device_id,
            merchant=t.merchant_id,
            category=str(
                t.merchant_category.value if hasattr(t.merchant_category, "value") else t.merchant_category
            ),
            channel=str(t.channel.value if hasattr(t.channel, "value") else t.channel),
            hour=ts.hour,
            weekday=ts.weekday(),
        )


def _mode_first(items: Sequence[object]) -> object:
    """Most frequent item; ties broken by first occurrence (deterministic)."""
    counts = Counter(items)
    best = max(counts.values())
    for it in items:
        if counts[it] == best:
            return it
    raise ValueError("empty sequence")


def _compute(t: _View, hist: Sequence[_View]) -> dict[str, float]:
    """Core feature computation. ``hist`` = strictly prior transactions, ascending, <= HISTORY_LIMIT."""
    n = len(hist)
    f: dict[str, float] = dict.fromkeys(FEATURE_COLUMNS, 0.0)
    f["amount_log"] = math.log1p(t.amount)
    f["merchant_category_risk"] = category_risk(t.category)
    f["hour_of_day"] = float(t.hour)
    f["is_night"] = 1.0 if t.hour < 6 else 0.0
    f["day_of_week"] = float(t.weekday)
    if t.channel in _CHANNELS:
        f[f"channel_{t.channel}"] = 1.0
    f["n_prior_txns"] = float(n)

    if n == 0:
        f["amount_ratio_customer_median"] = 1.0
        f["secs_since_last_txn"] = SECS_CAP
        f["is_new_device"] = 1.0
        f["is_new_merchant"] = 1.0
        return f

    amounts = [h.amount for h in hist]
    if n >= MIN_HISTORY_FOR_ZSCORE:
        mean = math.fsum(amounts) / n
        std = math.sqrt(math.fsum((a - mean) ** 2 for a in amounts) / n)
        std = max(std, 0.05 * mean, 0.01)
        z = (t.amount - mean) / std
        f["amount_zscore_customer"] = max(-_ZSCORE_CAP, min(_ZSCORE_CAP, z))
    med = median(amounts)
    f["amount_ratio_customer_median"] = t.amount / med if med > 0 else 1.0

    c1h = c24h = small1h = 0
    sum24h = 0.0
    for h in reversed(hist):
        dt = t.ts - h.ts
        if dt > 86_400:
            break
        c24h += 1
        sum24h += h.amount
        if dt <= 3_600:
            c1h += 1
            if h.amount < SMALL_AMOUNT:
                small1h += 1
    f["txn_count_1h"] = float(c1h)
    f["txn_count_24h"] = float(c24h)
    f["amount_sum_24h"] = round(sum24h, 2)
    f["small_txn_count_1h"] = float(small1h)

    last = hist[-1]
    secs = max(0.0, t.ts - last.ts)
    f["secs_since_last_txn"] = min(secs, SECS_CAP)
    dist = haversine_km(last.lat, last.lon, t.lat, t.lon)
    f["geo_distance_km_from_last"] = dist
    f["geo_speed_kmh"] = dist / max(secs / 3600.0, 1.0 / 60.0)

    # Home = mode location cell (1-degree grid) of prior transactions; coordinates = mean of the
    # priors in that cell. Home country = mode of prior countries.
    cells = [(round(h.lat), round(h.lon)) for h in hist]
    home_cell = _mode_first(cells)
    in_home = [h for h, c in zip(hist, cells, strict=True) if c == home_cell]
    home_lat = math.fsum(h.lat for h in in_home) / len(in_home)
    home_lon = math.fsum(h.lon for h in in_home) / len(in_home)
    f["distance_from_home_km"] = haversine_km(home_lat, home_lon, t.lat, t.lon)
    home_country = _mode_first([h.country for h in hist])
    f["is_foreign_country"] = 1.0 if t.country != home_country else 0.0
    f["is_new_device"] = 0.0 if any(h.device == t.device for h in hist) else 1.0
    f["is_new_merchant"] = 0.0 if any(h.merchant == t.merchant for h in hist) else 1.0
    return f


def build_features(txn: Transaction, history: Sequence[Transaction]) -> dict[str, float]:
    """Features for ``txn`` given the customer's prior ``history`` (ascending).

    Defensive: entries that are not strictly before ``txn.timestamp``, belong to another customer or
    are the transaction itself are dropped; only the most recent ``HISTORY_LIMIT`` are used.
    Returns a dict with exactly ``FEATURE_COLUMNS`` keys (in order).
    """
    t = _View.of(txn)
    prior = [
        h for h in history if h.customer_id == txn.customer_id and h.transaction_id != txn.transaction_id
    ]
    views = sorted(((_View.of(h), h.transaction_id) for h in prior), key=lambda p: (p[0].ts, p[1]))
    hist = [v for v, _ in views if v.ts < t.ts][-HISTORY_LIMIT:]
    return _compute(t, hist)


def build_feature_frame(txns: Sequence[Transaction]) -> pd.DataFrame:
    """Batch features for ``txns`` (history = the other transactions in ``txns`` of the same
    customer strictly before each one). Index = ``transaction_id`` in input order; columns =
    ``FEATURE_COLUMNS``. Identical to calling ``build_features`` per row with the repo history."""
    by_customer: dict[str, list[tuple[float, str, int, _View]]] = {}
    for i, t in enumerate(txns):
        v = _View.of(t)
        by_customer.setdefault(t.customer_id, []).append((v.ts, t.transaction_id, i, v))

    rows: list[dict[str, float] | None] = [None] * len(txns)
    for items in by_customer.values():
        items.sort(key=lambda r: (r[0], r[1]))
        views = [r[3] for r in items]
        start = 0  # first index of the current equal-timestamp group
        for j, (ts, _tid, i, v) in enumerate(items):
            if j > 0 and ts != items[j - 1][0]:
                start = j
            rows[i] = _compute(v, views[max(0, start - HISTORY_LIMIT) : start])
    frame = (
        pd.DataFrame.from_records(rows, columns=FEATURE_COLUMNS)
        if rows
        else pd.DataFrame(columns=FEATURE_COLUMNS)
    )
    frame.index = pd.Index([t.transaction_id for t in txns], name="transaction_id")
    return frame.astype("float64")


def _fmt_duration(secs: float) -> str:
    if secs >= SECS_CAP:
        return "30+ days"
    if secs < 120:
        return f"{secs:.0f} s"
    if secs < 7200:
        return f"{secs / 60:.0f} min"
    if secs < 2 * 86_400:
        return f"{secs / 3600:.1f} h"
    return f"{secs / 86_400:.1f} days"


def describe_feature(name: str, value: float) -> str:
    """Human-readable sentence for a feature value (used for SHAP contributions)."""
    v = float(value)
    yes = v >= 0.5
    if name == "amount_log":
        return f"Transaction amount is {math.expm1(v):,.2f}"
    if name == "amount_zscore_customer":
        if v == 0:
            return "Amount is at the customer's average (or history too short to compare)"
        side = "above" if v > 0 else "below"
        return f"Amount is {abs(v):.1f}σ {side} the customer's mean"
    if name == "amount_ratio_customer_median":
        return f"Amount is {v:.1f}x the customer's median transaction"
    if name == "txn_count_1h":
        return f"{v:.0f} transaction(s) by this customer in the previous hour"
    if name == "txn_count_24h":
        return f"{v:.0f} transaction(s) by this customer in the previous 24 hours"
    if name == "amount_sum_24h":
        return f"{v:,.2f} spent by this customer in the previous 24 hours"
    if name == "small_txn_count_1h":
        return (
            f"{v:.0f} small (<{SMALL_AMOUNT:.0f}) transaction(s) in the previous hour (card-testing signal)"
        )
    if name == "secs_since_last_txn":
        return f"{_fmt_duration(v)} since the customer's previous transaction"
    if name == "geo_distance_km_from_last":
        return f"{v:,.0f} km from the customer's previous transaction location"
    if name == "geo_speed_kmh":
        return f"Implied travel speed of {v:,.0f} km/h since the previous transaction"
    if name == "distance_from_home_km":
        return f"{v:,.0f} km from the customer's usual location"
    if name == "is_foreign_country":
        return (
            "Transaction in a country other than the customer's home country"
            if yes
            else "Transaction in the customer's home country"
        )
    if name == "is_new_device":
        return (
            "Transaction from a device never seen for this customer"
            if yes
            else "Transaction from a known device"
        )
    if name == "is_new_merchant":
        return "First transaction with this merchant" if yes else "Customer has used this merchant before"
    if name == "merchant_category_risk":
        level = "high" if v >= 0.6 else "elevated" if v >= 0.3 else "low"
        return f"Merchant category has a {level} risk prior ({v:.2f})"
    if name == "hour_of_day":
        return f"Transaction at {int(v):02d}:00 UTC"
    if name == "is_night":
        return "Transaction at night (00:00-05:59)" if yes else "Transaction during daytime hours"
    if name == "day_of_week":
        return f"Transaction on a {_DAYS[int(v) % 7]}"
    if name.startswith("channel_"):
        label = FEATURE_LABELS.get(name, name).removeprefix("Channel: ")
        return f"Channel is {label}" if yes else f"Channel is not {label}"
    if name == "n_prior_txns":
        return f"Customer has {v:.0f} prior transaction(s)"
    return f"{FEATURE_LABELS.get(name, name)} = {v:g}"
