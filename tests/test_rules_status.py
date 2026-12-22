import hashlib

from g2f.report import Report
from g2f.rules.actions import plan_fold
from g2f.rules.base import Ctx, RULES, RunInfo, convert_row
from g2f.rules.status import rewrite_run_link


def ctx():
    c = Ctx(secret_key="k", report=Report())
    c.runs = {1234: RunInfo(5, "abc", 7), 99: RunInfo(5, "zzz", 1234)}
    c.run_by_index = {(5, 7): 1234, (5, 1234): 99}
    c.job_run = {10: 1234, 20: 1234}
    c.fold = plan_fold([{"id": 1234, "latest_attempt_id": 2}, {"id": 99, "latest_attempt_id": 0}],
                       [{"id": 10, "run_id": 1234, "run_attempt_id": 1, "attempt_job_id": 7, "task_id": 100, "source_task_id": 0},
                        {"id": 20, "run_id": 1234, "run_attempt_id": 2, "attempt_job_id": 7, "task_id": 200, "source_task_id": 0}],
                       [{"id": 100, "job_id": 10}, {"id": 200, "job_id": 20}])
    return c


U = "https://git.example.org/acme/x/actions/runs/"


def test_id_based_run_and_job():
    assert rewrite_run_link(U + "1234/jobs/20", 5, "abc", ctx()) == (U + "7/jobs/0", None)


def test_old_attempt_job_gets_attempt_path():
    assert rewrite_run_link(U + "1234/jobs/10", 5, "abc", ctx()) == (U + "7/jobs/0/attempt/1", None)


def test_index_based_left_alone():
    assert rewrite_run_link(U + "7", 5, "zzz", ctx()) == (U + "7", None)


def test_run_id_and_index_with_other_commit_is_ambiguous():
    url, reason = rewrite_run_link(U + "1234", 5, "zzz", ctx())
    assert url == U + "1234" and reason == "run link is ambiguous (run ID and run index); left unchanged"


def test_job_link_ignores_status_sha():
    assert rewrite_run_link(U + "1234/jobs/20", 5, "other", ctx()) == (U + "7/jobs/0", None)


def test_unsupported_shapes_reported():
    for tail in ("1234/jobs/20/attempt/1", "1234/attempts/2", "1234/jobs/20/logs", "1234/"):
        assert rewrite_run_link(U + tail, 5, "abc", ctx()) == (U + tail, "run link has an unsupported shape; left unchanged")


def test_unknown_reported():
    url, reason = rewrite_run_link(U + "555", 5, "abc", ctx())
    assert url == U + "555" and reason


def test_job_of_another_run_left_unchanged():
    # run 1234 matches repository and commit, job 30 is not part of it, so the link is read as index-based;
    # run index 1234 (run 99) has no job index 30, so the link is dead in Gitea too
    assert rewrite_run_link(U + "1234/jobs/30", 5, "abc", ctx()) == (U + "1234/jobs/30", "run link matches no job; left unchanged")
    c = ctx()
    c.run_by_index = {(5, 7): 1234}  # no run has index 1234
    assert rewrite_run_link(U + "1234/jobs/30", 5, "abc", c) == (U + "1234/jobs/30", "run link matches no run; left unchanged")


def test_index_based_job_link_checks_job_index():
    # run index 7 is run 1234, whose newest attempt has one job (index 0); Gitea's resolver 404s on index 1
    assert rewrite_run_link(U + "7/jobs/0", 5, "zzz", ctx()) == (U + "7/jobs/0", None)
    assert rewrite_run_link(U + "7/jobs/1", 5, "zzz", ctx()) == (U + "7/jobs/1", "run link matches no job; left unchanged")


def test_link_keeps_prefix_and_suffix():
    assert rewrite_run_link(U + "1234/jobs/20?x=1#l5", 5, "abc", ctx())[0] == U + "7/jobs/0?x=1#l5"


def test_non_actions_url_untouched():
    assert rewrite_run_link("https://ci.example/build/1", 5, "abc", ctx()) == ("https://ci.example/build/1", None)


COLS = {"id", "repo_id", "sha", "creator_id", "context", "context_hash", "target_url"}


def test_context_hash_recomputed_for_actions_user():
    c = ctx()
    out = convert_row(RULES["commit_status"], {"id": 1, "repo_id": 5, "sha": "abc", "creator_id": -2, "context": "ci / build (push)",
                      "context_hash": "old", "target_url": U + "1234"}, c, COLS, set())
    assert out["context_hash"] == hashlib.sha1(b"ci / build (push)").hexdigest()
    assert out["target_url"] == U + "7"


def test_merged_status_groups_reported():
    c = ctx()
    for i, old in ((3, "h-a"), (4, "h-b"), (5, "h-a")):
        convert_row(RULES["commit_status"], {"id": i, "repo_id": 5, "sha": "abc", "creator_id": -2, "context": "ci / build (push)",
                    "context_hash": old, "target_url": ""}, c, COLS, set())
    RULES["commit_status"].after(c)
    assert c.report.col_drops[("commit_status", "context_hash", "statuses of different workflows now share one check name")] == [3]
