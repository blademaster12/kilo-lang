#!/usr/bin/env python3
"""Rejilla de deducción de tipos dentro y fuera de una genérica (M1 y m3 de la auditoría r5), con un oráculo independiente del compilador.

Uso: generic_grid.py [--tenaxo RUTA] [--n LLAMADAS] [--semilla S] [--sin-gcc]
Cada caso es un cuerpo escrito dos veces: con un tipo concreto (`struct A`) y dentro de una genérica (`fn g[T]`), sin llamarla. Los
parámetros de tipo de las funciones llamadas se llaman igual que los del llamante (T, U). Se exige:
  1. la genérica se acepta o se rechaza igual que la concreta;
  2. lo que no tiene solución por unificación, o deja un tipo sin decidir, se rechaza;
  3. lo que la tiene se acepta, salvo si depende de una función genérica por su nombre cuyos PARÁMETROS nada decide (lo único que
     Tenaxo no deduce: no va del resultado a los parámetros), que tiene que ser un K071;
  4. los aceptados compilan con gcc y se ejecutan.
Última línea: «genéricas: N casos (A aceptados, R sin deducir), F fallos»."""
import importlib.util, itertools, os, random, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
A, INT = ("A",), ("Int",)       # tipos: (constructor, hijos...); variables: enteros
L, M, R, D = (lambda k: (lambda t: (k, t)))("List"), (lambda t: ("Maybe", t)), (lambda t: ("Result", t)), (lambda t: ("Map", t))
F1, F2 = (lambda a, r: ("fn", a, r)), (lambda a, b, r: ("fn", a, b, r))


def text(t, names, a):
    if isinstance(t, int):
        return names[t]
    if t[0] == "A":
        return a
    if t[0] == "Map":
        return f"Map[Int, {text(t[1], names, a)}]"
    if t[0] == "fn":
        return f"fn({', '.join(text(x, names, a) for x in t[1:-1])}) -> {text(t[-1], names, a)}"
    return t[0] + (f"[{text(t[1], names, a)}]" if len(t) > 1 else "")


# expresiones: (texto, tipo; las variables son suyas, ¿lleva una genérica por su nombre?)
CLOSED = [("x", A), ("xs", L(A)), ("m", M(A)), ("r", R(A)), ("k", D(A)), ("f", F1(A, A)), ("1", INT), ("[1]", L(INT)), ("[x]", L(A)), ("Some(x)", M(A)), ("Ok(x)", R(A)),
          ("[xs]", L(L(A))), ("[None, m]", L(M(A))), ("Some(Some(x))", M(M(A))), ("{1: x}", D(A)), ("fn(q: A) -> Maybe[A] { return Some(q) }", F1(A, M(A))),
          ("fn(q: Int) -> A { return x }", F1(INT, A)), ("id(x)", A), ("wrap(x)", M(A)), ("[id, f]", L(F1(A, A)))]
OPEN = [("None", M(0)), ("[]", L(0)), ("{}", D(0)), ('Err("e")', R(0)), ("[None]", L(M(0))), ("[[], []]", L(L(0))), ("Some(None)", M(M(0))), ("Some([])", M(L(0))), ("Ok(None)", R(M(0))),
        ("{1: None}", D(M(0))), ("[Err(\"e\")]", L(R(0)))]
NAMED = [("id", F1(0, 0)), ("wrap", F1(0, M(0))), ("una", F2(0, 1, 0)), ("[id]", L(F1(0, 0))), ("Some(wrap)", M(F1(0, M(0)))), ("{1: id}", D(F1(0, 0))), ("[None, Some(id)]", L(M(F1(0, 0)))),
         ("Ok([wrap, wrap])", R(L(F1(0, M(0)))))]
EXPRS = [(*e, 0) for e in CLOSED + OPEN] + [(*e, 1) for e in NAMED]
PARAMS = [0, 1, L(0), L(1), M(0), M(1), R(0), R(1), D(0), F1(0, 0), F1(0, 1), F1(1, 0), F2(0, 0, 0), F2(0, 1, 0), F1(0, M(1)), L(L(0)), L(M(0)), M(M(0)), L(F1(0, 1)), M(F1(0, 1)), D(F1(0, 0)), D(M(1)),
          R(L(F1(0, 1))), INT]
