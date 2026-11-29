"""stdlib-sqlite3 persistence: connection helpers, schema and repositories (ARCHITECTURE.md section 4.6)."""

from fraudintel.storage.db import ConnectionSource, Database, connect, init_db, init_schema
from fraudintel.storage.investigations_repo import InvestigationsRepo
from fraudintel.storage.policy_chunks_repo import ChunkRow, PolicyChunksRepo, content_hash
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

__all__ = [
    "ChunkRow",
    "ConnectionSource",
    "Database",
    "InvestigationsRepo",
    "PolicyChunksRepo",
    "ScoresRepo",
    "TransactionsRepo",
    "connect",
    "content_hash",
    "init_db",
    "init_schema",
]
