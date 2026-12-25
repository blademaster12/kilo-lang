#!/usr/bin/env python3
"""Rejilla de la relación pure fn / fn (M1 de la auditoría global) con un oráculo independiente del compilador.

Uso: pure_grid.py [--tenaxo RUTA] [--sin-gcc]
Para cada forma de tipo con funciones dentro (fn, List/Maybe/Result/Map de fn, fn como parámetro, como retorno, parámetro de un parámetro...)
y cada par (tipo del valor, tipo esperado) que solo difiere en dónde pone `pure`, se comprueba en cada CONTEXTO del lenguaje si el
compilador acepta. Oráculo: por POLARIDAD, sin recursión sobre la relación: se numeran los `pure` del tipo; en posición positiva
(fuera de parámetros, o dentro de un número par de ellos) el valor debe ser puro si lo esperado lo es; en negativa, al revés.
Los programas aceptados se juntan y se compilan con gcc (ningún K901). Última línea: «pureza: N casos, F fallos»."""
import importlib.util, itertools, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
F = "f"         # hoja: una función Int -> Int con marca de pureza
# forma: ("fn", [parámetros], retorno) | ("List"|"Maybe"|"Result"|"Map", forma) | "Int"
f0 = ("fn", ["Int"], "Int")
SHAPES = [f0, ("List", f0), ("Maybe", f0), ("Result", f0), ("Map", f0), ("fn", [f0], "Int"), ("fn", ["Int"], f0), ("fn", [f0], f0),
          ("List", ("fn", [f0], "Int")), ("fn", [("List", f0)], "Int"), ("fn", [("fn", [f0], "Int")], "Int"), ("fn", ["Int"], ("fn", [f0], "Int"))]


def slots(sh, pol=1):
    """Polaridad de cada marca de pureza, en preorden."""
    if sh == "Int":
        return []
    if sh[0] == "fn":
        return [pol] + [x for p in sh[1] for x in slots(p, -pol)] + slots(sh[2], pol)
    return slots(sh[1], pol)


def text(sh, marks):
    if sh == "Int":
        return "Int"
    if sh[0] == "fn":
        m = "pure " if next(marks) else ""
        ps = ", ".join([text(p, marks) for p in sh[1]])
        return f"{m}fn({ps}) -> {text(sh[2], marks)}"
    return f"Map[Int, {text(sh[1], marks)}]" if sh[0] == "Map" else f"{sh[0]}[{text(sh[1], marks)}]"


