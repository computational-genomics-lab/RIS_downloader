"""Configuration: built-in defaults, overridden by config.yaml, overridden by command-line options."""
from __future__ import annotations

import copy
import logging
from pathlib import Path

import yaml

from .providers import ALL_PROVIDERS

log = logging.getLogger(__name__)

DEFAULTS: dict = {
    "contact_email": "",
    "providers": {
        "enabled": list(ALL_PROVIDERS),
        "openalex_api_key": "",
        "github_token": "",
    },
    "crosscheck": {"openalex": True, "europepmc": True},
    "http": {
        "timeout_seconds": 20,
        "max_retries": 3,
        "backoff_base_seconds": 1.5,
        "backoff_max_seconds": 60,
        "circuit_breaker_failures": 3,
        "respect_robots_txt": True,
        "max_page_bytes": 2_000_000,
        "min_interval_seconds": {
            "crossref-lookup": 0.25,
            "crossref-search": 1.1,
            "datacite": 0.25,
            "openalex": 0.2,
            "europepmc": 0.25,
            "github": 1.0,
            "raw.githubusercontent.com": 0.5,
            "default": 1.0,
        },
    },
    "cache": {"enabled": True, "directory": None, "ttl_days": 30, "negative_ttl_hours": 24},
    "matching": {},
    "search": {"rows": 5},
    "datacite": {"max_version_lookups": 100},
    "github": {"max_release_pages": 3},
    "ris": {
        "line_ending": "crlf",
        "utf8_bom": False,
        "include_abstracts": True,
        "provenance_note": "unverified",
        "combined_file": "all_references.ris",
    },
}


def _merge(base: dict, override: dict, path: str = "") -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        where = f"{path}{key}"
        if key not in base:
            log.warning("Unknown configuration key '%s' ignored.", where)
            continue
        if isinstance(base[key], dict) and isinstance(value, dict) and key not in ("min_interval_seconds", "matching"):
            out[key] = _merge(base[key], value, where + ".")
        elif isinstance(base[key], dict) and isinstance(value, dict):
            out[key] = {**base[key], **value}
        else:
            out[key] = value
    return out


def find_config(explicit: str | None) -> Path | None:
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            raise FileNotFoundError(f"Config file not found: {p}")
        return p
    for candidate in (Path.cwd() / "config.yaml", Path(__file__).resolve().parents[2] / "config.yaml"):
        if candidate.is_file():
            return candidate
    return None


def load_config(explicit: str | None = None) -> tuple[dict, Path | None]:
    path = find_config(explicit)
    if path is None:
        return copy.deepcopy(DEFAULTS), None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return _merge(DEFAULTS, data), path
