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


def test_change_swaps_settings_and_notifies_subscribers(tmp_path):
    manager = ConfigManager(config_path=write_config(tmp_path))
    seen = []
    manager.subscribe(lambda old, new: seen.append((old, new)))

    manager.client.set("default_settings.queue.max_size", 5)

    ((old, new),) = seen
    assert (old.apis["mock"].queue.max_size, new.apis["mock"].queue.max_size) == (
        200,
        5,
    )
    assert manager.settings is new


def test_reload_failure_keeps_the_current_settings(tmp_path):
    path = write_config(tmp_path)
    manager = ConfigManager(config_path=path)
    before = manager.settings

    with open(path, "w") as handle:
        handle.write("apis: {}\n")
    manager.reload()

    assert manager.settings is before
