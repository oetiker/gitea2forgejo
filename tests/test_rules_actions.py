from g2f.report import Report
from g2f.rules.actions import plan_fold
from g2f.rules.base import Ctx, RULES, convert_row

def ctx():
    c = Ctx(secret_key="k", report=Report())
    c.fold = plan_fold([{"id": 1, "latest_attempt_id": 2}],
                       [{"id": 10, "run_id": 1, "run_attempt_id": 1, "attempt_job_id": 7, "task_id": 100, "source_task_id": 0},
                        {"id": 20, "run_id": 1, "run_attempt_id": 2, "attempt_job_id": 7, "task_id": 200, "source_task_id": 0}],
                       [{"id": 100, "job_id": 10}, {"id": 200, "job_id": 20}])
    c.workflow_dirs[("run", 1)] = ".github/workflows"
    return c

def test_old_job_row_folded():
    c = ctx()
    assert convert_row(RULES["action_run_job"], {"id": 10, "run_id": 1, "run_attempt_id": 1, "attempt_job_id": 7,
                       "task_id": 100, "source_task_id": 0, "attempt": 1}, c, {"id", "run_id", "task_id", "attempt"}, set()) is None
    assert not c.report.row_drops and c.report.reported_rows("action_run_job") == 1

def test_kept_job_gets_current_task_and_attempt():
    out = convert_row(RULES["action_run_job"], {"id": 20, "run_id": 1, "run_attempt_id": 2, "attempt_job_id": 7,
                      "task_id": 200, "source_task_id": 0, "attempt": 2}, ctx(), {"id", "run_id", "task_id", "attempt", "handle"}, set())
    assert out == {"id": 20, "run_id": 1, "task_id": 200, "attempt": 2, "handle": None}

def test_task_moves_to_kept_job():
    out = convert_row(RULES["action_task"], {"id": 100, "job_id": 10, "attempt": 1}, ctx(), {"id", "job_id", "attempt"}, set())
    assert out == {"id": 100, "job_id": 20, "attempt": 1}

def test_run_fields():
    out = convert_row(RULES["action_run"], {"id": 1, "commit_sha": "a", "workflow_commit_sha": "a", "latest_attempt_id": 2,
                      "raw_concurrency": "", "is_scoped_run": False, "workflow_repo_id": 0},
                      ctx(), {"id", "commit_sha", "workflow_directory", "workflow_source_commit"}, set())
    assert out == {"id": 1, "commit_sha": "a", "workflow_directory": ".github/workflows", "workflow_source_commit": None}


def test_dropped_artifact_is_reported():
    c = ctx()
    c.artifact_keep = {5}
    assert convert_row(RULES["action_artifact"], {"id": 1, "run_attempt_id": 1}, c, {"id"}, set()) is None
    assert convert_row(RULES["action_artifact"], {"id": 5, "run_attempt_id": 2}, c, {"id"}, set()) == {"id": 5}
    assert c.report.row_drops == {("action_artifact", "artifact of an older attempt than the newest one with this name"): [1]}


def test_old_job_row_without_task_is_a_reported_loss():
    c = Ctx(secret_key="k", report=Report())
    c.fold = plan_fold([{"id": 1, "latest_attempt_id": 2}],
                       [{"id": 11, "run_id": 1, "run_attempt_id": 1, "attempt_job_id": 7, "task_id": 0, "source_task_id": 0},
                        {"id": 20, "run_id": 1, "run_attempt_id": 2, "attempt_job_id": 7, "task_id": 200, "source_task_id": 0}],
                       [{"id": 200, "job_id": 20}])
    assert convert_row(RULES["action_run_job"], {"id": 11, "run_id": 1, "run_attempt_id": 1, "attempt_job_id": 7,
                       "task_id": 0, "source_task_id": 0, "attempt": 1}, c, {"id", "run_id", "task_id", "attempt"}, set()) is None
    assert c.report.row_drops == {("action_run_job", "attempt that never ran; its status is not shown in Forgejo"): [11]}
