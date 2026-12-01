"""Plugin registry and dynamic loader for AI PR reviewer adapters."""

import importlib
import json
from pathlib import Path
from typing import Any

from providers.base import (
    ProviderConfig,
    ProviderError,
    ProviderTimeoutError,
    QuotaExceededError,
    ReviewRequest,
    ReviewerAdapter,
    TransientProviderError,
)

__all__ = [
    "ProviderConfig",
    "ProviderError",
    "ProviderTimeoutError",
    "QuotaExceededError",
    "ReviewRequest",
    "ReviewerAdapter",
    "TransientProviderError",
    "load_provider_configs",
    "instantiate_adapter",
]


def load_provider_configs(config_path: Path) -> dict[str, ProviderConfig]:
    """Load and validate provider entries from providers.json."""
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "providers" not in raw or not isinstance(raw["providers"], dict):
        raise ValueError("providers.json must contain a top-level 'providers' object")

    configs: dict[str, ProviderConfig] = {}
    for name, entry in raw["providers"].items():
        configs[name] = ProviderConfig(
            name=name,
            adapter=entry["adapter"],
            enabled=entry.get("enabled", True),
            mode=entry.get("mode", "github-pr"),
            repo=entry.get("repo"),
            base_branch=entry.get("base_branch", "pilot/base"),
            plan=entry.get("plan"),
            model=entry.get("model"),
            poll_interval_seconds=float(entry.get("poll_interval_seconds", 10.0)),
            timeout_seconds=float(entry.get("timeout_seconds", 300.0)),
            bot_logins=list(entry.get("bot_logins", [])),
            quota_patterns=list(entry.get("quota_patterns", [])),
            settings=dict(entry.get("settings", {})),
        )
    return configs


def instantiate_adapter(config: ProviderConfig) -> ReviewerAdapter:
    """Dynamically import 'module.path:ClassName' from config.adapter and instantiate it."""
    if ":" not in config.adapter:
        raise ValueError(f"Invalid adapter spec {config.adapter!r}; expected 'module:ClassName'")
    module_path, class_name = config.adapter.split(":", 1)
    module = importlib.import_module(module_path)
    cls = getattr(module, class_name)
    if not isinstance(cls, type) or not issubclass(cls, ReviewerAdapter):
        raise TypeError(f"{config.adapter} is not a ReviewerAdapter subclass")
    return cls(config)
