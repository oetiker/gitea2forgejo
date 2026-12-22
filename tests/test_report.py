from g2f.report import Report

def test_markdown_has_ids_and_no_values():
    r = Report()
    r.count("two_factor", 9, 9, 0)
    r.drop_row("comment", 42, "time estimate comment (type 38)")
    r.drop_value("issue", "time_estimate", 7, "Forgejo has no time estimates")
    r.note("Teams", "Team visibility is not kept.")
    md = r.to_markdown()
    assert "| two_factor | 9 | 9 | 0 |" in md
    assert "42" in md and "issue.time_estimate" in md and "Team visibility" in md

def test_long_id_lists_are_shortened():
    r = Report()
    for i in range(120):
        r.drop_row("t", i, "x")
    assert "and 70 more" in r.to_markdown()

def test_value_notes_do_not_read_as_lost_data():
    r = Report()
    r.drop_value("commit_status", "target_url", 3, "run link matches no run; left unchanged")
    md = r.to_markdown()
    assert "## Dropped values" not in md and "## Changed values" in md
    assert "- `commit_status.target_url` — run link matches no run; left unchanged: rows 3" in md

def test_skipped_rows_count_but_are_not_drops():
    r = Report()
    r.drop_row("user_setting", 2, "x")
    r.skip_row("user_setting", 1, "holds Gitea's default")
    r.skip_row("action_run_job", 9, "folded")
    md = r.to_markdown()
    assert "## Rows left out without loss" in md and "- `user_setting` — holds Gitea's default: 1 rows (1)" in md
    assert r.reported_rows("user_setting") == 2 and r.reported_rows("action_run_job") == 1

def test_rows_without_an_id():
    r = Report()
    r.drop_row("repo_topic", None, "x")
    r.drop_row("repo_topic", None, "x")
    assert "- `repo_topic` — x: 2 rows (the table has no row IDs)" in r.to_markdown()