WANTS = [A, L(A), M(A), R(A), D(A), F1(A, A), F1(A, M(A)), F2(A, INT, A), L(M(A)), L(L(A)), M(M(A)), M(L(A)), R(M(A)), D(M(A)), L(R(A)), L(F1(A, A)), M(F1(A, M(A))), D(F1(A, A)), L(M(F1(A, A))),
         R(L(F1(A, M(A)))), INT, L(INT), M(INT)]


def walk(t, s):
    while isinstance(t, int) and t in s:
        t = s[t]
    return t


def unify(a, b, s):
    a, b = walk(a, s), walk(b, s)
    if a == b:
        return True
    if isinstance(a, int):
        if occurs(a, b, s):
            return False
        s[a] = b
        return True
    if isinstance(b, int):
        return unify(b, a, s)
    return a[0] == b[0] and len(a) == len(b) and all(unify(x, y, s) for x, y in zip(a[1:], b[1:]))


def occurs(v, t, s):
    t = walk(t, s)
    return t == v if isinstance(t, int) else any(occurs(v, x, s) for x in t[1:])


def ground(t, s):
    t = walk(t, s)
    return False if isinstance(t, int) else all(ground(x, s) for x in t[1:])


def full(t, s):
    t = walk(t, s)
    return (t[0], *(full(x, s) for x in t[1:]))


def fresh(t, base):
    return t + base if isinstance(t, int) else (t[0], *(fresh(x, base) for x in t[1:]))


def variables(t):
    return {t} if isinstance(t, int) else {v for x in t[1:] for v in variables(x)}


HEAD = ("struct A { a: Int }\nfn id[T](x: T) -> T { return x }\nfn wrap[T](x: T) -> Maybe[T] { return Some(x) }\nfn una[T, U](x: T, y: U) -> T { return x }\n"
        "fn dos[T](x: T, y: T) -> List[T] { return [x, y] }\n")
CTX = [("let", "let z: W = E"), ("asignación", "var z: W = w\n    z = E"), ("lista", "let z = [w, E]"), ("lista al revés", "let z = [E, w]"), ("push", "let z = push([w], E)"), ("set", "let z = set([w], 0, E)"),
       ("put", "let z = put({1: w}, 2, E)"), ("Map", "let z = {1: E, 2: w}"), ("Some", "let z: Maybe[W] = Some(E)"), ("Ok", "let z: Result[W] = Ok(E)"), ("lambda", "let l = fn(q: W) -> Int { return 1 }\n    let z = l(E)"),
       ("retorno de lambda", "let l = fn() -> W { return E }"), ("genérica", "let z = dos(w, E)"), ("genérica al revés", "let z = dos(E, w)"), ("genérica de lista", "let z = dos([E], [w])"),
       ("en if", "var z: W = w\n    if b { z = E } else { z = w }"), ("en match", "var z: W = w\n    match m {\n        Some(h) => { z = E }\n        None => { z = E }\n    }"), ("fold", "let z = fold([1], w, fn(c: W, h: Int) -> W { return E })"),
       ("retorno", "RET")]


def program(decls, body, w, gen):
    """El mismo cuerpo, con T o con A."""
    ps = "x: A, xs: List[A], m: Maybe[A], r: Result[A], k: Map[Int, A], f: fn(A) -> A, b: Bool" + (f", w: {text(w[0], (), 'A')}" if w else "")
    rt = text(w[0], (), "A") if body == "RET" else "Int"
    if body == "RET":
        body = f"return {w[1]}"
    else:
        body = (re.sub(r"\bE\b", lambda _: w[1], re.sub(r"\bW\b", text(w[0], (), "A"), body)) if w else body) + "\n    return 1"
    src = f"({ps}) -> {rt} {{\n    {body}\n}}\n"
    return decls + "fn @g" + ("[T]" + re.sub(r"\bA\b", "T", src) if gen else src)


