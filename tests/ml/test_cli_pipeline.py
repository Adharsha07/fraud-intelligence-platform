"""CLI end-to-end on a small dataset: generate -> ingest -> train -> retrain -> score-all."""

from __future__ import annotations

import json

import pytest

from fraudintel import cli
from fraudintel.config import Settings
from fraudintel.ml.registry import ModelRegistry
from fraudintel.storage.db import init_db
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo


def test_cli_pipeline(tmp_settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        cli.main(["generate", "--n", "2000", "--fraud-rate", "0.05", "--seed", "3", "--invalid-rate", "0.01"])
        == 0
    )
    assert "wrote 2000 transactions" in capsys.readouterr().out
    assert tmp_settings.raw_data_path.is_file()

    assert cli.main(["ingest"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["received"], report["accepted"], report["rejected"]) == (2020, 2000, 20)

    assert cli.main(["score-all"]) == cli.EXIT_ERROR  # no model yet
    assert "No trained model" in capsys.readouterr().err

    assert cli.main(["train"]) == 0
    out = capsys.readouterr().out
    assert "model v1 [sklearn]" in out and "-> promoted" in out

    assert cli.main(["retrain"]) == 0
    assert "model v2 [sklearn]" in capsys.readouterr().out
    reg = ModelRegistry(tmp_settings.models_dir)
    assert [m.model_version for m in reg.list_versions()] == ["v1", "v2"]
    assert reg.current_version() == "v2"  # same data/seed -> equal pr_auc -> promoted under if_better

    assert cli.main(["score-all", "--batch-size", "500"]) == 0
    assert "scored 2000 transactions" in capsys.readouterr().out
    db = init_db(tmp_settings)
    assert ScoresRepo(db).count_scored_transactions() == TransactionsRepo(db).count() == 2000


def test_cli_train_without_data_exits_1(tmp_settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["train"]) == cli.EXIT_ERROR
    assert "no labelled transactions" in capsys.readouterr().err


def test_cli_generate_bad_config_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["generate", "--n", "0"]) == cli.EXIT_ERROR
    assert "n_transactions" in capsys.readouterr().err
