#!/usr/bin/env python3
"""Rejilla de comentarios para `tenaxo fmt`: un comentario (o dos) en cada hueco entre piezas donde el lenguaje admite un salto de línea,
en programas que combinan lambdas de varias líneas y contenedores partidos con todas las instrucciones y formas de expresión.

  fmt_grid.py [--tenaxo RUTA] [--pares N] [--semilla S] [--ancho] [--ver [N]]

Falla si fmt da un error en un texto que el parser acepta (K910: AST, comentarios o idempotencia). Código 1 si hay algún fallo."""
import importlib.util, os, random, re, sys
from collections import Counter

LAM = "fn(a: Int) -> Int {\n return a\n }"
LAMI = "fn(a: Int) -> Int { return a }"
LAM2 = "fn(a: Int) -> Int {\n let k = a + g(1, fn(b: Int) -> Int {\n return b\n })\n\n return k\n }"
LAME = "fn(a: Int) {\n }"
EXPRS = [
    f"1 + g(0, {LAM})", f"g(0, {LAM}) + 1 + g(1, {LAM})", f"g(0, {LAMI}) * 2", f"1 + g(0, {LAM2})", f"g(1 + g(2, {LAM}), {LAM})",
    f"g(\n 1,\n {LAM}\n )", f"[1, g(0, {LAM}), 3]", f"[\n 1,\n g(0, {LAM})\n ]", f"{{1: g(0, {LAM}), 2: 3}}", f"P {{ x: 1 + g(0, {LAM}), f: {LAM} }}",
    f"({LAM})(1 + 2)", f"g(0, {LAM})[1 + 2]", f"g(0, {LAM}).x + 1", f"g(0, {LAM})? + 1", f"- g(0, {LAM}) - (1 + g(2, {LAM}))",
    f"h({LAME}) + [1, 2]", "g([\n 1, 2], {\n 1: 2}) + 1", f"a and g(0, {LAM}) and (b or g(1, {LAM}))", "1 + g(1, 2) + [3, 4]", LAM, LAM2,
    f"g(1, {LAM}, [\n 1 + 2, {LAM}])", '"x\\(g(1, 2))" + g(0, ' + LAM + ")", f"s[1 + g(0, {LAM})..2 + 3]",
]
STMTS = ["let v = @", "v = @", "return @", "h(@)", "if @ {\n h(1)\n }", "if a {\n h(1)\n } else if @ {\n h(2)\n } else {\n h(3)\n }",
         "while @ {\n h(1)\n }", "for i in 0..@ {\n h(i)\n }", "for x in @ {\n }", "match @ {\n Some(x) => { h(x) }\n None => { }\n }",
         "let q = 1 + g(0, fn(z: Int) -> Int {\n h(2)\n return @\n })", "if a {\n v = @\n }"]


def load(path):
    spec = importlib.util.spec_from_file_location("tenaxo_fmt_grid", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def gaps(m, text):
    """Posiciones (en el texto) justo detrás de cada pieza."""
    lines, pos, n = text.split("\n"), [], 0
    for ln in lines:
        pos.append(n)
        n += len(ln) + 1
    out = set()
    for tk in m.lex(text, 0, []):
        if tk.kind not in ("nl", "eof"):
            out.add(pos[tk.line - 1] + tk.col - 1 + len(tk.val))
    return sorted(out)


def main(a):
    opt = lambda n, v: a[a.index(n) + 1] if n in a else v
    m = load(opt("--tenaxo", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tenaxo.py")))
    npairs, R = int(opt("--pares", "4")), random.Random(int(opt("--semilla", "1")))
    cnt, fails = Counter(), []

    def one(text):
        try:
            m.fmt_parse(text)
        except m.TenaxoError:
            cnt["no se lee"] += 1
            return
        try:
            m.fmt_source(text.encode())
            cnt["ok"] += 1
        except m.TenaxoError as e:
            cnt["FALLO"] += 1
            fails.append((e.code + " " + e.msg, text))
    for st in STMTS:
        for ex in EXPRS:
            text = "fn main() {\n h(0)\n " + st.replace("@", ex) + "\n h(9)\n}\n"
            if "--ancho" in a:      # nombres largos: los contenedores también se parten por ancho
                text = re.sub(r"\bg\(", "g_" + "n" * 45 + "(", text)
            one(text)
            gs = [g for g in gaps(m, text) if g > len("fn main() {\n h(0)")]
            forms = {"final": " // c%d\n", "propio": "\n // c%d\n", "dos": " // c%d\n // d\n", "aire": "\n\n // c%d\n\n"}
            for g in gs:
                for f in forms.values():
                    one(text[:g] + f % 1 + text[g:])
            for _ in range(npairs * len(gs) // 4):
                g1, g2 = sorted(R.sample(gs, 2))
                f1, f2 = R.choice(list(forms.values())), R.choice(list(forms.values()))
                one(text[:g1] + f1 % 1 + text[g1:g2] + f2 % 2 + text[g2:])
    print("rejilla fmt:", dict(cnt), dict(Counter(f[0][:110] for f in fails)))
    if "--ver" in a:
        for w, t in sorted(fails, key=lambda f: len(f[1]))[:int(opt("--ver", "3"))]:
            print("-----", w)
            print(t)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
