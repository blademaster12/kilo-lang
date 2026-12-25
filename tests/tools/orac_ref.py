#!/usr/bin/env python3
"""(copia del oráculo del árbitro, ronda 4; se usa como prueba externa de K055)
Oráculo propio K055 (árbitro r4). Definición tomada de SPEC §3 (a)-(c), no de k55grid.py.
Programa = AST pequeño; semántica = exploración exacta del conjunto de estados (todas las ramas posibles,
bucles 0..K vueltas). Estado: var -> (sitio|None, leído). Eventos globales: pérdida por sobrescritura, sitios leídos.
Esperado: K055 si (sobrescritura de valor de llamada sin leer con K=1) o (sitio que ningún camino lee con K=2);
OK si con K=2 no hay ninguna pérdida; cualquiera si la única pérdida es por arista de vuelta (hueco SPEC §3 (2))."""
import random, sys, os, subprocess, json, time

VARS = ["a", "b"]

class Gen:
    def __init__(self, rnd, mode):
        self.r = rnd; self.n = 0; self.mode = mode; self.sites = 0; self.decls = []
    def fresh(self, p):
        self.n += 1; return f"{p}{self.n}"
    def site(self):
        self.sites += 1; return self.sites
    def rhs(self, v):
        r = self.r.random()
        if r < 0.5: return ("call", self.site(), self.r.choice(["wl", "wl", "wf", "fw"]))
        if r < 0.75: return ("fill", self.r.choice(["Ok(0)", "Err(\"x\")", "Ok(1 + 2)"]))
        if r < 0.87: return ("alias", self.site(), [x for x in VARS if x != v][0])
        return ("self", self.site(), v)       # v = sig(ctx, v)
    def block(self, depth, maxn):
        out = []
        n = self.r.randint(1, maxn)
        for i in range(n):
            s = self.stmt(depth)
            out.append(s)
            if s[0] == "ret" or term(s): break
            if s[0] == "asg" and s[2][0] != "fill" and self.r.random() < 0.5:
                out.append(("read", s[1], self.r.choice(["match", "chk", "interp", "q", "pass"])))
        return out
    def stmt(self, depth):
        r = self.r.random()
        v = self.r.choice(VARS)
        if depth <= 0: r = r * 0.45
        if r < 0.18: return ("asg", v, self.rhs(v))
        if r < 0.38: return ("read", v, self.r.choice(["match", "chk", "interp", "q", "pass"]))
        if r < 0.41: return ("let", self.fresh("l"), self.site(), self.r.random() < 0.6)
        if r < 0.45: return ("ret", self.r.choice(["a", "b", "ok"]))
        if r < 0.62:
            c = self.cond()
            th = self.block(depth - 1, 3)
            el = None; eif = None
            x = self.r.random()
            if x < 0.45: el = self.block(depth - 1, 3)
            elif x < 0.6: eif = (self.cond(), self.block(depth - 1, 2)); el = self.block(depth - 1, 2) if self.r.random() < .5 else None
            return ("if", c, th, eif, el)
        if r < 0.72:
            return ("mmatch", self.fresh("x"), self.block(depth - 1, 3), self.block(depth - 1, 3))
        if r < 0.86:
            return ("while", self.fresh("i"), self.cond() if self.r.random() < 0.4 else None, self.block(depth - 1, 3))
        return ("for", self.fresh("y"), self.r.random() < 0.5, self.block(depth - 1, 3))
    def cond(self):
        x = self.r.random()
        if x < 0.7: return ("p", self.r.choice(["p1", "p2", "p3"]))
        return ("chk", self.r.choice(VARS))

def term(s):
    if s[0] == "ret": return True
    if s[0] == "if":
        if s[4] is None: return False
        bs = [s[2], s[4]] + ([s[3][1]] if s[3] is not None else [])
        return all(b and term(b[-1]) for b in bs)
    if s[0] == "mmatch":
        return all(b and term(b[-1]) for b in (s[2], s[3]))
    return False

