import pytest

import psycopg
from g2f.files import FilesError, copy_work_dir, list_custom, missing_files


def test_copy_skips_queues(tmp_path):
    g = tmp_path / "g"
    for d in ("data/attachments/a", "data/queues/q", "data/gitea-repositories/op/x.git", "custom/templates"):
        (g / d).mkdir(parents=True)
    (g / "data/attachments/a/f").write_text("x")
    (g / "custom/templates/home.tmpl").write_text("x")
    copy_work_dir(g, tmp_path / "f")
    assert (tmp_path / "f/data/attachments/a/f").exists() and not (tmp_path / "f/data/queues").exists()
    assert (tmp_path / "f/data/gitea-repositories/op/x.git").exists()
    assert (tmp_path / "f/custom/templates/home.tmpl").exists()
    assert list_custom(g) == ["custom/templates/home.tmpl"]


def test_custom_dir_elsewhere(tmp_path):
    c = tmp_path / "etc-custom"
    (c / "public").mkdir(parents=True)
    (c / "public/logo.svg").write_text("x")
    (tmp_path / "g/data").mkdir(parents=True)
    copied = copy_work_dir(tmp_path / "g", tmp_path / "f", c).copied
    assert copied == ["custom"] and (tmp_path / "f/custom/public/logo.svg").exists()
    assert list_custom(tmp_path / "g", c) == ["custom/public/logo.svg"]


def test_unreferenced_artifacts_left_out(tmp_path):
    g = tmp_path / "g"
    a = g / "data/actions_artifacts"
    (a / "1/2").mkdir(parents=True)
    (a / "tmp7").mkdir()
    (a / "1/2/keep.zip").write_text("x")
    (a / "1/2/old.zip").write_text("x")
    (a / "tmp7/1-2-0-9.chunk").write_text("x")
    left_out = copy_work_dir(g, tmp_path / "f", artifacts={"1/2/keep.zip"}).left_out
    assert left_out == ["data/actions_artifacts/1/2/old.zip", "data/actions_artifacts/tmp7/1-2-0-9.chunk"]
    f = tmp_path / "f/data/actions_artifacts"
    assert (f / "1/2/keep.zip").exists() and not (f / "1/2/old.zip").exists()


def test_all_artifacts_copied_without_set(tmp_path):
    a = tmp_path / "g/data/actions_artifacts/1"
    a.mkdir(parents=True)
    (a / "x").write_text("x")
    copy_work_dir(tmp_path / "g", tmp_path / "f")
    assert (tmp_path / "f/data/actions_artifacts/1/x").exists()


def test_existing_target_refused(tmp_path):
    (tmp_path / "g/data/lfs").mkdir(parents=True)
    (tmp_path / "g/data/avatars").mkdir()
    (tmp_path / "f/data/lfs").mkdir(parents=True)
    with pytest.raises(FilesError, match="data/lfs"):
        copy_work_dir(tmp_path / "g", tmp_path / "f")
    assert not (tmp_path / "f/data/avatars").exists()      # nothing copied before the refusal


def test_log_dir_copied_whole(tmp_path):
    (tmp_path / "g/data/actions_log/org/repo/01").mkdir(parents=True)
    (tmp_path / "g/data/actions_log/org/repo/01/1.log.zst").write_text("x")
    copy_work_dir(tmp_path / "g", tmp_path / "f")
    assert (tmp_path / "f/data/actions_log/org/repo/01/1.log.zst").exists()


@pytest.mark.pg
def test_missing_files(dbs, tmp_path):
    g, f = dbs
    f.execute("insert into attachment (id, uuid) values (1, 'abcdef01-0000-4000-8000-000000000000')"); f.commit()
    assert missing_files(f, tmp_path) == ["attachment 1: attachments/a/b/abcdef01-0000-4000-8000-000000000000"]


@pytest.mark.pg
def test_missing_artifacts_and_dbfs_logs(dbs, tmp_path):
    _, f = dbs
    f.execute("insert into action_artifact (id, run_id, runner_id, repo_id, owner_id, commit_sha, storage_path,"
              " file_size, file_compressed_size, content_encoding, artifact_path, artifact_name, status,"
              " created_unix, updated_unix, expired_unix) values"
              " (1,1,1,1,1,'s','1/1/a.zip',1,1,'','p','n1',2,0,0,0),"
              " (2,1,1,1,1,'s','1/1/b.zip',1,1,'','p','n2',2,0,0,0),"
              " (3,1,1,1,1,'s','1/1/c.zip',1,1,'','p','n3',6,0,0,0),"
              " (4,1,1,1,1,'s','',1,1,'','p','n4',1,0,0,0)")
    f.execute("insert into dbfs_meta (id, full_path, block_size, file_size, create_timestamp, modify_timestamp)"
              " values (1, '4:actions_log/org/r/01/5.log', 1, 1, 0, 0)")
    cols = "(id, job_id, attempt, runner_id, status, started, stopped, repo_id, owner_id, commit_sha, is_fork_pull_request, token_hash, token_salt, token_last_eight, log_filename, log_in_storage, log_length, log_size, log_indexes, log_expired)"
    f.execute(f"insert into action_task {cols} values"
              " (5,1,1,1,1,0,0,1,1,'s',false,'h5','s','',  'org/r/01/5.log', false,0,0,null,false),"
              " (6,1,1,1,1,0,0,1,1,'s',false,'h6','s','',  'org/r/01/6.log', false,0,0,null,false)")
    f.commit()
    (tmp_path / "actions_artifacts/1/1").mkdir(parents=True)
    (tmp_path / "actions_artifacts/1/1/a.zip").write_text("x")
    assert missing_files(f, tmp_path) == [
        "action_task 6: DBFS actions_log/org/r/01/6.log",
        "action_artifact 2: actions_artifacts/1/1/b.zip",
    ]


