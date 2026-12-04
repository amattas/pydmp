"""YAML configuration loading for the PyDMP CLI."""

import sys
from pathlib import Path
from typing import Any

import yaml

from ..const.protocol import DEFAULT_PORT
from ._render import console


def load_config(config_path: Path) -> dict[str, Any]:
    """Load configuration from YAML file.

    Args:
        config_path: Path to config file

    Returns:
        Configuration dictionary
    """
    try:
        with open(config_path) as f:
            raw = yaml.safe_load(f)
    except FileNotFoundError:
        console.print(f"[red]Config file not found: {config_path}[/red]")
        sys.exit(1)
    except yaml.YAMLError as e:
        console.print(f"[red]Error parsing config: {e}[/red]")
        sys.exit(1)
    # Normalize common shapes
    cfg = _normalize_config(raw)
    if cfg is None:
        console.print(
            "[red]Invalid config. Expected mapping with 'panel' section, e.g.\n"
            "panel:\n  host: 192.168.1.100\n  account: '00001'\n  remote_key: 'YOURKEY'[/red]"
        )
        sys.exit(1)
    return cfg


def _normalize_config(raw: Any) -> dict[str, Any] | None:
    """Normalize YAML into a dict with a 'panel' mapping.

    Accepts these shapes:
    - {panel: {host, account, remote_key}}
    - {host, account, remote_key}
    - [{...}] (list with a single mapping)
    Returns None if unknown.
    """
    data = raw
    if isinstance(raw, list) and raw:
        data = raw[0]
    if not isinstance(data, dict):
        return None
    if "panel" in data and isinstance(data["panel"], dict):
        # Coerce types
        p = data["panel"]
        if not {"host", "account"}.issubset(p.keys()):
            return None
        p = {
            "host": str(p.get("host", "")),
            "account": str(p.get("account", "")),
            "remote_key": str(p.get("remote_key", "")),
            "port": (int(p.get("port", DEFAULT_PORT)) if str(p.get("port", "")).strip() != "" else DEFAULT_PORT),
            "timeout": float(p.get("timeout", 10.0)),
        }
        return {"panel": p}
    # Top-level keys
    if {"host", "account"}.issubset(data.keys()):
        p = {
            "host": str(data.get("host", "")),
            "account": str(data.get("account", "")),
            "remote_key": str(data.get("remote_key", "")),
            "port": (int(data.get("port", DEFAULT_PORT)) if str(data.get("port", "")).strip() != "" else DEFAULT_PORT),
            "timeout": float(data.get("timeout", 10.0)),
        }
        return {"panel": p}
    return None