# ---------------- emisión Tenaxo
def em_rhs(rhs):
    k = rhs[0]
    if k == "fill": return rhs[1]
    if k == "call":
        return {"wl": f'write_line(ctx, "s{rhs[1]}")', "wf": f'write_file(ctx, "o{rhs[1]}.txt", "z")', "fw": f'wr(ctx, {rhs[1]})'}[rhs[2]]
    if k == "alias": return rhs[2]
    if k == "self": return f"sig(ctx, {rhs[2]})"

def em_cond(c):
    return c[1] if c[0] == "p" else f"chk({c[1]})"

def em_block(b, ind, g):
    out = []
    sp = "    " * ind
    for s in b:
        k = s[0]
        if k == "asg": out.append(f"{sp}{s[1]} = {em_rhs(s[2])}")
        elif k == "read":
            v, how = s[1], s[2]
            if how == "match": out.append(f"{sp}match {v} {{ Ok(n) => {{ }} Err(e) => {{ }} }}")
            elif how == "chk": out.append(f"{sp}if chk({v}) {{ g = g + 1 }}")
            elif how == "interp": out.append(f'{sp}match write_line(ctx, "v \\({v})") {{ Ok(n) => {{ }} Err(e) => {{ }} }}')
            elif how == "q": out.append(f"{sp}let {g.fresh('q')} = {v}?")
            elif how == "pass": out.append(f"{sp}g = g + cnt({v})")
        elif k == "let":
            out.append(f'{sp}let {s[1]} = write_line(ctx, "l{s[2]}")')
            if s[3]: out.append(f"{sp}match {s[1]} {{ Ok(n) => {{ }} Err(e) => {{ }} }}")
        elif k == "ret":
            out.append(f"{sp}return {'Ok(0)' if s[1] == 'ok' else s[1]}")
        elif k == "if":
            out.append(f"{sp}if {em_cond(s[1])} {{")
            out += em_block(s[2], ind + 1, g)
            if s[3] is not None:
                out.append(f"{sp}}} else if {em_cond(s[3][0])} {{")
                out += em_block(s[3][1], ind + 1, g)
            if s[4] is not None:
                out.append(f"{sp}}} else {{")
                out += em_block(s[4], ind + 1, g)
            out.append(f"{sp}}}")
        elif k == "mmatch":
            out.append(f"{sp}match mb {{")
            out.append(f"{sp}    Some({s[1]}) => {{")
            out += em_block(s[2], ind + 2, g)
            out.append(f"{sp}    }}")
            out.append(f"{sp}    None => {{")
            out += em_block(s[3], ind + 2, g)
            out.append(f"{sp}    }}")
            out.append(f"{sp}}}")
        elif k == "while":
            i = s[1]
            out.append(f"{sp}var {i} = 0")
            c = f"{i} < 2" if s[2] is None else f"{em_cond(s[2])} and {i} < 2"
            out.append(f"{sp}while {c} {{")
            out += em_block(s[3], ind + 1, g)
            if not s[3] or not term(s[3][-1]):
                out.append(f"{sp}    {i} = {i} + 1")
            out.append(f"{sp}}}")
        elif k == "for":
            if s[2]: out.append(f"{sp}for {s[1]} in xs {{")
            else: out.append(f"{sp}for {s[1]} in 0..nn {{")
            out += em_block(s[3], ind + 1, g)
            out.append(f"{sp}}}")
    return out