# contexto: (nombre, declaraciones, cuerpo de `fn t(g: G)`, ¿qué se espera?) — «sub»: G sirve como W; «rev»: W sirve como G; «sí»: siempre
# @ = sufijo único del caso; G, W: los tipos; TOP: el tipo común más general
CTX = [
    ("let", "", "let x: W = g", "sub"),
    ("asignación", "", "var x: W = w\n    x = g", "sub"),
    ("argumento", "fn a@(x: W) -> Int { return 1 }\n", "let n = a@(g)", "sub"),
    ("retorno", "fn r@(g: G) -> W { return g }\n", "", "sub"),
    ("retorno en rama", "fn r@(g: G, w: W, b: Bool) -> W {\n    if b { return w } else { return g }\n}\n", "", "sub"),
    ("retorno en match", "fn r@(g: G, w: W, m: Maybe[Int]) -> W {\n    match m {\n        Some(n) => { return w }\n        None => { return g }\n    }\n}\n", "", "sub"),
    ("asignación en rama", "", "var x: W = w\n    if b { x = w } else { x = g }", "sub"),
    ("campo", "struct S@ { c: W }\n", "let s = S@ { c: g }", "sub"),
    ("lista", "", "let x: List[W] = [w, g]", "sub"),
    ("valor de Map", "", "let x: Map[Int, W] = {1: w, 2: g}", "sub"),
    ("enum", "enum E@ { V@(Int, W) }\n", "let x = V@(1, g)", "sub"),
    ("Some", "", "let x: Maybe[W] = Some(g)", "sub"),
    ("Ok", "", "let x: Result[W] = Ok(g)", "sub"),
    ("push", "", "let xs: List[W] = [w]\n    let y = push(xs, g)", "sub"),
    ("set", "", "let xs: List[W] = [w]\n    let y = set(xs, 0, g)", "sub"),
    ("put", "", "let xs: Map[Int, W] = {1: w}\n    let y = put(xs, 0, g)", "sub"),
    ("valor de tipo función", "", "let n = k(g)", "sub"),
    ("lambda: argumento", "", "let l = fn(x: W) -> Int { return 1 }\n    let n = l(g)", "sub"),
    ("lambda: retorno", "", "let l = fn() -> W { return g }", "sub"),
    ("lambda: captura", "", "let l = fn() -> Int {\n        let x: W = g\n        return 1\n    }", "sub"),
    ("for", "", "for x in [g] {\n        let y: W = x\n    }", "sub"),
    ("campo leído", "struct S@ { c: G }\n", "let s = S@ { c: g }\n    let y: W = s.c", "sub"),
    ("?", "fn q@(g: Maybe[G]) -> Maybe[Int] {\n    let x: W = g?\n    return Some(1)\n}\n", "", "sub"),
    ("genérica: valor y función", "fn ap@[T](x: T, h: fn(T) -> Int) -> Int { return h(x) }\n", "let n = ap@(g, k)", "sub"),
    ("genérica: función y valor", "fn ap@[T](h: fn(T) -> Int, x: T) -> Int { return h(x) }\n", "let n = ap@(k, g)", "sub"),
    ("genérica: lista y función", "fn ap@[T](x: List[T], h: fn(T) -> Int) -> Int { return h(x[0]) }\n", "let n = ap@([g], k)", "sub"),
    ("genérica: resultado", "fn id@[T](x: T) -> T { return x }\n", "let y: W = id@(g)", "sub"),
    ("genérica: tres apariciones", "fn ap@[T](x: T, y: T, h: fn(T) -> Int) -> Int { return h(x) + h(y) }\n", "let n = ap@(w, g, k)", "sub"),
    ("genérica: parámetro de parámetro", "fn ap@[T](h: fn(fn(T) -> Int) -> Int, j: fn(T) -> Int) -> Int { return h(j) }\n", "let n = ap@(kk, k)", "sub"),
    ("genérica como valor", "fn id@[T](x: T) -> T { return x }\n", "let l: fn(G) -> W = id@", "sub"),
    ("genérica: común, a W", "fn dos@[T](x: T, y: T) -> List[T] { return [x, y] }\n", "let y: List[W] = dos@(g, w)", "sub"),
    ("genérica: común, a G", "fn dos@[T](x: T, y: T) -> List[T] { return [x, y] }\n", "let y: List[G] = dos@(g, w)", "rev"),
    ("genérica: común, a TOP", "fn dos@[T](x: T, y: T) -> List[T] { return [x, y] }\n", "let y: List[TOP] = dos@(g, w)", "sí"),
    ("lista sin anotar, a W", "", "let xs = [g, w]\n    let y: List[W] = xs", "sub"),
    ("lista sin anotar, a TOP", "", "let xs = [g, w]\n    let y: List[TOP] = xs", "sí"),
    ("Map sin anotar, a W", "", "let xs = {1: g, 2: w}\n    let y: Map[Int, W] = xs", "sub"),
    ("Map sin anotar, a TOP", "", "let xs = {1: w, 2: g}\n    let y: Map[Int, TOP] = xs", "sí"),
    ("map con nombre", "fn a@(x: W) -> Int { return 1 }\n", "let n = map([g], a@)", "sub"),
    ("map con lambda", "", "let n = map([g], fn(x: W) -> Int { return 1 })", "sub"),
    ("filter", "", "let n = filter([g], fn(x: W) -> Bool { return true })", "sub"),
    ("sort_by", "", "let n = sort_by([g], fn(x: G, y: W) -> Bool { return true })", "sub"),
    ("fold: elemento", "", "let n = fold([g], 0, fn(a: Int, y: W) -> Int { return a })", "sub"),
    ("fold: inicial", "", "let n = fold([1], g, fn(a: W, y: Int) -> G { return g })", "sub"),
    ("fold: retorno", "", "let n = fold([1], w, fn(a: W, y: Int) -> G { return g })", "sub"),
    ("módulo: argumento", "M:pub fn a@(x: W) -> Int { return 1 }\n", "let n = m.a@(g)", "sub"),
    ("módulo: campo", "M:pub struct S@ { c: W }\n", "let s = m.S@ { c: g }", "sub"),
    ("módulo: enum", "M:pub enum E@ { V@(W) }\n", "let s = m.V@(g)", "sub"),
    ("módulo: genérica", "M:pub fn ap@[T](x: T, h: fn(T) -> Int) -> Int { return h(x) }\n", "let n = m.ap@(g, k)", "sub"),
    ("módulo: retorno", "M:pub fn a@(x: G) -> G { return x }\n", "let y: W = m.a@(g)", "sub"),
]


