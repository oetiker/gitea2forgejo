"""Insert order and orphan handling for Forgejo's foreign keys."""
from collections import defaultdict

from g2f.report import Report
from g2f.schema import Table

# Nullable FK columns whose missing parent becomes NULL instead of dropping the row.
NULL_ON_MISSING = {
    ("tracked_time", "user_id"): "user deleted in Gitea; tracked time kept without a user, as Forgejo migration v41 does",
}


def insert_order(tables: dict[str, Table]) -> list[str]:
    deps = {t: {fk.ref_table for fk in tables[t].fks if fk.ref_table != t} for t in tables}
    order, done = [], set()
    while len(order) < len(tables):
        ready = sorted(t for t in tables if t not in done and deps[t] <= done)
        if not ready:
            raise ValueError(f"foreign key cycle among {sorted(set(tables) - done)}")
        order += ready
        done |= set(ready)
    return order


class FKFilter:
    def __init__(self, fschema: dict[str, Table], report: Report | None = None):
        self.report = report
        self.fks = defaultdict(list)
        self.parents = set()
        for t in fschema.values():
            for fk in t.fks:
                nullable = t.columns[fk.column].nullable
                self.fks[t.name].append((fk, nullable))
                self.parents.add(fk.ref_table)
        self.ids: dict[str, set[int]] = defaultdict(set)

    def kept(self, table: str, row_id: int) -> None:
        if table in self.parents:
            self.ids[table].add(row_id)

    def check(self, table: str, row: dict) -> str | None:
        nulled = []
        for fk, nullable in self.fks.get(table, ()):
            v = row.get(fk.column)
            if v is None:
                continue
            if v == 0 and nullable:
                row[fk.column] = None
                continue
            if v not in self.ids[fk.ref_table]:
                if nullable and (table, fk.column) in NULL_ON_MISSING:
                    nulled.append(fk.column)
                    continue
                return f"orphan: {table}.{fk.column} refers to a missing {fk.ref_table}"
        for col in nulled:  # only for rows that are kept
            row[col] = None
            if self.report is not None:
                self.report.drop_value(table, col, row.get("id"), NULL_ON_MISSING[(table, col)])
        return None
