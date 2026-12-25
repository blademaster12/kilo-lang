#!/usr/bin/env python3
"""Rejilla de coste: cada forma (menos la última de FORMS, B1 de la auditoría r3) actualiza una colección (List o Map) dentro de un struct dos veces por vuelta, pasando por un
constructor o una instrucción distinta. Se mide lo que reserva el programa (bytes pedidos a k_alloc_obj, no el tiempo: no depende
de la carga) con 1.000 y 2.000 vueltas: en el sitio son menos de 1,1 MB (el Map crece x4: la razón entre los dos tamaños no sirve de medida);
una sola copia por vuelta pasa de 16 MB. Tope: 3 MB. SPEC §4 («Regla de propiedad»).
  prop_lineal.py [--tenaxo RUTA] [--ver] [--solo FORMA]"""
import os, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import prop_diff

HEAD = """struct S { c: COL, n: Int }
struct W { s: S, t: Text, k: Int }
struct D { a: COL, b: COL }
enum E { Uno(S), Dos }
fn st(c: COL, n: Int) -> S { return S { c: c, n: n } }
fn paso(s: S, i: Int) -> S { return S { c: ADD(s.c, i), n: s.n + 1 } }
fn igual(s: S) -> S { return s }
fn col(c: COL) -> COL { return c }
fn mira(s: S) -> Int { return len(s.c) }
fn res(s: S, i: Int) -> Result[S] { return Ok(S { c: ADD(s.c, i), n: s.n }) }
fn may(s: S, i: Int) -> Maybe[S] { return Some(paso(s, i)) }
fn dos(s: S, i: Int) -> Result[S] {
    let x = res(s, i)?
    let r = res(x, 0 - i)
    let y = r?
    return Ok(S { c: ADD(y.c, i), n: y.n })
}
fn pronto(s: S, i: Int) -> S {
    let x = S { c: ADD(s.c, i), n: s.n }
    if i % 2 == 0 { return S { c: ADD(x.c, 0 - i), n: x.n } }
    return paso(x, 0 - i)
}
fn gen[T](x: T) -> T { return x }
fn partes(d: D, i: Int) -> D {
    let a = d.a
    let b = d.b
    return D { b: ADD(b, i), a: ADD(a, i) }
}
fn ida(s: S, n: Int) -> S {
    if n <= 0 { return s }
    return vuelta(S { c: ADD(s.c, n), n: s.n }, n - 1)
}
fn vuelta(s: S, n: Int) -> S {
    if n <= 0 { return s }
    return ida(S { n: s.n, c: ADD(s.c, 0 - n) }, n - 1)
}
fn cola(s: S, t: Text, n: Int) -> S {
    if n <= 0 { return s }
    let x = paso(s, n)
    return cola(S { c: ADD(x.c, 0 - n), n: x.n }, t + "", n - 1)
}
"""
V = "var s = S { c: EMPTY, n: 0 }"
FORMS = {
    "struct dos veces": (V, "s = S { c: ADD(s.c, i), n: s.n }\ns = S { n: s.n, c: ADD(s.c, 0 - i) }"),
    "struct tres anidadas": (V, "s = S { c: ADD(ADD(ADD(s.c, i), 0 - i), i), n: s.n + 1 }"),
    "let encadenados": (V, "let x = S { c: ADD(s.c, i), n: s.n }\nlet y = S { c: ADD(x.c, 0 - i), n: x.n }\ns = y"),
    "let de la colección": (V, "let x = ADD(s.c, i)\nlet y = ADD(x, 0 - i)\ns = S { c: y, n: s.n }"),
    "campo a let": (V, "let n = s.n\nlet x = s.c\ns = S { c: ADD(ADD(x, i), 0 - i), n: n + 1 }"),
    "argumento": (V, "s = paso(S { c: ADD(s.c, i), n: s.n }, 0 - i)"),
    "argumento dos veces": (V, "s = paso(paso(paso(s, i), 0 - i), i)"),
    "función con dos argumentos": (V, "s = st(ADD(s.c, i), s.n)\ns = st(ADD(s.c, 0 - i), s.n)"),
    "campo de un resultado": (V, "s = S { c: ADD(paso(s, i).c, 0 - i), n: i }"),
    "resultado de una genérica": (V, "s = gen(S { c: ADD(s.c, i), n: 0 })\ns = S { c: ADD(gen(s.c), 0 - i), n: 0 }"),
    "return temprano": (V, "s = pronto(s, i)\ns = pronto(s, 0 - i)"),
    "dentro de if": (V, "s = paso(s, i)\nif i % 2 == 0 { s = S { c: ADD(s.c, 0 - i), n: s.n } } else { s = paso(s, 0 - i) }"),
    "condición con temporal": (V, "if mira(igual(s)) > 3 { s = paso(s, i) }\nif len(igual(s).c) >= 0 { s = paso(s, 0 - i) }"),
    "while con temporal": (V, "var j = 0\nwhile j < 2 and mira(igual(s)) >= 0 {\n j = j + 1\n s = S { c: ADD(s.c, i * j), n: s.n }\n}"),
    "for con límite temporal": (V, "for j in 0..(len(igual(s).c) % 2 + 1) { s = S { c: ADD(s.c, i * j), n: s.n } }"),
    "for sobre un temporal": (V, "for j in [i, 0 - i] { s = S { c: ADD(s.c, j), n: s.n } }"),
    "struct dentro de struct": ("var w = W { s: S { c: EMPTY, n: 0 }, t: \"a\" + \"b\", k: 0 }",
                                "w = W { s: S { c: ADD(w.s.c, i), n: w.s.n }, t: w.t, k: w.k + 1 }\nw = W { k: w.k, t: w.t, s: paso(w.s, 0 - i) }\nlet x = w.s\nw = W { s: x, t: w.t, k: 1 }"),
    "dos colecciones": ("var d = D { a: EMPTY, b: EMPTY }", "d = D { a: ADD(d.a, i), b: ADD(d.b, i) }\nd = partes(d, 0 - i)\nd = D { b: ADD(d.a, 7), a: d.b }"),
    "lecturas junto a la cesión": (V, "s = paso(s, len(s.c))\ns = S { n: len(s.c), c: ADD(s.c, len(s.c) + s.n) }"),
    "variable de colección": ("var c = EMPTYT", "c = ADD(c, i)\nlet s = st(c, i)\nc = ADD(s.c, 0 - i)\nlet x = col(ADD(c, i))\nc = x"),
    "interpolación entre medias": (V, "s = paso(s, i)\nlet t = \"<\\(mira(igual(s)))>\"\nprint(len(t) < 0)\ns = paso(s, 0 - i)"),
    "lambda": (V, "let f = fn(x: S, k: Int) -> S { return S { c: ADD(x.c, k), n: x.n } }\ns = f(f(s, i), 0 - i)\ns = f(S { c: ADD(s.c, i), n: 0 }, 0 - i)"),
    "lista literal y fold": (V, "s = fold([i, 0 - i], s, fn(a: S, k: Int) -> S {\n let b = S { c: ADD(a.c, k), n: a.n }\n return S { c: ADD(b.c, 0 - k), n: b.n }\n })"),
    "actualización con una lambda que actualiza": ("var c = EMPTYT", "c = ADD(c, fold([i, 1], 0, fn(a: Int, k: Int) -> Int {\n var d = col(EMPTY)\n d = ADD(d, fold([k], a, fn(b: Int, j: Int) -> Int {\n var e = [b]\n e = push(e, j)\n return e[1]\n }))\n return len(d) * i\n }))"),
}
# colecciones pequeñas que esa forma crea y suelta en cada vuelta (unos 3,4 kB con Map: 6,9 MB con 2.000 vueltas); una copia por vuelta del Map exterior da 136 MB
TOPE = {"actualización con una lambda que actualiza": 10_000_000}
FUNCS = {
    "Result y ?": "fn todo(n: Int) -> Result[S] {\n var s = S { c: EMPTY, n: 0 }\n for i in 0..n {\n s = dos(s, i)?\n s = res(s, i)?\n }\n return Ok(s)\n}\nfn main() {\n match todo(N) {\n Ok(s) => { print(len(s.c)) }\n Err(e) => { print(e) }\n }\n}\n",
    "Maybe y ?": "fn todo(n: Int) -> Maybe[S] {\n var s = S { c: EMPTY, n: 0 }\n for i in 0..n {\n let x = may(s, i)?\n s = may(S { c: ADD(x.c, 0 - i), n: 1 }, i)?\n }\n return Some(s)\n}\nfn main() {\n match todo(N) {\n Some(s) => { print(len(s.c)) }\n None => { print(0) }\n }\n}\n",
    "recursión mutua": "fn main() { print(len(ida(S { c: EMPTY, n: 0 }, N).c)) }\n",
    "recursión de cola": "fn main() { print(len(cola(S { c: EMPTY, n: 0 }, \"a\" + \"b\", N).c)) }\n",
}
COLS = {"Map": ("Map[Int, Int]", "{}", "put(X, V, V)"), "List": ("List[Int]", "[]", "push(X, V)")}


