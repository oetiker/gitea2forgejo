import pytest
from g2f.db import column, dicts, rows, scalar

pytestmark = pytest.mark.pg

def test_helpers_ignore_row_factory(dbs):
    g, _ = dbs                                   # a dict_row connection
    assert rows(g, "SELECT 1, 'a'") == [(1, "a")]
    assert dicts(g, "SELECT 1 AS n") == [{"n": 1}]
    assert column(g, "SELECT generate_series(1, 3)") == [1, 2, 3]
    assert scalar(g, "SELECT %s::int + 1", 1) == 2
    assert scalar(g, "SELECT 1 WHERE false") is None
