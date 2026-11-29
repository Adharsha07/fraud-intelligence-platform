"""End-to-end fixtures (QA, task T40). No fakes: the real CLI, ML, RAG, agent and API components.

``e2e`` (module scope) builds an isolated project tree in a temp dir and runs the real offline
pipeline through the CLI as separate processes:

    generate -> ingest -> train -> score-all -> index-policies

The environment is fully explicit: dotenv loading disabled (the repo's ``.env`` is never read),
``llm_provider=template``, ``embedding_provider=hashing``, sklearn backend, and the Ollama base URL
pointed at an unused local port, so nothing ever reaches a model server or the network.
The temp tree is deleted on teardown.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fraudintel.api.main import create_app
from fraudintel.config import PROJECT_ROOT, Settings

API = "/api/v1"
E2E_KEY = "e2e-test-key-0123456789abcdef"
AUTH = {"X-API-Key": E2E_KEY}
DEAD_OLLAMA_URL = "http://127.0.0.1:59999"  # nothing listens here
N_TXNS = 3000
INVALID_RATE = 0.01
SEED = 42
REAL_POLICIES = PROJECT_ROOT / "data" / "policies"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MALICIOUS_DOC = FIXTURES / "malicious_policies" / "zz_injected_override_policy.md"
CLI_TIMEOUT_S = 180


def e2e_env_vars(root: Path) -> dict[str, str]:
    return {
        "FRAUDINTEL_ENV_FILE": "",
        "FRAUDINTEL_ENV": "test",
        "FRAUDINTEL_PROJECT_ROOT": str(root),
        "FRAUDINTEL_API_KEY": E2E_KEY,
        "FRAUDINTEL_DATA_DIR": str(root / "data"),
        "FRAUDINTEL_DB_PATH": str(root / "data" / "app.db"),
        "FRAUDINTEL_CHECKPOINT_DB_PATH": str(root / "data" / "checkpoints.db"),
        "FRAUDINTEL_MODELS_DIR": str(root / "artifacts" / "models"),
        "FRAUDINTEL_REPORTS_DIR": str(root / "reports" / "generated"),
        "FRAUDINTEL_POLICIES_DIR": str(root / "data" / "policies"),
        "FRAUDINTEL_RAW_DATA_PATH": str(root / "data" / "raw" / "transactions.csv"),
        "FRAUDINTEL_MODEL_BACKEND": "sklearn",
        "FRAUDINTEL_LLM_PROVIDER": "template",
        "FRAUDINTEL_EMBEDDING_PROVIDER": "hashing",
        "FRAUDINTEL_OLLAMA_BASE_URL": DEAD_OLLAMA_URL,
        "FRAUDINTEL_LOG_LEVEL": "WARNING",
        "FRAUDINTEL_LOG_FORMAT": "text",
    }


def settings_from_env(env: dict[str, str], **overrides: Any) -> Settings:
    kwargs: dict[str, Any] = {
        k.removeprefix("FRAUDINTEL_").lower(): v for k, v in env.items() if k != "FRAUDINTEL_ENV_FILE"
    }
    kwargs.update(overrides)
    return Settings(_env_file=None, **kwargs)  # type: ignore[call-arg]


@dataclass
class CliResult:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str
    seconds: float

    def json_head(self) -> dict[str, Any]:
        """The JSON object printed by ingest/train/index-policies (before any trailing status line)."""
        text = self.stdout
        start = text.index("{")
        depth = 0
        for i, ch in enumerate(text[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(text[start : i + 1])
        raise ValueError(f"no JSON object in output: {text[:200]!r}")


@dataclass
class E2E:
    root: Path
    env: dict[str, str]
    settings: Settings
    outputs: dict[str, CliResult] = field(default_factory=dict)

    def cli(self, *args: str, check: bool = True) -> CliResult:
        proc_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("FRAUDINTEL_")}
        for var in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY"):
            proc_env.pop(var, None)
        proc_env.update(self.env)
        cmd = [sys.executable, "-m", "fraudintel.cli", *args]
        started = time.perf_counter()
        proc = subprocess.run(
            cmd,
            env=proc_env,
            cwd=str(self.root),
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT_S,
            check=False,
        )
        result = CliResult(
            list(args), proc.returncode, proc.stdout, proc.stderr, time.perf_counter() - started
        )
        if check and proc.returncode != 0:
            raise AssertionError(
                f"cli {' '.join(args)} exited {proc.returncode}\nstdout:\n{proc.stdout[-2000:]}\n"
                f"stderr:\n{proc.stderr[-2000:]}"
            )
        return result


@pytest.fixture(scope="module")
def e2e() -> Iterator[E2E]:
    root = Path(tempfile.mkdtemp(prefix="fi_e2e_"))
    try:
        env = e2e_env_vars(root)
        shutil.copytree(REAL_POLICIES, root / "data" / "policies")
        ctx = E2E(root=root, env=env, settings=settings_from_env(env))
        csv = root / "data" / "raw" / "transactions.csv"
        ctx.outputs["generate"] = ctx.cli(
            "generate",
            "--n",
            str(N_TXNS),
            "--seed",
            str(SEED),
            "--invalid-rate",
            str(INVALID_RATE),
            "--out",
            str(csv),
        )
        ctx.outputs["ingest"] = ctx.cli("ingest", str(csv))
        ctx.outputs["train"] = ctx.cli("train")
        ctx.outputs["score-all"] = ctx.cli("score-all")
        ctx.outputs["index-policies"] = ctx.cli("index-policies")
        yield ctx
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module")
def client(e2e: E2E) -> Iterator[TestClient]:
    """Real app (create_app) over the pipeline's data: real scorer, retriever, LangGraph service."""
    with TestClient(create_app(e2e.settings)) as c:
        yield c


def wait_for_status(
    client: TestClient, inv_id: str, wanted: set[str], timeout_s: float = 60.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        r = client.get(f"{API}/investigations/{inv_id}", headers=AUTH)
        assert r.status_code == 200, r.text
        body = r.json()
        if body["status"] in wanted:
            return body
        if body["status"] == "failed":
            raise AssertionError(f"investigation {inv_id} failed: {body.get('error')}")
        time.sleep(0.2)
    raise AssertionError(f"investigation {inv_id} did not reach {wanted} (last: {body.get('status')})")
