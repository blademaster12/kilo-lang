#!/usr/bin/env python3
"""Generador dirigido por tipos para la regla de propiedad de temporales (SPEC §5.4; auditoría global r2, M1/m1).

program(seed) -> {archivo: texto} (main.tnax y, a veces, m.tnax). Mezcla structs (anidados), enums, List, Map, Text, lambdas con
capturas, módulos, `?`, retornos tempranos, recursión (propia y mutua), match, for/while y temporales de todas esas formas en
cualquier posición, y actualizaciones en el sitio anidadas: `x = push|set|put|remove(x, …)` cuyo argumento lleva lambdas o genéricas que a
su vez actualizan lo suyo, a 1–3 niveles (B1 de la auditoría global r3), y dos «trampas» fijas por programa (traps; auditoría global r4). No calcula el resultado: se compara con la misma versión sin cesión («copia siempre») y con --sanitize.

Diferencial: prop_diff.py."""
import random, re

TYPES = '''struct St { m: Map[Int, Int], n: Int }
struct Gr { s: St, xs: List[Int], t: Text, e: E, q: Maybe[List[Int]] }
enum E { Vac, Hoja(Text, Int), Rama(List[Int], St), Rec(List[E]) }
'''
# genéricas del usuario: aplican una función o actualizan en el sitio una copia propia
GENERIC = '''fn ap[T](x: T, f: fn(T) -> T) -> T { return f(x) }
fn ult[T](xs: List[T], x: T) -> T {
    var r = xs
    r = push(r, x)
    r = set(r, 0, r[len(r) - 1])
    return r[0]
}
fn mete[K, T](a: Map[Int, T], k: K, x: T, f: fn(K) -> Int) -> Map[Int, T] {
    var r = a
    r = put(r, f(k), x)
    r = remove(r, 7)
    return r
}
'''
LI, LT, LS, LE = ("L", "Int"), ("L", "Text"), ("L", "St"), ("L", "E")
MI, MT, ML = ("M", "Int", "Int"), ("M", "Text", "Text"), ("M", "Int", LI)
MS = ("M", "Text", "St")
ALL = ["Int", "Bool", "Text", "St", "Gr", "E", LI, LT, LS, LE, MI, MT, ML, MS,
       ("?", "St"), ("?", "Text"), ("?", LI), ("!", "St"), ("!", LI), ("!", "Gr"), ("F", ("Int",), "Int"), ("F", ("St", "Int"), "St")]
WEIGHT = [2, 1, 4, 7, 5, 4, 6, 2, 3, 2, 4, 2, 3, 2, 3, 2, 2, 3, 2, 2, 1, 2]
FIELDS = {"St": [("m", MI), ("n", "Int")],
          "Gr": [("s", "St"), ("xs", LI), ("t", "Text"), ("e", "E"), ("q", ("?", LI))]}
VARIANTS = {"Vac": [], "Hoja": ["Text", "Int"], "Rama": [LI, "St"], "Rec": [LE]}


def ty(t, mod=""):
    if isinstance(t, str):
        return mod + t if t in ("St", "Gr", "E") else t
    k = t[0]
    if k == "L":
        return f"List[{ty(t[1], mod)}]"
    if k == "M":
        return f"Map[{t[1]}, {ty(t[2], mod)}]"
    if k == "?":
        return f"Maybe[{ty(t[1], mod)}]"
    if k == "!":
        return f"Result[{ty(t[1], mod)}]"
    return f"fn({', '.join(ty(x, mod) for x in t[1])}) -> {ty(t[2], mod)}"


