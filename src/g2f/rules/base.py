"""Per-table rules and the generic copier."""
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from g2f.report import Report


class StrictError(Exception):
    """Gitea data without a rule: conversion must stop."""


@dataclass(frozen=True)
class RepoInfo:
    owner_id: int
    is_private: bool
    owner_visibility: int  # 0 public, 1 limited, 2 private
    owner_name: str
    name: str


@dataclass(frozen=True)
class RunInfo:
    repo_id: int
    commit_sha: str
    index: int


@dataclass
class Ctx:
    secret_key: str
    report: Report
    repos: dict[int, RepoInfo] = field(default_factory=dict)
    has_restricted_users: bool = False
    runs: dict[int, RunInfo] = field(default_factory=dict)
    run_by_index: dict[tuple[int, int], int] = field(default_factory=dict)
    job_run: dict[int, int] = field(default_factory=dict)
    fold: Any = None
    sorting: dict[str, dict[int, int]] = field(default_factory=dict)
    workflow_dirs: dict[tuple[str, int], str] = field(default_factory=dict)
    artifact_keep: set[int] = field(default_factory=set)
    scratch: dict = field(default_factory=dict)
    # (repo_id, unit_type) pairs where a covering team with members has no team_unit row >= read:
    # Gitea gave those members read there and ignored everyone_access_mode; Forgejo would grant write.
    team_unit_gaps: set[tuple[int, int]] = field(default_factory=set)
    force_private: bool = False      # Gitea [repository] FORCE_PRIVATE: public access grants were inert


Transform = Callable[[dict, Ctx], dict | None]


@dataclass
class Rule:
    source: str
    target: str | None = ""          # "" = same name; None = table not carried over
    drop: dict[str, str] = field(default_factory=dict)      # column -> reason, reported when non-default
    ignore: frozenset[str] = frozenset()                    # derived data, dropped silently
    rename: dict[str, str] = field(default_factory=dict)
    consume: frozenset[str] = frozenset()                   # read by transform, not copied
    transform: Transform | None = None
    after: Callable[[Ctx], None] | None = None               # runs after the table is copied
    reason: str = ""                                         # why a table is not carried over
    report_ids: bool = False                                 # not carried over: list every row id as dropped

    @property
    def target_table(self) -> str | None:
        return self.source if self.target == "" else self.target


RULES: dict[str, Rule] = {}
EXTRA_ROWS: list[Callable[[Ctx, Any], Iterable[tuple[str, dict]]]] = []


def register(rule: Rule) -> Rule:
    if rule.source in RULES:
        raise ValueError(f"duplicate rule for {rule.source}")
    RULES[rule.source] = rule
    return rule


def rule_for(table: str) -> Rule:
    return RULES.get(table) or Rule(source=table)


def is_default(v) -> bool:
    # Gitea stores empty JSON TEXT columns as 'null', '[]' or '{}'; False == 0.
    return v is None or v in ("", b"", 0, "null", "[]", "{}")


def undeclared(rule: Rule, gitea_cols: set[str], forgejo_cols: set[str]) -> set[str]:
    return gitea_cols - forgejo_cols - set(rule.drop) - rule.ignore - set(rule.rename) - rule.consume


def convert_row(rule: Rule, row: dict, ctx: Ctx, forgejo_cols: set[str], undeclared_cols: set[str]) -> dict | None:
    rid = row.get("id")
    for col in undeclared_cols:
        if not is_default(row.get(col)):
            raise StrictError(f"{rule.source}.{col} has data (row {rid}) but no rule")
    for col, reason in rule.drop.items():
        if not is_default(row.get(col)):
            ctx.report.drop_value(rule.source, col, rid, reason)
    for old, new in rule.rename.items():
        if new not in forgejo_cols and not is_default(row.get(old)):
            raise StrictError(f"{rule.source}.{old} is renamed to {new}, which Forgejo lacks (row {rid})")
    row = dict(row)
    for col in (*rule.drop, *rule.ignore):
        row.pop(col, None)
    for old, new in rule.rename.items():
        row[new] = row.pop(old)
    if rule.transform is not None:
        row = rule.transform(row, ctx)
        if row is None:
            return None
    for col in rule.consume:
        row.pop(col, None)
    return {k: v for k, v in row.items() if k in forgejo_cols}
