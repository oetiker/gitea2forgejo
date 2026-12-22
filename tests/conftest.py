import itertools
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from g2f.prepare import create_forgejo_schema
from g2f.scratchpg import ScratchPG

FIX = Path(__file__).parent / "fixtures"
_n = itertools.count()

@pytest.fixture(scope="session")
def scratch_pg(tmp_path_factory):
    pg = ScratchPG(name="g2f-test-pg", port=35433, secret_dir=tmp_path_factory.mktemp("pgsecret", numbered=True))
    pg.start()  # stops its own container if it never becomes ready
    try:
        yield pg
    finally:
        pg.stop(check=False)


@pytest.fixture(scope="session")
def forgejo_template(scratch_pg, tmp_path_factory):
    """Name of a database with the empty schema that the Forgejo container image creates."""
    db = "forgejo_template"
    scratch_pg.create_db(db)
    create_forgejo_schema(scratch_pg, db, tmp_path_factory.mktemp("forgejo-schema"))
    return db


@pytest.fixture
def dbs(scratch_pg, forgejo_template):
    i = next(_n)
    g, f = f"gitea_{i}", f"forgejo_{i}"
    scratch_pg.create_db(g)
    scratch_pg.create_db(f, template=forgejo_template)
    scratch_pg.exec(["psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", scratch_pg.user, "-d", g],
                    stdin_path=FIX / "gitea-1.27.3-schema.sql")
    with psycopg.connect(scratch_pg.dsn(g), row_factory=dict_row, autocommit=True) as gc, \
         psycopg.connect(scratch_pg.dsn(f), row_factory=dict_row) as fc:
        yield gc, fc
