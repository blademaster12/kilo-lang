#!/usr/bin/env python3
"""Diferencial «expresión con literales» / «la misma con variables» / modelo exacto en Python (B1 de la auditoría global).

Uso: fuzz_const.py SEMILLA N [--sanitize] [--tenaxo RUTA]
Cada expresión (Int, Dec, Bool; literales en los límites de Int64 y de Dec, unarios anidados, paréntesis, + - * / %, comparaciones,
and/or/not, round/int/dec/fmt_dec/text) se genera dos veces en el mismo programa: con sus literales escritos y con cada literal sustituido por
una variable leída en ejecución (parse_int/parse_dec: el generador no puede plegar nada). Se coloca en un contexto al azar
(argumento de print, let, return, elemento de lista, campo de struct, valor y clave de Map, valor de enum leído con match, argumento de
función, lambda, interpolación, condición de if, límite de for). Las dos formas se ejecutan en procesos separados y deben dar la misma salida, el
mismo código y el mismo mensaje (sin el número de línea), y los tres deben ser los del modelo.
Última línea: «constantes: N expresiones, D diferencias, A abortos, K901 k»; sale con 1 si D o k no son 0."""
import os, random, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
IMAX, IMIN = 2 ** 63 - 1, -2 ** 63
E = 10 ** 12
DMAX = 2 ** 127 - 1


class Abort(Exception):
    pass


def tdiv(a, b):
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q


def ic(v, op):
    if not IMIN <= v <= IMAX:
        raise Abort(f"desbordamiento en {op} (Int)")
    return v


def dc(v, op):
    if abs(v) > DMAX:
        raise Abort(f"desbordamiento en {op} (Dec)")
    return v


def rnd(a, p):
    if not 0 <= p <= 12:
        raise Abort("round(): los decimales deben estar entre 0 y 12")
    u = 10 ** (12 - p)
    q, r = divmod(abs(a), u)
    if 2 * r > u or (2 * r == u and q & 1):
        q += 1
    if q * u > DMAX:
        raise Abort("desbordamiento en round()")
    return -q * u if a < 0 else q * u


def show(t, v):
    if t == "Int":
        return str(v)
    if t == "Bool":
        return "true" if v else "false"
    s = str(abs(v) % E).rjust(12, "0").rstrip("0") or "0"
    return ("-" if v < 0 else "") + f"{abs(v) // E}.{s}"


def fmtdec(a, n):
    n = max(n, 0)
    k = min(n, 12)
    u = 10 ** (12 - k)
    q, r = divmod(abs(a), u)
    if 2 * r > u or (2 * r == u and q & 1):
        q += 1
    s = str(q).rjust(k + 1, "0")
    out = s[:len(s) - k] + ("." + s[len(s) - k:] if k else "")
    out += ("." if not k and n else "") + "0" * (n - k)
    return ("-" if a < 0 and q else "") + out


