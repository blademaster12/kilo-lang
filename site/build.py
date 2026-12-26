#!/usr/bin/env python3
"""Builds the static site in site/_out: index.html + every example without `use io` compiled to WebAssembly.

    python3 site/build.py      # needs clang with wasm32-wasi and wasi-libc (see README)
"""
import html, json, os, shutil, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "site", "_out")
STDIN = {"entrada.tnax": "1.5\n2.25\nhola\n-0.75\n", "palabras.tnax": "btc\neth\nbtc\nsol\nbtc\neth\n"}


def main():
    shutil.rmtree(OUT, True)
    os.makedirs(os.path.join(OUT, "wasm"))
    examples = []
    for f in sorted(os.listdir(os.path.join(ROOT, "ejemplos"))):
        p = os.path.join(ROOT, "ejemplos", f)
        if not f.endswith(".tnax") or not os.path.isfile(p):
            continue
        src = open(p, encoding="utf-8").read()
        if "use io" in src:
            continue
        w = os.path.join(OUT, "wasm", f[:-5] + ".wasm")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tenaxo.py"), "build", p, "--wasm", "-o", w], capture_output=True, text=True)
        if r.returncode:
            print(f"skip {f}: {r.stderr.strip()[:200]}", file=sys.stderr)
            continue
        examples.append({"name": f, "wasm": "wasm/" + f[:-5] + ".wasm", "source": src, "stdin": STDIN.get(f, "")})
    page = open(os.path.join(ROOT, "site", "index.html"), encoding="utf-8").read()
    data = json.dumps(examples, ensure_ascii=False).replace("</", "<\\/")
    page = page.replace("/*EXAMPLES*/[]", data)
    open(os.path.join(OUT, "index.html"), "w", encoding="utf-8").write(page)
    shutil.copy(os.path.join(ROOT, "site", "wasi.js"), OUT)
    print(f"site/_out: {len(examples)} examples")


if __name__ == "__main__":
    main()