def test_report_of_absent_skipped_and_unlisted(tmp_path):
    g = tmp_path / "g"
    for d in ("data/lfs", "data/queues", "data/home", "data/ssh"):
        (g / d).mkdir(parents=True)
    res = copy_work_dir(g, tmp_path / "f")
    assert "data/ssh" in res.copied and "data/gitea-repositories" in res.not_present
    assert res.skipped == ["data/queues"] and res.not_copied == ["data/home"]
    assert not (tmp_path / "f/data/home").exists()


def test_gitea_app_ini_not_copied(tmp_path):
    (tmp_path / "g/custom/conf").mkdir(parents=True)
    (tmp_path / "g/custom/conf/app.ini").write_text("secret")
    (tmp_path / "g/custom/conf/other").write_text("x")
    res = copy_work_dir(tmp_path / "g", tmp_path / "f")
    assert res.left_out == ["custom/conf/app.ini"]
    assert (tmp_path / "f/custom/conf/other").exists() and not (tmp_path / "f/custom/conf/app.ini").exists()


def test_copy_failure_names_target(tmp_path, monkeypatch):
    (tmp_path / "g/data/lfs").mkdir(parents=True)
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr("g2f.files.shutil.copytree", boom)
    with pytest.raises(FilesError, match="remove it"):
        copy_work_dir(tmp_path / "g", tmp_path / "f")


@pytest.mark.pg
def test_missing_lfs_package_and_stored_logs(dbs, tmp_path):
    _, f = dbs
    oid, h = "ab" * 32, "cd" * 32
    f.execute("insert into lfs_meta_object (id, oid, size, repository_id, created_unix) values (1, %s, 1, 1, 0)", (oid,))
    f.execute("insert into package_blob (id, size, hash_md5, hash_sha1, hash_sha256, hash_sha512, hash_blake2b, created_unix)"
              " values (1, 1, 'a', 'b', %s, 'd', 'e', 0)", (h,))
    cols = "(id, job_id, attempt, runner_id, status, started, stopped, repo_id, owner_id, commit_sha, is_fork_pull_request, token_hash, token_salt, token_last_eight, log_filename, log_in_storage, log_length, log_size, log_indexes, log_expired)"
    f.execute(f"insert into action_task {cols} values"
              " (7,1,1,1,1,0,0,1,1,'s',false,'h7','s','','o/r/07/7.log.zst', true,0,0,null,false),"
              " (8,1,1,1,1,0,0,1,1,'s',false,'h8','s','','o/r/08/8.log.zst', true,0,0,null,true),"
              " (9,1,1,1,1,0,0,1,1,'s',false,'h9','s','','o/r/09/9.log.zst', true,0,0,null,false)")
    f.commit()
    (tmp_path / "actions_log/o/r/09").mkdir(parents=True)
    (tmp_path / "actions_log/o/r/09/9.log.zst").write_text("x")
    assert missing_files(f, tmp_path) == [
        "lfs_meta_object 1: lfs/ab/ab/" + "ab" * 30,
        "package_blob 1: packages/cd/cd/" + h,
        "action_task 7: actions_log/o/r/07/7.log.zst",
    ]
    (tmp_path / "lfs/ab/ab").mkdir(parents=True)
    (tmp_path / "lfs/ab/ab" / ("ab" * 30)).write_text("x")
    assert "lfs_meta_object 1: lfs/ab/ab/" + "ab" * 30 not in missing_files(f, tmp_path)


@pytest.mark.pg
def test_files_handler(dbs, scratch_pg, tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    from g2f.commands import _files
    _, f = dbs
    f.execute("insert into action_artifact (id, run_id, runner_id, repo_id, owner_id, commit_sha, storage_path,"
              " file_size, file_compressed_size, content_encoding, artifact_path, artifact_name, status,"
              " created_unix, updated_unix, expired_unix) values (1,1,1,1,1,'s','1/1/a.zip',1,1,'','p','n',2,0,0,0)")
    f.commit()
    dsn = scratch_pg.dsn(f.info.dbname)
    monkeypatch.setattr("g2f.prepare.pg_from_state", lambda work: SimpleNamespace(dsn=lambda name: dsn))
    g = tmp_path / "g"
    (g / "data/actions_artifacts/1/1").mkdir(parents=True)
    (g / "data/actions_artifacts/1/1/a.zip").write_text("x")
    (g / "data/actions_artifacts/1/1/old.zip").write_text("x")
    (g / "data/home").mkdir()
    (g / "custom/templates").mkdir(parents=True)
    (g / "custom/templates/home.tmpl").write_text("x")
    args = SimpleNamespace(work=tmp_path / "w", gitea_work=g, forgejo_work=tmp_path / "f", custom=None)
    assert _files(args) == 0
    out = capsys.readouterr().out
    assert "not present: data/lfs" in out and "not copied: data/home" in out
    assert "data/actions_artifacts/1/1/old.zip" in out and "custom/templates/home.tmpl" in out
    assert "Gitea templates may not render in Forgejo; check these by hand." in out
    assert _files(args) == 1                       # the targets exist now
    assert "refusing to overwrite" in capsys.readouterr().err
    monkeypatch.setattr("g2f.prepare.pg_from_state",
                        lambda work: SimpleNamespace(dsn=lambda name: "postgresql://x@127.0.0.1:1/none?connect_timeout=2"))
    assert _files(args) == 1
    assert "cannot read the scratch Forgejo database" in capsys.readouterr().err
