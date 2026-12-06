import pytest

from nya.utils.substitution import apply_body_substitutions


def apply_one_condition(body, condition):
    return apply_body_substitutions(
        body,
        [
            {
                "name": "mark",
                "operation": "set",
                "path": "matched",
                "value": True,
                "conditions": [condition],
            }
        ],
    )


def test_invalid_or_non_json_bodies_are_returned_unchanged():
    assert apply_body_substitutions(b"{not-json", [{"name": "x"}]) == b"{not-json"
    assert apply_body_substitutions("plain text", [{"name": "x"}]) == "plain text"
    assert apply_body_substitutions(42, [{"name": "x"}]) == 42
    assert apply_body_substitutions({"a": 1}, []) == {"a": 1}


def test_rules_that_cannot_be_applied_are_skipped():
    body = {"a": 1}

    for rule in (
        {"operation": "set", "path": "b"},
        {"name": "no operation", "path": "b", "value": 1},
        {"name": "unknown", "operation": "move", "path": "b", "value": 1},
        {
            "name": "bad condition",
            "operation": "set",
            "path": "b",
            "value": 1,
            "conditions": [{"field": "a"}],
        },
    ):
        assert apply_body_substitutions(body, [rule]) == body


def test_rules_apply_in_order_without_mutating_input():
    original = {"model": "small", "drop": True, "items": [{"name": "old"}]}

    result = apply_body_substitutions(
        original,
        [
            {
                "name": "set nested",
                "operation": "set",
                "path": "items[1].name",
                "value": "new",
            },
            {
                "name": "add alias",
                "operation": "set",
                "path": "meta.model",
                "value": "${{model}}",
            },
            {
                "name": "replace alias",
                "operation": "set",
                "path": "summary",
                "value": "Using ${{model}} with ${{items}}",
            },
            {"name": "remove", "operation": "remove", "path": "drop"},
        ],
    )

    assert original == {"model": "small", "drop": True, "items": [{"name": "old"}]}
    assert result["items"] == [{"name": "old"}, {"name": "new"}]
    assert result["meta"]["model"] == "small"
    assert result["summary"].startswith("Using small with ")
    assert "drop" not in result


def test_root_replacement_and_removal():
    assert apply_body_substitutions(
        {"payload": {"ok": True}},
        [{"name": "root", "operation": "set", "path": "$", "value": "${{payload}}"}],
    ) == {"ok": True}
    assert (
        apply_body_substitutions(
            [1, 2], [{"name": "remove root", "operation": "remove", "path": ""}]
        )
        == []
    )


@pytest.mark.parametrize(
    ("body", "condition"),
    [
        ({"value": "x"}, {"field": "value", "operator": "eq", "value": "x"}),
        ({"value": "x"}, {"field": "value", "operator": "ne", "value": "y"}),
        ({"value": 3}, {"field": "value", "operator": "gt", "value": 2}),
        ({"value": 3}, {"field": "value", "operator": "lt", "value": 4}),
        ({"value": 3}, {"field": "value", "operator": "ge", "value": 3}),
        ({"value": 3}, {"field": "value", "operator": "le", "value": 3}),
        ({"value": "a"}, {"field": "value", "operator": "in", "value": ["a", "b"]}),
        ({"value": "c"}, {"field": "value", "operator": "nin", "value": ["a", "b"]}),
        ({"value": "hello"}, {"field": "value", "operator": "like", "value": "he%o"}),
        ({"value": "hello"}, {"field": "value", "operator": "nlike", "value": "bye%"}),
        (
            {"value": ["a", "b"]},
            {"field": "value", "operator": "contains", "value": "a"},
        ),
        ({"value": "hello"}, {"field": "value", "operator": "ncontains", "value": "z"}),
        ({"value": 5}, {"field": "value", "operator": "between", "value": [1, 10]}),
        ({"value": 15}, {"field": "value", "operator": "nbetween", "value": [1, 10]}),
        (
            {"value": "hello"},
            {"field": "value", "operator": "startswith", "value": "he"},
        ),
        ({"value": "hello"}, {"field": "value", "operator": "endswith", "value": "lo"}),
        ({"value": ""}, {"field": "value", "operator": "exists"}),
        ({}, {"field": "missing", "operator": "nexists"}),
        ({"value": None}, {"field": "value", "operator": "isnull"}),
        ({"value": 0}, {"field": "value", "operator": "notnull"}),
    ],
)
def test_conditions_that_match_apply_rule(body, condition):
    assert apply_one_condition(body, condition)["matched"] is True


