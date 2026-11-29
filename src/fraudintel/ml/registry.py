"""Versioned model registry on the local filesystem (ARCHITECTURE.md section 4.3, AC5).

Layout::

    <root>/registry.json          {"current": "vN" | null, "versions": ["v1", "v2", ...]}
    <root>/vN/model.joblib        (sklearn)  or  model.json (xgboost)
    <root>/vN/metrics.json        ModelMetrics
    <root>/vN/features.json       {"feature_columns": [...], "backend": "...", "model_file": "..."}

Versions are never deleted or overwritten. A version directory is written to a temporary sibling
and renamed into place, and ``registry.json`` is replaced atomically, so a crash never leaves a
half-written current model. Model files are loaded only from ``root`` (trusted), and version names
are validated against ``^v[0-9]+$`` so callers cannot traverse paths.

Concurrency: writers (version allocation, ``save``, ``promote``) are serialised both inside a process
(a re-entrant ``threading.RLock``) and across processes (an exclusive ``fcntl.flock`` on
``<root>/.lock``). Use ``with registry.lock():`` to make ``next_version()`` + ``save()`` (+ an
optional ``promote()``) one atomic step; the lock is re-entrant within the holding thread.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fraudintel.domain.scoring import ModelMetrics
from fraudintel.errors import (
    ConflictError,
    ModelNotTrainedError,
    NotFoundError,
    StorageError,
    ValidationError,
)
from fraudintel.ml.backends import ModelBackend, backend_class

__all__ = ["REGISTRY_FILE", "VERSION_PATTERN", "ModelRegistry"]

log = logging.getLogger(__name__)

REGISTRY_FILE = "registry.json"
LOCK_FILE = ".lock"
METRICS_FILE = "metrics.json"
FEATURES_FILE = "features.json"
VERSION_PATTERN = re.compile(r"^v([1-9][0-9]{0,8})$")

_LOCK = threading.RLock()  # process-wide: registry writes are rare, keep them serialised
# Depth of re-entrant ``lock()`` use per registry root, only touched while holding ``_LOCK``. flock
# locks belong to an open file description, so a nested ``open()+flock`` in the same process would
# deadlock; the file lock is therefore taken only by the outermost ``lock()``.
_FLOCK_DEPTH: dict[Path, int] = {}


def _version_number(version: str) -> int:
    m = VERSION_PATTERN.match(str(version))
    if not m:
        raise ValidationError(f"invalid model version {version!r} (expected 'v<number>')")
    return int(m.group(1))


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ModelRegistry:
    """Filesystem registry of trained model versions."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    # ------------------------------------------------------------------ locking
    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Exclusive registry write lock: in-process ``RLock`` + ``fcntl.flock`` on ``<root>/.lock``.

        Re-entrant for the holding thread. Blocks until other threads/processes release it."""
        with _LOCK:
            key = self.root.resolve()
            depth = _FLOCK_DEPTH.get(key, 0)
            if depth:
                _FLOCK_DEPTH[key] = depth + 1
                try:
                    yield
                finally:
                    _FLOCK_DEPTH[key] -= 1
                return
            self.root.mkdir(parents=True, exist_ok=True)
            with open(self.root / LOCK_FILE, "a+b") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                _FLOCK_DEPTH[key] = 1
                try:
                    yield
                finally:
                    _FLOCK_DEPTH.pop(key, None)
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # ------------------------------------------------------------------ registry.json
    @property
    def registry_path(self) -> Path:
        return self.root / REGISTRY_FILE

    def _read(self) -> dict[str, Any]:
        path = self.registry_path
        if not path.is_file():
            return {"current": None, "versions": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageError(f"model registry file is unreadable: {path.name}") from exc
        current = data.get("current")
        versions = [v for v in data.get("versions", []) if isinstance(v, str) and VERSION_PATTERN.match(v)]
        if current is not None and not (isinstance(current, str) and VERSION_PATTERN.match(current)):
            current = None
        return {"current": current, "versions": sorted(set(versions), key=_version_number)}

    def _write(self, data: dict[str, Any]) -> None:
        _atomic_write_json(self.registry_path, data)

    def version_dir(self, version: str) -> Path:
        _version_number(version)
        return self.root / version

    # ------------------------------------------------------------------ queries
    def versions(self) -> list[str]:
        """Registered version names, ascending."""
        return list(self._read()["versions"])

    def exists(self, version: str) -> bool:
        try:
            return (
                version in self._read()["versions"] and (self.version_dir(version) / METRICS_FILE).is_file()
            )
        except ValidationError:
            return False

    def next_version(self) -> str:
        """``v1``, ``v2``, ... - one past the highest registered *or* on-disk version.

        Only reserved while ``lock()`` is held: wrap ``next_version()`` and ``save()`` in one
        ``with registry.lock():`` block when another process may train concurrently."""
        with self.lock():
            numbers = [_version_number(v) for v in self._read()["versions"]]
            if self.root.is_dir():
                for child in self.root.iterdir():
                    m = VERSION_PATTERN.match(child.name)
                    if m and child.is_dir():
                        numbers.append(int(m.group(1)))
            return f"v{max(numbers, default=0) + 1}"

    def current_version(self) -> str | None:
        """The promoted version from ``registry.json`` (``None`` if nothing promoted yet)."""
        return self._read()["current"]

    def get_metrics(self, version: str) -> ModelMetrics:
        path = self.version_dir(version) / METRICS_FILE
        if not path.is_file():
            raise NotFoundError(f"model version {version} not found")
        try:
            return ModelMetrics.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StorageError(f"metrics for model version {version} are unreadable") from exc

    def feature_columns(self, version: str) -> list[str]:
        path = self.version_dir(version) / FEATURES_FILE
        if not path.is_file():
            raise NotFoundError(f"model version {version} not found")
        return [str(c) for c in self._read_features(version, path)["feature_columns"]]

    @staticmethod
    def _read_features(version: str, path: Path) -> dict[str, Any]:
        """Parse ``features.json``; corrupt/incomplete content -> ``StorageError``."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data["feature_columns"], list):
                raise TypeError("features.json must be an object with a 'feature_columns' list")
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise StorageError(f"features for model version {version} are unreadable") from exc
        return data

    def list_versions(self) -> list[ModelMetrics]:
        """Metrics of every registered version, ascending by version number."""
        out = []
        for v in self._read()["versions"]:
            try:
                out.append(self.get_metrics(v))
            except (NotFoundError, StorageError):
                log.warning("skipping unreadable model version", extra={"model_version": v})
        return out

    # ------------------------------------------------------------------ writes
    def save(
        self, version: str, backend: ModelBackend, metrics: ModelMetrics, feature_columns: list[str]
    ) -> Path:
        """Persist a new version (not promoted). Raises ``ConflictError`` if it already exists."""
        _version_number(version)
        if metrics.model_version != version:
            raise ValidationError(f"metrics.model_version {metrics.model_version!r} != {version!r}")
        with self.lock():
            final = self.version_dir(version)
            if final.exists():
                raise ConflictError(f"model version {version} already exists; versions are immutable")
            self.root.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=f".{version}.", dir=self.root))
            try:
                backend.save(staging / backend.model_filename)
                (staging / METRICS_FILE).write_text(
                    metrics.model_dump_json(indent=2) + "\n", encoding="utf-8"
                )
                features = {
                    "feature_columns": list(feature_columns),
                    "backend": backend.name,
                    "model_file": backend.model_filename,
                }
                (staging / FEATURES_FILE).write_text(json.dumps(features, indent=2) + "\n", encoding="utf-8")
                os.rename(staging, final)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            data = self._read()
            data["versions"] = sorted({*data["versions"], version}, key=_version_number)
            self._write(data)
        log.info("model version saved", extra={"model_version": version, "backend": backend.name})
        return final

    def promote(self, version: str) -> None:
        """Make ``version`` the current model. Raises ``NotFoundError`` if it is not registered."""
        with self.lock():
            data = self._read()
            if version not in data["versions"] or not (self.version_dir(version) / METRICS_FILE).is_file():
                raise NotFoundError(f"model version {version} not found")
            data["current"] = version
            self._write(data)
        log.info("model version promoted", extra={"model_version": version})

    # ------------------------------------------------------------------ load
    def load(self, version: str | None = None) -> tuple[ModelBackend, ModelMetrics]:
        """Load ``version`` (default: current). ``ModelNotTrainedError`` if nothing is promoted."""
        if version is None:
            version = self.current_version()
            if version is None:
                raise ModelNotTrainedError(
                    "No trained model is available. Run 'python -m fraudintel.cli train' first."
                )
        directory = self.version_dir(version)
        features_path = directory / FEATURES_FILE
        if not features_path.is_file():
            raise NotFoundError(f"model version {version} not found")
        info = self._read_features(version, features_path)
        cls = backend_class(str(info.get("backend", "")))
        model_file = directory / cls.model_filename  # fixed name; never taken from file contents
        if not model_file.is_file():
            raise StorageError(f"model file missing for version {version}")
        backend = cls.load(model_file)
        return backend, self.get_metrics(version)
