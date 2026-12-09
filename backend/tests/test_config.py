"""Configuration carried over from before the JellyTTV -> FlinchTV rename."""

from __future__ import annotations

from pathlib import Path

from app import config


def test_legacy_env_vars_stand_in_for_the_new_names(tmp_path: Path):
    environ = {"JELLYTTV_SESSION_SECRET": "old-secret", "JELLYTTV_LOG_LEVEL": "DEBUG"}
    config.adopt_legacy_env(environ, env_file=tmp_path / "missing.env")
    assert environ["FLINCHTV_SESSION_SECRET"] == "old-secret"
    assert environ["FLINCHTV_LOG_LEVEL"] == "DEBUG"


def test_a_new_name_always_wins_over_its_legacy_twin(tmp_path: Path):
    environ = {"JELLYTTV_SESSION_SECRET": "old", "FLINCHTV_SESSION_SECRET": "new"}
    config.adopt_legacy_env(environ, env_file=tmp_path / "missing.env")
    assert environ["FLINCHTV_SESSION_SECRET"] == "new"


def test_legacy_names_in_a_dotenv_file_are_adopted(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("JELLYTTV_PUBLIC_BASE_URL=https://old.example.com\n", encoding="utf-8")
    environ: dict[str, str] = {}
    config.adopt_legacy_env(environ, env_file=env_file)
    assert environ["FLINCHTV_PUBLIC_BASE_URL"] == "https://old.example.com"


def test_an_existing_install_keeps_its_database_file(tmp_path: Path):
    cfg = config.AppConfig(config_dir=tmp_path, media_root=tmp_path / "media")
    assert cfg.db_path.name == config.DB_FILENAME, "a new install uses the new name"

    (tmp_path / config.LEGACY_DB_FILENAME).write_bytes(b"")
    assert cfg.db_path.name == config.LEGACY_DB_FILENAME

    (tmp_path / config.DB_FILENAME).write_bytes(b"")
    assert cfg.db_path.name == config.DB_FILENAME, "once both exist the new one is used"
