"""Environment lookups for model connection settings."""

from __future__ import annotations

from collections.abc import Mapping


def env_api_key(environment: Mapping[str, str]) -> str:
    raw = environment.get("MINI_API_KEY") or environment.get("OPENAI_API_KEY") or ""
    return raw.strip()


def env_base_url(environment: Mapping[str, str]) -> str | None:
    return environment.get("MINI_BASE_URL") or None


def env_model(environment: Mapping[str, str]) -> str | None:
    return environment.get("MINI_MODEL") or None