class G:
    INTS = [0, 1, 2, 3, 7, 10, 12, 13, 63, 64, 2 ** 31, 2 ** 32, 3037000499, 3037000500, 2 ** 62, 2 ** 62 - 1, IMAX, IMAX - 1, IMAX // 2]

    def __init__(self, r):
        self.r, self.vars = r, []

    def var(self, t, v):
        n = f"v{len(self.vars)}"
        txt = show(t, v)
        self.vars.append(f'let {n} = {"pi" if t == "Int" else "pd"}("{txt}")')
        return n

    def lit(self, t):
        """(texto literal, texto con variable, función que da el valor)"""
        r = self.r
        if t == "Int":
            v = r.choice(self.INTS) if r.random() < .8 else r.randrange(0, 200)
            if r.random() < .25:
                v = IMIN
                return "-9223372036854775808", self.var(t, v), lambda: v
            s = str(v)
            if r.random() < .1:
                s = "0" + s if r.random() < .5 else re.sub(r"(\d)(?=\d{3}$)", r"\1_", s)
            return s, self.var(t, v), lambda: v
        c = r.random()
        v = (DMAX if c < .2 else DMAX - r.randrange(5) if c < .3 else r.choice([0, 1, E, E // 2, E + E // 2, 10 * E, IMAX * E, IMAX * E + E - 1,
             -IMIN * E, E - 1, 5, 25 * 10 ** 10]) if c < .8 else r.randrange(DMAX))
        return show("Dec", v), self.var(t, v), lambda: v

    def e(self, t, d):
        r = self.r
        if d <= 0 or r.random() < .12:
            if t == "Bool":
                v = r.random() < .5
                return ("true" if v else "false",) * 2 + (lambda: v,)
            return self.lit(t)
        if t == "Bool":
            c = r.random()
            if c < .15:
                a, b, f = self.e(t, d - 1)
                return f"not {self.p(a)}", f"not {self.p(b)}", lambda: not f()
            if c < .35:
                op = r.choice(["and", "or"])
                a, b, f = self.e(t, d - 1)
                a2, b2, g = self.e(t, d - 1)
                return f"{self.p(a)} {op} {self.p(a2)}", f"{self.p(b)} {op} {self.p(b2)}", (lambda: f() and g()) if op == "and" else (lambda: f() or g())
            op = r.choice(["==", "!=", "<", "<=", ">", ">="])
            u = r.choice(["Int", "Int", "Dec"])
            a, b, f = self.e(u, d - 1)
            a2, b2, g = self.e(u, d - 1)
            cmp_ = {"==": lambda x, y: x == y, "!=": lambda x, y: x != y, "<": lambda x, y: x < y, "<=": lambda x, y: x <= y,
                    ">": lambda x, y: x > y, ">=": lambda x, y: x >= y}[op]

            def ev():
                x = f()
                return cmp_(x, g())
            return f"{self.p(a)} {op} {self.p(a2)}", f"{self.p(b)} {op} {self.p(b2)}", ev
        c = r.random()
        if c < .42:                                  # unarios, sobre todo encadenados
            a, b, f = self.lit(t) if r.random() < .5 else self.e(t, d - 1)
            for _ in range(r.choice([1, 1, 2, 2, 3])):
                style = r.randrange(3)
                a, b = (f"-({a})", f"-({b})") if style == 0 or not self.atom(a) else (f"- {a}", f"- {b}") if style == 1 or a[0] == "-" else (f"-{a}", f"-{b}")
                f = (lambda g=f: ic(-g(), "-")) if t == "Int" else (lambda g=f: -g())
                if r.random() < .3:
                    a, b = f"({a})", f"({b})"
            return a, b, f
        if c < .52:
            if t == "Int":
                a, b, f = self.e("Dec", d - 1)

                def ev():
                    v = tdiv(f(), E)
                    if not IMIN <= v <= IMAX:
                        raise Abort("Dec demasiado grande para Int")
                    return v
                return f"int({a})", f"int({b})", ev
            if r.random() < .5:
                a, b, f = self.e("Int", d - 1)
                return f"dec({a})", f"dec({b})", lambda: f() * E
            a, b, f = self.e("Dec", d - 1)
            a2, b2, g = self.e("Int", 0) if r.random() < .3 else (lambda k: (str(k), self.var("Int", k), lambda: k))(r.randrange(14))

            def ev():
                x = f()
                return rnd(x, g())
            return f"round({a}, {a2})", f"round({b}, {b2})", ev
        op = r.choice("+-*/%" if t == "Int" else "+-*/")
        a, b, f = self.e(t, d - 1)
        a2, b2, g = self.e(t, d - 1)

        def ev():
            x = f()
            y = g()
            if t == "Int":
                if op in "/%" and y == 0:
                    raise Abort("división por cero" if op == "/" else "módulo por cero")
                q = {"+": lambda: x + y, "-": lambda: x - y, "*": lambda: x * y, "/": lambda: tdiv(x, y), "%": lambda: x - y * tdiv(x, y)}[op]()
                return ic(q, op)
            if op == "/" and y == 0:
                raise Abort("división por cero")
            return dc({"+": lambda: x + y, "-": lambda: x - y, "*": lambda: tdiv(x * y, E), "/": lambda: tdiv(x * E, y)}[op](), op)
        return f"{self.p(a)} {op} {self.p(a2)}", f"{self.p(b)} {op} {self.p(b2)}", ev

    @staticmethod
    def atom(a):
        return re.fullmatch(r"[-\w.]+|\([^()]*\)", a) is not None

    def p(self, a):
        return a if re.fullmatch(r"-?[\w.]+", a) and self.r.random() < .7 else f"({a})"


def context(r, t, x):
    """Instrucciones que evalúan x (texto de una expresión de tipo t) en un contexto y muestran su valor."""
    k = CTX if CTX is not None else r
    z = {"Int": "0", "Dec": "0.0", "Bool": "false"}[t]
    opts = [f"print({x})", f"let z = {x}\n    print(z)", f"print([{z}, {x}][1])", f"print(\"\\({x})\")", f"var z = {z}\n    z = {x}\n    print(z)",
            f"print(S{t} {{ a: {x} }}.a)", f"match K{t}({x}) {{\n        K{t}(z) => {{ print(z) }}\n    }}", f"print(id{t}({x}))",
            f"print((fn(z: {t}) -> {t} {{ return z }})({x}))", f"let f = fn() -> {t} {{ return {x} }}\n    print(f())",
            f"for z in [{x}] {{ print(z) }}", f"print(text({x}))", f"for z in values({{1: {x}}}) {{ print(z) }}",
            f"match Some({x}) {{\n        Some(z) => {{ print(z) }}\n        None => {{ }}\n    }}", f"print(map([1], fn(q: Int) -> {t} {{ return {x} }})[0])"]
    if t == "Bool":
        opts += [f"if {x} {{ print(true) }} else {{ print(false) }}", f"var z = true\n    while z and ({x}) {{ z = false }}\n    print(not z)"]
    if t == "Int":
        opts += [f"for z in {x}..9223372036854775807 {{\n        print(z)\n        return\n    }}\n    print(9223372036854775807)",
                 f"for z in keys({{{x}: 1}}) {{ print(z) }}"]
    return opts[k % len(opts)]


CTX = None
HEAD = """struct SInt { a: Int }
struct SDec { a: Dec }
struct SBool { a: Bool }
enum EInt { KInt(Int) }
enum EDec { KDec(Dec) }
enum EBool { KBool(Bool) }
fn idInt(x: Int) -> Int { return x }
fn idDec(x: Dec) -> Dec { return x }
fn idBool(x: Bool) -> Bool { return x }
fn pi(t: Text) -> Int {
    match parse_int(t) {
        Some(x) => { return x }
        None => { return 0 }
    }
}
fn pd(t: Text) -> Dec {
    match parse_dec(t) {
        Some(x) => { return x }
        None => { return 0.0 }
    }
}
"""


def main(argv):
    global CTX
    seed, n = int(argv[1]), int(argv[2])
    tenaxo = argv[argv.index("--tenaxo") + 1] if "--tenaxo" in argv else os.path.join(ROOT, "tenaxo.py")
    san = ["--sanitize"] if "--sanitize" in argv else []
    r = random.Random(seed)
    tmp = tempfile.mkdtemp(prefix="tenaxo-const-")
    diffs = aborts = k901 = done = 0
    per = 100
    norm = lambda b: re.sub(rb"l\xc3\xadnea \d+", b"L", b)
    while done < n:
        cases, src = [], HEAD
        for i in range(min(per, n - done)):
            g = G(r)
            t = r.choice(["Int", "Int", "Int", "Dec", "Dec", "Bool"])
            a, b, f = g.e(t, r.choice([1, 2, 2, 3]))
            CTX = r.randrange(1000)
            src += f"fn a{i}() {{\n    {context(r, t, a)}\n}}\nfn b{i}() {{\n    " + "\n    ".join(g.vars + [context(r, t, b)]) + "\n}\n"
            try:
                want = (0, show(t, f()) + "\n", "")
            except Abort as e:
                want = (70, "", f"tenaxo: error en L: {e}\n")
                aborts += 1
            cases.append((a, want))
        src += "fn main() {\n    var k = 0\n    match read_line() {\n        Some(l) => { k = pi(l) }\n        None => { }\n    }\n"
        src += "".join(f"    if k == {2 * i} {{ a{i}() }}\n    if k == {2 * i + 1} {{ b{i}() }}\n" for i in range(len(cases))) + "}\n"
        p = os.path.join(tmp, f"c{done}.tnax")
        with open(p, "w") as fh:
            fh.write(src)
        exe = p[:-5]
        c = subprocess.run([sys.executable, tenaxo, "build", p, "-o", exe, *san], capture_output=True)
        if c.returncode:
            k901 += 1
            print(f"no compila (código {c.returncode}): {p}: {c.stderr.decode()[:300]}")
            return 1
        for i, (a, want) in enumerate(cases):
            for j, form in enumerate(("literales", "variables")):
                try:
                    x = subprocess.run([exe], input=str(2 * i + j).encode(), capture_output=True, timeout=30)
                    got = (x.returncode, x.stdout.decode(), norm(x.stderr).decode())
                except subprocess.TimeoutExpired:
                    got = "no termina"
                if got != want:
                    diffs += 1
                    if diffs <= 10:
                        print(f"DIFERENCIA con {form}: {a}\n   da {got}\n   debe {want}")
        done += len(cases)
        os.unlink(exe)
    subprocess.run(["rm", "-rf", tmp])
    print(f"constantes: {done} expresiones, {diffs} diferencias, {aborts} abortos, K901 {k901}")
    return 1 if diffs or k901 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
