"""List the app.ini keys of Gitea and say for each one whether Forgejo reads it in the same section.

usage: G2F_SRC=DIR extract-ini-keys.py [--out FILE]   (default: src/g2f/gitea_ini_keys.txt)

Writes one line "section<TAB>key<TAB>yes|no" per Gitea key: every key that modules/setting reads or that
app.example.ini documents. Keys that only Forgejo has are not listed.

Static scan of modules/setting in both source trees. The code reads keys in these ways, all handled:
  * `sec.Key("X")`, `ConfigSectionKey*(sec, "X")`, `ConfigInheritedKey*(sec, "X")`, `sec.HasKey("X")`,
    `loadSecret(sec, "X_URI", "X")`, with `sec` bound by `sec := cfg.Section("name")` in the same function
    (or written inline as `cfg.Section("name").Key("X")`);
  * `Section("name").MapTo(&T)` and `mustMapSetting(cfg, "name", &T)`: every field of T that has no
    `ini:"-"` tag is a key, named by its `ini:"X"` tag or by go-ini's SnackCase of the field name; a nested
    struct with `ini:"a.b"` is the section a.b, not part of the parent;
  * the signing-key helper that builds names from a prefix (`JWT_` in [oauth2], `LFS_JWT_` in [server]).
Keys read through a section that cannot be resolved statically are written under the section "@dynamic"
(printed to stderr for review) or, in storage.go, under "@storage" (valid in every storage section).
"""
import os
import re
import sys
import pathlib

SECTION_BIND = re.compile(r'(\w+)\s*(?:,\s*\w+\s*)?:?=\s*[\w.]+\.(?:Get)?Section\("([^"]*)"\)')
SECTION_BIND_VAR = re.compile(r'(\w+)\s*(?:,\s*\w+\s*)?:?=\s*[\w.]+\.(?:Get)?Section\((\w+)\)')
SECTION_BIND_DYN = re.compile(r'(\w+)\s*(?:,\s*\w+\s*)?:?=\s*[\w.]+\.(?:Get)?Section\(')
KEY_CALLS = [
    re.compile(r'(\w+)\.Key\("([A-Z][A-Z0-9_]*)"\)'),
    re.compile(r'(\w+)\.HasKey\("([A-Z][A-Z0-9_]*)"\)'),
    re.compile(r'ConfigSection\w*\(\s*(\w+)\s*,\s*"([A-Z][A-Z0-9_]*)"'),
    re.compile(r'ConfigInherited\w*\(\s*(\w+)\s*,\s*"([A-Z][A-Z0-9_]*)"'),
]
INLINE_KEY = re.compile(r'Section\("([^"]*)"\)\.(?:Key|HasKey)\("([A-Z][A-Z0-9_]*)"\)')
INLINE_CFG = re.compile(r'ConfigSection\w*\(\s*[\w.]+\.Section\("([^"]*)"\)\s*,\s*"([A-Z][A-Z0-9_]*)"')
LOAD_SECRET = re.compile(r'loadSecret\(\s*(\w+)\s*,\s*"([A-Z0-9_]+)"\s*,\s*"([A-Z0-9_]+)"')
MAP_INLINE = re.compile(r'Section\("([^"]*)"\)\.MapTo\(\s*&?([\w.]+)')
MAP_VAR = re.compile(r'(\w+)\.MapTo\(\s*&?([\w.]+)')
MAP_MUST = re.compile(r'mustMapSetting\(\s*\w+\s*,\s*"([^"]*)"\s*,\s*&?([\w.]+)')


def snack(raw):
    out = []
    for i, c in enumerate(raw):
        if "A" <= c <= "Z" and i > 0:
            out.append("_")
        out.append(c.upper())
    return "".join(out)


