#!/usr/bin/env python3
"""Generador de programas para probar la cesión (move) por último uso (v0.3 arreglo 3).

Cada programa mezcla los patrones que ceden o casi ceden una List/Map: helpers con parámetros List
(`return push(xs, v)`), `let y = push(xs, …)` con xs muerta o viva, recursión con acumulador (de cola y con
el elemento que contiene la lista), `?`, `match` con enlaces, `fold`/`map`/`filter` con acumulador List,
lambdas que capturan, bucles donde la variable se lee en la siguiente iteración, `x = x`, `x = y`, Map de
listas, `f(xs, xs)`, `push(xs, S{kids: xs})`. Imprime huellas de todas las variables y de las fotos `let`.

Uso como biblioteca: program(seed, steps) -> texto Tenaxo. Uso directo (diferencial):
    gen_mover.py DESDE HASTA [PASOS] --ref REF.py [--tenaxo tenaxo.py] [--dir carpeta] [--sanitize]
compara la salida y el código de `tenaxo run` (con --sanitize si se pide) contra `REF run` (una versión que
copia siempre). Sale con 1 si hay alguna diferencia.
"""
import os, random, subprocess, sys

HEAD = '''struct S { id: Int, kids: List[S] }
fn fp(xs: List[S]) -> Int {
    var t = len(xs)
    for x in xs {
        var u = x.id
        for k in x.kids { u = (u * 7 + k.id + len(k.kids)) % 1000003 }
        t = (t * 31 + u + len(x.kids) * 3) % 1000003
    }
    return t
}
fn fpm(m: Map[Int, List[S]]) -> Int {
    var t = len(m)
    for k in keys(m) {
        match get(m, k) {
            Some(l) => { t = (t * 17 + k + fp(l)) % 1000003 }
            None => { t = t + 1 }
        }
    }
    return t
}
fn ps(xs: List[S], v: S) -> List[S] { return push(xs, v) }
fn ps2(xs: List[S], ys: List[S]) -> List[S] {
    let a = push(xs, S { id: len(ys), kids: ys })
    return push(a, S { id: 1, kids: xs })
}
fn st(xs: List[S], i: Int, v: S) -> List[S] {
    if len(xs) == 0 { return push(xs, v) }
    return set(xs, i % len(xs), v)
}
fn rec(xs: List[S], n: Int) -> List[S] {
    if n == 0 { return xs }
    return rec(push(xs, S { id: n, kids: xs }), n - 1)
}
fn rec2(xs: List[S], n: Int) -> List[S] {
    if n == 0 { return xs }
    return rec2(push(xs, S { id: n, kids: [] }), n - 1)
}
fn keep(xs: List[S], ys: List[S]) -> List[S] { return xs }
fn same(xs: List[S]) -> List[S] {
    let y = xs
    return y
}
fn mput(m: Map[Int, List[S]], k: Int, xs: List[S]) -> Map[Int, List[S]] { return put(m, k, xs) }
fn mself(m: Map[Int, List[S]], k: Int) -> Map[Int, List[S]] {
    match get(m, k) {
        Some(l) => { return put(m, k + 1, push(l, S { id: k, kids: l })) }
        None => { return remove(m, k) }
    }
}
fn mb(xs: List[S], i: Int) -> Maybe[List[S]] {
    if i % 2 == 0 { return None }
    return Some(push(xs, S { id: i, kids: xs }))
}
fn tq(xs: List[S], i: Int) -> Maybe[List[S]] {
    let ys = mb(xs, i)?
    return Some(push(ys, S { id: 0, kids: ys }))
}
fn rq(xs: List[S], i: Int) -> Result[List[S]] {
    if i % 3 == 0 { return Err("x") }
    return Ok(push(xs, S { id: i, kids: [] }))
}
fn tr(xs: List[S], i: Int) -> Result[List[S]] {
    let ys = rq(xs, i)?
    return rq(push(ys, S { id: 5, kids: xs }), i + 1)
}
fn both(xs: List[S], ys: List[S]) -> Int { return len(xs) + len(ys) }
fn loopy(xs: List[S], n: Int) -> List[S] {
    var r = xs
    var i = 0
    while i < n {
        r = ps(r, S { id: i, kids: xs })
        i = i + 1
    }
    return r
}
fn addl(xs: List[S]) -> List[S] { return push(xs, S { id: len(xs), kids: [] }) }
fn addi(xs: List[S]) -> List[S] {
    if len(xs) == 0 { return push(xs, S { id: 0, kids: [] }) }
    return push(xs, S { id: xs[len(xs) - 1].id + 1, kids: xs[0].kids })
}
fn bumpk(xs: List[S], i: Int) -> List[S] {
    if len(xs) == 0 { return xs }
    let j = i % len(xs)
    return set(xs, j, S { id: xs[j].id + 1, kids: xs[j].kids })
}
fn pr2(e: S, ys: List[S]) -> List[S] { return push(ys, e) }
fn swp(xs: List[S], v: S) -> List[S] {
    if len(xs) == 0 { return xs }
    return pr2(xs[0], set(xs, 0, v))
}
fn lenp(ys: List[S], n: Int) -> Int { return len(ys) * 1000 + n }
fn aft(xs: List[S]) -> Int { return lenp(push(xs, S { id: 1, kids: [] }), len(xs)) }
fn cnt(xs: List[S]) -> Int { return len(xs) }
fn idxu(xs: List[S]) -> Int {
    if len(xs) == 0 { return 0 }
    return xs[cnt(xs) % len(xs)].id
}
fn mlen(m: Map[Int, List[S]], xs: List[S]) -> Map[Int, List[S]] { return put(m, len(m), xs) }
fn put2(o: Maybe[List[S]], m: Map[Int, List[S]]) -> Map[Int, List[S]] {
    match o {
        Some(l) => { return put(m, 100 + len(l), l) }
        None => { return m }
    }
}
fn mg2(m: Map[Int, List[S]], k: Int) -> Map[Int, List[S]] { return put2(get(m, k), put(m, k, [])) }
fn mhas(m: Map[Int, List[S]], k: Int) -> Map[Int, List[S]] {
    if has(m, k) { return remove(m, k + len(m) % 2) }
    return put(m, k, [])
}
fn rl(xs: List[S], n: Int) -> List[S] {
    if n == 0 { return xs }
    return rl(push(xs, S { id: len(xs), kids: xs[len(xs) - 1].kids }), n - 1)
}
fn gl(xs: List[S], i: Int) -> List[S] {
    match get(xs, i) {
        Some(q) => { return push(xs, q) }
        None => { return xs }
    }
}
fn gl2(xs: List[S], i: Int) -> List[S] {
    if len(xs) == 0 { return xs }
    return glm(get(xs, i), set(xs, 0, S { id: 9, kids: [] }))
}
fn glm(o: Maybe[S], ys: List[S]) -> List[S] {
    match o {
        Some(q) => { return push(ys, q) }
        None => { return ys }
    }
}
'''

