"""Transaction domain model and enums (ARCHITECTURE.md section 4.1)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "COUNTRY_PATTERN",
    "CUSTOMER_ID_PATTERN",
    "DEVICE_ID_PATTERN",
    "LABEL_FIELDS",
    "MAX_AMOUNT",
    "MAX_FUTURE_SKEW",
    "MERCHANT_ID_PATTERN",
    "SUPPORTED_CURRENCIES",
    "TRANSACTION_ID_PATTERN",
    "Channel",
    "FraudPattern",
    "MerchantCategory",
    "Transaction",
    "format_timestamp",
    "to_utc",
]

TRANSACTION_ID_PATTERN = r"^TXN-[0-9]{8}$"
CUSTOMER_ID_PATTERN = r"^CUST-[0-9]{6}$"
MERCHANT_ID_PATTERN = r"^MER-[0-9]{5}$"
DEVICE_ID_PATTERN = r"^DEV-[0-9a-f]{8}$"
COUNTRY_PATTERN = r"^[A-Z]{2}$"
SUPPORTED_CURRENCIES: frozenset[str] = frozenset({"USD", "EUR", "GBP", "INR", "SGD", "AUD", "CAD", "JPY"})
MAX_AMOUNT = Decimal("1000000")
MAX_FUTURE_SKEW = timedelta(minutes=5)
LABEL_FIELDS: tuple[str, ...] = ("is_fraud", "fraud_pattern")
"""Synthetic ground-truth fields: never features, never returned by the API."""

_CENT = Decimal("0.01")


class Channel(StrEnum):
    CARD_PRESENT = "card_present"
    ECOMMERCE = "ecommerce"
    MOBILE_APP = "mobile_app"
    ATM = "atm"
    TRANSFER = "transfer"


class MerchantCategory(StrEnum):
    GROCERY = "grocery"
    RESTAURANT = "restaurant"
    FUEL = "fuel"
    RETAIL = "retail"
    ELECTRONICS = "electronics"
    TRAVEL = "travel"
    UTILITIES = "utilities"
    DIGITAL_GOODS = "digital_goods"
    GIFT_CARDS = "gift_cards"
    CRYPTO = "crypto"
    GAMBLING = "gambling"
    MONEY_TRANSFER = "money_transfer"


class FraudPattern(StrEnum):
    CARD_TESTING = "card_testing"
    ACCOUNT_TAKEOVER = "account_takeover"
    GEO_VELOCITY = "geo_velocity"
    HIGH_RISK_MERCHANT = "high_risk_merchant"
    AMOUNT_SPIKE = "amount_spike"


def to_utc(value: datetime) -> datetime:
    """Convert a tz-aware datetime to UTC (naive values are assumed to already be UTC)."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def format_timestamp(value: datetime) -> str:
    """Canonical fixed-width ISO-8601 UTC string used in SQLite (sorts lexicographically).

    Example: ``2026-01-01T08:30:00.000000+00:00``. Naive input is assumed UTC.
    """
    return to_utc(value).isoformat(timespec="microseconds")


class Transaction(BaseModel):
    """One card/payment transaction. Validation rules double as ingestion rules (AC2)."""

    model_config = ConfigDict(frozen=False, extra="forbid")

    transaction_id: str = Field(pattern=TRANSACTION_ID_PATTERN)
    customer_id: str = Field(pattern=CUSTOMER_ID_PATTERN)
    merchant_id: str = Field(pattern=MERCHANT_ID_PATTERN)
    merchant_category: MerchantCategory
    amount: Decimal
    currency: str
    timestamp: datetime
    channel: Channel
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    country: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    is_fraud: bool | None = None
    fraud_pattern: FraudPattern | None = None

    @field_validator(
        "transaction_id", "customer_id", "merchant_id", "device_id", "currency", "country", mode="before"
    )
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("amount", mode="before")
    @classmethod
    def _parse_amount(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("amount must be a number")
        if isinstance(value, float):
            return Decimal(repr(value))
        if isinstance(value, str):
            try:
                return Decimal(value.strip())
            except InvalidOperation as exc:
                raise ValueError("amount must be a decimal number") from exc
        return value

    @field_validator("amount", mode="after")
    @classmethod
    def _check_amount(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("amount must be finite")
        if value <= 0:
            raise ValueError("amount must be > 0")
        if value > MAX_AMOUNT:
            raise ValueError("amount must be <= 1,000,000")
        if value != value.quantize(_CENT):
            raise ValueError("amount must have at most 2 decimal places")
        return value.quantize(_CENT)

    @field_validator("currency", mode="after")
    @classmethod
    def _check_currency(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Z]{3}", value):
            raise ValueError("currency must be an uppercase ISO-4217 code")
        if value not in SUPPORTED_CURRENCIES:
            raise ValueError(f"unsupported currency {value!r}")
        return value

    @field_validator("country", mode="after")
    @classmethod
    def _check_country(cls, value: str) -> str:
        if not re.fullmatch(COUNTRY_PATTERN, value):
            raise ValueError("country must be an uppercase ISO-3166 alpha-2 code")
        return value

    @field_validator("timestamp", mode="after")
    @classmethod
    def _check_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValueError("timestamp must be timezone-aware")
        value = value.astimezone(UTC)
        if value > datetime.now(UTC) + MAX_FUTURE_SKEW:
            raise ValueError("timestamp must not be in the future")
        return value

    @field_validator("is_fraud", "fraud_pattern", mode="before")
    @classmethod
    def _blank_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def without_labels(self) -> dict[str, Any]:
        """JSON-mode dump without ground-truth labels (``TransactionOut`` payload)."""
        return self.model_dump(mode="json", exclude=set(LABEL_FIELDS))