def main():
    av = sys.argv
    path = av[av.index("--tenaxo") + 1] if "--tenaxo" in av else os.path.join(ROOT, "tenaxo.py")
    n = int(av[av.index("--n") + 1]) if "--n" in av else 3000
    rnd = random.Random(int(av[av.index("--semilla") + 1]) if "--semilla" in av else 1)
    spec = importlib.util.spec_from_file_location("tenaxo_mod", path)
    tenaxo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tenaxo)
    sys.setrecursionlimit(20000)

    def verdict(src):
        try:
            tenaxo.compile_src((HEAD + src.replace("@", "") + "fn main() { }\n").encode())
        except tenaxo.TenaxoError as e:
            return e.code
        return "OK"
    cases = []          # (nombre, declaraciones, cuerpo, (tipo esperado, expresión) | None, ¿solución?, ¿lleva genérica por su nombre?)
    for (cn, body), (e, t, g), w in itertools.product(CTX, EXPRS, WANTS):
        s = {}
        if not unify(t, w, s) and rnd.random() > 0.15:
            continue                # de los que no encajan basta una muestra
        s = {}
        cases.append((f"{cn}: {e} como {text(w, (), 'T')}", "", body, (w, e), unify(t, w, s) and ground(t, s), g))
    for _ in range(n):
        k = rnd.choice((2, 2, 3))
        while True:
            ps = [rnd.choice(PARAMS) for _ in range(k)]
            vs = sorted(set().union(*map(variables, ps)))
            if vs == list(range(len(vs))) and vs:
                break
        for tries in range(30):     # casi siempre, argumentos que encajan; si no salen, los que haya
            es = [rnd.choice(EXPRS) for _ in range(k)]
            s, good = {}, True
            for i, (p, (_, t, _)) in enumerate(zip(ps, es)):
                good = unify(p, fresh(t, 10 * (i + 1)), s) and good
            if good or rnd.random() < 0.05:
                break
        names = ["T", "U"][:len(vs)]
        good = good and all(ground(v, s) for v in vs) and all(ground(fresh(t, 10 * (i + 1)), s) for i, (_, t, _) in enumerate(es))
        sig = ", ".join(f"a{i}: {text(p, names, '?')}" for i, p in enumerate(ps))
        rv = rnd.choice(vs)
        decl = f"fn @c[{', '.join(names)}]({sig}) -> List[{names[rv]}] {{ return [] }}\n"
        call = f"@c({', '.join(e for e, _, _ in es)})"
        if good:        # el resultado es de ese tipo, y de ningún otro
            rt = ("List", full(rv, s))
            cases.append((f"{sig} <- {call}", decl, f"let z: {text(rt, (), 'A')} = {call}", None, True, any(g for _, _, g in es)))
            if rnd.random() < 0.2:
                cases.append((f"{sig} <- {call} (otro tipo)", decl, f"let z: List[{text(rt, (), 'A')}] = {call}", None, False, 0))
        else:
            cases.append((f"{sig} <- {call}", decl, f"let z = {call}", None, False, any(g for _, _, g in es)))
    bad, acc, undeduced, good_src = 0, 0, 0, []
    for i, (name, decl, body, w, good, named) in enumerate(cases):
        con, gen = verdict(program(decl, body, w, False)), verdict(program(decl, body, w, True))
        why = None
        if con != gen:
            why = f"concreta {con}, genérica {gen}"
        elif con == "OK" and not good:
            why = "aceptado y no encaja"
        elif con != "OK" and good and not (named and con == "K071"):
            why = f"encaja y da {con}"
        if why:
            bad += 1
            if bad <= 15:
                print(f"FALLO {name}: {why}")
        elif con == "OK":
            acc += 1
            good_src.append((program(decl, body, w, True).replace("@", f"n{i}_"), f"n{i}", w and text(w[0], (), "List[Text]")))
        elif good:
            undeduced += 1
    if "--sin-gcc" not in av:
        for j in range(0, len(good_src), 400):      # se llaman con T = List[Text] y se ejecutan
            part = good_src[j:j + 400]
            calls, uses = "", ""
            for _, nm, wt in part:
                call = f'print({nm}_g(["a"], [["a"]], Some(["a"]), Ok(["a"]), {{1: ["a"]}}, fn(x: List[Text]) -> List[Text] {{ return x }}, true'
                calls += f"    {nm}_use()\n"
                uses += f"fn {nm}_use() {{\n    " + (f"let ws: List[{wt}] = []\n    for w in ws {{ {call}, w)) }}" if wt else call + "))") + "\n}\n"
            with tempfile.TemporaryDirectory() as d:
                f = os.path.join(d, "a.tnax")
                with open(f, "w") as fh:
                    fh.write(HEAD + "".join(x for x, _, _ in part) + uses + "fn main() {\n" + calls + "}\n")
                r = subprocess.run([sys.executable, path, "run", f], capture_output=True, text=True)
            if r.returncode or r.stderr:
                bad += 1
                print(f"FALLO gcc/ejecución (lote {j // 400}): {r.returncode} {r.stderr[-600:]}")
    print(f"genéricas: {len(cases)} casos ({acc} aceptados, {undeduced} sin deducir), {bad} fallos")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