V = ["a", "b", "c"]


def program(seed, steps=25):
    R = random.Random(seed)
    L = []
    snaps = []
    n = [0]

    def u():
        n[0] += 1
        return n[0]

    def v():
        return R.choice(V)

    def K():
        return str(R.randint(0, 9))

    def guard(s, x="a"):
        return f"if len({x}) < 60 {{ {s} }}"

    for _ in range(steps):
        x, y, z = v(), v(), v()
        r = R.randint(0, 30) if R.random() < 0.6 else R.randint(31, 44)
        if r == 0:
            L.append(f"{x} = ps({x}, S {{ id: {K()}, kids: {y} }})")
        elif r == 1:
            L.append(f"{x} = ps({y}, S {{ id: {K()}, kids: {x} }})")
        elif r == 2:
            t = f"t{u()}"
            L.append(f"let {t} = push({x}, S {{ id: {K()}, kids: {z} }})")
            L.append(f"{y} = {t}")
        elif r == 3:
            L.append(guard(f"{x} = ps2({y}, {z})", y))
        elif r == 4:
            L.append(f"{x} = st({x}, {K()}, S {{ id: {K()}, kids: {y} }})")
        elif r == 5:
            L.append(guard(f"{x} = rec({y}, {R.randint(0, 3)})", y))
        elif r == 6:
            L.append(guard(f"{x} = rec2({y}, {R.randint(0, 4)})", y))
        elif r == 7:
            L.append(f"{x} = keep({y}, {z})")
        elif r == 8:
            L.append(f"m = mput(m, {K()}, {x})")
        elif r == 9:
            L.append(f"m = mself(m, {K()})")
        elif r == 10:
            b = f"l{u()}"
            L.append(f"match get(m, {K()}) {{\n        Some({b}) => {{ {x} = push({b}, S {{ id: 1, kids: {b} }}) }}\n"
                     f"        None => {{ {x} = ps({x}, S {{ id: 2, kids: {y} }}) }}\n    }}")
        elif r == 11:
            b = f"l{u()}"
            L.append(f"match tq({x}, {K()}) {{\n        Some({b}) => {{ {y} = {b} }}\n        None => {{ {y} = same({y}) }}\n    }}")
        elif r == 12:
            b, e = f"l{u()}", f"e{u()}"
            L.append(f"match tr({x}, {K()}) {{\n        Ok({b}) => {{ {y} = {b} }}\n        Err({e}) => {{ print({e}) }}\n    }}")
        elif r == 13:
            L.append(guard(f"{x} = fold({y}, {x}, fn(acc: List[S], q: S) -> List[S] {{ return push(acc, S {{ id: q.id + 1, kids: acc }}) }})", y))
        elif r == 14:
            L.append(guard(f"{x} = fold({y}, {z}, fn(acc: List[S], q: S) -> List[S] {{ return ps(acc, q) }})", y))
        elif r == 15:
            s = f"s{u()}"
            L.append(f"let {s} = {y}")
            snaps.append(s)
            L.append(f"{x} = map({x}, fn(q: S) -> S {{ return S {{ id: q.id * 2 % 97, kids: {s} }} }})")
        elif r == 16:
            L.append(f"{x} = filter({y}, fn(q: S) -> Bool {{ return q.id % 2 == 0 }})")
        elif r == 17:
            i = f"i{u()}"
            L.append(f"var {i} = 0")
            L.append(f"while {i} < 3 {{\n        {x} = ps({x}, S {{ id: {i}, kids: {y} }})\n        {y} = push({y}, S {{ id: {i}, kids: {x} }})\n        {i} = {i} + 1\n    }}")
        elif r == 18:
            e = f"e{u()}"
            L.append(guard(f"for {e} in {y} {{ {z} = ps({x}, {e}) }}", y))
        elif r == 19:
            s = f"s{u()}"
            L.append(f"let {s} = {x}")
            snaps.append(s)
        elif r == 20:
            L.append(f"{x} = {x}")
        elif r == 21:
            L.append(f"{x} = {y}")
        elif r == 22:
            L.append(f"print(both({x}, {x}), both({x}, {y}))")
        elif r == 23:
            L.append(f"{x} = push({x}, S {{ id: {K()}, kids: {x} }})")
        elif r == 24:
            L.append(f"if len({x}) > 3 {{ {x} = [] }} else {{ {y} = ps({y}, S {{ id: 4, kids: {x} }}) }}")
        elif r == 25:
            L.append(guard(f"{x} = loopy({y}, {R.randint(0, 3)})", y))
        elif r == 26:
            s, w = f"s{u()}", f"w{u()}"
            L.append(f"let {w} = {y}")
            L.append(f"let {s} = fn(q: Int) -> List[S] {{ return push({w}, S {{ id: q, kids: {w} }}) }}")
            L.append(f"{x} = {s}(len({x}))")
            snaps.append(w)
        elif r == 27:
            L.append(f"{x} = sort_by({x}, fn(p: S, q: S) -> Bool {{ return p.id < q.id }})")
        elif r == 28:
            L.append(f"{x} = set({x}, 0, S {{ id: 3, kids: {x} }})" if R.random() < 0.5 else
                     f"if len({x}) > 0 {{ {x} = set({x}, 0, S {{ id: 3, kids: {x} }}) }}")
        elif r == 29:
            L.append(f"m = put(m, {K()}, {x})")
        elif r == 31:
            L.append(guard(f"{x} = addl({y})", y))
        elif r == 32:
            L.append(guard(f"{x} = addi({x})", x))
        elif r == 33:
            L.append(f"{x} = bumpk({x}, {K()})")
        elif r == 34:
            L.append(f"{x} = swp({x}, S {{ id: {K()}, kids: {y} }})")
        elif r == 35:
            L.append(f"print(aft({x}), idxu({x}), cnt({x}))")
        elif r == 36:
            L.append(f"m = mlen(m, {x})")
        elif r == 37:
            L.append(f"m = mg2(m, {K()})")
        elif r == 38:
            L.append(f"m = mhas(m, {K()})")
        elif r == 39:
            L.append(guard(f"if len({y}) > 0 {{ {x} = rl({y}, {R.randint(0, 4)}) }}", y))
        elif r == 40:
            L.append(f"{x} = gl({x}, {K()})" if R.random() < 0.5 else f"{x} = gl2({x}, {K()})")
        elif r == 41:
            L.append(guard(f"{x} = fold({y}, {x}, fn(acc: List[S], q: S) -> List[S] {{ return push(acc, S {{ id: len(acc) + q.id, kids: q.kids }}) }})", y))
        elif r == 42:
            L.append(guard(f"{x} = ps({x}, S {{ id: len({x}) + len({y}), kids: {y} }})", x))
        elif r == 43:
            L.append(f"if len({x}) > 0 {{ {x} = push({x}, {x}[len({x}) - 1]) }}")
        elif r == 44:
            L.append(f"if len({x}) > 0 {{ {y} = ps({x}, S {{ id: {x}[0].id, kids: {x} }}) }}")
        else:
            L.append(f"print(fp(a), fp(b), fp(c), fpm(m))")
    # la primera variante de r == 28 puede fallar con lista vacía: se protege siempre
    L = [s if not s.startswith(tuple(f"{q} = set({q}, 0" for q in V)) else f"if len({s[0]}) > 0 {{ {s} }}" for s in L]
    body = "\n    ".join(L)
    tail = "\n    ".join([f"print(fp(a), fp(b), fp(c), fpm(m))"] + [f"print(fp({s}))" for s in snaps])
    return (HEAD + "fn main() {\n    var a: List[S] = []\n    var b: List[S] = []\n    var c: List[S] = []\n"
            "    var m: Map[Int, List[S]] = {}\n    " + body + "\n    " + tail + "\n}\n")


