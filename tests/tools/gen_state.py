#!/usr/bin/env python3
"""Estado «en curso» del generador (clase Gen) y del formateador (Formatter): comprueba que ninguna expresión, lambda ni función deja
cambiado un campo que pertenece a lo que la rodea (B1 de la auditoría global r3: `self.upd` borrado desde dentro de una lambda).

  gen_state.py [--tenaxo RUTA] [ARCHIVO.tnax ...] [--semillas N]

Se envuelven Gen._ex, Gen.lambda_ y Gen.gen_fn: se anotan TODOS los campos del objeto antes y después. Un campo que cambia y no está en la
lista de acumuladores de abajo es un fallo; así, un campo nuevo obliga a decidir a qué grupo pertenece. Además, al empezar el cuerpo de una
lambda, lo que es de la instrucción de fuera debe estar vacío o ser lo de la lambda. Código 1 si hay algún fallo."""
import importlib.util, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# Solo crecen o son memoria de un cálculo que no depende de dónde se esté: no hay nada que reponer.
ACUM = {"types", "mangle_memo", "reach_memo", "reach_order", "managed_memo", "size_memo", "open_memo", "expo_memo", "node_t", "written",
        "tmp", "n_own", "own_tmps", "spent", "lam_count", "lambda_defs", "env_defs", "adapters", "extra", "instances", "queue", "instance_nodes",
        "uses_io", "uses_parse", "io_used", "text_used", "live"}
# Los pone la instrucción (set_stmt_expr / return) y los usa solo la expresión que viene detrás; una llamada los puede consumir.
CONSUME = {"tail_node"}
# Aviso dejado para UNA lambda (por id de su nodo): hof/block lo ponen y esa lambda lo recoge. Vacío al empezar cada función.
BUZON = {"borrow"}


