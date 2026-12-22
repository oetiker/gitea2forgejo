"""Conversion report. It records names, row IDs and counts only;
no method takes a data value, so secrets cannot leak into it."""
from collections import defaultdict

MAX_IDS = 50


def _ids(ids: list[int | None]) -> str:
    ids = sorted({i for i in ids if i is not None})
    if not ids:
        return "the table has no row IDs"
    shown = ", ".join(map(str, ids[:MAX_IDS]))
    return shown + (f" … and {len(ids) - MAX_IDS} more" if len(ids) > MAX_IDS else "")


class Report:
    def __init__(self):
        self.counts: dict[str, tuple[int, int, int]] = {}
        self.row_drops: dict[tuple[str, str], list[int]] = defaultdict(list)
        self.row_skips: dict[tuple[str, str], list[int]] = defaultdict(list)   # left out, nothing lost
        self.col_drops: dict[tuple[str, str, str], list[int]] = defaultdict(list)
        self.notes: dict[str, list[str]] = defaultdict(list)

    def count(self, table: str, source: int, copied: int, dropped: int) -> None:
        self.counts[table] = (source, copied, dropped)

    def drop_row(self, table: str, row_id: int, reason: str) -> None:
        self.row_drops[(table, reason)].append(row_id)

    def skip_row(self, table: str, row_id: int, reason: str) -> None:
        """A row that is not copied although no data is lost (a default value, a folded duplicate)."""
        self.row_skips[(table, reason)].append(row_id)

    def reported_rows(self, table: str) -> int:
        """Rows of a source table that the report accounts for as dropped or skipped."""
        return sum(len(ids) for d in (self.row_drops, self.row_skips) for (t, _), ids in d.items() if t == table)

    def drop_value(self, table: str, column: str, row_id: int, reason: str) -> None:
        self.col_drops[(table, column, reason)].append(row_id)

    def note(self, section: str, text: str) -> None:
        self.notes[section].append(text)

    def to_markdown(self) -> str:
        out = ["# g2f conversion report", "", "## Rows per table", "",
               "| Table | Source | Copied | Dropped |", "|---|---|---|---|"]
        out += [f"| {t} | {s} | {c} | {d} |" for t, (s, c, d) in sorted(self.counts.items())]
        out += ["", "## Dropped rows", ""]
        out += [f"- `{t}` — {reason}: {len(ids)} rows ({_ids(ids)})" for (t, reason), ids in sorted(self.row_drops.items())]
        if self.row_skips:
            out += ["", "## Rows left out without loss", ""]
            out += [f"- `{t}` — {reason}: {len(ids)} rows ({_ids(ids)})"
                    for (t, reason), ids in sorted(self.row_skips.items())]
        # col_drops also holds values that were rewritten or kept and only noted; each reason says which.
        out += ["", "## Changed values", "",
                "Values that were dropped, rewritten, or kept as they were but need attention. "
                "The reason of each line says which.", ""]
        out += [f"- `{t}.{c}` — {reason}: rows {_ids(ids)}" for (t, c, reason), ids in sorted(self.col_drops.items())]
        for section, texts in sorted(self.notes.items()):
            out += ["", f"## {section}", ""] + [f"- {x}" for x in texts]
        return "\n".join(out) + "\n"