def run(cmd, timeout=180):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def main(argv):
    a, b = int(argv[1]), int(argv[2])
    steps = int(argv[3]) if len(argv) > 3 and not argv[3].startswith("--") else 25
    opt = {argv[i]: argv[i + 1] for i in range(len(argv) - 1) if argv[i] in ("--ref", "--tenaxo", "--dir")}
    san = ["--sanitize"] if "--sanitize" in argv else []
    tenaxo = opt.get("--tenaxo", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tenaxo.py"))
    ref, d = opt["--ref"], opt.get("--dir", "/tmp/tenaxo-mover")
    os.makedirs(d, exist_ok=True)
    from concurrent.futures import ThreadPoolExecutor

    def one(seed):
        f = os.path.join(d, f"m{seed}.tnax")
        open(f, "w").write(program(seed, steps))
        rr, ro, re_ = run(["python3", ref, "run", f, "--mem-limit=512"])
        if rr in (1, 3):
            return seed, "COMPILA-REF", rr, re_[:300]
        ra, oa, ea = run(["python3", tenaxo, "run", f, "--mem-limit=512", *san])
        if (ra, oa) != (rr, ro):
            return seed, "DIF", (rr, ra), (ro[-200:], oa[-200:], ea[-300:])
        return seed, "OK", rr, ""

    with ThreadPoolExecutor(3) as ex:
        res = list(ex.map(one, range(a, b)))
    from collections import Counter
    print(Counter(r[1] for r in res), "códigos:", Counter(r[2] for r in res if r[1] == "OK"))
    bad = [r for r in res if r[1] != "OK"]
    for r in bad:
        print(r)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