def emit(prog, g, mode):
    init, body, fin = prog
    L = ["use io",
         "fn chk(r: Result[Int]) -> Bool {", "    match r { Ok(n) => { return true } Err(e) => { return false } }", "}",
         "fn cnt(r: Result[Int]) -> Int {", "    match r { Ok(n) => { return n } Err(e) => { return 0 } }", "}",
         "fn sig(ctx: Ctx, r: Result[Int]) -> Result[Int] {", "    match r { Ok(n) => { return write_line(ctx, \"sig\") } Err(e) => { return Err(e) } }", "}",
         "fn wr(ctx: Ctx, k: Int) -> Result[Int] {", "    return write_line(ctx, text(k))", "}"]
    hdr = "ctx: Ctx, p1: Bool, p2: Bool, p3: Bool, mb: Maybe[Int], xs: List[Int], nn: Int"
    inner = []
    for v in VARS:
        rhs = init[v]
        if rhs[0] == "fill": inner.append(f"    var {v}: Result[Int] = {rhs[1]}")
        else: inner.append(f"    var {v} = {em_rhs(rhs)}")
    inner.append("    var g = 0")
    inner += em_block(body, 1, g)
    if not body or not term(body[-1]):
        inner.append(f"    return {'Ok(g)' if fin == 'ok' else fin}")
    if mode == "fn":
        L.append(f"fn body({hdr}) -> Result[Int] {{")
        L += inner
        L.append("}")
        call = "body(ctx, true, false, true, Some(1), [1, 2], 2)"
        L.append("fn main(ctx: Ctx) {")
    else:   # lambda: el mismo cuerpo dentro de una lambda (captura ctx)
        L.append("fn main(ctx: Ctx) {")
        L.append(f"    let body = fn(p1: Bool, p2: Bool, p3: Bool, mb: Maybe[Int], xs: List[Int], nn: Int) -> Result[Int] {{")
        L += ["    " + x for x in inner]
        L.append("    }")
        call = "body(true, false, true, Some(1), [1, 2], 2)"
    L.append(f"    match {call} {{ Ok(k) => {{ }} Err(e) => {{ }} }}")
    L.append("}")
    return "\n".join(L) + "\n"

# ---------------- oráculo: exploración de conjuntos de estados
class Orc:
    def __init__(self, K):
        self.K = K; self.loss = set(); self.observed = set(); self.allsites = set()
    def rd(self, st, v):
        s, r = st[v]
        if s is not None: self.observed.add(s)
        d = dict(st); d[v] = (s, True); return d
    def assign(self, st, v, site, where):
        s, r = st[v]
        if s is not None and not r: self.loss.add(where)
        d = dict(st); d[v] = (site, False); return d
    def eval_rhs(self, st, v, rhs, where):
        k = rhs[0]
        if k == "fill": return self.assign(st, v, None, where)
        if k == "call": self.allsites.add(rhs[1]); return self.assign(st, v, rhs[1], where)
        # alias / self: lee la otra (o la misma) variable y crea un sitio nuevo
        self.allsites.add(rhs[1])
        st = self.rd(st, rhs[2])
        return self.assign(st, v, rhs[1], where)
    def cond(self, st, c):
        if c[0] == "chk": return self.rd(st, c[1])
        return st
    def block(self, states, b):
        """states: lista de estados (dict). Devuelve (estados que siguen)."""
        cur = states
        for idx, s in enumerate(b):
            cur = self.stmt(cur, s)
            cur = dedup(cur)
            if not cur: break
        return cur
    def stmt(self, states, s):
        k = s[0]
        out = []
        if k == "asg":
            return [self.eval_rhs(st, s[1], s[2], id(s)) for st in states]
        if k == "read":
            res = []
            for st in states:
                st2 = self.rd(st, s[1])
                res.append(st2)          # `?`: el camino de salida no pierde nada nuevo (las vars son locales)
            return res
        if k == "let":
            self.allsites.add(s[2])
            if s[3]: self.observed.add(s[2])
            return states
        if k == "ret":
            for st in states:
                if s[1] != "ok": self.rd(st, s[1])
            return []
        if k == "if":
            res = []
            sts = [self.cond(st, s[1]) for st in states]
            res += self.block(sts, s[2])
            rest = sts
            if s[3] is not None:
                sts2 = [self.cond(st, s[3][0]) for st in rest]
                res += self.block(sts2, s[3][1])
                rest = sts2
            if s[4] is not None: res += self.block(rest, s[4])
            else: res += rest
            return res
        if k == "mmatch":
            return self.block(states, s[2]) + self.block(states, s[3])
        if k in ("while", "for"):
            c = s[2] if k == "while" else None
            res = []
            cur = states
            for it in range(self.K + 1):
                if c is not None and c is not True and c is not False: cur = [self.cond(st, c) for st in cur]
                res += cur                          # sale aquí
                if it == self.K: break
                cur = dedup(self.block(cur, s[3]))
                if not cur: break
            return res
        raise ValueError(k)

