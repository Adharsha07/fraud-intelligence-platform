from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fraudintel.domain.scoring import RiskBand
from fraudintel.domain.transaction import FraudPattern
from fraudintel.storage.db import connect
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo


def test_round_trip_preserves_all_fields(txn_repo: TransactionsRepo, make_transaction) -> None:
    txn = make_transaction(
        amount=Decimal("1234.50"),
        is_fraud=True,
        fraud_pattern=FraudPattern.ACCOUNT_TAKEOVER,
        timestamp=datetime(2026, 2, 3, 4, 5, 6, 789, tzinfo=UTC),
    )
    assert txn_repo.upsert_many([txn]) == (1, 0)
    loaded = txn_repo.get(txn.transaction_id)
    assert loaded == txn
    assert loaded is not None and loaded.timestamp.tzinfo is not None
    assert txn_repo.exists(txn.transaction_id)
    assert txn_repo.get("TXN-00000999") is None


def test_amount_stored_as_decimal_text(db, txn_repo: TransactionsRepo, make_transaction) -> None:
    txn = make_transaction(amount=Decimal("10.1"))
    txn_repo.upsert_many([txn])
    with db.session() as conn:
        assert conn.execute("SELECT amount FROM transactions").fetchone()[0] == "10.10"


def test_upsert_is_idempotent_and_counts_duplicates(txn_repo: TransactionsRepo, make_transaction) -> None:
    a, b = make_transaction(), make_transaction()
    assert txn_repo.upsert_many([a, b]) == (2, 0)
    c = make_transaction()
    assert txn_repo.upsert_many([a, c, c]) == (1, 2)
    assert txn_repo.count() == 3
    assert txn_repo.upsert_many([]) == (0, 0)


def test_history_is_strictly_prior_ascending_and_limited(
    txn_repo: TransactionsRepo, make_transaction
) -> None:
    txns = [make_transaction() for _ in range(6)]
    other = make_transaction(customer_id="CUST-000002")
    txn_repo.upsert_many([*reversed(txns), other])
    target = txns[4]
    hist = txn_repo.history("CUST-000001", target.timestamp)
    assert [t.transaction_id for t in hist] == [t.transaction_id for t in txns[:4]]
    limited = txn_repo.history("CUST-000001", target.timestamp, limit=2)
    assert [t.transaction_id for t in limited] == [txns[2].transaction_id, txns[3].transaction_id]
    assert txn_repo.history("CUST-000001", target.timestamp, limit=0) == []
    # naive datetimes are treated as UTC
    naive = target.timestamp.replace(tzinfo=None)
    assert len(txn_repo.history("CUST-000001", naive)) == 4


def test_history_respects_timezone_normalisation(txn_repo: TransactionsRepo, make_transaction) -> None:
    from datetime import timezone

    t1 = make_transaction(timestamp=datetime(2026, 1, 1, 10, 0, tzinfo=UTC))
    t2 = make_transaction(
        timestamp=datetime(2026, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=5)))
    )  # 07:00Z
    txn_repo.upsert_many([t1, t2])
    hist = txn_repo.history("CUST-000001", datetime(2026, 1, 1, 9, 0, tzinfo=UTC))
    assert [t.transaction_id for t in hist] == [t2.transaction_id]


def test_all_and_ids_are_chronological(txn_repo: TransactionsRepo, make_transaction) -> None:
    txns = [make_transaction() for _ in range(5)]
    txn_repo.upsert_many(list(reversed(txns)))
    expected = [t.transaction_id for t in txns]
    assert [t.transaction_id for t in txn_repo.all(batch_size=2)] == expected
    assert txn_repo.ids() == expected


def test_list_joins_latest_score_sorted_and_filtered(
    txn_repo: TransactionsRepo, scores_repo: ScoresRepo, make_transaction, make_score_result
) -> None:
    t_low, t_med, t_high, t_unscored = (make_transaction() for _ in range(4))
    txn_repo.upsert_many([t_low, t_med, t_high, t_unscored])
    scores_repo.add(make_score_result(t_low.transaction_id, 0.05))
    scores_repo.add(make_score_result(t_med.transaction_id, 0.95))  # superseded below
    scores_repo.add(make_score_result(t_med.transaction_id, 0.5, model_version="v2"))
    scores_repo.add(make_score_result(t_high.transaction_id, 0.9))

    items = txn_repo.list()
    assert [t.transaction_id for t, _ in items] == [
        t_high.transaction_id,
        t_med.transaction_id,
        t_low.transaction_id,
        t_unscored.transaction_id,
    ]
    assert items[1][1] is not None and items[1][1].model_version == "v2"
    assert items[3][1] is None

    flagged = txn_repo.list(flagged=True)
    assert [t.transaction_id for t, _ in flagged] == [t_high.transaction_id, t_med.transaction_id]
    assert txn_repo.count(flagged=True) == 2
    assert [t.transaction_id for t, _ in txn_repo.list(flagged=False)] == [t_low.transaction_id]
    assert [t.transaction_id for t, _ in txn_repo.list(risk_band=RiskBand.MEDIUM)] == [t_med.transaction_id]
    assert txn_repo.count(risk_band="high") == 1
    assert txn_repo.count() == 4
    page = txn_repo.list(limit=2, offset=1)
    assert [t.transaction_id for t, _ in page] == [t_med.transaction_id, t_low.transaction_id]


def test_repo_accepts_a_caller_owned_connection(db, make_transaction) -> None:
    conn = connect(db.path)
    try:
        repo = TransactionsRepo(conn)
        repo.upsert_many([make_transaction()])
        assert repo.count() == 1
    finally:
        conn.close()
    assert TransactionsRepo(db).count() == 1  # committed
