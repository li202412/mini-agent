"""Persist user approval for project-level resources in trust.json."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import suppress
from pathlib import Path

from mini_coding import paths


def _key(workspace: Path) -> str:
    return os.path.normcase(str(Path(workspace).resolve()))


class TrustStore:
    """Reads and writes the set of trusted workspace directories."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (paths.mini_home() / "trust.json")

    def trusted(self) -> set[str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return set()
        if not isinstance(data, dict):
            return set()
        entries = data.get("trusted")
        if not isinstance(entries, list):
            return set()
        return {entry for entry in entries if isinstance(entry, str)}

    def is_trusted(self, workspace: Path) -> bool:
        return _key(workspace) in self.trusted()

    def trust(self, workspace: Path) -> None:
        entries = self.trusted()
        entries.add(_key(workspace))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"trusted": sorted(entries)}, ensure_ascii=False, indent=2)
        descriptor, temp_name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload + "\n")
            os.replace(temp_name, self.path)
        except BaseException:
            with suppress(OSError):
                os.unlink(temp_name)
            raise
