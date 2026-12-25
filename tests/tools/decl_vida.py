#!/usr/bin/env python3
"""¿El análisis de vida (Liveness) y el generador (Gen) entienden lo mismo por cada nombre? (B1 de la auditoría global r4: `_`.)

  decl_vida.py [--tenaxo RUTA] [ARCHIVO.tnax ...] [--semillas N] [--prop N] [--ver]

1. Declaraciones: lo que Gen.declare declara en cada función, test y lambda (nombre y posición) es exactamente lo que Liveness.declared y
   Liveness.arm_names dicen que declara cada instrucción (más los parámetros).
2. Nombres únicos: se apunta a qué declaración llega cada lectura según los ámbitos del generador, se reescribe una copia del árbol con un
   nombre distinto por declaración y se repite el análisis. Con nombres únicos no puede confundir dos variables; por tanto, todo lo que el
   análisis del original permite ceder tiene que permitirlo también el de la copia. Si no, cede una variable que aún se lee.
Programas: todos los .tnax de tests/ y ejemplos/, los de gen_prop.py y otros al azar con muy pocos nombres (`_` entre ellos) que se repiten
en patrones, for, lambdas, ramas, parámetros, funciones y tests. Código 1 si hay algún fallo."""
import importlib.util, os, random, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def load(path):
    spec = importlib.util.spec_from_file_location("tenaxo_decl", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Check:
    def __init__(self, m):
        self.m, self.fails, self.n = m, [], {"cuerpos": 0, "declaraciones": 0, "expresiones": 0, "cesiones": 0, "solo con nombres únicos": 0}
        G, me = m.Gen, self
        dec0, blk0, fn0, lam0, st0 = G.declare, G.block, G.gen_fn, G.lambda_, G.stmt
        self.stack = []

        def declare(g, name, typ, mut, tok):
            dec0(g, name, typ, mut, tok)
            uid = f"{name}@{tok.line}:{tok.col}"
            g.scopes[-1][name]["uid"] = uid
            me.stack[-1]["decl"].append((name, tok.line, tok.col))

        def body(g, params, stmts, run):
            me.stack.append({"decl": [], "ref": {}})
            r = run()
            me.compare(params, stmts, me.stack.pop())
            return r

        def stmt(g, s):
            ref = me.stack[-1]["ref"]
            for e in m.Liveness().stmt_exprs(s):
                me.resolve(g, e, ref)
            if s["k"] == "assign":
                ref[id(s)] = me.uid(g, s["name"])
            return st0(g, s)
        G.declare, G.stmt = declare, stmt
        G.gen_fn = lambda g, f, sub, cname: body(g, f["params"], f["body"], lambda: fn0(g, f, sub, cname))
        G.lambda_ = lambda g, e: body(g, e["params"], e["body"], lambda: lam0(g, e))

    @staticmethod
    def uid(g, name):
        """Declaración que ve el generador en este punto, o None (función, interna o nombre que no existe)."""
        sc, lam = g.scopes, g.lam
        while True:
            for s in reversed(sc):
                if name in s:
                    return s[name]["uid"]
            if not lam:
                return None
            sc, lam = lam["outer_scopes"], lam["outer_lam"]

    def resolve(self, g, e, ref):
        """Lecturas de una expresión, sin entrar en las lambdas (sus instrucciones pasan por Gen.stmt con sus propios ámbitos)."""
        st = [e]
        while st:
            x = st.pop()
            if isinstance(x, dict):
                if x["k"] == "lambda":
                    # el cuerpo de la lambda se analiza entero dos veces: aquí, como lectura de fuera, y en compare() al terminarlo
                    continue
                if x["k"] in ("var", "call") and isinstance(x.get("name"), str):
                    u = self.uid(g, x["name"])
                    if u is not None:
                        ref[id(x)] = u
                st += [v for k, v in x.items() if k != "tok" and isinstance(v, (dict, list, tuple))]
            elif isinstance(x, (list, tuple)):
                st += [y for y in x if isinstance(y, (dict, list, tuple))]

    def stmts(self, block):
        L = self.m.Liveness
        for s in block:
            yield s
            for b in L().stmt_blocks(s):
                yield from self.stmts(b)

    def compare(self, params, body, rec):
        self.n["cuerpos"] += 1
        L = self.m.Liveness
        # 1. declaraciones
        want = {(n, t.line, t.col) for n, _, t in params}
        for s in self.stmts(body):
            if s["k"] == "match":
                for a in s["arms"]:
                    ns = L.arm_names(a)
                    want |= {(b.val, b.line, b.col) for b in a["binds"] or [] if b.val in ns}
            else:
                want |= {(n, s["tok"].line, s["tok"].col) for n in L.declared(s)}
        got = set(rec["decl"])
        self.n["declaraciones"] += len(got)
        if got != want:
            self.fails.append(f"declaran distinto: solo el generador {sorted(got - want)}, solo el análisis {sorted(want - got)}")
        # 2. nombres únicos (las lambdas de dentro ya han dejado aquí sus lecturas)
        for r in self.stack[-1:]:
            r["ref"].update(rec["ref"])
        pairs, ref = [], rec["ref"]

        def ex(x):
            if isinstance(x, list):
                return [ex(y) for y in x]
            if isinstance(x, tuple) and not isinstance(x, self.m.Tok):
                return tuple(ex(y) for y in x)
            if not isinstance(x, dict):
                return x
            if x["k"] == "lambda":
                return {**x, "body": block(x["body"])}
            y = {k: v if k == "tok" else ex(v) for k, v in x.items()}
            if x["k"] in ("var", "call") and id(x) in ref:
                y["name"] = ref[id(x)]
            return y

        def block(b):
            return [st(s) for s in b]

        def st(s):
            k, y = s["k"], dict(s)
            pos = lambda n, t: f"{n}@{t.line}:{t.col}"
            for f in ("expr", "from", "to", "list", "cond", "subj"):
                if isinstance(s.get(f), dict):
                    y[f] = ex(s[f])
                    pairs.append((s[f], y[f]))
            if k in ("let", "for", "foreach"):
                y["name"] = pos(s["name"], s["tok"])
            elif k == "assign":
                y["name"] = ref.get(id(s), s["name"])
            if k == "if":
                y["branches"] = []
                for c, b, t in s["branches"]:
                    c2 = ex(c)
                    pairs.append((c, c2))
                    y["branches"].append((c2, block(b), t))
                y["else"] = block(s["else"]) if s["else"] is not None else None
            elif k == "match":
                y["arms"] = [{**a, "body": block(a["body"]), "binds": [self.m.Tok("name", pos(b.val, b), b.line, b.col) for b in a["binds"]]
                              if a["binds"] else a["binds"]} for a in s["arms"]]
            elif "body" in s:
                y["body"] = block(s["body"])
            return y
        new, a, b = block(body), L(), L()
        a.block(body, set())
        b.block(new, set())
        for e, e2 in pairs:
            if id(e) not in a.mv:       # (instrucción de una lambda de dentro: se compara al terminar esa lambda)
                continue
            names = {}
            stk = [e]
            while stk:
                x = stk.pop()
                if isinstance(x, dict) and x["k"] != "lambda":
                    if x["k"] in ("var", "call") and id(x) in ref:
                        names[x["name"]] = ref[id(x)]
                    stk += [v for k, v in x.items() if k != "tok" and isinstance(v, (dict, list, tuple))]
                elif isinstance(x, (list, tuple)):
                    stk += [y for y in x if isinstance(y, (dict, list, tuple))]
            conv = lambda p: ".".join([names.get(p.split(".")[0], p.split(".")[0]), *p.split(".")[1:]])
            mv, mv2 = {conv(p) for p in a.mv[id(e)]}, b.mv[id(e2)]
            self.n["expresiones"] += 1
            self.n["cesiones"] += len(mv)
            self.n["solo con nombres únicos"] += len(mv2 - mv)
            if mv - mv2:
                self.fails.append(f"cede lo que aún se lee: {sorted(mv - mv2)}")


# ---------------------------------------------------------------- programas con muy pocos nombres
class Pocos:
    """Programas válidos sobre List[Int] en los que `_`, a, b y f se repiten en todas las construcciones que pueden declarar."""
    def __init__(self, seed):
        self.R = random.Random(seed)
        self.noms = ["_", "_", "a", "b", "f"]

    def li(self, env, d):
        R = self.R
        vs = [n for n, m in env.items() if m in "lv"]
        r = R.randint(0, 9)
        if vs and (d <= 0 or r <= 3):
            return R.choice(vs)
        if d <= 0 or r == 4:
            return f"[{R.randint(0, 9)}]"
        if r <= 7:
            return f"push({self.li(env, d - 1)}, {self.it(env, d - 1)})"
        if r == 8:
            return f"id({self.li(env, d - 1)})"
        return f"map({self.li(env, d - 1)}, {self.lam(env, d)})"

    def it(self, env, d):
        R = self.R
        vs = [n for n, m in env.items() if m == "i"]
        if vs and R.random() < 0.4:
            return R.choice(vs)
        return f"len({self.li(env, d - 1)})" if R.random() < 0.6 else str(R.randint(0, 9))

    def lam(self, env, d):
        env = {n: "x" if m == "v" else m for n, m in env.items()}     # x: existe (no se puede repetir) pero no se puede leer aquí
        n = self.free(env)
        if n is None or self.deep > 1:
            return "uno"
        self.deep += 1
        x = f"fn({n}: Int) -> Int {{\n" + self.block({**env, n: "i"}, 1, "        ", 2)
        x += f"        return {self.it(self.last, d)}\n    }}"
        self.deep -= 1
        return x

    def free(self, env, disc=False):
        ns = [n for n in self.noms if n not in env and n not in self.fns or disc and n == "_"]
        return self.R.choice(ns) if ns else None

    def block(self, env, d, ind, k=4):
        R, env, L = self.R, dict(env), []
        for _ in range(R.randint(1, k)):
            r = R.randint(0, 11)
            muts = [n for n, m in env.items() if m == "v"]
            n = self.free(env)
            if r <= 3 and n:
                m = R.choice(["l", "v"])
                L.append(f"{ind}{'var' if m == 'v' else 'let'} {n} = {self.li(env, 2)}")
                env[n] = m
            elif r <= 5 and muts:
                L.append(f"{ind}{R.choice(muts)} = {self.li(env, 2)}")
            elif r == 6 or d <= 0:
                L.append(f"{ind}print({self.li(env, 2)})")
            elif r == 7:
                L += [f"{ind}if {self.it(env, 1)} > 1 {{", self.block(env, d - 1, ind + "    ") + f"{ind}}} else {{", self.block(env, d - 1, ind + "    ") + ind + "}"]
            elif r <= 9:
                n = self.free(env, True)
                if n is None:
                    continue
                e2 = env if n == "_" else {**env, n: "i"}
                src = R.choice([f"0..{R.randint(1, 3)}", self.li(env, 1)])
                L += [f"{ind}for {n} in {src} {{", self.block(e2, d - 1, ind + "    ") + ind + "}"]
            else:
                par = R.randint(0, 1)
                bs, e2 = [], dict(env)
                for m in ("l", "i")[:1 + par]:
                    n = self.free(e2, True) or "_"
                    bs.append(n)
                    if n != "_":
                        e2[n] = m
                if par:
                    L += [f"{ind}match Par({self.li(env, 1)}, {self.it(env, 1)}) {{", f"{ind}Par({bs[0]}, {bs[1]}) => {{"]
                else:
                    L += [f"{ind}match Some({self.li(env, 1)}) {{", f"{ind}Some({bs[0]}) => {{"]
                L += [self.block(e2, d - 1, ind + "    ") + ind + "}", f"{ind}{'Nada' if par else 'None'} => {{", self.block(env, d - 1, ind + "    ") + ind + "}", ind + "}"]
        vis = sorted(n for n, m in env.items() if m != "x")
        for n in R.sample(vis, min(len(vis), R.randint(0, 2))):
            L.append(f"{ind}print({n})")
        self.last = env         # lo declarado al acabar el bloque: lo que venga detrás en el mismo ámbito no puede repetirlo
        return "\n".join(L) + "\n"

    def program(self):
        R, self.deep = self.R, 0
        self.fns = {n for n in ("f", "g", "a", "_") if R.random() < 0.3}
        out = "enum P { Par(List[Int], Int) Nada }\nfn id(x: List[Int]) -> List[Int] { return x }\nfn uno(x: Int) -> Int { return x + 1 }\n"
        for n in sorted(self.fns) + ["h1", "h2"]:
            ps = {}
            for _ in range(R.randint(1, 2)):
                p = self.free(ps)
                if p:
                    ps[p] = "l"
            out += f"fn {n}({', '.join(p + ': List[Int]' for p in ps)}) -> List[Int] {{\n{self.block(ps, 2, '    ')}    return {self.li(self.last, 2)}\n}}\n"
            if n[0] == "h":
                out += f"test fn t{n}() {{\n{self.block({}, 2, '    ')}}}\n"
        return out + f"fn main() {{\n{self.block({}, 3, '    ')}}}\n"


def main(a):
    opt = lambda n, v: a[a.index(n) + 1] if n in a else v
    sys.setrecursionlimit(20000)
    m = load(opt("--tenaxo", os.path.join(HERE, "..", "..", "tenaxo.py")))
    c, bad, n, rej = Check(m), 0, 0, 0

    def one(name, src, path):
        nonlocal bad, n, rej
        for what in ("run", "ignore"):
            c.fails.clear()
            c.stack.clear()
            try:
                m.compile_src(src, path, tests=what)
            except m.TenaxoError as e:
                if name.startswith("pocos") and "--ver" in a:
                    print(name, e.code, e.msg)
                rej += 1
                continue
            n += 1
            if c.fails:
                bad += 1
                if bad <= 12:
                    print(f"FALLO {name} ({what}): " + " | ".join(dict.fromkeys(c.fails[:4])))
    files = [x for i, x in enumerate(a) if x.endswith(".tnax") and a[i - 1] != "--tenaxo"]
    solo = bool(files)
    if not files:
        for top in ("..", os.path.join("..", "..", "ejemplos")):
            for d, _, fs in os.walk(os.path.join(HERE, top)):
                files += [os.path.join(d, f) for f in fs if f.endswith(".tnax")]
    for f in sorted(files):
        one(os.path.basename(f), open(f, "rb").read(), f)
    print(f"corpus: {n} compilaciones, {bad} con fallos, {rej} rechazadas")
    if not solo:
        import gen_prop, tempfile
        with tempfile.TemporaryDirectory() as d:
            for s in range(int(opt("--prop", "80"))):
                fs, _ = gen_prop.program(s)
                for f, x in fs.items():
                    open(os.path.join(d, f), "w", encoding="utf-8").write(x)
                one(f"gen_prop {s}", fs["main.tnax"].encode(), os.path.join(d, "main.tnax"))
        n0, r0 = n, rej
        for s in range(int(opt("--semillas", "400"))):
            one(f"pocos {s}", Pocos(s).program().encode(), None)
        print(f"pocos nombres: {n - n0} compilaciones, {rej - r0} rechazadas")
    print(f"declaraciones y vida: {n} compilaciones, {bad} con fallos;", c.n)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
