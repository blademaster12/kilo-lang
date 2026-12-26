#!/usr/bin/env python3
"""Builds tenaxo.py from the parts in src/ (in name order).

tenaxo.py stays a single file for users: copy it and run it. The parts in src/
are the same code split by stage (lexer, parser, checker and C generator, C
runtime, text library, modules, formatter, driver) so it is easier to read and
review. Edit src/, then run:

    python3 tools/bundle.py          # writes tenaxo.py
    python3 tools/bundle.py --check  # exit 1 if tenaxo.py is out of date (CI)
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build():
    d = os.path.join(ROOT, "src")
    names = sorted(n for n in os.listdir(d) if n.endswith(".py") and n[:2].isdigit())
    return b"".join(open(os.path.join(d, n), "rb").read() for n in names)


def main(argv):
    out = os.path.join(ROOT, "tenaxo.py")
    data = build()
    if argv[1:] == ["--check"]:
        cur = open(out, "rb").read()
        if cur != data:
            print("tools/bundle.py: tenaxo.py is not the bundle of src/ (run python3 tools/bundle.py)", file=sys.stderr)
            return 1
        print("tenaxo.py == bundle of src/")
        return 0
    if argv[1:]:
        print(__doc__, file=sys.stderr)
        return 2
    tmp = out + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, os.stat(out).st_mode & 0o777 if os.path.exists(out) else 0o755)
    os.replace(tmp, out)
    print(f"tenaxo.py written ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
