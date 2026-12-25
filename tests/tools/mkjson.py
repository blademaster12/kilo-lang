#!/usr/bin/env python3
"""Genera el .json de una prueba de tests/runtime a partir de una ejecución REAL (revisar el resultado a mano
antes de aceptarlo). Uso: mkjson.py prueba.tnax [--stdin TEXTO] [--stderr SUBCADENA] [--flags a b c]
[--no-sanitize]"""
import json, os, subprocess, sys
here = os.path.dirname(os.path.abspath(__file__))
tenaxo = os.path.join(here, "..", "..", "tenaxo.py")
a = sys.argv[1:]
f = a.pop(0)
stdin, stderr, flags, nosan = "", "", [], False
while a:
    x = a.pop(0)
    if x == "--stdin":
        stdin = a.pop(0).encode().decode("unicode_escape").encode("latin-1").decode("utf-8", "surrogateescape")
    elif x == "--stderr":
        stderr = a.pop(0)
    elif x == "--flags":
        flags = list(a); a = []
    elif x == "--no-sanitize":
        nosan = True
r = subprocess.run([sys.executable, tenaxo, "run", f, *flags], input=stdin.encode("utf-8", "surrogateescape"), capture_output=True)
spec = {"code": r.returncode, "stderr": stderr, "stdout": r.stdout.decode("utf-8")}
if stdin:
    spec["stdin"] = stdin
if flags:
    spec["run_flags"] = flags
if nosan:
    spec["no_sanitize"] = True
json.dump(spec, open(f[:-5] + ".json", "w"), ensure_ascii=False)
print(f, spec["code"], repr(spec["stdout"])[:100], r.stderr.decode()[:100])
