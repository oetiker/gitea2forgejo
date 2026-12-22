"""Schema introspection and diff: columns, types, nullability,
defaults, unique indexes, check constraints and foreign keys."""
from dataclasses import dataclass, field

from psycopg import sql

from g2f.db import rows


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    nullable: bool
    default: str | None


@dataclass(frozen=True)
class FK:
    table: str
    column: str
    ref_table: str
    ref_column: str


@dataclass
class Table:
    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    unique: set[tuple[str, ...]] = field(default_factory=set)
    checks: set[str] = field(default_factory=set)
    fks: list[FK] = field(default_factory=list)


def load_schema(conn) -> dict[str, Table]:
    tables: dict[str, Table] = {}
    for t, c, typ, nullable, default in rows(conn, """
            SELECT table_name, column_name, data_type, is_nullable, column_default
            FROM information_schema.columns WHERE table_schema = 'public'
            ORDER BY table_name, ordinal_position"""):
        tables.setdefault(t, Table(t)).columns[c] = Column(c, typ, nullable == "YES", default)
    for t, cols in rows(conn, """
            SELECT tc.relname, array_agg(a.attname ORDER BY k.ord)
            FROM pg_index x
            JOIN pg_class tc ON tc.oid = x.indrelid
            JOIN pg_namespace n ON n.oid = tc.relnamespace AND n.nspname = 'public'
            CROSS JOIN LATERAL unnest(x.indkey) WITH ORDINALITY AS k(attnum, ord)
            JOIN pg_attribute a ON a.attrelid = tc.oid AND a.attnum = k.attnum
            WHERE x.indisunique AND NOT x.indisprimary
            GROUP BY x.indexrelid, tc.relname"""):
        if t in tables:
            tables[t].unique.add(tuple(cols))
    for t, definition in rows(conn, """
            SELECT tc.relname, pg_get_constraintdef(c.oid) FROM pg_constraint c
            JOIN pg_class tc ON tc.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = tc.relnamespace AND n.nspname = 'public'
            WHERE c.contype = 'c'"""):
        tables[t].checks.add(definition)
    for t, col, rt, rcol in rows(conn, """
            SELECT tc.relname, a.attname, rc.relname, ra.attname FROM pg_constraint c
            JOIN pg_class tc ON tc.oid = c.conrelid
            JOIN pg_class rc ON rc.oid = c.confrelid
            JOIN pg_namespace n ON n.oid = tc.relnamespace AND n.nspname = 'public'
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
            JOIN pg_attribute ra ON ra.attrelid = c.confrelid AND ra.attnum = c.confkey[1]
            WHERE c.contype = 'f'"""):
        tables[t].fks.append(FK(t, col, rt, rcol))
    return tables


@dataclass
class SchemaDiff:
    only_gitea: list[str]
    only_forgejo: list[str]
    cols_only_gitea: dict[str, list[str]]
    cols_only_forgejo: dict[str, list[str]]
    type_diff: list[tuple[str, str, str, str]]
    null_diff: list[tuple[str, str, bool, bool]]
    default_diff: list[tuple[str, str, str | None, str | None]]
    unique_only_forgejo: list[tuple[str, tuple[str, ...]]]
    checks_only_forgejo: list[tuple[str, str]]


def diff(g: dict[str, Table], f: dict[str, Table]) -> SchemaDiff:
    shared = sorted(set(g) & set(f))
    d = SchemaDiff(sorted(set(g) - set(f)), sorted(set(f) - set(g)), {}, {}, [], [], [], [], [])
    for t in shared:
        gc, fc = g[t].columns, f[t].columns
        if extra := [c for c in gc if c not in fc]:
            d.cols_only_gitea[t] = extra
        if extra := [c for c in fc if c not in gc]:
            d.cols_only_forgejo[t] = extra
        for c in gc.keys() & fc.keys():
            a, b = gc[c], fc[c]
            if a.data_type != b.data_type:
                d.type_diff.append((t, c, a.data_type, b.data_type))
            if a.nullable != b.nullable:
                d.null_diff.append((t, c, a.nullable, b.nullable))
            if a.default != b.default:
                d.default_diff.append((t, c, a.default, b.default))
        d.unique_only_forgejo += [(t, u) for u in sorted(f[t].unique - g[t].unique)]
        d.checks_only_forgejo += [(t, ch) for ch in sorted(f[t].checks - g[t].checks)]
    d.type_diff.sort()
    d.null_diff.sort()
    d.default_diff.sort(key=lambda r: (r[0], r[1]))
    return d


def format_diff(d: SchemaDiff) -> str:
    out = ["== tables only in Gitea", " ".join(d.only_gitea),
           "== tables only in Forgejo", " ".join(d.only_forgejo),
           "== columns only in Gitea"] + [f"{t}: {' '.join(c)}" for t, c in sorted(d.cols_only_gitea.items())]
    out += ["== columns only in Forgejo"] + [f"{t}: {' '.join(c)}" for t, c in sorted(d.cols_only_forgejo.items())]
    out += ["== type differences (table column gitea forgejo)"] + [" ".join(map(str, r)) for r in d.type_diff]
    out += ["== nullability differences (table column gitea_nullable forgejo_nullable)"] + [" ".join(map(str, r)) for r in d.null_diff]
    out += ["== default differences"] + [" | ".join(map(str, r)) for r in d.default_diff]
    out += ["== unique indexes only in Forgejo"] + [f"{t} ({', '.join(u)})" for t, u in d.unique_only_forgejo]
    out += ["== check constraints only in Forgejo"] + [f"{t}: {c}" for t, c in d.checks_only_forgejo]
    return "\n".join(out) + "\n"


def json_keys(conn, table: str, column: str, group_by: str | None = None) -> dict[tuple, int]:
    grp = sql.Identifier(group_by) if group_by else sql.SQL("NULL")
    q = sql.SQL("""SELECT {grp} AS g, k, count(*) FROM {t},
                   LATERAL jsonb_object_keys(CASE WHEN {c} IS NULL OR btrim({c}) IN ('', 'null')
                                                  THEN '{{}}'::jsonb ELSE {c}::jsonb END) AS k
                   GROUP BY 1, 2""").format(grp=grp, t=sql.Identifier(table), c=sql.Identifier(column))
    return {(g, k) if group_by else (k,): n for g, k, n in rows(conn, q)}


def setting_keys(conn, table: str) -> dict[str, int]:
    return dict(rows(conn, sql.SQL("SELECT setting_key, count(*) FROM {} GROUP BY 1").format(sql.Identifier(table))))
