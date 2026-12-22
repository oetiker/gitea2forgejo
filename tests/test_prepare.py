import subprocess

import psycopg
import pytest
from g2f.prepare import ForgejoMigrateError, prepare
from g2f.workdir import WorkDir

pytestmark = [pytest.mark.pg, pytest.mark.slow]

def test_prepare(scratch_pg, tmp_path):
    scratch_pg.create_db("t_gitea_src")
    with psycopg.connect(scratch_pg.dsn("t_gitea_src"), autocommit=True) as c:
        c.execute("create table version (id bigint primary key, version bigint)")
        c.execute("insert into version values (1, 343)")
    dump = tmp_path / "gitea.pgdump"
    scratch_pg.pg_dump("t_gitea_src", dump)
    work = WorkDir(tmp_path / "work")
    pg = prepare(dump, work, name="g2f-test-prepare", port=35441)
    try:
        with psycopg.connect(pg.dsn("gitea")) as g, psycopg.connect(pg.dsn("forgejo")) as f:
            assert g.execute("select version from version").fetchone()[0] == 343
            assert f.execute("select version from version").fetchone()[0] == 305
            assert f.execute("select version from forgejo_version").fetchone()[0] == 44
            assert f.execute("select count(*) from forgejo_migration").fetchone()[0] == 39
        assert work.load_state()["major"] == 16
    finally:
        pg.stop()


def test_dbs_fixture(dbs):
    gc, fc = dbs
    assert gc.execute("select version from version").fetchone()["version"] == 343
    assert fc.execute("select version from version").fetchone()["version"] == 305


def test_prepare_failure_stops_container(scratch_pg, tmp_path, monkeypatch):
    import g2f.prepare as prep
    real = prep.create_forgejo_schema
    # a nonexistent image tag makes 'forgejo migrate' fail after the container started
    monkeypatch.setattr(prep, "create_forgejo_schema",
                        lambda pg, db, work, _image: real(pg, db, work, image="code.forgejo.org/forgejo/forgejo:0.0.0-none"))
    dump = tmp_path / "gitea.pgdump"
    scratch_pg.pg_dump("postgres", dump)
    work = WorkDir(tmp_path / "work")
    with pytest.raises(ForgejoMigrateError, match="forgejo migrate failed"):
        prepare(dump, work, name="g2f-test-prepfail", port=35443)
    assert subprocess.run(["podman", "container", "exists", "g2f-test-prepfail"]).returncode != 0
