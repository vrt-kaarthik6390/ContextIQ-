"""Tests for pydantic-settings configuration loading."""

from pytest import MonkeyPatch

from app.core.config import Settings


def test_settings_defaults() -> None:
    """Default settings load cleanly with expected Phase 0 values."""
    settings = Settings(_env_file=None)
    assert settings.APP_NAME == "ContextIQ"
    assert settings.APP_ENV == "development"
    assert settings.API_V1_PREFIX == "/api/v1"
    assert settings.is_production is False


def test_settings_reads_env_vars(monkeypatch: MonkeyPatch) -> None:
    """Settings override defaults from environment variables."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com,https://admin.example.com")

    settings = Settings(_env_file=None)
    assert settings.APP_ENV == "production"
    assert settings.is_production is True
    assert settings.LOG_LEVEL == "WARNING"
    assert settings.CORS_ORIGINS == [
        "https://app.example.com",
        "https://admin.example.com",
    ]


def test_settings_parses_json_cors_origins(monkeypatch: MonkeyPatch) -> None:
    """Settings accept JSON-encoded CORS_ORIGINS lists."""
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:3000", "http://127.0.0.1:3000"]')
    settings = Settings(_env_file=None)
    assert settings.CORS_ORIGINS == ["http://localhost:3000", "http://127.0.0.1:3000"]
