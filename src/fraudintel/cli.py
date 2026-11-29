"""Command-line entry point: ``python -m fraudintel.cli <command>`` (or the ``fraudintel`` script).

Commands: generate | ingest | train | retrain | score-all | index-policies.

Implementations are imported lazily so ``--help`` stays fast and a missing module yields a clear
"not implemented yet" message (exit code 3) instead of a traceback. Domain errors exit 1 with a
one-line message; argument errors exit 2 (argparse).
"""

from __future__ import annotations

import argparse
import importlib
import logging
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fraudintel import __version__
from fraudintel.errors import FraudIntelError

__all__ = ["EXIT_ERROR", "EXIT_NOT_IMPLEMENTED", "EXIT_OK", "NotImplementedYet", "build_parser", "main"]

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_IMPLEMENTED = 3

log = logging.getLogger("fraudintel.cli")


class NotImplementedYet(Exception):
    """Raised when a subcommand's implementation module/function does not exist yet."""


def _load(module: str, *names: str) -> tuple[Any, ...]:
    """Import ``names`` from ``module``; raise ``NotImplementedYet`` if the module or a name is missing."""
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        # Only treat a missing *fraudintel* module as "not implemented"; a missing third-party
        # dependency is a real error and must surface.
        if exc.name and (exc.name == module or module.startswith(exc.name + ".")):
            raise NotImplementedYet(f"{module} is not implemented yet") from exc
        raise
    missing = [n for n in names if not hasattr(mod, n)]
    if missing:
        raise NotImplementedYet(f"{module}.{', '.join(missing)} is not implemented yet")
    return tuple(getattr(mod, n) for n in names)


def _settings() -> Any:
    from fraudintel.config import get_settings

    return get_settings()


def _db(settings: Any) -> Any:
    from fraudintel.storage.db import init_db

    return init_db(settings)


def _print_model(obj: Any) -> None:
    if hasattr(obj, "model_dump_json"):
        print(obj.model_dump_json(indent=2))
    else:
        print(obj)


# ----------------------------------------------------------------------------- commands


def cmd_generate(args: argparse.Namespace) -> int:
    settings = _settings()
    generator_config, generate, write_csv = _load(
        "fraudintel.data.generator", "GeneratorConfig", "generate", "write_csv"
    )
    cfg = generator_config(
        n_transactions=args.n if args.n is not None else settings.gen_n_transactions,
        fraud_rate=args.fraud_rate if args.fraud_rate is not None else settings.gen_fraud_rate,
        seed=args.seed if args.seed is not None else settings.seed,
        invalid_rate=args.invalid_rate,
    )
    out = Path(args.out) if args.out else settings.raw_data_path
    path = write_csv(generate(cfg), out)
    print(f"wrote {cfg.n_transactions} transactions to {path}")
    return EXIT_OK


def cmd_ingest(args: argparse.Namespace) -> int:
    settings = _settings()
    path = Path(args.path) if args.path else settings.raw_data_path
    if not path.is_file():
        raise FraudIntelError(f"input file not found: {path}", code="not_found")
    (ingest_csv,) = _load("fraudintel.data.ingest", "ingest_csv")
    from fraudintel.storage.transactions_repo import TransactionsRepo

    report = ingest_csv(path, TransactionsRepo(_db(settings)))
    _print_model(report)
    return EXIT_OK


def _train(args: argparse.Namespace, default_policy: str) -> int:
    settings = _settings()
    (train,) = _load("fraudintel.ml.train", "train")
    _db(settings)
    metrics = train(settings, promote_policy=args.promote or default_policy)
    _print_model(metrics)
    try:
        (model_registry,) = _load("fraudintel.ml.registry", "ModelRegistry")
        current = model_registry(settings.models_dir).current_version()
    except NotImplementedYet:
        current = None
    status = "promoted" if current == metrics.model_version else f"not promoted (current: {current})"
    print(
        f"model {metrics.model_version} [{metrics.backend}] roc_auc={metrics.roc_auc:.4f} "
        f"pr_auc={metrics.pr_auc:.4f} -> {status}"
    )
    return EXIT_OK


def cmd_train(args: argparse.Namespace) -> int:
    return _train(args, "always")


def cmd_retrain(args: argparse.Namespace) -> int:
    return _train(args, "if_better")


def cmd_score_all(args: argparse.Namespace) -> int:
    settings = _settings()
    (fraud_scorer,) = _load("fraudintel.ml.scoring", "FraudScorer")
    (model_registry,) = _load("fraudintel.ml.registry", "ModelRegistry")
    from fraudintel.storage.transactions_repo import TransactionsRepo

    db = _db(settings)
    scorer = fraud_scorer(settings, model_registry(settings.models_dir), TransactionsRepo(db))
    n = scorer.score_all(batch_size=args.batch_size)
    print(f"scored {n} transactions")
    return EXIT_OK


def cmd_index_policies(args: argparse.Namespace) -> int:
    settings = _settings()
    (index_policies,) = _load("fraudintel.rag.indexer", "index_policies")
    _db(settings)
    report = index_policies(settings, rebuild=args.rebuild)
    _print_model(report)
    return EXIT_OK


# ----------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fraudintel",
        description="Fraud Intelligence Platform offline pipeline (synthetic data, local only).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--log-level", default=None, help="override FRAUDINTEL_LOG_LEVEL")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    p = sub.add_parser("generate", help="generate a deterministic synthetic transactions CSV")
    p.add_argument("--n", type=int, default=None, help="number of transactions (default: settings)")
    p.add_argument("--fraud-rate", type=float, default=None, help="fraud rate (default: settings)")
    p.add_argument("--seed", type=int, default=None, help="random seed (default: settings)")
    p.add_argument("--invalid-rate", type=float, default=0.0, help="append malformed rows (demo)")
    p.add_argument("--out", default=None, help="output CSV path (default: FRAUDINTEL_RAW_DATA_PATH)")
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("ingest", help="validate a CSV and load it into the SQLite DB")
    p.add_argument("path", nargs="?", default=None, help="CSV path (default: FRAUDINTEL_RAW_DATA_PATH)")
    p.set_defaults(func=cmd_ingest)

    for name, func, default in (("train", cmd_train, "always"), ("retrain", cmd_retrain, "if_better")):
        p = sub.add_parser(name, help=f"train a new model version (promotion policy default: {default})")
        p.add_argument("--promote", choices=["always", "if_better"], default=None)
        p.set_defaults(func=func)

    p = sub.add_parser("score-all", help="batch-score all ingested transactions")
    p.add_argument("--batch-size", type=int, default=1000)
    p.set_defaults(func=cmd_score_all)

    p = sub.add_parser("index-policies", help="chunk + embed data/policies/*.md into the vector index")
    p.add_argument("--rebuild", action="store_true", help="re-embed every chunk")
    p.set_defaults(func=cmd_index_policies)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        from fraudintel.logging_setup import configure_logging

        configure_logging(_settings(), level=args.log_level)
        func: Callable[[argparse.Namespace], int] = args.func
        return func(args)
    except NotImplementedYet as exc:
        print(f"error: '{args.command}' is not implemented yet ({exc})", file=sys.stderr)
        return EXIT_NOT_IMPLEMENTED
    except FraudIntelError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:  # pydantic settings errors, IO errors, ...
        log.debug("command failed", exc_info=True)
        print(f"error: {type(exc).__name__}: {exc}".splitlines()[0], file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
