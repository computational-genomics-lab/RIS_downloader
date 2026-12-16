"""Configuration: built-in defaults, overridden by config.yaml, overridden by command-line options."""
from __future__ import annotations

import copy
import logging
import os
import sys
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


TEMPLATE = Path(__file__).with_name("config_template.yaml")
APP_DIR = "ris-downloader"


def user_config_dir() -> Path:
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_DIR
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP_DIR


def find_config(explicit: str | None) -> Path | None:
    """--config, then $RIS_DOWNLOADER_CONFIG, then ./config.yaml, then the user config folder."""
    for given, label in ((explicit, "Config file"), (os.environ.get("RIS_DOWNLOADER_CONFIG"),
                                                     "RIS_DOWNLOADER_CONFIG points to a file that")):
        if given:
            p = Path(given).expanduser()
            if not p.is_file():
                raise FileNotFoundError(f"{label} not found: {p}" if label == "Config file"
                                        else f"{label} does not exist: {p}")
            return p
    for candidate in (Path.cwd() / "config.yaml", user_config_dir() / "config.yaml"):
        if candidate.is_file():
            return candidate
    return None


def write_template(target: str | Path) -> Path:
    """Copy the commented configuration template to ``target`` (never overwrites)."""
    p = Path(target).expanduser()
    if p.is_dir():
        p = p / "config.yaml"
    if p.exists():
        raise FileExistsError(str(p))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    return p


def load_config(explicit: str | None = None) -> tuple[dict, Path | None]:
    path = find_config(explicit)
    if path is None:
        return copy.deepcopy(DEFAULTS), None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"{path} is not valid YAML: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return _merge(DEFAULTS, data), path
