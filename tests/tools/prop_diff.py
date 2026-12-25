#!/usr/bin/env python3
"""Diferencial de propiedad: programas de gen_prop.py compilados por TENAXO y por la misma versión con `CEDE = False` («copia siempre»).

  prop_diff.py DESDE HASTA [--tenaxo RUTA] [--ref RUTA] [--dir CARPETA] [--modo san|o2|mix|ambos] [--hilos N] [--para]

Compara stdout, código y línea del pánico. san: el binario de TENAXO va con ASan+UBSan y recuento de fugas (código 71); o2: con las
opciones reales de `tenaxo build`; ambos: los dos binarios por programa. La referencia se compila con -O0. Salida: una línea por diferencia y un resumen; código 1 si hay alguna."""
import importlib.util, os, subprocess, sys
from collections import Counter
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gen_prop

SAN = ["-O0", "-g0", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-DTENAXO_NO_SIGNALS", "-DTENAXO_CHECK_LEAKS"]


def load(path, name, cede=True):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    if not cede:
        m.Gen.CEDE = False
        m.Gen.OWN_UPDATE = {}
        m.Gen.list_may_cycle = lambda self, t: True      # sin prefijo compartido en push
    return m


def one(tenaxo, ref, seed, d, mode):
    files, use = gen_prop.program(seed)
    w = os.path.join(d, f"p{seed}")
    os.makedirs(w, exist_ok=True)
    for f, s in files.items():
        open(os.path.join(w, f), "w", encoding="utf-8").write(s)
    main = os.path.join(w, "main.tnax")
    src = files["main.tnax"].encode()
    cs = []
    for m in (ref, tenaxo):
        try:
            cs.append(m.compile_src(src, main))
        except m.TenaxoError as e:
            cs.append(None)
            why = f"{e.code} {e.msg} línea {e.line & 0xFFFFFF}"
    if None in cs:
        return ("NO-COMPILA" if cs == [None, None] else "DIF-ACEPTA"), why, use
    res = []
    base = [f for f in tenaxo.CFLAGS if not f.startswith(("-O", "-D_FORTIFY"))] + ["-Wno-error=" + x for x in tenaxo.FLOW_WARNINGS]
    if mode == "mix":
        mode = "o2" if seed % 4 == 0 else "san"
    kinds = ["o2", "san"] if mode == "ambos" else [mode]
    for who, c, fl in [("ref", cs[0], ["-O0"])] + [("tenaxo", cs[1], SAN if k == "san" else ["-O2"]) for k in kinds]:
        open(os.path.join(w, who + ".c"), "w", encoding="utf-8").write(c)
        g = subprocess.run(["gcc", *base, *fl, "-DTENAXO_MEM_LIMIT=((size_t)256<<20)", "-o", who, who + ".c"], cwd=w, capture_output=True, text=True)
        if g.returncode:
            return "GCC", who + ": " + g.stderr[:400], use
        try:
            r = subprocess.run(["./" + who], cwd=w, capture_output=True, timeout=20, env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0"})
        except subprocess.TimeoutExpired:
            if who == "ref":
                return "LENTO", "", use
            return "DIF", "tenaxo no terminó", use
        res.append((r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")))
        if who == "ref" and r.returncode == 70 and b"memoria agotada" in r.stderr:
            return "MEMORIA", "", use
    for k, x in zip(kinds, res[1:]):
        if res[0] != x:
            return "DIF", f"({k}) ref {res[0][0]} {res[0][2][-160:]!r} tenaxo {x[0]} {x[2][:700]!r}", use
    subprocess.run(["rm", "-rf", w])
    return f"ok{res[0][0]} {'+'.join(kinds)}", "", use


def main(a):
    lo, hi = int(a[0]), int(a[1])
    opt = lambda n, v: a[a.index(n) + 1] if n in a else v
    here = os.path.join(HERE, "..", "..", "tenaxo.py")
    path = opt("--tenaxo", here)
    tenaxo, ref = load(path, "tenaxo_a"), load(opt("--ref", path), "tenaxo_b", False)
    d = opt("--dir", os.path.join(os.environ.get("TMPDIR", "/tmp"), "tenaxo-prop"))
    n, bad, cnt, uses = int(opt("--hilos", "2")), 0, Counter(), Counter()
    from concurrent.futures import ProcessPoolExecutor, as_completed
    global W
    W = (tenaxo, ref, d, opt("--modo", "mix"))
    import multiprocessing as mp
    with ProcessPoolExecutor(n, mp_context=mp.get_context("fork")) as ex:
        fs = {ex.submit(_w, s): s for s in range(lo, hi)}
        for f in as_completed(fs):
            st, why, use = f.result()
            cnt[st] += 1
            uses.update(use)
            if st in ("DIF", "DIF-ACEPTA", "GCC") or (st == "NO-COMPILA" and "--ver" in a):
                bad += st != "NO-COMPILA"
                print(f"{st} semilla {fs[f]}: {why}", flush=True)
                if "--para" in a:
                    ex.shutdown(cancel_futures=True)
                    break
    print("resumen:", dict(cnt), "formas:", dict(uses.most_common()), flush=True)
    return 1 if bad else 0


def _w(s):
    return one(W[0], W[1], s, W[2], W[3])


if __name__ == "__main__":
    sys.setrecursionlimit(20000)
    sys.exit(main(sys.argv[1:]))
