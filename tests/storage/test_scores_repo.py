from __future__ import annotations

import pytest

from fraudintel.errors import NotFoundError
from fraudintel.storage.scores_repo import ScoresRepo


def test_add_and_latest_round_trip(ingested_transactions, scores_repo: ScoresRepo, make_score_result) -> None:
    txn_id = ingested_transactions[0].transaction_id
    assert scores_repo.latest(txn_id) is None
    first = make_score_result(txn_id, 0.2)
    second = make_score_result(txn_id, 0.8, model_version="v2")
    scores_repo.add(first)
    scores_repo.add(second)
    assert scores_repo.latest(txn_id) == second
    assert scores_repo.history(txn_id) == [second, first]
    assert scores_repo.count() == 2
    assert scores_repo.count_scored_transactions() == 1


def test_add_many_and_latest_many(ingested_transactions, scores_repo: ScoresRepo, make_score_result) -> None:
    ids = [t.transaction_id for t in ingested_transactions]
    assert scores_repo.add_many([make_score_result(i, 0.1) for i in ids[:3]]) == 3
    scores_repo.add(make_score_result(ids[0], 0.99))
    latest = scores_repo.latest_many([*ids, ids[0]])
    assert set(latest) == set(ids[:3])
    assert latest[ids[0]].probability == pytest.approx(0.99)
    assert scores_repo.add_many([]) == 0


def test_score_for_unknown_transaction_raises_not_found(
    db, scores_repo: ScoresRepo, make_score_result
) -> None:
    with pytest.raises(NotFoundError):
        scores_repo.add(make_score_result("TXN-12345678"))
    assert scores_repo.count() == 0