def subst(src, col):
    """ADD(x, v) -> put(x, v, v) o push(x, v), también anidado."""
    ct, empty, op = COLS[col]
    while "ADD(" in src:
        i = src.rindex("ADD(")
        d, parts, j = 0, [i + 4], i + 4
        while True:
            c = src[j]
            if c == ")" and d == 0:
                break
            d += (c in "([{") - (c in ")]}")
            if c == "," and d == 0:
                parts.append(j + 1)
            j += 1
        a, b = src[parts[0]:parts[1] - 1], src[parts[1]:j].strip()
        src = src[:i] + op.replace("X", a).replace("V", b) + src[j + 1:]
    return src.replace("EMPTYT", {"Map": "col({})", "List": "col([])"}[col]).replace("EMPTY", empty).replace("COL", ct)


def program(name, col):
    if name in FUNCS:
        body = FUNCS[name]
    else:
        v, st = FORMS[name]
        x = v.split()[1]
        body = f"fn main() {{\n {v}\n for i in 0..N {{\n{st}\n }}\n print({'len(' + x + ')' if x == 'c' else x + '.' + {'s': 'n', 'w': 'k', 'd': 'a'}[x] if x != 'd' else 'len(d.a)'})\n}}\n"
    return subst(HEAD + body, col)


def main(a):
    path = a[a.index("--tenaxo") + 1] if "--tenaxo" in a else os.path.join(HERE, "..", "..", "tenaxo.py")
    k = prop_diff.load(path, "tenaxo_l")
    d = tempfile.mkdtemp(prefix="tenaxo-lin-")
    bad = n = 0
    for name in [*FORMS, *FUNCS] if "--solo" not in a else [a[a.index("--solo") + 1]]:
        for col in COLS:
            n += 1
            tot = []
            try:
                for size in (1000, 2000):
                    c = k.compile_src(program(name, col).replace("N)", f"{size})").replace("..N ", f"..{size} ").encode())
                    c = c.replace("    o->rc = 1; o->bytes = real;", "    k_total += total; o->rc = 1; o->bytes = real;", 1).replace("static size_t k_mem_used", "static size_t k_total = 0;\nstatic size_t k_mem_used", 1)
                    c = c.replace("k_flush_out();\n#ifdef TENAXO_CHECK_LEAKS", "k_flush_out(); fprintf(stderr, \"%zu\", k_total);\n#ifdef TENAXO_CHECK_LEAKS", 1)
                    open(f"{d}/x.c", "w").write(c)
                    subprocess.run(["gcc", "-std=gnu11", "-O2", "-w", "-DTENAXO_CHECK_LEAKS", "-o", f"{d}/x", f"{d}/x.c"], check=True)
                    r = subprocess.run([f"{d}/x"], capture_output=True, text=True, timeout=120)
                    tot.append(int(r.stderr) if r.returncode == 0 else None)
                ratio = tot[1] / tot[0]
                good, why = tot[1] < TOPE.get(name, 3_000_000), f"{tot[0]} -> {tot[1]} bytes (x{ratio:.1f})"
            except Exception as e:
                good, why = False, f"{type(e).__name__}: {getattr(e, 'msg', e)} {getattr(e, 'line', '')}"
            bad += not good
            if not good or "--ver" in a:
                print(f"{'bien ' if good else 'FALLO'} {name} ({col}): {why}", flush=True)
    subprocess.run(["rm", "-rf", d])
    print(f"formas: {n}, no lineales: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
