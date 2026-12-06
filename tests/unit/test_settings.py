"""Typed settings: defaults, inheritance, validation, and the shipped schema."""

import json
from importlib import resources

import pytest
from pydantic import ValidationError

from nya.config.settings import Settings, format_validation_error, json_schema


def api(**overrides):
    return {
        "name": "Mock",
        "endpoint": "https://upstream.test/v1",
        "headers": {"Authorization": "Bearer ${{keys}}"},
        "variables": {"keys": ["k1", "k2"]},
        **overrides,
    }


def load(**root):
    return Settings.model_validate({"apis": {"mock": api()}, **root})


def errors_of(**kwargs):
    with pytest.raises(ValidationError) as caught:
        load(**kwargs)
    return "\n".join(format_validation_error(caught.value))


def test_builtin_defaults_apply_without_default_settings():
    mock = load().apis["mock"]

    assert mock.queue.max_size == 200
    assert mock.retry.retry_status_codes == [429, 500, 502, 503, 504]
    assert mock.key_blocking.enabled is False
    assert mock.rate_limit.key_limits == ["0"]
    assert mock.keys == ["k1", "k2"]
    assert mock.body_rules == []


def test_api_values_override_default_settings_leaf_by_leaf():
    settings = load(
        default_settings={
            "queue": {"max_size": 50, "max_workers": 4},
            "retry": {"attempts": 5},
            "timeouts": {"request_timeout_seconds": 30},
        },
        apis={
            "inherits": api(),
            "overrides": api(queue={"max_size": 7}, retry={"enabled": False}),
        },
    )

    inherits, overrides = settings.apis["inherits"], settings.apis["overrides"]
    assert (inherits.queue.max_size, inherits.queue.max_workers) == (50, 4)
    assert inherits.timeouts.request_timeout_seconds == 30
    assert (overrides.queue.max_size, overrides.queue.max_workers) == (7, 4)
    assert (overrides.retry.enabled, overrides.retry.attempts) == (False, 5)


def test_key_rate_limits_list_takes_precedence_over_single_limit():
    single = load(apis={"mock": api(rate_limit={"key_rate_limit": "10/m"})})
    both = load(
        apis={
            "mock": api(
                rate_limit={
                    "key_rate_limit": "10/m",
                    "key_rate_limits": ["40/m", "1000/d"],
                }
            )
        }
    )

    assert single.apis["mock"].rate_limit.key_limits == ["10/m"]
    assert both.apis["mock"].rate_limit.key_limits == ["40/m", "1000/d"]


def test_routes_cover_names_and_aliases_without_leading_slash():
    settings = load(apis={"mock": api(aliases=["/m", "alt"]), "other": api()})

    assert settings.routes == {
        "mock": "mock",
        "m": "mock",
        "alt": "mock",
        "other": "other",
    }


def test_numeric_variable_values_are_exposed_as_strings():
    mock = load(apis={"mock": api(variables={"keys": ["k"], "org": [42]})}).apis["mock"]

    assert mock.values("org") == ["42"]


def test_body_rules_are_empty_unless_enabled_and_keep_absent_values_absent():
    rule = {"name": "drop", "operation": "remove", "path": "user"}
    disabled = load(apis={"mock": api(request_body_substitution={"rules": [rule]})})
    enabled = load(
        apis={"mock": api(request_body_substitution={"enabled": True, "rules": [rule]})}
    )

    assert disabled.apis["mock"].body_rules == []
    assert enabled.apis["mock"].body_rules == [rule]


@pytest.mark.parametrize(
    "api_key, master",
    [
        (None, None),
        ("solo", "solo"),
        (["first", "second"], "first"),
        ([" ", "x"], None),
    ],
)
def test_master_key_is_the_first_configured_key(api_key, master):
    assert load(server={"api_key": api_key}).server.master_key == master


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"apis": {}}, "apis"),
        ({"apis": {"bad name": api()}}, "apis"),
        ({"apis": {"mock": api(endpoint="ftp://x")}}, "apis.mock.endpoint"),
        ({"apis": {"mock": api(unknown=1)}}, "apis.mock.unknown"),
        (
            {"apis": {"mock": api(rate_limit={"key_rate_limit": "ten per minute"})}},
            "apis.mock.rate_limit.key_rate_limit",
        ),
        (
            {"apis": {"mock": api(key_variable="tokens")}},
            "missing key variable 'tokens'",
        ),
        (
            {"apis": {"mock": api(headers={"X": "${{nope}}"})}},
            "headers.X: references undefined variable 'nope'",
        ),
        (
            {
                "apis": {
                    "mock": api(load_balancing_strategy="weighted", key_weights=[1])
                }
            },
            "expected 2 weights, got 1",
        ),
        (
            {
                "apis": {
                    "mock": api(load_balancing_strategy="weighted", key_weights=[0, 0])
                }
            },
            "at least one weight must be positive",
        ),
        (
            {"apis": {"mock": api(key_blocking={"status_codes": [200]})}},
            "apis.mock.key_blocking.status_codes",
        ),
        (
            {"apis": {"mock": api(key_blocking={"duration_seconds": 0})}},
            "apis.mock.key_blocking.duration_seconds",
        ),
        (
            {"apis": {"mock": api(aliases=["other"]), "other": api()}},
            "route 'other' is already claimed by 'other'",
        ),
        (
            {"server": {"cors": {"allow_credentials": True}}},
            "wildcard origin cannot be used",
        ),
        (
            {"default_settings": {"queue": {"max_size": 0}}},
            "default_settings.queue.max_size",
        ),
    ],
)
def test_invalid_configuration_is_rejected_with_its_location(kwargs, expected):
    assert expected in errors_of(**kwargs)


def test_shipped_schema_matches_the_models():
    """After changing the settings models, regenerate it as CONTRIBUTING.md says."""
    shipped = json.loads(resources.files("nya").joinpath("schema.json").read_text())

    assert shipped == json_schema()