class G:
    def __init__(self, seed):
        self.R, self.seed = random.Random(seed), seed
        self.n = 0
        self.fns = []           # (nombre C a llamar, [tipos], retorno)
        self.mod = ""           # prefijo de los tipos del módulo en el archivo actual
        self.use = {}
        self.line = False
        self.sure = set()       # listas con algún elemento seguro
        self.inup = False       # dentro de updating(): las lambdas de relleno ya no añaden más niveles
        self.outer = None       # tipo de la colección de la actualización exterior (nested_stmts)
        # uno de cada 16, un programa largo (varias funciones, recursión); el resto, cortos y centrados en las actualizaciones
        # anidadas; 12 de cada 16, además, con pocos tipos y sin struct ni enum (cada tipo cuesta tiempo de gcc: así caben muchos más programas)
        self.small = seed % 16 != 0
        self.mini = seed % 16 > 3
        self.allow = ["Int", "Bool", "Text", LI, ("?", LI), ("F", ("Int",), "Int"), *self.R.sample([LT, MI, MT, ML], 2)] if self.mini else ALL

    def new(self, p):
        self.n += 1
        return f"{p}{self.n}"

    def hit(self, k):
        self.use[k] = self.use.get(k, 0) + 1

    def ok(self, t):
        return t in self.allow

    def ch(self, ts):
        """Un tipo de `ts` de los que usa este programa."""
        return self.R.choice([t for t in ts if self.ok(t)] or [LI])

    def pick(self):
        while True:
            t = self.R.choices(ALL, WEIGHT)[0]
            if self.ok(t):
                return t

    # env: lista de (nombre, tipo, ¿var?)
    def vars_of(self, t, env):
        return [v for v in env if v[1] == t]

    def paths(self, t, env):
        """Variables y campos (hasta dos niveles) de tipo t."""
        out = []
        for n, vt, _ in env:
            stack = [(n, vt, 0)]
            while stack:
                p, pt, d = stack.pop()
                if pt == t:
                    out += [p] * (1 if d == 0 else 2)
                if pt in FIELDS and d < 2:
                    stack += [(f"{p}.{f}", ft, d + 1) for f, ft in FIELDS[pt]]
        return out

    def ex(self, t, d, env, known=False):
        """Expresión de tipo t con profundidad d. known: su tipo se tiene que deducir de ella sola (sin None, [], {}, Err)."""
        R = self.R
        ps = self.paths(t, env)
        if ps and (d <= 0 or R.random() < 0.34):
            return R.choice(ps)
        forms = [self.leaf]
        if d > 0:
            forms += [self.build] * 4 + [self.call] * 3 + [self.via] * 2
        r = R.choice(forms)(t, d, env, known)
        return r if r is not None else self.build(t, max(d, 1) if known else d, env, known)

    def leaf(self, t, d, env, known):
        R = self.R
        if t == "Int":
            return str(R.randint(0, 9))
        if t == "Bool":
            return R.choice(["true", "false"])
        if t == "Text":
            return R.choice(['""', '"a"', '"ñu"', '"x y"', '"k1"'])
        if t == "E" and R.random() < 0.7:
            return self.mod + "Vac"
        if known or isinstance(t, str):
            return None
        if t[0] == "L":
            return "[]"
        if t[0] == "M":
            return "{}"
        if t[0] == "?":
            return "None"
        if t[0] == "!":
            return f'Err({self.ex("Text", d - 1, env)})'
        return None

    def call(self, t, d, env, known):
        fs = [f for f in self.fns if f[2] == t]
        if not fs:
            return None
        n, ps, _ = self.R.choice(fs)
        self.hit("llamada")
        return f"{n}({', '.join(self.ex(p, d - 1, env) for p in ps)})"

    def via(self, t, d, env, known):
        """El valor sale de dentro de otro: campo del resultado de algo, elemento, get, interpolación, función valor."""
        R = self.R
        c = []
        for st, fs in FIELDS.items():
            for f, ft in fs:
                if ft == t and self.ok(st):
                    c += [lambda st=st, f=f: f"{self.base(st, d, env)}.{f}"] * 2
        for lt in (LI, LT, LS, LE):
            if lt[1] == t and self.ok(lt):
                x = lambda lt=lt: f"{self.some(lt, d, env)}[{0 if R.random() < 0.97 else 1}]"
                c += [x] * (4 if any(v[0] in self.sure and v[1] == lt for v in env) else 1)
        if isinstance(t, tuple) and t[0] == "?":
            for lt in (LI, LT, LS):
                if lt[1] == t[1] and self.ok(lt):
                    c.append(lambda lt=lt: f"get({self.ex(lt, d - 1, env, True)}, {R.randint(0, 3)})")
            for mt in (MI, MT, ML, MS):
                if mt[2] == t[1] and self.ok(mt):
                    c.append(lambda mt=mt: f"get({self.ex(mt, d - 1, env, True)}, {self.ex(mt[1], d - 1, env)})")
        for n, ft, _ in env:
            if isinstance(ft, tuple) and ft[0] == "F" and ft[2] == t:
                c.append(lambda n=n, ft=ft: f"{n}({', '.join(self.ex(p, d - 1, env) for p in ft[1])})")
        if t in ("St", "Text", LI, "Gr") and self.ret and self.ret[0] in "?!" and isinstance(self.ret, tuple) and not self.inlam:
            rt = (self.ret[0], t)
            if rt in ALL:
                c += [lambda rt=rt: f"{self.ex(rt, d - 1, env, True)}?"] * 3
        if t in ("St", "Gr", "Text", "E", LI, LE, ML):
            c.append(lambda: f"fold({self.ex(LI, d - 1, env, True)}, {self.ex(t, d - 1, env, True)}, {self.lam(('F', (t, 'Int'), t), d, env)})")
        if not c:
            return None
        self.hit("via")
        return R.choice(c)()

    def base(self, t, d, env):
        return self.ex(t, d - 1, env, True)

    def some(self, t, d, env):
        """Lista de tipo t con algún elemento."""
        sure = [v[0] for v in env if v[1] == t and v[0] in self.sure]
        if sure and self.R.random() < 0.7:
            return self.R.choice(sure)
        return f"push({self.ex(t, d - 1, env, True)}, {self.ex(t[1], d - 1, env)})"

    def lam(self, ft, d, env):
        """Lambda que puede capturar variables inmutables."""
        ps = [(self.new("p"), t, False) for t in ft[1]]
        fixed = [v for v in env if not v[2]]
        old, self.inlam = self.inlam, True
        if not self.line and not self.inup and self.R.random() < 0.2:
            body = self.updating(ft[2], self.R.randint(1, 2), ps * 2 + self.R.sample(fixed, min(len(fixed), 2)))
            self.inlam = old
            return f"fn({', '.join(f'{n}: {ty(t, self.mod)}' for n, t, _ in ps)}) -> {ty(ft[2], self.mod)} {{\n{body}    }}"
        body = self.ex(ft[2], d - 1, ps * 2 + self.R.sample(fixed, min(len(fixed), 3)))
        pre = ""
        if self.R.random() < 0.3 and not self.line:
            n = self.new("w")
            pre = f"\n        let {n}: {ty(ft[2], self.mod)} = {body}\n        "
            body = self.ex(ft[2], 1, ps + [(n, ft[2], False)] * 3)
        self.inlam = old
        self.hit("lambda")
        return (f"fn({', '.join(f'{n}: {ty(t, self.mod)}' for n, t, _ in ps)}) -> {ty(ft[2], self.mod)} {{ {pre}return {body}"
                + ("\n    }" if pre else " }"))

    # ---------------------------------------------------------------- actualizaciones en el sitio anidadas
    def update(self, n, t, lvl, env, ind):
        """`n = push|set|put|remove(n, …)` con, si lvl > 0, otra actualización dentro de algún argumento. n: List/Map no vacía si es List."""
        R = self.R
        deep = lambda x: self.nest(x, lvl, env) if lvl > 0 else self.ex(x, 1, env)
        some = lambda x: deep(x) if R.random() < 0.15 else self.ex(x, 1, env)
        if t[0] == "L":
            if R.random() < 0.6:
                e = f"push({n}, {deep(t[1])})"
            elif R.random() < 0.7:
                e = f"set({n}, {some('Int')} % 1, {deep(t[1])})"
            else:
                e = f"set({n}, {deep('Int')} % 1, {some(t[1])})"
        else:
            r = R.random()
            e = (f"put({n}, {some(t[1])}, {deep(t[2])})" if r < 0.5 else f"put({n}, {deep(t[1])}, {some(t[2])})" if r < 0.75
                 else f"remove({n}, {deep(t[1])})")
        self.hit(f"anidada {min(lvl, 3)}")
        return f"{ind}{n} = {e}"

    def start(self, t, env):
        """Colección inicial con algún elemento."""
        k = lambda x, known=False: self.ex(x, 1, env, known)
        return f"[{k(t[1], True)}]" if t[0] == "L" else f"{{{k(t[1])}: {k(t[2], True)}}}"

    def updating(self, t, lvl, env):
        """Cuerpo de una lambda -> t que actualiza en el sitio una o dos colecciones propias y devuelve algo que depende de ellas."""
        R, L = self.R, []
        env = [v for v in env if not v[2]]
        loc, up, self.inup = [], self.inup, True
        for _ in range(R.choice([1, 1, 2])):
            c = self.new("c")
            ct = t if isinstance(t, tuple) and t[0] in "LM" and R.random() < 0.4 else self.outer if self.outer and R.random() < 0.4 else self.ch([LI, LT, LS, MI, MT, ML])
            L.append(f"        var {c}: {ty(ct, self.mod)} = {self.start(ct, env)}")
            loc.append((c, ct, True))
        for i in range(R.randint(1, 3)):
            c, ct, _m = R.choice(loc)
            u = lambda e=env, deep=i == 0: self.update(c, ct, lvl - 1 if deep else 0, e, "            ")
            r = R.randint(0, 5)
            if r == 0:
                L += [f"        if {self.ex('Bool', 1, env)} {{", u(), "        } else {", u(deep=False), "        }"]
            elif r == 1:
                j = self.new("i")
                L += [f"        for {j} in 0..{R.randint(1, 2)} {{", u(env + [(j, "Int", False)]), "        }"]
            elif r == 2:
                b, m = self.new("b"), self.ch([("?", "Text"), ("?", "St"), ("?", LI)])
                L += [f"        match {self.ex(m, 1, env, True)} {{", f"        Some({b}) => {{", u(env + [(b, m[1], False)] * 2), "        }", "        None => {", u(deep=False), "        }", "        }"]
            else:
                L.append(u())
        c, ct, _m = R.choice(loc)
        if t == ct:
            x = c
        elif t == "Text":
            x = R.choice([f"text({c})", f'"<\\({c})>"'])
        elif t == "Int":
            x = f"len(text({c}))"
        elif t == "Bool":
            x = f"len({c}) > 1"
        elif t == "E":
            x = f"{self.mod}Hoja(text({c}), len({c}))"
        else:
            x = self.ex(t, 2, env + loc * 4)
        self.inup = up
        return "\n".join(L) + f"\n        return {self.cap(t, x)}\n"

    def nest(self, t, lvl, env):
        """Expresión de tipo t cuya evaluación pasa por una lambda (o genérica) que actualiza en el sitio."""
        R = self.R
        env = [v for v in env if not v[2]]
        old, self.inlam = self.inlam, True

        def lam(ps, ret):
            qs = [(self.new("p"), x, False) for x in ps]
            return (f"fn({', '.join(f'{n}: {ty(x, self.mod)}' for n, x, _ in qs)}) -> {ty(ret, self.mod)} {{\n{self.updating(ret, lvl, env + qs * 2)}        }}")
        r = R.randint(0, 8)
        k = lambda x: self.ex(x, 1, env, True)
        if t[0] in ("F",):
            out = lam(t[1], t[2])
        elif r == 0:
            out = f"ap({k(t)}, {lam([t], t)})"
        elif r == 1:
            out = f"({lam(['Int'], t)})({k('Int')})"
        elif r == 2:
            out = f"ult([{k(t)}], {self.nest(t, lvl - 1, env) if lvl > 1 else k(t)})"
        elif r == 3 and t[0] == "L":
            out = f"map([1, 2], {lam(['Int'], t[1])})"
        elif r == 3 and t[0] == "M" and t[1] == "Int":
            out = f"mete({k(t)}, {k('Text')}, {k(t[2])}, {lam(['Text'], 'Int')})"
        elif r == 4 and t[0] == "L":
            out = f"filter([{k(t[1])}, {k(t[1])}], {lam([t[1]], 'Bool')})"
        elif r == 4 and t == "Text":
            out = f'"<\\(ult([{self.inline(LI)}], {self.inline(LI)}))>" + {self.nest(t, lvl, env)}'
        elif r == 5 and t[0] == "?":
            out = f"Some({self.nest(t[1], lvl, env)})"
        else:
            out = f"fold([1, 2], {k(t)}, {lam([t, 'Int'], t)})"
        self.inlam = old
        return out

    def inline(self, t):
        old, self.line = self.line, True
        x = self.ex(t, 1, [], True)
        self.line = old
        return x

    def nested_stmts(self, env, ind):
        """Una colección local, de una a tres actualizaciones con otras dentro, y se imprime."""
        R = self.R
        t = self.outer = self.ch([LI, LT, LS, LE, MI, MT, ML, MS])
        n = self.new("u")
        env = [v for v in env if not v[2]]
        L = [f"{ind}var {n}: {ty(t, self.mod)} = {self.start(t, env)}"]
        for _ in range(R.randint(1, 2)):
            L.append(self.update(n, t, R.randint(1, 3), env, ind))
        self.outer = None
        return L + [f"{ind}print({n})"], (n, t, True)

    def build(self, t, d, env, known):
        R, e = self.R, lambda x, k=False: self.ex(x, d - 1, env, k)
        if t == "Int":
            r = R.randint(0, 6)
            if r == 0:
                return f"({e('Int')} {R.choice('+-*')} {e('Int')}) % 1000"
            if r == 1:
                return f"ec({e('Int')})"
            if r == 2 and d > 0:
                lt = self.ch([LI, LS, MI, MS, "Text"])
                return f"len({e(lt, True)})"
            if r == 3 and d > 0:
                return f"fold({e(R.choice([LI]), True)}, {e('Int')}, {self.lam(('F', ('Int', 'Int'), 'Int'), d, env)})"
            return str(R.randint(0, 9))
        if t == "Bool":
            r = R.randint(0, 4)
            if d <= 0:
                return "true"
            if r == 0:
                return f"({e('Bool')} {R.choice(['and', 'or'])} {e('Bool')})"
            if r == 1:
                return f"has({e(self.ch([MI, ML]), True)}, {e('Int')})" if self.ok(MI) or self.ok(ML) else f"len({e(LI, True)}) > 1"
            if r == 2:
                return f"({e('Text')} {R.choice(['==', '<', '!='])} {e('Text')})"
            return f"({e('Int')} {R.choice(['<', '==', '>'])} {e('Int')})"
        if t == "Text":
            if d <= 0:
                return '"b"'
            r = R.randint(0, 6)
            if r <= 1:
                return f"{e('Text')} + {e('Text')}"
            if r in (2, 3):
                x = self.ch([LI, "St", "E", MI, "Int", "Text"])
                self.hit("interp")
                old, self.line = self.line, True        # una interpolación no puede contener saltos de línea
                s = f'"<\\({e(x, True)})\\({e("Text")})>"' if r == 2 else f'"\\({e("Text")})"'
                self.line = old
                return s
            if r == 4:
                return f"text({e(self.ch([LI, 'St', 'Text', 'E']), True)})"
            if r == 5:
                i = R.choice([i for i, x in enumerate(ALL) if isinstance(x, tuple) and x[0] in "LM" and self.ok(x)])
                return f"mira{i}({e(ALL[i])})"
            return f"upper({e('Text')})"
        if t in FIELDS:
            fs = list(FIELDS[t])
            R.shuffle(fs)
            self.hit("struct")
            vs = [f"{f}: {e(ft)}" for f, ft in fs]
            return f"{self.mod}{t} {{ {', '.join(vs)} }}"
        if t == "E":
            v = R.choice(["Hoja", "Rama", "Rama", "Rec"])
            self.hit("enum")
            return f"{self.mod}{v}({', '.join(e(x) for x in VARIANTS[v])})"
        k = t[0]
        if k == "L":
            r = R.randint(0, 9)
            if d <= 0 or r <= 1:
                self.hit("literal")
                return "[" + ", ".join(e(t[1], i == 0) for i in range(R.randint(1, 3))) + "]"
            if r <= 5:
                return f"push({e(t, True)}, {e(t[1])})"
            if r == 6:
                return f"set({self.some(t, d, env)}, {0 if R.random() < 0.97 else 1}, {e(t[1])})"
            if r == 7:
                src = self.ch([LI, LS])
                return f"map({e(src, True)}, {self.lam(('F', (src[1],), t[1]), d, env)})"
            if r == 8:
                return f"filter({e(t, True)}, {self.lam(('F', (t[1],), 'Bool'), d, env)})"
            if t in (LI, LT):
                return f"{R.choice(['sort'])}({e(t, True)})"
            return f"sort_by({e(t, True)}, {self.lam(('F', (t[1], t[1]), 'Bool'), d, env)})"
        if k == "M":
            r = R.randint(0, 9)
            if d <= 0 or r <= 1:
                self.hit("literal")
                return "{" + ", ".join(f"{e(t[1])}: {e(t[2], i == 0)}" for i in range(R.randint(1, 3))) + "}"
            if r <= 7:
                return f"put({e(t, True)}, {e(t[1])}, {e(t[2])})"
            return f"remove({e(t, True)}, {e(t[1])})"
        if k == "?":
            return f"Some({e(t[1], known)})"
        if k == "!":
            return f"Ok({e(t[1], known)})"
        return self.lam(t, d, env)

    # ---------------------------------------------------------------- instrucciones
    def cap(self, t, x):
        """Acota el tamaño: los valores no crecen sin fin en los bucles."""
        return f"cap{ALL.index(t)}({x})" if t not in ("Int", "Bool") and t[0] != "F" else x

    def focus(self, env):
        """A veces, una expresión en la que casi todo sale de una o dos variables: usos repetidos, lecturas y capturas de lo mismo."""
        refs = [v for v in env if v[1] not in ("Int", "Bool")]
        if not refs or self.R.random() < 0.55:
            return env
        self.hit("foco")
        return [self.R.choice(refs) for _ in range(self.R.randint(1, 2))]

    def assign(self, v, env, d, ind):
        n, t, _ = v
        if t[0] == "M" and self.R.random() < 0.25:
            return [self.update(n, t, self.R.randint(1, 2), env, ind)]
        x = self.ex(t, d, self.focus(env + [v] * 3))
        return [f"{ind}{n} = {self.cap(t, x) if self.R.random() < 0.6 else x}"]

    def block(self, env, depth, k, ind, loop=False):
        """k instrucciones; devuelve (líneas, ¿acaba en return?)."""
        R, L = self.R, []
        env = list(env)
        for _ in range(k):
            if R.random() < 0.25:
                # efímera: una variable con un único consumidor, que la lee, la cede o la repite en una sola instrucción, y muere
                self.hit("efímera")
                t = self.ch(["Gr", "Gr", "St", LE, LE, LS, LT, ML, MS, ("?", "St")])
                z, w, wt = self.new("z"), self.new("v"), self.ch(["Gr", "Gr", t, "St", LS, LE, LT, "Text"])
                x = self.cap(t, self.ex(t, 2, env))
                if t[0] == "L":
                    self.sure.add(z)
                    x = f"push({x}, {self.ex(t[1], 2, env)})"
                L.append(f"{ind}let {z}: {ty(t, self.mod)} = {x}")
                x = self.ex(wt, 3, [(z, t, False)])
                if t[0] in "LM" and R.random() < 0.4:       # un elemento leído y, en la misma instrucción, la colección cedida a otro
                    wt = t[1] if t[0] == "L" else ("?", t[2])
                    if wt in ALL and self.ok(wt) and wt != "Int":
                        el = f"{z}[0]" if t[0] == "L" else f"get({z}, {self.ex(t[1], 1, [])})"
                        ar = [el, f"mira{ALL.index(t)}({R.choice([z, self.ex(t, 2, [(z, t, False)])])})"]
                        x = f"cruza{ALL.index(wt)}({', '.join(ar)})"
                    else:
                        wt, x = "Text", f"mira{ALL.index(t)}({z})"
                elif t in FIELDS and R.random() < 0.35:     # un campo leído y, en la misma instrucción, el struct entero cedido a otro
                    f, wt = R.choice([(f, ft) for f, ft in FIELDS[t] if ft != "Int"])
                    x = f"cruza{ALL.index(wt)}({z}.{f}, mira{ALL.index(t)}({z}))"
                if t == LE and R.random() < 0.3:            # la lista dentro de su propio elemento
                    wt, x = LE, f"push({z}, {self.mod}Rec({z}))"
                L.append(f"{ind}let {w}: {ty(wt, self.mod)} = {x}")
                env.append((w, wt, False))
                continue
            if R.random() < 0.06 and not self.line:
                b, v = self.nested_stmts(env, ind)
                L += b
                env.append(v)
            muts = [v for v in env if v[2]]
            r = R.randint(0, 24)
            if r <= 6 and not (loop and len(env) > 14) or not muts:
                t = self.pick()
                n = self.new("v")
                mut = R.random() < 0.6
                fe = self.focus(env)
                if fe is not env and R.random() < 0.5:
                    t = R.choice(fe)[1]         # otra versión de la misma variable
                x = self.ex(t, R.randint(1, 3), fe)
                L.append(f"{ind}{'var' if mut else 'let'} {n}: {ty(t, self.mod)} = {self.cap(t, x) if R.random() < 0.4 else x}")
                env.append((n, t, mut))
            elif r <= 12:
                v = R.choice(muts)
                L += self.assign(v, env, R.randint(1, 3), ind)
                if R.random() < 0.3:
                    L += self.assign(v, env, 2, ind)
            elif r == 13:
                L.append(f"{ind}print({', '.join(self.ex(self.showable(), 2, env, True) for _ in range(R.randint(1, 2)))})")
            elif (r <= 15 or r >= 23) and depth > 0:
                L.append(f"{ind}if {self.ex('Bool', 2, env)} {{")
                b, ends = self.block(env, depth - 1, R.randint(1, 3), ind + "    ", loop)
                L += b
                if R.random() < 0.5:
                    L.append(ind + "} else {")
                    b, e2 = self.block(env, depth - 1, R.randint(1, 3), ind + "    ", loop)
                    L += b
                    ends = ends and e2
                else:
                    ends = False
                L.append(ind + "}")
                if ends:
                    return L, True
            elif r == 16 and depth > 0:
                i = self.new("i")
                L.append(f"{ind}for {i} in 0..{R.randint(1, 4)} {{")
                L += self.block(env + [(i, "Int", False)], depth - 1, R.randint(1, 3), ind + "    ", True)[0]
                L.append(ind + "}")
            elif r == 17 and depth > 0:
                i, t = self.new("x"), self.ch([LI, LS, LE])
                L.append(f"{ind}for {i} in {self.ex(t, 2, env, True)} {{")
                L += self.block(env + [(i, t[1], False)] * 2, depth - 1, R.randint(1, 2), ind + "    ", True)[0]
                L.append(ind + "}")
            elif r == 18 and depth > 0:
                w = self.new("c")
                L.append(f"{ind}var {w} = 0")
                L.append(f"{ind}while {w} < {R.randint(1, 3)} and len({self.ex(R.choice([LI, MI]), 2, env, True)}) >= 0 {{")
                L.append(f"{ind}    {w} = {w} + 1")
                L += self.block(env, depth - 1, R.randint(1, 3), ind + "    ", True)[0]
                L.append(ind + "}")
            elif depth > 0:
                t = self.ch([x for x in ALL if isinstance(x, tuple) and x[0] in "?!"] + ["E"] * 3)
                L.append(f"{ind}match {self.ex(t, 2, env, True)} {{")
                arms = ([(v, ps) for v, ps in VARIANTS.items()] if t == "E" else
                        [("Some", [t[1]]), ("None", [])] if t[0] == "?" else [("Ok", [t[1]]), ("Err", ["Text"])])
                ends = True
                self.hit("match")
                for v, ps in arms:
                    bs = [(self.new("b"), p, False) for p in ps]
                    L.append(f"{ind}    {self.mod if t == 'E' else ''}{v}{'(' + ', '.join(b[0] for b in bs) + ')' if bs else ''} => {{")
                    b, e2 = self.block(env + bs * 2, depth - 1, R.randint(1, 2), ind + "        ", loop)
                    L += b + [ind + "    }"]
                    ends = ends and e2
                L.append(ind + "}")
                if ends:
                    return L, True
            if self.ret and depth < 2 and R.random() < 0.2:
                L.append(f"{ind}return {self.ex(self.ret, 2, env)}")
                self.hit("return temprano")
                return L, True
        if not loop and depth == 2:
            seen = [v for v in dict.fromkeys(env) if self.can_show(v[1])]
            for v in R.sample(seen, min(4, len(seen))):
                L.append(f"{ind}print({v[0]})")
        return L, False

    def can_show(self, t):
        return True

    def showable(self):
        return self.ch([t for t in ALL if t not in ("Int", "Bool")])

    def function(self, name, params, ret, pub=""):
        self.ret, self.inlam = ret, False
        env = [(self.new("a"), t, False) for t in params]
        body, ends = self.block(env, 2, self.R.randint(1, 4), "    ")
        if not ends:
            body.append(f"    return {self.ex(ret, 3, env)}")
        return f"{pub}fn {name}({', '.join(f'{n}: {ty(t, self.mod)}' for n, t, _ in env)}) -> {ty(ret, self.mod)} {{\n" + "\n".join(body) + "\n}\n"

    def recursive(self, pre, pub=""):
        """Pareja mutuamente recursiva y una recursiva de cola con acumuladores de tipos con referencias."""
        a, b, c = self.new("ra"), self.new("rb"), self.new("rc")
        t, u = self.R.choice(["St", "Gr", LI, ML]), self.R.choice(["Text", "St", "E", ("?", LI)])
        self.ret, self.inlam = t, False
        out = ""
        for f, g in ((a, b), (b, a), (c, c)):
            env = [(self.new("a"), t, False), (self.new("a"), u, False), (self.new("a"), "Int", False)]
            r, self.ret = self.ret, None        # (sin retorno temprano: la llamada de cola es la última instrucción)
            mid, _ = self.block(env, 0, self.R.randint(0, 2), "    ", True)
            self.ret = r
            x, y, n = (v[0] for v in env)
            out += (f"{pub}fn {f}({x}: {ty(t, self.mod)}, {y}: {ty(u, self.mod)}, {n}: Int) -> {ty(t, self.mod)} {{\n"
                    f"    if {n} <= 0 {{ return {x} }}\n" + "".join(s + "\n" for s in mid) +
                    f"    return {g}({self.cap(t, self.ex(t, 3, env * 2))}, {self.cap(u, self.ex(u, 2, env))}, {n} - 1)\n}}\n")
        self.hit("recursión")
        return out, [(pre + f, [t, u, None], t) for f in (a, c)]

    def caps(self, pub=""):
        out = f"{pub}fn ec(x: Int) -> Int {{\n    print(\"ec\", x)\n    return x\n}}\n"
        dflt = {"Text": '"-"', "St": f"{self.mod}St {{ m: {{}}, n: 0 }}", "E": self.mod + "Vac",
                "Gr": f"{self.mod}Gr {{ s: {self.mod}St {{ m: {{}}, n: 1 }}, xs: [], t: \"\", e: {self.mod}Vac, q: None }}"}
        for i, t in enumerate(ALL):
            if t in ("Int", "Bool") or t[0] == "F":
                continue
            if t in FIELDS or t[0] in ("L", "M"):       # consumen una colección o un struct y devuelven otra cosa
                out += f"{pub}fn mira{i}(x: {ty(t, self.mod)}) -> Text {{ return text({'len(x)' if t not in FIELDS else 'x.n' if t == 'St' else 'x.s.n'}) }}\n"
            out += (f"{pub}fn cruza{i}(x: {ty(t, self.mod)}, y: Text) -> {ty(t, self.mod)} {{\n    if y == \"99\" {{ print(y) }}\n"
                    "    return x\n}\n")
            dv = dflt.get(t) or {"L": "[]", "M": "{}", "?": "None", "!": 'Err("cap")'}[t[0]]
            out += f"{pub}fn cap{i}(x: {ty(t, self.mod)}) -> {ty(t, self.mod)} {{\n    if len(text(x)) > 300 {{ return {dv} }}\n    return x\n}}\n"
        return out

    def traps(self):
        """(r4) Dos de cuatro situaciones en las que ceder de más se ve siempre, que el resto del programa forma pocas veces: un campo leído
        después de ceder su variable, una lambda que captura lo que otro argumento ya cedió, un campo y la variable entera en la
        misma expresión, y dos `push` desde la misma lista. Con su propio azar: el resto del programa de cada semilla no cambia."""
        R, n = random.Random(f"trampas {self.seed}"), lambda: R.randint(1, 9)
        lst = lambda: "[" + ", ".join(str(n()) for _ in range(R.randint(1, 5))) + "]"
        rec = lambda: f'Tr {{ xs: {lst()}, t: "a" + text({n()}) }}'
        L, st = [], False
        for i, k in enumerate(R.sample(range(4), 2)):
            z, w, v = f"z{i}", f"w{i}", f"v{i}"
            see = lambda x: R.choice([f"print({x})", f"print(text({x}))"])
            if k == 0:          # la variable se cede entera y después se lee solo un campo
                b = [f"let {w} = {R.choice([f'[{z}]', f'Some({z})', f'push([{rec()}], {z})'])}", see(f"{z}.{R.choice(['xs', 't'])}"), see(w)]
            elif k == 1:        # el primer argumento cede; la lambda del segundo captura después
                cap = R.choice([f"len({z})", f"{z}[0]", f"len(text({z}))"])
                b = [f"let {w} = push(push({z}, {n()}), fold([1, 2], 0, fn(a: Int, b: Int) -> Int {{ return a + b * {cap} }}))", see(w)]
            elif k == 2:        # un campo y, después, la variable entera dos veces (con una sola se cedería ella y el campo se retiene aparte)
                y = R.choice([f"text({z}) + text({z})", f"text([{z}, {z}])", f'"\\({z}) \\({z})"'])
                b = [f"let {w} = push(push({z}.xs, {n()}), len({y}))", see(w)]
            else:               # dos versiones de la misma lista: la segunda no puede escribir en lo que ve la primera
                b = [f"let {w} = push({z}, {n()})", f"{z} = push({z}, {n() + 10})", see(w), see(z)]
                if R.random() < 0.5:
                    b.insert(2, f"let {v} = push({z}, {n() + 20})")
                    b += [f"{z} = push({z}, {n() + 30})", see(v)]
            st = st or k in (0, 2)
            b.insert(0, f"{'var' if k == 3 else 'let'} {z} = {rec() if k in (0, 2) else lst()}")
            form = R.randint(0, 2)
            L += ([f"for i{i} in 0..2 {{", *("    " + x for x in b), "}"] if form == 0 else [f"if {n()} > 0 {{", *("    " + x for x in b), "}"] if form == 1 else b)
        self.hit("trampa")
        # (el struct va detrás: `prune` quita cada función de apoyo sin uso con todo lo que la sigue hasta la siguiente)
        return "fn trampa() {\n" + "".join(f"    {x}\n" for x in L) + "}\n" + ("struct Tr { xs: List[Int], t: Text }\n" if st else "")

    def program(self):
        R = self.R
        files, two = {}, not self.mini and R.random() < (0.2 if self.small else 0.35)
        recs = []
        if two:     # los tipos y parte de las funciones viven en un módulo
            m = TYPES.replace("struct", "pub struct").replace("enum", "pub enum") + self.caps("pub ") + GENERIC
            for _ in range(R.randint(1, 3)):
                n, ps, rt = self.new("g"), [self.pick() for _ in range(R.randint(1, 3))], self.pick()
                m += self.function(n, ps, rt, "pub ")
                self.fns.append((n, ps, rt))
            r, rf = self.recursive("m.", "pub ")
            files["m.tnax"] = m + r
            recs += rf
            self.fns = [("m." + n, ps, rt) for n, ps, rt in self.fns]
            self.mod = "m."
            self.hit("módulo")
            src = 'import "m.tnax"\n' + self.caps()
        else:
            src = ("" if self.mini else TYPES) + self.caps()
        for _ in range(R.randint(0, 1) if self.mini else 1 if self.small else R.randint(2, 5)):
            n, ps, rt = self.new("f"), [self.pick() for _ in range(R.randint(1, 3))], self.pick()
            src += self.function(n, ps, rt)
            self.fns.append((n, ps, rt))
        r, rf = self.recursive("") if not self.small else ("", [])
        src += r
        recs += rf
        self.ret, self.inlam = None, False
        env = []
        body, _ = self.block(env, 2, R.randint(1, 2) if self.mini else R.randint(1, 3) if self.small else R.randint(5, 9), "    ")
        for n, ps, t in recs:
            body.append(f"    print({n}({self.ex(ps[0], 2, [])}, {self.ex(ps[1], 2, [])}, {R.randint(1, 6)}))")
        for n, ps, t in self.fns:
            body.append(f"    print({n}({', '.join(self.ex(p, 2, []) for p in ps)}))")
        for _ in range(R.randint(1, 2)):
            body += self.nested_stmts([], "    ")[0]
        src += GENERIC + self.traps()
        files["main.tnax"] = src + "fn main() {\n    trampa()\n" + "\n".join(body) + "\n}\n"
        return {f: self.prune(x) for f, x in files.items()}

    @staticmethod
    def prune(text):
        """Quita las funciones de apoyo (caps, GENERIC) que nadie usa: solo cuestan tiempo de gcc."""
        parts = re.split(r"(?m)^(?=(?:pub )?fn )", text)
        names = [re.match(r"(?:pub )?fn (\w+)", x) for x in parts]
        used = set(re.findall(r"\b(?:cap|mira|cruza)\d+\(|\b(?:ap|ult|mete)\(", re.sub(r"(?m)^(?:pub )?fn \w+", "", text)))
        return "".join(x for x, n in zip(parts, names)
                       if not n or not re.fullmatch(r"(cap|mira|cruza)\d+|ap|ult|mete", n[1]) or n[1] + "(" in used)


def program(seed):
    g = G(seed)
    files = g.program()
    return files, g.use


if __name__ == "__main__":
    import sys
    for f, s in program(int(sys.argv[1]))[0].items():
        print("//", f)
        print(s)