@pytest.mark.parametrize(
    ("body", "condition"),
    [
        ({"value": "x"}, {"field": "value", "operator": "eq", "value": "y"}),
        ({"value": "x"}, {"field": "value", "operator": "ne", "value": "x"}),
        ({"value": "3"}, {"field": "value", "operator": "gt", "value": 2}),
        ({"value": 3}, {"field": "value", "operator": "lt", "value": 2}),
        ({"value": 2}, {"field": "value", "operator": "ge", "value": 3}),
        ({"value": 4}, {"field": "value", "operator": "le", "value": 3}),
        ({"value": "a"}, {"field": "value", "operator": "in", "value": "a"}),
        ({"value": "a"}, {"field": "value", "operator": "nin", "value": ["a"]}),
        ({"value": 1}, {"field": "value", "operator": "like", "value": "%"}),
        ({"value": "hello"}, {"field": "value", "operator": "nlike", "value": "%"}),
        ({"value": ["a"]}, {"field": "value", "operator": "contains", "value": "b"}),
        (
            {"value": {"a": 1}},
            {"field": "value", "operator": "ncontains", "value": "a"},
        ),
        ({"value": 5}, {"field": "value", "operator": "between", "value": [6, 10]}),
        ({"value": 5}, {"field": "value", "operator": "nbetween", "value": [1, 10]}),
        (
            {"value": "hello"},
            {"field": "value", "operator": "startswith", "value": "x"},
        ),
        ({"value": "hello"}, {"field": "value", "operator": "endswith", "value": "x"}),
        ({}, {"field": "missing", "operator": "exists"}),
        ({"value": ""}, {"field": "value", "operator": "nexists"}),
        ({"value": 0}, {"field": "value", "operator": "isnull"}),
        ({"value": None}, {"field": "value", "operator": "notnull"}),
        ({"value": 1}, {"field": "[", "operator": "exists"}),
    ],
)
def test_conditions_that_do_not_match_skip_rule(body, condition):
    assert "matched" not in apply_one_condition(body, condition)


def test_invalid_paths_and_impossible_list_navigation_are_noops():
    body = {"items": [{"name": "a"}], "scalar": 1}

    assert (
        apply_body_substitutions(
            body,
            [
                {
                    "name": "bad list path",
                    "operation": "set",
                    "path": "items.name",
                    "value": "x",
                }
            ],
        )
        == body
    )
    assert (
        apply_body_substitutions(
            body,
            [{"name": "bad remove path", "operation": "remove", "path": "items.name"}],
        )
        == body
    )
    assert (
        apply_body_substitutions(
            body,
            [
                {
                    "name": "bad scalar path",
                    "operation": "set",
                    "path": "scalar.name",
                    "value": "x",
                }
            ],
        )
        == body
    )


def test_value_references_handle_missing_invalid_nested_and_binary_json_values():
    result = apply_body_substitutions(
        b'{"source":{"name":"nya"},"items":[1,2]}',
        [
            {
                "name": "refs",
                "operation": "set",
                "path": "derived",
                "value": {
                    "direct": "${{source.name}}",
                    "missing": "${{missing.value}}",
                    "embedded": "items=${{items}} bad=${{[}}",
                },
            }
        ],
    )

    assert result["derived"]["direct"] == "nya"
    assert result["derived"]["missing"] is None
    assert result["derived"]["embedded"] == "items=[1, 2] bad="


def set_at(body, path, value):
    return apply_body_substitutions(
        body, [{"name": "set", "operation": "set", "path": path, "value": value}]
    )


def remove_at(body, path):
    return apply_body_substitutions(
        body, [{"name": "remove", "operation": "remove", "path": path}]
    )


def test_set_creates_the_path_it_needs():
    assert set_at({"items": []}, "items[2]", "x") == {"items": [None, None, "x"]}
    assert set_at([], "1.name", "nya") == [{}, {"name": "nya"}]
    assert set_at({"a": 1}, ".", "ignored") == {"a": 1}
    assert set_at({"items": []}, "items.name.value", "x") == {"items": []}


def test_remove_leaves_missing_fields_alone():
    assert remove_at({"items": ["a", "b"]}, "items[1]") == {"items": ["a"]}
    assert remove_at({"items": ["a"]}, "items.name") == {"items": ["a"]}
    assert remove_at({"items": [{"x": 1}]}, "items[0].x") == {"items": [{}]}
    assert remove_at({"items": [1]}, "items[0].x") == {"items": [1]}
    assert remove_at({"items": [1]}, "items[0].x[") == {"items": [1]}
    assert remove_at({"user": None}, "user") == {"user": None}


def test_references_resolve_inside_lists_and_copy_what_they_reference():
    result = set_at({"a": [1]}, "b", ["${{a}}", 2, "${{[}}", "plain"])

    assert result["b"] == [[1], 2, None, "plain"]
    assert result["b"][0] is not result["a"]


def test_contains_works_on_strings_collections_and_scalars():
    for body in ({"value": "abc"}, {"value": ["a", "b"]}, {"value": {"b": 1}}):
        condition = {"field": "value", "operator": "contains", "value": "b"}
        assert apply_one_condition(body, condition)["matched"] is True
    condition = {"field": "value", "operator": "contains", "value": 3}
    assert apply_one_condition({"value": 3}, condition)["matched"] is True


def test_comparison_against_an_incomparable_value_does_not_match():
    condition = {"field": "a", "operator": "gt", "value": "bad"}
    assert "matched" not in apply_one_condition({"a": 1}, condition)
