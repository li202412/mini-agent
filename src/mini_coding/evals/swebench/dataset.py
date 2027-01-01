"""SWE-bench instance loading and deterministic subset selection."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

_REQUIRED_FIELDS = (
    "instance_id",
    "repo",
    "base_commit",
    "problem_statement",
    "test_patch",
    "fail_to_pass",
    "pass_to_pass",
)


@dataclass(frozen=True, slots=True)
class SweInstance:
    """One SWE-bench task: a real GitHub issue judged by the official test suite.

    The gold ``patch`` and ``hints_text`` columns are deliberately not loaded:
    the model only ever sees ``problem_statement``.
    """

    instance_id: str
    repo: str
    base_commit: str
    problem_statement: str
    test_patch: str
    fail_to_pass: tuple[str, ...]
    pass_to_pass: tuple[str, ...]
    version: str = ""


def _parse_test_list(raw: object, where: str, field_name: str) -> tuple[str, ...]:
    """Parse a test-id list stored either as a JSON string (dataset form) or a list."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{where}: {field_name} is not valid JSON: {exc}") from exc
    if not isinstance(raw, list):
        raise ValueError(f"{where}: {field_name} must be a list of test ids")
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{where}: {field_name} must contain non-empty test ids")
    return tuple(raw)


def swe_instance_from_dict(data: object, where: str) -> SweInstance:
    """Build and validate one instance from a mapping."""
    if not isinstance(data, dict):
        raise ValueError(f"{where}: instance must be a JSON object")
    missing = [field for field in _REQUIRED_FIELDS if data.get(field) in (None, "")]
    if missing:
        raise ValueError(f"{where}: missing required field(s): {', '.join(missing)}")
    fail_to_pass = _parse_test_list(data["fail_to_pass"], where, "fail_to_pass")
    if not fail_to_pass:
        raise ValueError(f"{where}: fail_to_pass must not be empty")
    pass_to_pass = _parse_test_list(data["pass_to_pass"], where, "pass_to_pass")
    version = data.get("version")
    return SweInstance(
        instance_id=str(data["instance_id"]).strip(),
        repo=str(data["repo"]).strip(),
        base_commit=str(data["base_commit"]).strip(),
        problem_statement=str(data["problem_statement"]),
        test_patch=str(data["test_patch"]),
        fail_to_pass=fail_to_pass,
        pass_to_pass=pass_to_pass,
        version=str(version) if isinstance(version, str) else "",
    )


def load_swe_instances(path: Path) -> list[SweInstance]:
    """Load instances from a JSONL file (one JSON object per line)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read SWE-bench dataset {path}: {exc}") from exc
    instances: list[SweInstance] = []
    seen: set[str] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        where = f"{path}:{line_number}"
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{where}: invalid JSON: {exc}") from exc
        instance = swe_instance_from_dict(data, where)
        if instance.instance_id in seen:
            raise ValueError(f"{where}: duplicate instance_id {instance.instance_id!r}")
        seen.add(instance.instance_id)
        instances.append(instance)
    if not instances:
        raise ValueError(f"{path}: no SWE-bench instances found")
    return instances


def select_instances(
    instances: list[SweInstance],
    *,
    count: int,
    seed: int,
    repos: tuple[str, ...] | None = None,
) -> list[SweInstance]:
    """Deterministically sample ``count`` instances (sorted by id, seeded RNG).

    ``repos`` optionally restricts the pool before sampling; the seed and pool
    are recorded in evaluation reports so the subset choice is reproducible and
    never tuned towards results.
    """
    if count < 1:
        raise ValueError("count must be at least 1")
    pool = sorted(instances, key=lambda instance: instance.instance_id)
    if repos:
        wanted = set(repos)
        pool = [instance for instance in pool if instance.repo in wanted]
        if not pool:
            raise ValueError(f"no instances match repos {sorted(wanted)}")
    if count > len(pool):
        raise ValueError(f"requested {count} instances but only {len(pool)} available")
    # Deterministic sampling for reproducible subsets, not security-sensitive.
    # Deterministic sampling for reproducible subsets, not security-sensitive.
    return random.Random(seed).sample(pool, count)  # nosec B311  # nosec B311
