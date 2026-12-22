import psycopg
import pytest
from g2f.scratchpg import dump_major_version

pytestmark = pytest.mark.pg

def test_connect(scratch_pg):
    scratch_pg.create_db("t_connect")
    with psycopg.connect(scratch_pg.dsn("t_connect")) as c:
        assert c.execute("select 1").fetchone()[0] == 1

def test_dump_major_version(scratch_pg, tmp_path):
    scratch_pg.create_db("t_dump")
    out = tmp_path / "t.pgdump"
    scratch_pg.pg_dump("t_dump", out)
    assert dump_major_version(out) == 16

def test_dump_major_version_rejects_plain_sql(tmp_path):
    p = tmp_path / "x.sql"; p.write_text("-- plain")
    with pytest.raises(ValueError, match="custom format"):
        dump_major_version(p)
