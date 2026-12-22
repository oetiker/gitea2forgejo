import pytest

from g2f import enums


def test_tables_cover_spec_list():
    need = {("comment", "type"), ("action", "op_type"), ("repo_unit", "type"), ("team_unit", "access_mode"),
            ("access", "mode"), ("collaboration", "mode"), ("team", "authorize"), ("notification", "source"),
            ("notification", "status"), ("action_run", "status"), ("action_run_job", "status"),
            ("action_task", "status"), ("review", "type"), ("watch", "mode"),
            ("repo_unit", "anonymous_access_mode"), ("repo_unit", "everyone_access_mode")}
    assert need <= set(enums.GITEA) and set(enums.GITEA) == set(enums.FORGEJO)
    assert {("package", "type"), ("hook_task", "event_type")} <= set(enums.STRING_ENUMS)   # string columns


def test_comment_38_is_handled():
    assert ("comment", "type", 38) in enums.HANDLED
    assert enums.compare("comment", "type", [0, 38]) == []


def test_unknown_code_is_reported():
    assert enums.compare("comment", "type", [999]) == ["comment.type=999: unknown in Gitea 1.27.3"]


def test_meaning_mismatch_is_reported(monkeypatch):
    monkeypatch.setitem(enums.FORGEJO, ("review", "type"), {**enums.FORGEJO[("review", "type")], 1: "Something"})
    assert "differs" in enums.compare("review", "type", [1])[0]


def test_scopes():
    assert enums.compare_scopes(["read:repository,write:issue"]) == []
    assert enums.compare_scopes(["read:bogus"]) != []


def test_webhook_events():
    assert enums.compare_webhook_events(["push", "pull_request"]) == []
    assert enums.compare_webhook_events(["bogus"]) == ["webhook.events key 'bogus' is not valid on both sides"]


@pytest.mark.pg
def test_check_enums_on_gitea_schema(dbs):
    g, _ = dbs
    assert enums.check_enums(g) == []
    g.execute("INSERT INTO comment (type) VALUES (0), (38)")
    g.execute("INSERT INTO action_run (status) VALUES (1), (8)")
    g.execute("INSERT INTO package (owner_id, type, name, lower_name) VALUES (1, 'terraform', 'x', 'x')")
    g.execute("INSERT INTO webhook (events) VALUES (NULL), ('null'), ('{\"push_only\":true,\"events\":null}'),"
              " ('{\"events\":{\"push\":true,\"status\":true,\"workflow_run\":false}}')")
    assert enums.check_enums(g) == [
        "package.type='terraform': not valid on both sides",
        "webhook.events key 'status' is not valid on both sides",
    ]
