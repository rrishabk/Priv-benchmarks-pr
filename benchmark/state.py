"""Crash-safe atomic state persistence, retry/backoff, and quota-halt orchestration."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import tempfile
import time
from typing import Any, Callable

from benchmark.models import AttemptRecord, AttemptStatus


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write JSON via same-directory temp file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


class RunStateStore:
    """Manages runs/<run_id>/manifest.json and runs/<run_id>/state.json crash-safely."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.manifest_path = run_dir / "manifest.json"
        self.state_path = run_dir / "state.json"
        self.manifest: dict[str, Any] = {}
        self.attempts: dict[str, AttemptRecord] = {}
        self.provider_halted: dict[str, dict[str, Any]] = {}

    @classmethod
    def create_new(
        cls,
        run_dir: Path,
        run_id: str,
        providers: list[str],
        cases: list[str],
        context: str,
        repeats: int,
        config_hashes: dict[str, str],
        rubric_id: str,
        dataset_id: str,
        backoff_config: dict[str, Any],
        metadata_exposure: list[dict[str, Any]] | None = None,
    ) -> "RunStateStore":
        if run_dir.exists() and (run_dir / "state.json").exists():
            raise FileExistsError(f"Run {run_id!r} already exists at {run_dir}; use --resume {run_id}.")

        store = cls(run_dir)
        store.manifest = {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "created_at": utc_now_iso(),
            "rubric_id": rubric_id,
            "dataset_id": dataset_id,
            **config_hashes,
            "context": context,
            "providers": providers,
            "cases": cases,
            "repeats": repeats,
            "backoff": backoff_config,
            "unavoidable_metadata_exposure": metadata_exposure or [],
            "isolation_audits": {},
        }
        for provider in providers:
            for case_id in cases:
                for attempt in range(1, repeats + 1):
                    rec = AttemptRecord(
                        provider=provider,
                        case_id=case_id,
                        context=context,
                        attempt=attempt,
                        status=AttemptStatus.UNATTEMPTED.value,
                    )
                    store.attempts[rec.key()] = rec
        store.save_manifest()
        store.save_state()
        return store

    @classmethod
    def load_for_resume(cls, run_dir: Path, expected_config_hash: str) -> "RunStateStore":
        if not (run_dir / "manifest.json").exists() or not (run_dir / "state.json").exists():
            raise FileNotFoundError(f"Cannot resume: missing manifest.json or state.json in {run_dir}")

        store = cls(run_dir)
        store.manifest = json.loads(store.manifest_path.read_text(encoding="utf-8"))
        locked_hash = store.manifest.get("config_hash")
        if locked_hash != expected_config_hash:
            raise ValueError(
                f"Config lock mismatch for run {store.manifest.get('run_id')}: "
                f"manifest has {locked_hash}, current rubric/ground_truth hash is {expected_config_hash}."
            )

        state = json.loads(store.state_path.read_text(encoding="utf-8"))
        store.provider_halted = state.get("provider_halted", {})
        for key, rec_dict in state.get("attempts", {}).items():
            store.attempts[key] = AttemptRecord.from_dict(rec_dict)
        return store

    def save_manifest(self) -> None:
        atomic_write_json(self.manifest_path, self.manifest)

    def save_state(self) -> None:
        counts: dict[str, int] = {status.value: 0 for status in AttemptStatus}
        for rec in self.attempts.values():
            counts[rec.status] = counts.get(rec.status, 0) + 1
        payload = {
            "schema_version": "1.0.0",
            "run_id": self.manifest["run_id"],
            "updated_at": utc_now_iso(),
            "status_counts": counts,
            "provider_halted": self.provider_halted,
            "attempts": {k: v.to_dict() for k, v in self.attempts.items()},
        }
        atomic_write_json(self.state_path, payload)

    def record_isolation_audit(self, key: str, audit: dict[str, Any]) -> None:
        self.manifest.setdefault("isolation_audits", {})[key] = audit
        self.save_manifest()

    def record_metadata_exposure(self, entry: dict[str, Any]) -> None:
        exposures = self.manifest.setdefault("unavoidable_metadata_exposure", [])
        if entry not in exposures:
            exposures.append(entry)
            self.save_manifest()

    def is_provider_halted(self, provider: str) -> bool:
        return provider in self.provider_halted

    def halt_provider_on_quota(self, provider: str, case_id: str, reason: str) -> None:
        self.provider_halted[provider] = {
            "halted_at": utc_now_iso(),
            "case_id": case_id,
            "reason": reason,
        }
        self.save_state()

    def update_attempt(self, record: AttemptRecord) -> None:
        self.attempts[record.key()] = record
        self.save_state()

    def pending_attempts(self, retry_quota: bool = False) -> list[AttemptRecord]:
        """Return attempts eligible to run on start or --resume."""
        eligible_statuses = {
            AttemptStatus.UNATTEMPTED.value,
            AttemptStatus.ERROR.value,
            AttemptStatus.TIMEOUT.value,
        }
        if retry_quota:
            eligible_statuses.add(AttemptStatus.QUOTA_STOP.value)
        return [
            rec
            for rec in self.attempts.values()
            if rec.status in eligible_statuses
            and (retry_quota or not self.is_provider_halted(rec.provider))
        ]


def compute_backoff_seconds(
    retry_index: int,
    base_seconds: float = 1.0,
    multiplier: float = 2.0,
    max_seconds: float = 30.0,
    jitter_ratio: float = 0.1,
    rng: Callable[[], float] = random.random,
) -> float:
    """Compute bounded exponential backoff with small positive jitter."""
    raw = min(max_seconds, base_seconds * (multiplier ** max(0, retry_index)))
    jitter = raw * jitter_ratio * rng()
    return round(raw + jitter, 3)


def execute_with_backoff(
    fn: Callable[[], Any],
    max_retries: int,
    base_seconds: float,
    multiplier: float,
    max_seconds: float,
    sleep_fn: Callable[[float], None] = time.sleep,
    transient_exceptions: tuple[type[BaseException], ...] = (),
) -> tuple[Any, int]:
    """Execute fn with exponential backoff on transient exceptions; returns (result, retries_used)."""
    attempt = 0
    while True:
        try:
            return fn(), attempt
        except transient_exceptions:
            if attempt >= max_retries:
                raise
            delay = compute_backoff_seconds(
                retry_index=attempt,
                base_seconds=base_seconds,
                multiplier=multiplier,
                max_seconds=max_seconds,
            )
            sleep_fn(delay)
            attempt += 1
