"""Write the defaults that Gitea 1.27.3 documents in custom/conf/app.example.ini.

usage: G2F_SRC=DIR extract-gitea-defaults.py [--out FILE]   (default: src/g2f/gitea_ini_defaults.txt)

Lines are "section<TAB>key<TAB>default". Only `KEY = value` and `;KEY = value` lines count; `;;` lines are prose.
A trailing ` ; comment` is cut off, as go-ini does for values.
"""
import os
import re
import sys
import pathlib


def defaults(path):
    out = {}
    section = ""
    for line in path.read_text().splitlines():
        m = re.match(r'^;?\[([^\]]+)\]\s*$', line)
        if m:
            section = m.group(1)
            continue
        m = re.match(r'^;?([A-Z][A-Z0-9_]*)\s*=\s*(.*)$', line)
        if m and not line.startswith(";;"):
            val = re.split(r'\s[;#]', m.group(2))[0].strip()
            out.setdefault((section, m.group(1)), val)
    return out


def main():
    args = sys.argv[1:]
    if "G2F_SRC" not in os.environ:
        sys.exit("set G2F_SRC to a directory that holds the source tree gitea/ (v1.27.3)")
    src = pathlib.Path(os.environ["G2F_SRC"]) / "gitea/custom/conf/app.example.ini"
    default = pathlib.Path(__file__).parent.parent / "src/g2f/gitea_ini_defaults.txt"
    out = pathlib.Path(args[args.index("--out") + 1]) if "--out" in args else default
    d = defaults(src)
    out.write_text("".join(f"{s}\t{k}\t{v}\n" for (s, k), v in sorted(d.items())))
    print(len(d), "defaults")


if __name__ == "__main__":
    main()
