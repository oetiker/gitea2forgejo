"""Row helpers that return the same shape whatever row factory the connection uses."""
from psycopg.rows import dict_row, tuple_row


def _cur(conn, factory, q, args):
    return conn.cursor(row_factory=factory).execute(q, args or None)


def rows(conn, q, *args) -> list[tuple]:
    return _cur(conn, tuple_row, q, args).fetchall()


def dicts(conn, q, *args) -> list[dict]:
    return _cur(conn, dict_row, q, args).fetchall()


def column(conn, q, *args) -> list:
    return [r[0] for r in rows(conn, q, *args)]


def scalar(conn, q, *args):
    r = _cur(conn, tuple_row, q, args).fetchone()
    return None if r is None else r[0]