def load(path):
    spec = importlib.util.spec_from_file_location("tenaxo_state", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def snap(g):
    """Campo -> huella. Listas y conjuntos: identidad y longitud; lo demás, identidad (o valor si es simple)."""
    out = {}
    for k, v in vars(g).items():
        if k in ACUM | BUZON or k.startswith("_t_"):
            continue
        if isinstance(v, (list, dict, set)):
            out[k] = (id(v), len(v))
        elif v is None or isinstance(v, (int, str, bool, frozenset, tuple)):
            out[k] = v
        else:
            out[k] = id(v)
    if "scopes" in out:
        out["scopes"] = (id(g.scopes), tuple(id(s) for s in g.scopes))
    return out


def install(m, fails, seen):
    G = m.Gen
    ex0, lam0, fn0, blk0 = G._ex, G.lambda_, G.gen_fn, G.block

    def cmp(where, a, b, grow=()):
        for k in set(a) | set(b):
            if k in grow:
                if isinstance(a.get(k), tuple) and (a[k][0] != b[k][0] or a[k][1] > b[k][1]):
                    fails.append(f"{where}: '{k}' ya no es el de antes")
            elif a.get(k) != b.get(k):
                fails.append(f"{where}: '{k}' cambia de {str(a.get(k))[:60]} a {str(b.get(k))[:60]}")

    # sites/trail/outer_log/out crecen dentro de la expresión (C emitido, lecturas de K055); lam.caps no se ve (identidad de lam)
    GROW = ("out", "trail", "outer_log", "sites")

    def ex(self, e, want):
        a = snap(self)
        r = ex0(self, e, want)
        seen["_ex"] = seen.get("_ex", 0) + 1
        b = snap(self)
        for k in CONSUME:
            if b.get(k) is None:
                a.pop(k, None), b.pop(k, None)
        cmp(f"_ex({e['k']})", a, b, GROW)
        return r

    def lam(self, e):
        a, tok = snap(self), self.tail_node
        if tok is not None:
            fails.append("lambda_: una llamada de cola pendiente entra en la lambda")
        self._t_lambda = True
        r = lam0(self, e)
        seen["lambda_"] = seen.get("lambda_", 0) + 1
        if id(e) in self.borrow:
            fails.append("lambda_: no recoge su aviso de `borrow`")
        cmp("lambda_", a, snap(self), GROW)
        return r

    def block(self, stmts):
        if vars(self).get("_t_lambda"):
            self._t_lambda = False
            seen["cuerpo de lambda"] = seen.get("cuerpo de lambda", 0) + 1
            if self.movable or self.sites or self.trail or self.outer_log or self.no_touch or self.tail_node is not None or len(self.scopes) != 1:
                fails.append("cuerpo de lambda: hereda estado de la instrucción de fuera")
        return blk0(self, stmts)

    def gen_fn(self, f, sub, cname):
        for k, vacio in (("upd", None), ("tail_node", None), ("no_touch", False), ("sites", []), ("borrow", {})):
            if getattr(self, k) != vacio:
                fails.append(f"gen_fn({f['name']}): empieza con {k} = {getattr(self, k)!r}"[:160])
        seen["gen_fn"] = seen.get("gen_fn", 0) + 1
        if self._t_fn:
            fails.append("gen_fn: se genera una función a mitad de otra")
        self._t_fn = True
        try:
            return fn0(self, f, sub, cname)
        finally:
            self._t_fn = False
    G._t_fn = False
    G._ex, G.lambda_, G.block, G.gen_fn = ex, lam, block, gen_fn
    F = m.Formatter
    fex0, fst0 = F.ex, F.stmt

    def fsnap(f):
        return {"out": (id(f.out), len(f.out)), "nogap": f.nogap, "inl": f.inl, "sdepth": f.sdepth, "last_src": f.last_src, "force_blank": f.force_blank}

    def fex(self, e, ind):
        a = fsnap(self)
        r = fex0(self, e, ind)
        cmp(f"Formatter.ex({e['k']})", a, fsnap(self))
        seen["Formatter.ex"] = seen.get("Formatter.ex", 0) + 1
        return r

    def fst(self, st, ind):
        a = {k: v for k, v in fsnap(self).items() if k in ("nogap", "inl", "sdepth")}
        fst0(self, st, ind)
        cmp("Formatter.stmt", a, {k: v for k, v in fsnap(self).items() if k in a})
        bad = [d for d, _ in self.deferred if d > self.sdepth]
        if bad:
            fails.append("Formatter.stmt: queda un comentario diferido de un bloque ya cerrado")
    F.ex, F.stmt = fex, fst


def main(a):
    opt = lambda n, v: a[a.index(n) + 1] if n in a else v
    m = load(opt("--tenaxo", os.path.join(HERE, "..", "..", "tenaxo.py")))
    fails, seen = [], {}
    install(m, fails, seen)
    files = [x for i, x in enumerate(a) if x.endswith(".tnax") and a[i - 1] != "--tenaxo"]
    if not files:
        for d, _, fs in os.walk(os.path.join(HERE, "..")):
            files += [os.path.join(d, f) for f in fs if f.endswith(".tnax")]
        for d, _, fs in os.walk(os.path.join(HERE, "..", "..", "ejemplos")):
            files += [os.path.join(d, f) for f in fs if f.endswith(".tnax")]
    n = bad = 0

    def one(name, src, path):
        nonlocal n, bad
        for what in ("run", "ignore", "fmt"):
            fails.clear()
            try:
                m.fmt_source(src) if what == "fmt" else m.compile_src(src, path, tests=what)
            except m.TenaxoError:
                continue        # (tras un error no se sigue: el estado ya no importa)
            n += 1
            if fails:
                bad += 1
                if bad <= 20:
                    print(f"FALLO {name} ({what}): {len(fails)}: " + " | ".join(dict.fromkeys(fails[:6])))
    for f in sorted(files):
        one(os.path.basename(f), open(f, "rb").read(), f)
    import gen_prop, tempfile
    with tempfile.TemporaryDirectory() as d:
        for s in range(int(opt("--semillas", "60"))):
            fs, _ = gen_prop.program(s)
            for f, x in fs.items():
                open(os.path.join(d, f), "w", encoding="utf-8").write(x)
            one(f"gen_prop {s}", fs["main.tnax"].encode(), os.path.join(d, "main.tnax"))
    print(f"estado: {n} programas, {bad} con fallos;", seen)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.setrecursionlimit(20000)
    sys.exit(main(sys.argv[1:]))
