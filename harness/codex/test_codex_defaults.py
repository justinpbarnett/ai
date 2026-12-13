"""Invariants for Codex default config (`gpt-6.3-astra`, `high`) and live user config hygiene."""

from __future__ import annotations

import tomllib
from pathlib import Path

CODEX_DIR = Path(__file__).resolve().parent
DEFAULTS_TOML = CODEX_DIR / "defaults.toml"
LEGACY_CONFIG_TOML = CODEX_DIR / "config.toml"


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
    assert parsed.get("model") == "gpt-6.3-astra"
    assert parsed.get("model_reasoning_effort") == "high"
    # Existing user/TUI/project entries must remain intact
    assert "tui" in parsed
    assert "projects" in parsed
