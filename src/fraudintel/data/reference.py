"""Static reference data for the synthetic generator and feature builder (ARCHITECTURE.md section 5.1).

Everything here is hand-set. ``CATEGORY_RISK`` is a prior, **not** derived from labels, so using it
as a feature does not leak the target.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from fraudintel.domain.transaction import Channel, MerchantCategory

__all__ = [
    "CATEGORY_CHANNELS",
    "CATEGORY_RISK",
    "CATEGORY_WEIGHTS",
    "CITIES",
    "HIGH_RISK_CATEGORIES",
    "HOME_CITY_INDEXES",
    "City",
    "category_risk",
]


@dataclass(frozen=True)
class City:
    name: str
    country: str
    latitude: float
    longitude: float
    currency: str


CITIES: tuple[City, ...] = (
    City("New York", "US", 40.7128, -74.0060, "USD"),
    City("Chicago", "US", 41.8781, -87.6298, "USD"),
    City("San Francisco", "US", 37.7749, -122.4194, "USD"),
    City("Toronto", "CA", 43.6532, -79.3832, "CAD"),
    City("Vancouver", "CA", 49.2827, -123.1207, "CAD"),
    City("London", "GB", 51.5074, -0.1278, "GBP"),
    City("Manchester", "GB", 53.4808, -2.2426, "GBP"),
    City("Berlin", "DE", 52.5200, 13.4050, "EUR"),
    City("Paris", "FR", 48.8566, 2.3522, "EUR"),
    City("Madrid", "ES", 40.4168, -3.7038, "EUR"),
    City("Amsterdam", "NL", 52.3676, 4.9041, "EUR"),
    City("Mumbai", "IN", 19.0760, 72.8777, "INR"),
    City("Bengaluru", "IN", 12.9716, 77.5946, "INR"),
    City("Singapore", "SG", 1.3521, 103.8198, "SGD"),
    City("Sydney", "AU", -33.8688, 151.2093, "AUD"),
    City("Melbourne", "AU", -37.8136, 144.9631, "AUD"),
    City("Tokyo", "JP", 35.6762, 139.6503, "JPY"),
    City("Osaka", "JP", 34.6937, 135.5023, "JPY"),
    City("Dubai", "AE", 25.2048, 55.2708, "USD"),
    City("Lagos", "NG", 6.5244, 3.3792, "USD"),
    City("Sao Paulo", "BR", -23.5505, -46.6333, "USD"),
    City("Mexico City", "MX", 19.4326, -99.1332, "USD"),
)
"""Cities with ISO-3166 country, coordinates and the currency used by customers living there."""

HOME_CITY_INDEXES: tuple[int, ...] = tuple(range(18))
"""Customers live in the first 18 cities; the rest only appear as foreign/fraud locations."""

CATEGORY_RISK: MappingProxyType[MerchantCategory, float] = MappingProxyType(
    {
        MerchantCategory.GROCERY: 0.05,
        MerchantCategory.RESTAURANT: 0.08,
        MerchantCategory.FUEL: 0.10,
        MerchantCategory.UTILITIES: 0.05,
        MerchantCategory.RETAIL: 0.20,
        MerchantCategory.TRAVEL: 0.35,
        MerchantCategory.ELECTRONICS: 0.45,
        MerchantCategory.DIGITAL_GOODS: 0.55,
        MerchantCategory.MONEY_TRANSFER: 0.65,
        MerchantCategory.GAMBLING: 0.70,
        MerchantCategory.GIFT_CARDS: 0.75,
        MerchantCategory.CRYPTO: 0.80,
    }
)
"""Hand-set category risk priors in [0, 1] (not learned from labels)."""

HIGH_RISK_CATEGORIES: frozenset[MerchantCategory] = frozenset(
    {
        MerchantCategory.CRYPTO,
        MerchantCategory.GAMBLING,
        MerchantCategory.GIFT_CARDS,
        MerchantCategory.MONEY_TRANSFER,
        MerchantCategory.DIGITAL_GOODS,
    }
)

CATEGORY_WEIGHTS: MappingProxyType[MerchantCategory, float] = MappingProxyType(
    {
        MerchantCategory.GROCERY: 0.20,
        MerchantCategory.RESTAURANT: 0.18,
        MerchantCategory.FUEL: 0.10,
        MerchantCategory.RETAIL: 0.17,
        MerchantCategory.ELECTRONICS: 0.07,
        MerchantCategory.TRAVEL: 0.06,
        MerchantCategory.UTILITIES: 0.07,
        MerchantCategory.DIGITAL_GOODS: 0.05,
        MerchantCategory.GIFT_CARDS: 0.03,
        MerchantCategory.CRYPTO: 0.025,
        MerchantCategory.GAMBLING: 0.025,
        MerchantCategory.MONEY_TRANSFER: 0.02,
    }
)
"""Merchant category mix; high-risk categories total ~15% of merchants. Sums to 1."""

CATEGORY_CHANNELS: MappingProxyType[MerchantCategory, tuple[Channel, ...]] = MappingProxyType(
    {
        MerchantCategory.GROCERY: (Channel.CARD_PRESENT, Channel.CARD_PRESENT, Channel.MOBILE_APP),
        MerchantCategory.RESTAURANT: (Channel.CARD_PRESENT, Channel.CARD_PRESENT, Channel.MOBILE_APP),
        MerchantCategory.FUEL: (Channel.CARD_PRESENT,),
        MerchantCategory.RETAIL: (Channel.CARD_PRESENT, Channel.ECOMMERCE),
        MerchantCategory.ELECTRONICS: (Channel.CARD_PRESENT, Channel.ECOMMERCE),
        MerchantCategory.TRAVEL: (Channel.ECOMMERCE, Channel.MOBILE_APP),
        MerchantCategory.UTILITIES: (Channel.TRANSFER, Channel.ECOMMERCE),
        MerchantCategory.DIGITAL_GOODS: (Channel.ECOMMERCE, Channel.MOBILE_APP),
        MerchantCategory.GIFT_CARDS: (Channel.ECOMMERCE, Channel.CARD_PRESENT),
        MerchantCategory.CRYPTO: (Channel.TRANSFER, Channel.MOBILE_APP),
        MerchantCategory.GAMBLING: (Channel.ECOMMERCE, Channel.MOBILE_APP),
        MerchantCategory.MONEY_TRANSFER: (Channel.TRANSFER, Channel.ATM),
    }
)
"""Typical channels per category (picked uniformly)."""


def category_risk(category: MerchantCategory | str) -> float:
    """Prior risk of a merchant category (0.5 for an unknown value)."""
    try:
        return CATEGORY_RISK[MerchantCategory(category)]
    except ValueError:
        return 0.5
