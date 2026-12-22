import pytest
from g2f.report import Report
from g2f.rules.base import Ctx, Rule, StrictError, convert_row, is_default, undeclared

def ctx():
    return Ctx(secret_key="k", report=Report())

def test_is_default():
    assert all(is_default(v) for v in (None, 0, "", False, b"", "null", "[]", "{}"))   # empty JSON TEXT too
    assert not any(is_default(v) for v in (1, "x", True, b"x", '["a"]', '{"a":1}'))

def test_undeclared():
    r = Rule("t", drop={"a": "why"}, ignore=frozenset({"b"}), rename={"c": "c2"}, consume=frozenset({"d"}))
    assert undeclared(r, {"id", "a", "b", "c", "d", "e"}, {"id", "c2"}) == {"e"}

def test_generic_copy_projects_to_target_columns():
    out = convert_row(Rule("t"), {"id": 1, "x": 2, "gone": 0}, ctx(), {"id", "x"}, {"gone"})
    assert out == {"id": 1, "x": 2}

def test_strict_stops_on_undeclared_data():
    with pytest.raises(StrictError, match="t.gone"):
        convert_row(Rule("t"), {"id": 1, "gone": 5}, ctx(), {"id"}, {"gone"})

def test_drop_reports_non_default_only():
    c = ctx()
    r = Rule("t", drop={"a": "no Forgejo equivalent"})
    convert_row(r, {"id": 1, "a": 0}, c, {"id"}, set())
    convert_row(r, {"id": 2, "a": 7}, c, {"id"}, set())
    assert c.report.col_drops[("t", "a", "no Forgejo equivalent")] == [2]

def test_rename_and_transform():
    r = Rule("t", rename={"old": "new"}, transform=lambda row, c: {**row, "new": row["new"] + 1})
    assert convert_row(r, {"id": 1, "old": 1}, ctx(), {"id", "new"}, set()) == {"id": 1, "new": 2}

def test_transform_may_drop():
    r = Rule("t", transform=lambda row, c: None)
    assert convert_row(r, {"id": 1}, ctx(), {"id"}, set()) is None

def test_rename_to_missing_target_is_strict_error():
    with pytest.raises(StrictError, match="t.a"):
        convert_row(Rule("t", rename={"a": "b"}), {"id": 1, "a": 5}, ctx(), {"id"}, set())
    assert convert_row(Rule("t", rename={"a": "b"}), {"id": 1, "a": 0}, ctx(), {"id"}, set()) == {"id": 1}

def test_drop_and_ignore_are_not_copied_even_if_forgejo_has_column():
    r = Rule("t", drop={"a": "r"}, ignore=frozenset({"b"}))
    assert convert_row(r, {"id": 1, "a": 5, "b": 6}, ctx(), {"id", "a", "b"}, set()) == {"id": 1}

def test_consume_reaches_transform_but_is_not_copied():
    r = Rule("t", consume=frozenset({"c"}), transform=lambda row, c: {**row, "x": row["c"] + 1})
    assert convert_row(r, {"id": 1, "c": 1}, ctx(), {"id", "c", "x"}, set()) == {"id": 1, "x": 2}