def main(argv):
    tenaxo = argv[argv.index("--tenaxo") + 1] if "--tenaxo" in argv else os.path.join(ROOT, "tenaxo.py")
    sp = importlib.util.spec_from_file_location("tenaxo_grid", tenaxo)
    K = importlib.util.module_from_spec(sp)
    sys.dont_write_bytecode = True
    sp.loader.exec_module(K)
    sys.setrecursionlimit(20000)
    tmp = tempfile.mkdtemp(prefix="tenaxo-pure-")
    n = fails = 0
    good = {False: ["", ""], True: ["", ""]}

    def program(decl, body, G, W, TOP, i):
        mod = decl.startswith("M:")
        txt = lambda s: "".join({"G": G, "W": W}.get(w, w) for w in __import__("re").split(r"\b(G|W)\b", s.replace("TOP", TOP))).replace("@", str(i))
        d = txt(decl[2:] if mod else decl)
        fn = f"fn t{i}(g: {G}, w: {W}, k: fn({W}) -> Int, kk: fn(fn({G}) -> Int) -> Int, b: Bool) {{\n    {txt(body)}\n}}\n"
        return mod, (fn if mod else d + fn), (d if mod else "")

    main_p, mod_p = os.path.join(tmp, "main.tnax"), os.path.join(tmp, "m.tnax")
    for sh in SHAPES:
        pol = slots(sh)
        top = text(sh, iter([p < 0 for p in pol]))
        for mg in itertools.product((False, True), repeat=len(pol)):
            for mw in itertools.product((False, True), repeat=len(pol)):
                G, W = text(sh, iter(mg)), text(sh, iter(mw))
                sub = all((a or not b) if p > 0 else (b or not a) for a, b, p in zip(mg, mw, pol))
                rev = all((b or not a) if p > 0 else (a or not b) for a, b, p in zip(mg, mw, pol))
                for name, decl, body, exp in CTX:
                    want = {"sub": sub, "rev": rev, "sí": True}[exp]
                    n += 1
                    mod, m_src, x_src = program(decl, body, G, W, top, n)
                    src = ('import "m.tnax"\n' if mod else "") + m_src + "fn main() { }\n"
                    if mod:
                        with open(mod_p, "w") as fh:
                            fh.write(x_src)
                    try:
                        K.compile_src(src.encode(), main_p)
                        got = True
                    except K.TenaxoError as e:
                        got = False
                        if e.code not in ("K042", "K046", "K048", "K052", "K054", "K060"):
                            got = f"{e.code}: {e.msg}"
                    except Exception as e:
                        got = f"{type(e).__name__}: {e}"
                    if got != want:
                        fails += 1
                        if fails <= 25:
                            print(f"FALLO {name}: valor {G}, se espera {W}: {'acepta' if got is True else 'rechaza' if got is False else got}")
                    elif got and n % 11 == 0:
                        good[mod][0] += m_src
                        good[mod][1] += x_src
    if "--sin-gcc" not in argv:
        for mod, (a, b) in good.items():
            with open(main_p, "w") as fh:
                fh.write(('import "m.tnax"\n' if mod else "") + a + "fn main() { print(1) }\n")
            with open(mod_p, "w") as fh:
                fh.write(b)
            r = subprocess.run([sys.executable, tenaxo, "run", main_p], capture_output=True)
            if r.returncode or r.stdout != b"1\n":
                fails += 1
                print("FALLO gcc:", r.returncode, r.stderr.decode()[:400])
    subprocess.run(["rm", "-rf", tmp])
    print(f"pureza: {n} casos, {fails} fallos")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
