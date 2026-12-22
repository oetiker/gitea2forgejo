from g2f.rules.actions import choose_artifacts, plan_fold

def job(id, run, att=0, ajid=0, task=0, src=0):
    return {"id": id, "run_id": run, "run_attempt_id": att, "attempt_job_id": ajid, "task_id": task, "source_task_id": src}

def test_legacy_run_keeps_jobs_and_numbers_tasks():
    runs = [{"id": 1, "latest_attempt_id": 0}]
    jobs = [job(10, 1, task=102), job(11, 1, task=103)]
    tasks = [{"id": 101, "job_id": 10}, {"id": 102, "job_id": 10}, {"id": 103, "job_id": 11}]
    p = plan_fold(runs, jobs, tasks)
    assert p.job_keep == {10: 10, 11: 11}
    assert p.task_attempt == {101: 1, 102: 2, 103: 1}
    assert p.job_current_task[10] == 102 and p.job_attempt[10] == 2
    assert p.job_index == {10: 0, 11: 1}

def test_full_rerun_folds_attempts():
    runs = [{"id": 1, "latest_attempt_id": 2}]
    jobs = [job(10, 1, att=1, ajid=7, task=100), job(20, 1, att=2, ajid=7, task=200)]
    tasks = [{"id": 100, "job_id": 10}, {"id": 200, "job_id": 20}]
    p = plan_fold(runs, jobs, tasks)
    assert p.job_keep == {10: 20, 20: 20}
    assert p.task_job == {100: 20, 200: 20} and p.task_attempt == {100: 1, 200: 2}
    assert p.job_attempt[20] == 2 and p.old_job_attempt[10] == 1
    assert p.folded == {1: 1}

def test_partial_rerun_passed_through_job_opens_old_task():
    runs = [{"id": 1, "latest_attempt_id": 2}]
    jobs = [job(10, 1, att=1, ajid=7, task=100), job(11, 1, att=1, ajid=8, task=101),
            job(20, 1, att=2, ajid=7, task=200), job(21, 1, att=2, ajid=8, task=0, src=101)]
    tasks = [{"id": 100, "job_id": 10}, {"id": 101, "job_id": 11}, {"id": 200, "job_id": 20}]
    p = plan_fold(runs, jobs, tasks)
    assert p.job_current_task[21] == 101 and p.job_attempt[21] == 1
    assert p.task_job[101] == 21
    assert p.job_index == {20: 0, 21: 1}

def test_duplicate_attempt_numbers_renumbered():
    runs = [{"id": 1, "latest_attempt_id": 3}]
    jobs = [job(10, 1, att=1, ajid=7, task=100), job(20, 1, att=3, ajid=7, task=300)]
    tasks = [{"id": 100, "job_id": 10}, {"id": 150, "job_id": 10}, {"id": 300, "job_id": 20}]
    p = plan_fold(runs, jobs, tasks)
    assert sorted(p.task_attempt.values()) == [1, 2, 3]

def test_fold_null_attempt_ids():
    runs = [{"id": 1, "latest_attempt_id": None}]
    jobs = [{"id": 10, "run_id": 1, "run_attempt_id": None, "attempt_job_id": None, "task_id": None, "source_task_id": None}]
    p = plan_fold(runs, jobs, [])
    assert p.job_keep == {10: 10} and p.job_current_task[10] == 0 and p.job_attempt[10] == 0

def test_choose_artifacts_latest_per_key():
    rows = [{"id": 1, "run_id": 1, "artifact_name": "a", "artifact_path": "p"},
            {"id": 5, "run_id": 1, "artifact_name": "a", "artifact_path": "p"},
            {"id": 6, "run_id": 1, "artifact_name": "b", "artifact_path": "p"}]
    assert choose_artifacts(rows) == {5, 6}


def test_rerun_job_without_task_gets_next_attempt():
    runs = [{"id": 1, "latest_attempt_id": 2}]
    jobs = [job(10, 1, att=1, ajid=7, task=100), job(20, 1, att=2, ajid=7, task=0)]
    p = plan_fold(runs, [*jobs], [{"id": 100, "job_id": 10}])
    assert p.job_keep == {10: 20, 20: 20}
    assert p.job_current_task[20] == 0 and p.job_attempt[20] == 2 and p.task_attempt == {100: 1}


def test_job_without_any_task_keeps_attempt_zero():
    p = plan_fold([{"id": 1, "latest_attempt_id": 0}], [job(10, 1)], [])
    assert p.job_attempt[10] == 0


def test_choose_artifacts_keeps_newest_attempt_whole():
    rows = [{"id": 1, "run_id": 1, "run_attempt_id": 1, "artifact_name": "a", "artifact_path": "x"},
            {"id": 2, "run_id": 1, "run_attempt_id": 1, "artifact_name": "a", "artifact_path": "y"},
            {"id": 3, "run_id": 1, "run_attempt_id": 2, "artifact_name": "a", "artifact_path": "x"},
            {"id": 4, "run_id": 1, "run_attempt_id": 1, "artifact_name": "b", "artifact_path": "x"}]
    assert choose_artifacts(rows) == {3, 4}
