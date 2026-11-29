"""API routers. Every router except ``health`` requires the API key (applied in ``api.main``)."""

from fraudintel.api.routes import audit, health, investigations, model, policies, scoring, transactions

__all__ = ["audit", "health", "investigations", "model", "policies", "scoring", "transactions"]