def key(st): return tuple(sorted(st.items()))
def dedup(sts):
    seen = {}
    for st in sts: seen[key(st)] = st
    return list(seen.values())

def oracle(prog):
    init, body, fin = prog
    res = {}
    for K in (1, 2):
        o = Orc(K)
        st = {}
        for v in VARS:
            rhs = init[v]
            if rhs[0] == "call": o.allsites.add(rhs[1]); st[v] = (rhs[1], False)
            else: st[v] = (None, True)
        ends = o.block([st], body)
        if not body or not term(body[-1]):
            for e in ends:
                if fin != "ok": o.rd(e, fin)
        res[K] = (bool(o.loss), o.allsites - o.observed)
    over1, never1 = res[1]
    over2, never2 = res[2]
    if over1 or never2: return "K055"
    if over2: return "ANY"
    return "OK"

def gen(seed, mode):
    rnd = random.Random(seed)
    g = Gen(rnd, mode)
    init = {}
    for v in VARS:
        init[v] = ("call", g.site(), "wl") if rnd.random() < 0.4 else ("fill", rnd.choice(["Ok(0)", "Err(\"ini\")"]))
    body = g.block(rnd.randint(1, 3), 6)
    if not (body and term(body[-1])):
        for v in VARS:
            if rnd.random() < 0.6: body.append(("read", v, rnd.choice(["match", "chk", "interp", "q", "pass"])))
    fin = rnd.choice(["a", "b", "ok", "ok"])
    return (init, body, fin), g

# TENAXO o TENAXO_TEST_TARGET: otra copia de tenaxo.py; si no, la de este mismo árbol
TENAXO = (os.environ.get("TENAXO") or os.environ.get("TENAXO_TEST_TARGET")
        or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tenaxo.py"))
def check(path, tenaxo=TENAXO):
    p = subprocess.run(["python3", tenaxo, "check", path, "--json"], capture_output=True, text=True, timeout=120)
    try:
        j = json.loads(p.stdout.strip().splitlines()[0])
    except Exception:
        return "PARSE?", p.stdout + p.stderr
    if j.get("ok"): return "OK", ""
    errs = j.get("errors") or [j]
    codes = sorted(set(e.get("code") for e in errs))
    return ",".join(c for c in codes if c), p.stdout

if __name__ == "__main__":
    out = sys.argv[1]; s0 = int(sys.argv[2]); N = int(sys.argv[3]); mode = sys.argv[4] if len(sys.argv) > 4 else "fn"
    tenaxo = sys.argv[5] if len(sys.argv) > 5 else TENAXO
    os.makedirs(out, exist_ok=True)
    stats = {}
    bad = []
    for seed in range(s0, s0 + N):
        prog, g = gen(seed, mode)
        src = emit(prog, g, mode)
        exp = oracle(prog)
        p = f"{out}/p{seed}.tnax"
        open(p, "w").write(src)
        got, raw = check(p, tenaxo)
        verdict = "ok"
        if got not in ("OK", "K055"): verdict = "OTRO:" + got
        elif exp == "K055" and got == "OK": verdict = "FN"
        elif exp == "OK" and got == "K055": verdict = "FP"
        stats[(exp, got, verdict)] = stats.get((exp, got, verdict), 0) + 1
        if verdict != "ok":
            bad.append((seed, exp, got, verdict, raw[:300]))
        else:
            os.remove(p)
    for k, v in sorted(stats.items()): print(k, v)
    for b in bad[:40]: print("BAD", b)
    json.dump(bad, open(f"{out}/bad.json", "w"))
