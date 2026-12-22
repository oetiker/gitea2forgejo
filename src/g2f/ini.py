"""Reader/writer for Gitea/Forgejo app.ini that follows go-ini v1.67.3.

Gitea 1.27.3 and Forgejo 16.0.5 load app.ini with
`ini.LoadOptions{KeyValueDelimiterOnWrite: " = ", IgnoreContinuation: true}`
(modules/setting/config_provider.go, configProviderLoadOptions). Every other option is
at its default: delimiters "=:", inline comments recognised at the first "#" or ";",
no shadow keys (the last duplicate wins), no boolean keys, case-sensitive names.
Line references below are to go-ini v1.67.3: parser.go (P) and file.go (F).
"""

_DEFAULT_SECTION = "DEFAULT"   # go-ini's name for the top-level section; exposed here as ""
_DELIMITERS = "=:"


def _readKeyName(line: str) -> tuple[str, int]:
    """P:128 readKeyName. Returns the key and the offset of the value."""
    quote = ""
    if line[0] == '"':
        quote = '"""' if len(line) > 6 and line[:3] == '"""' else '"'
    elif line[0] == "`":
        quote = "`"
    if quote:
        start = len(quote)
        pos = line[start:].find(quote)
        if pos == -1:
            raise ValueError("missing closing key quote")
        pos += start
        i = _index_any(line[pos + start:], _DELIMITERS)
        if i < 0:
            raise ValueError("key-value delimiter not found")
        return line[start:pos].strip(), pos + i + start + 1
    end = _index_any(line, _DELIMITERS)
    if end < 0:
        raise ValueError("key-value delimiter not found")
    if end == 0:
        raise ValueError("empty key name")
    return line[:end].strip(), end + 1


def _index_any(s: str, chars: str) -> int:
    hits = [i for i in (s.find(c) for c in chars) if i >= 0]
    return min(hits) if hits else -1


def _surrounded(s: str, q: str) -> bool:
    """P:231 hasSurroundedQuote."""
    return len(s) >= 2 and s[0] == q and s[-1] == q and s[1:].find(q) == len(s) - 2


def _readValue(rest: str, lines: list[str], idx: int) -> tuple[str, int]:
    """P:236 readValue. `idx` is the index of the next unread line; returns the value and the new idx."""
    line = rest.lstrip()
    if not line:
        return "", idx
    quote = ""
    if len(line) > 3 and line[:3] == '"""':
        quote = '"""'
    elif line[0] == "`":
        quote = "`"
    if quote:
        start = len(quote)
        pos = line[start:].rfind(quote)
        if pos == -1:  # multi-line value, P:175 readMultilines
            val = line[start:]
            while True:
                if idx >= len(lines):
                    raise ValueError("missing closing key quote")
                nxt = lines[idx]
                idx += 1
                p = nxt.rfind(quote)
                if p > -1:
                    return val + nxt[:p], idx
                val += nxt
        return line[start:pos + start], idx
    line = line.strip()
    i = _index_any(line, "#;")   # P:289 (SpaceBeforeInlineComment is off)
    if i > -1:
        line = line[:i].strip()
    if _surrounded(line, "'") or _surrounded(line, '"'):   # P:300
        line = line[1:-1]
    return line, idx


def parse(text: str) -> dict[str, dict[str, str]]:
    """Top-level keys are under section ""; keys are case-sensitive, values unquoted as go-ini does.

    A ValueError names the line number only: app.ini lines hold secrets and must not reach error output."""
    if text.startswith("﻿"):   # P:BOM
        text = text[1:]
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
    out: dict[str, dict[str, str]] = {"": {}}
    section = ""
    idx = 0
    while idx < len(lines):
        line = lines[idx].lstrip()
        idx += 1
        lineno = idx
        if not line or line[0] in ";#":
            continue
        try:
            section, idx = _parse_statement(line, lines, idx, section, out)
        except ValueError as e:
            raise ValueError(f"{e} at line {lineno}") from None
    return out


def _parse_statement(line, lines, idx, section, out):
    """One section header or key line; returns the current section and the next unread line."""
    if line[0] == "[":   # P:433, section name runs to the last "]"; the rest is a comment
        close = line.rfind("]")
        if close == -1:
            raise ValueError("unclosed section")
        name = line[1:close]
        section = "" if name == _DEFAULT_SECTION else name
        out.setdefault(section, {})
        return section, idx
    key, offset = _readKeyName(line)
    out[section][key], idx = _readValue(line[offset:], lines, idx)
    return section, idx


def _key_name(k: str) -> str:
    """F:440 key quoting."""
    if '"' in k or any(c in k for c in _DELIMITERS):
        return f"`{k}`"
    if "`" in k:
        return f'"""{k}"""'
    return k


def _value(v: str) -> str:
    """F:461-468 value quoting, falling back to other quotings when go-ini's choice would not read back
    (for example a value that is itself wrapped in quotes)."""
    if "\n" in v or "`" in v:
        first = f'"""{v}"""'
    elif "#" in v or ";" in v:
        first = f"`{v}`"
    elif v.strip() != v:
        first = f'"{v}"'
    else:
        first = v
    candidates = [first, f"`{v}`", f'"""{v}"""']
    for c in candidates:
        try:
            if parse(f"k = {c}\n")[""]["k"] == v:
                return c
        except ValueError:
            pass
    raise ValueError("value cannot be written to app.ini so that Forgejo reads it back unchanged")


def dump(d: dict[str, dict[str, str]]) -> str:
    lines = [f"{_key_name(k)} = {_value(v)}" for k, v in d.get("", {}).items()]
    for section, kv in d.items():
        if section == "":
            continue
        lines += ["", f"[{section}]"] + [f"{_key_name(k)} = {_value(v)}" for k, v in kv.items()]
    return "\n".join(lines) + "\n"