def brace_body(text, start):
    """Text between the `{` at text[start] and its match."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return text[start + 1:]


def struct_keys(text, name, section, seen=()):
    """(section, key) pairs of the struct that variable or type `name` has, or None when it cannot be found."""
    pats = [rf'\btype\s+{re.escape(name)}\s+struct\s*{{', rf'\b{re.escape(name)}\s*=\s*struct\s*{{',
            rf'\bvar\s+{re.escape(name)}\s+struct\s*{{', rf'^\s*{re.escape(name)}\s+struct\s*{{']
    for p in pats:
        m = re.search(p, text, re.M)
        if m:
            return fields_of(text, brace_body(text, m.end() - 1), section, seen)
    if name not in seen:   # `Name = T{...}`, `var Name T`, `Name *T`, `Name T` in a var block
        for p in (rf'\b{re.escape(name)}\s*=\s*&?(\w+)\s*{{', rf'\bvar\s+{re.escape(name)}\s+\*?(\w+)\b',
                  rf'^\s*{re.escape(name)}\s+\*?([A-Z]\w+)\b'):
            m = re.search(p, text, re.M)
            if m and m.group(1) not in ("struct", "string", "int", "bool", "map", "func"):
                r = struct_keys(text, m.group(1), section, (*seen, name))
                if r is not None:
                    return r
    return None


def fields_of(text, body, section, seen):
    """Fields of a struct body as go-ini maps them: a plain field is a key of `section`; a nested struct (inline, or a
    named struct type with a tag or embedded) is the section named by its `ini:` tag, and `ini:"-"` is skipped."""
    pairs = set()
    pos = 0
    while pos < len(body):
        eol = body.find("\n", pos)
        eol = len(body) if eol < 0 else eol
        line = body[pos:eol]
        m = re.match(r'\s*([A-Z]\w*)\s+struct\s*{', line)
        if m:   # inline nested struct: its body may span lines, the tag follows the closing brace
            start = pos + line.index("{")
            inner = brace_body(body, start)
            end = start + len(inner) + 2
            eol = body.find("\n", end)
            eol = len(body) if eol < 0 else eol
            tag = re.search(r'`[^`]*ini:"([^"]*)"', body[end:eol])
            t = tag.group(1).split(",")[0] if tag else ""
            if t != "-":
                pairs |= fields_of(text, inner, t or snack(m.group(1)), seen)
            pos = eol + 1
            continue
        pos = eol + 1
        m = re.match(r'\s*(?:([A-Z]\w*)\s+)?\*?([A-Za-z][\w.]*)\s*(`[^`]*`)?\s*(?://.*)?$', line)
        f = re.match(r'\s*([A-Z]\w*)\s+(\S.*)$', line)
        if not f:
            continue
        fname, rest = f.groups()
        tag = re.search(r'`[^`]*ini:"([^"]*)"', rest)
        t = tag.group(1).split(",")[0] if tag else ""
        if tag and tag.group(1) == "-":
            continue
        typ = re.match(r'[*]?([A-Z]\w*)\b', rest)
        if t and typ and typ.group(1) not in seen and re.search(rf'\btype\s+{typ.group(1)}\s+struct\s*{{', text):
            sub = struct_keys(text, typ.group(1), t, (*seen, typ.group(1)))
            if sub:
                pairs |= sub
                continue
        pairs.add((section, t or snack(fname)))
    # an embedded struct type: `Cache `ini:"cache"``
    for em, tg in re.findall(r'^\s*\*?([A-Z]\w*)\s+`[^`]*ini:"([^",-]+)', body, re.M):
        if em not in seen and re.search(rf'\btype\s+{em}\s+struct\s*{{', text):
            pairs |= struct_keys(text, em, tg, (*seen, em)) or set()
    return pairs


def scan(root):
    pairs = set()
    dyn = set()
    for p in sorted((root / "modules/setting").glob("*.go")):
        if p.name.endswith("_test.go"):
            continue
        text = p.read_text(errors="replace")
        storage = p.name == "storage.go"
        funcs = re.split(r'\n(?=func )', text)
        for fn in funcs:
            strs = dict(re.findall(r'(\w+)\s*:?=\s*"([^"]*)"\s*\n', fn))
            binds = [(m.start(), m.group(1), m.group(2)) for m in SECTION_BIND.finditer(fn)]
            for m in SECTION_BIND_VAR.finditer(fn):
                if m.group(2) in strs:
                    binds.append((m.start(), m.group(1), strs[m.group(2)]))
            binds.sort()

            def section_at(var, pos):
                """The section `var` is bound to at `pos`: the latest binding before it (cache.go re-binds `sec`)."""
                found = None
                for bpos, bvar, bsec in binds:
                    if bvar == var and bpos < pos:
                        found = bsec
                return found

            def add(var, key, pos):
                sec = section_at(var, pos)
                if sec is not None:
                    pairs.add((sec, key))
                elif storage:
                    pairs.add(("@storage", key))
                else:
                    dyn.add((p.name, var, key))
            for rx in KEY_CALLS:
                for m in rx.finditer(fn):
                    add(m.group(1), m.group(2), m.start())
            for s_, k in INLINE_KEY.findall(fn) + INLINE_CFG.findall(fn):
                pairs.add((s_, k))
            for m in LOAD_SECRET.finditer(fn):
                add(m.group(1), m.group(2), m.start())
                add(m.group(1), m.group(3), m.start())
            maps = [(s_, t) for s_, t in MAP_INLINE.findall(fn)] + [(s_, t) for s_, t in MAP_MUST.findall(fn)]
            for m in MAP_VAR.finditer(fn):
                sec = section_at(m.group(1), m.start())
                if sec is not None:
                    maps.append((sec, m.group(2)))
            for s_, t in maps:
                ks = struct_keys(text, t, s_) or struct_keys(text, t.split(".")[-1], s_)
                if ks is None:
                    print(f"unresolved MapTo target {t} in {p.name} ({s_})", file=sys.stderr)
                    continue
                pairs |= ks
        # storage structs are mapped from the storage sections whatever their name
        if storage:
            pairs |= {("@storage", k) for k in re.findall(r'ini:"([A-Z][A-Z0-9_]*)', text)}
    # loadSigningKeyCfg builds the names from a prefix: [oauth2] JWT_*, [server] LFS_JWT_*
    for sec, pfx in (("oauth2", "JWT_"), ("server", "LFS_JWT_")):
        for suffix in ("SIGNING_ALGORITHM", "SECRET", "SECRET_URI", "SIGNING_PRIVATE_KEY_FILE"):
            pairs.add((sec, pfx + suffix))
    return pairs, dyn


def example_keys(root):
    """(section, key) pairs documented in custom/conf/app.example.ini, including commented-out ones."""
    pairs, section = set(), ""
    for line in (root / "custom/conf/app.example.ini").read_text().splitlines():
        if m := re.match(r'^;?\[([^\]]+)\]\s*$', line):
            section = m.group(1)
        elif m := re.match(r'^;?([A-Z][A-Z0-9_]*)\s*=', line):
            pairs.add((section, m.group(1)))
    return pairs


def main():
    args = sys.argv[1:]
    if "G2F_SRC" not in os.environ:
        sys.exit("set G2F_SRC to a directory that holds the source trees gitea/ (v1.27.3) and forgejo/ (v16.0.5)")
    src = pathlib.Path(os.environ["G2F_SRC"])
    default = pathlib.Path(__file__).parent.parent / "src/g2f/gitea_ini_keys.txt"
    out = pathlib.Path(args[args.index("--out") + 1]) if "--out" in args else default
    gitea, gdyn = scan(src / "gitea")
    forgejo, fdyn = scan(src / "forgejo")
    for f, v, k in sorted(gdyn | fdyn):
        print(f"dynamic section: {f} {v}.Key({k})", file=sys.stderr)
    pairs = gitea | example_keys(src / "gitea")
    out.write_text("".join(f"{s}\t{k}\t{'yes' if (s, k) in forgejo else 'no'}\n" for s, k in sorted(pairs)))
    print(len(pairs), "Gitea keys,", len(pairs & forgejo), "of them read by Forgejo")


if __name__ == "__main__":
    main()
