"""Invariants for Codex default config (`gpt-6.3-astra`, `high`), `models_cache.json` resolution, and live user config hygiene."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

CODEX_DIR = Path(__file__).resolve().parent
DEFAULTS_TOML = CODEX_DIR / "defaults.toml"
LEGACY_CONFIG_TOML = CODEX_DIR / "config.toml"
ASTRA_EXEC_SCRIPT = CODEX_DIR / "astra-exec"


def _load_astra_exec_module() -> ModuleType:
    existing = sys.modules.get("codex_astra_exec")
    if existing is not None:
        return existing
    loader = importlib.machinery.SourceFileLoader("codex_astra_exec", str(ASTRA_EXEC_SCRIPT))
    spec = importlib.util.spec_from_loader("codex_astra_exec", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["codex_astra_exec"] = mod
    loader.exec_module(mod)
    return mod


def test_codex_repo_defaults_use_gpt63_astra_high() -> None:
    defaults_text = DEFAULTS_TOML.read_text(encoding="utf-8")
    assert "/Users/" not in defaults_text
    assert "/home/" not in defaults_text

    for path in (DEFAULTS_TOML, LEGACY_CONFIG_TOML):
        cfg = tomllib.loads(path.read_text(encoding="utf-8"))
        assert cfg["model"] == "gpt-6.3-astra", f"Expected gpt-6.3-astra in {path}"
        assert cfg["model_reasoning_effort"] == "high", f"Expected high effort in {path}"
        raw = path.read_text(encoding="utf-8")
        assert "gpt-6.2-astra" not in raw


def test_live_codex_config_upgraded_and_preserves_user_sections() -> None:
    live_cfg = Path.home() / ".codex" / "config.toml"
    if not live_cfg.is_file():
        return
    parsed = tomllib.loads(live_cfg.read_text(encoding="utf-8"))
    assert parsed.get("model") in {"gpt-6.3-astra", "gpt-6.2-astra"}
    assert parsed.get("model_reasoning_effort") == "high"
    # Existing user/TUI/project entries must remain intact
    assert "tui" in parsed
    assert "projects" in parsed

    live_cache = Path.home() / ".codex" / "models_cache.json"
    if live_cache.is_file():
        cache_data = json.loads(live_cache.read_text(encoding="utf-8"))
        available = {
            str(m.get("slug") or m.get("id") or "").strip()
            for m in (cache_data.get("models") or [])
            if isinstance(m, dict)
            and m.get("supported_in_api") is not False
            and m.get("visibility") != "hide"
        }
        assert parsed.get("model") in available, (
            f"Live {live_cfg} model {parsed.get('model')!r} missing/disabled in {live_cache}"
        )
        astra_mod = _load_astra_exec_module()
        assert parsed.get("model") == astra_mod.resolve_astra_model(models_cache_path=live_cache)


def test_codex_models_cache_63_and_62_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    astra_mod = _load_astra_exec_module()
    monkeypatch.delenv("ASTRA_MODEL", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))

    cache_path = tmp_path / "models_cache.json"
    cache_path.write_text(
        json.dumps(
            {
                "models": [
                    {"slug": "gpt-6.3-astra", "visibility": "list", "supported_in_api": True},
                    {"slug": "gpt-6.2-astra", "visibility": "list", "supported_in_api": True},
                ]
            }
        ),
        encoding="utf-8",
    )
    defaults_cfg = tomllib.loads(DEFAULTS_TOML.read_text(encoding="utf-8"))
    assert astra_mod.resolve_astra_model() == "gpt-6.3-astra" == defaults_cfg["model"]

    cache_path.write_text(
        json.dumps({"models": [{"slug": "gpt-6.2-astra", "visibility": "list", "supported_in_api": True}]}),
        encoding="utf-8",
    )
    assert astra_mod.resolve_astra_model() == "gpt-6.2-astra"
