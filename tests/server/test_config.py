from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from server.config import (
    DEFAULT_DATA_DIR,
    REPO_ROOT,
    Config,
    configure_temp,
    load_config,
)


def test_defaults_match_the_brief(tmp_path, monkeypatch):
    assert DEFAULT_DATA_DIR == REPO_ROOT / "data" / "hosted"
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    config = load_config()
    assert config.repo_root == REPO_ROOT
    assert config.data_dir == tmp_path.resolve()
    assert config.db_path == tmp_path.resolve() / "myna.db"
    assert config.incoming_dir == tmp_path.resolve() / "incoming"
    assert (config.host, config.port) == ("127.0.0.1", 8000)
    assert config.session_days == 14
    assert config.session_lifetime_seconds == 14 * 24 * 60 * 60
    assert config.max_file_bytes == 4 * 1024**3
    assert config.max_duration_seconds == 6 * 60 * 60
    assert config.max_chunk_bytes == 16 * 1024**2
    assert config.max_chunks == 2000
    assert config.models == ("large-v3-turbo", "distil-large-v3")
    assert config.default_model == "large-v3-turbo"
    assert config.overflow_enabled is False
    assert config.overflow_provider == "groq"


def test_env_var_moves_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    config = load_config()
    assert config.data_dir == tmp_path.resolve()
    assert config.db_path == tmp_path.resolve() / "myna.db"
    assert config.incoming_dir == tmp_path.resolve() / "incoming"


def test_relative_env_var_resolves_from_the_repo(tmp_path, monkeypatch):
    relative = Path("data") / "pytest-tmp" / "relative-config-test"
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(relative))
    config = load_config()
    assert config.data_dir == (REPO_ROOT / relative).resolve()


def test_data_folder_outside_repo_data_is_refused(monkeypatch):
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(REPO_ROOT / "server"))
    with pytest.raises(ValueError):
        load_config()


def test_config_json_is_loaded(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "host": "0.0.0.0",
                "port": 9001,
                "session_days": 3,
                "limits": {
                    "max_file_bytes": 1024,
                    "max_duration_seconds": 60,
                    "max_chunk_bytes": 256,
                    "max_chunks": 4,
                },
                "models": ["distil-large-v3"],
                "default_model": "distil-large-v3",
                "overflow": {"enabled": True, "provider": "groq"},
                "db": "state.sqlite",
                "incoming": "chunks",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    config = load_config()
    assert (config.host, config.port) == ("0.0.0.0", 9001)
    assert config.session_days == 3
    assert config.max_file_bytes == 1024
    assert config.max_duration_seconds == 60
    assert config.max_chunk_bytes == 256
    assert config.max_chunks == 4
    assert config.models == ("distil-large-v3",)
    assert config.default_model == "distil-large-v3"
    assert config.overflow_enabled is True
    assert config.db_path == tmp_path / "state.sqlite"
    assert config.incoming_dir == tmp_path / "chunks"


def test_paths_in_config_json_cannot_escape_data(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        json.dumps({"db": "../../outside.db"}), encoding="utf-8"
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    with pytest.raises(ValueError):
        load_config()


def test_absolute_path_outside_data_is_refused(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        json.dumps({"incoming": str(REPO_ROOT / "server")}), encoding="utf-8"
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    with pytest.raises(ValueError):
        load_config()


def test_default_model_must_be_listed(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        json.dumps({"models": ["distil-large-v3"]}), encoding="utf-8"
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    with pytest.raises(ValueError):
        load_config()


def test_config_never_carries_a_secret(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        json.dumps({"groq_api_key": "would-be-a-secret"}), encoding="utf-8"
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    config = load_config()
    assert not hasattr(config, "groq_api_key")
    assert "would-be-a-secret" not in repr(config)


def test_paths_are_independent_of_the_current_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("MYNA_HOSTED_DATA", raising=False)
    monkeypatch.chdir(tmp_path)
    config = load_config()
    assert config.data_dir == REPO_ROOT / "data" / "hosted"


def test_configure_temp_points_everything_into_data_tmp(config, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    monkeypatch.delenv("TMPDIR", raising=False)
    tmp_dir = configure_temp(config)
    expected = config.repo_root / "data" / "tmp"
    assert tmp_dir == expected
    assert expected.is_dir()
    assert os.environ["TMP"] == str(expected)
    assert os.environ["TEMP"] == str(expected)
    assert os.environ["TMPDIR"] == str(expected)
    assert tempfile.tempdir == str(expected)


def test_startup_configures_temp(config, monkeypatch):
    from server.app import create_app

    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    create_app(config)
    expected = config.repo_root / "data" / "tmp"
    assert os.environ["TMP"] == str(expected)
    assert os.environ["TEMP"] == str(expected)
    assert tempfile.tempdir == str(expected)


def test_with_bind_returns_a_new_config(config):
    bound = config.with_bind("0.0.0.0", 9000)
    assert isinstance(bound, Config)
    assert (bound.host, bound.port) == ("0.0.0.0", 9000)
    assert (config.host, config.port) == ("127.0.0.1", 8000)
