"""ConfigManager against real files: loading, validation, and the editor."""

import pytest
import yaml

from nya.common.exceptions import ConfigurationError
from nya.config.manager import ConfigManager


def write_config(tmp_path, **root):
    config = {
        "apis": {
            "mock": {
                "name": "Mock",
                "endpoint": "https://upstream.test",
                "headers": {"Authorization": "Bearer ${{keys}}"},
                "variables": {"keys": ["k1"]},
            }
        },
        **root,
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    return str(path)


def test_loads_typed_settings_and_builds_the_editor_with_the_master_key(tmp_path):
    path = write_config(tmp_path, server={"api_key": ["master", "client"]})

    manager = ConfigManager(config_path=path)

    assert manager.api("mock").endpoint == "https://upstream.test"
    assert manager.settings.server.master_key == "master"
    assert manager.orchestrator.auth.api_key == "master"


def test_missing_config_file_is_a_configuration_error(tmp_path):
    with pytest.raises(ConfigurationError, match="not found"):
        ConfigManager(config_path=str(tmp_path / "absent.yaml"))


def test_schema_violations_are_reported(tmp_path):
    path = write_config(tmp_path, server={"bogus": True})

    with pytest.raises(ConfigurationError, match="bogus"):
        ConfigManager(config_path=path)


def test_cross_field_violations_are_reported(tmp_path):
    path = write_config(tmp_path, default_settings={"key_variable": "tokens"})

    with pytest.raises(ConfigurationError, match="missing key variable 'tokens'"):
        ConfigManager(config_path=path)


def test_callback_fires_when_the_stored_configuration_changes(tmp_path):
    calls = []
    manager = ConfigManager(
        config_path=write_config(tmp_path), callback=lambda **kw: calls.append(kw)
    )

    manager.client.set("default_settings.queue.max_size", 5)

    assert len(calls) == 1
