#!/usr/bin/env python3
"""Rejilla y fuzz de K055 (Result de E/S que se pierde) con un oráculo independiente del compilador.

Uso: k55grid.py grid                  -> rejilla dirigida (programas válidos e inválidos por construcción)
     k55grid.py fuzz N SEMILLA        -> N programas aleatorios con oráculo por enumeración de caminos
Imprime una línea final con los contadores y sale con 1 si hay falsos positivos o falsos negativos.

Oráculo del fuzz (sin mirar el código del compilador): se ejecuta el programa en todos los caminos posibles
(cada `if` por una de sus ramas; cada bucle 0, 1 o 2 vueltas; `match` por una de sus ramas). Hay pérdida si, en algún
camino, se asigna una variable que aún guarda un valor de llamada sin leer, o si un valor de llamada se asigna en algún
camino y ningún camino lo lee. Contra el compilador:
  - si con ≤2 vueltas no hay pérdida, el compilador DEBE aceptar (si no: falso positivo);
  - si hay sobrescritura con ≤1 vuelta, o un valor que ni con ≤2 vueltas lo lee ningún camino, DEBE dar K055 (si no:
    falso negativo);
  - si la pérdida solo aparece como sobrescritura en la 2.ª vuelta de un bucle («arista de vuelta», SPEC §3), vale
    cualquiera de los dos resultados y se cuenta aparte.
Condiciones independientes entre sí (el análisis no es sensible a condiciones correlacionadas: SPEC §3)."""
import itertools, json, os, random, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TENAXO = [sys.executable, os.environ.get("K55_TENAXO") or os.path.join(ROOT, "tenaxo.py")]

# operaciones de E/S por tipo de Result: (llamada, relleno Ok)
OPS = {
    "Int": [('write_line(ctx, "a")', "Ok(0)"), ('write(ctx, "a")', "Ok(0)"), ('write_file(ctx, "f.txt", "x")', "Ok(0)")],
    "Text": [('read_file(ctx, "f.txt")', 'Ok("")')],
    "Maybe[Text]": [('read_line(ctx)', "Ok(None)")],
}
CHK = {"Int": "chk_Int", "Text": "chk_Text", "Maybe[Text]": "chk_Maybe"}


def check(src, tmpdir, name):
    p = os.path.join(tmpdir, name + ".tnax")
    open(p, "w").write(src)
    r = subprocess.run(TENAXO + ["check", p, "--json"], capture_output=True, timeout=60)
    try:
        j = json.loads(r.stdout)
    except Exception:
        return "CRASH:" + (r.stdout + r.stderr)[:200].decode("utf8", "replace")
    return "OK" if j.get("ok") else j.get("code", "?")


def reader(T, how, cnt):
    """Tres maneras de leer un Result: match, `?` (la función devuelve Result) y pasarlo a una función que lo mira."""
    def rd(v):
        n = next(cnt)
        if how == "match":
            return f"match {v} {{ Ok(q{n}) => {{ }} Err(e{n}) => {{ }} }}"
        if how == "try":
            return f"let u{n} = {v}?"
        return f"let b{n} = {CHK[T]}({v})"
    return rd


# --------------------------------------------------------------------------------------------- rejilla dirigida
def shapes(T, A, B, PH, PHE, R):
    """(válidos, con pérdida); cada uno (nombre, cuerpo). R(v) produce el código que lee la variable v."""
    ty = f"Result[{T}]"
    ok = [
        ("ph_if_else_err", lambda: f"var r: {ty} = {PHE}\nif c {{ r = {A} }} else {{ r = {B} }}\n{R('r')}"),
        ("ph_if_else_ok", lambda: f"var r: {ty} = {PH}\nif c {{ r = {A} }} else {{ r = {B} }}\n{R('r')}"),
        ("ph_assign", lambda: f"var r: {ty} = {PH}\nr = {A}\n{R('r')}"),
        ("ph_if_noelse", lambda: f"var r: {ty} = {PHE}\nif c {{ r = {A} }}\n{R('r')}"),
        ("ph_elseif_chain", lambda: f"var r: {ty} = {PH}\nif c {{ r = {A} }} else if d {{ r = {B} }} else {{ r = {A} }}\n{R('r')}"),
        ("ph_loop_read_each", lambda: f"var r: {ty} = {PH}\nvar i = 0\nwhile i < 3 {{\nr = {A}\n{R('r')}\ni = i + 1\n}}\n{R('r')}"),
        ("ph_loop_last_read_after", lambda: f"var r: {ty} = {PH}\nvar i = 0\nwhile i < 3 {{\n{R('r')}\nr = {A}\ni = i + 1\n}}\n{R('r')}"),
        ("ph_for_read_each", lambda: f"var r: {ty} = {PH}\nfor k in 0..3 {{\nr = {A}\n{R('r')}\n}}"),
        ("ph_foreach_read_each", lambda: f"var r: {ty} = {PH}\nfor x in [\"p\", \"q\"] {{\nr = {A}\n{R('r')}\n}}"),
        ("ph_match_arms", lambda: f"var r: {ty} = {PH}\nmatch {B} {{ Ok(m) => {{ r = {A} }} Err(m) => {{ r = {A} }} }}\n{R('r')}"),
        ("direct", lambda: f"let r = {A}\n{R('r')}"),
        ("seq_read_between", lambda: f"var r = {A}\n{R('r')}\nr = {B}\n{R('r')}"),
        ("read_both_branches", lambda: f"var r = {A}\nif c {{ {R('r')} }} else {{ {R('r')} }}\nr = {B}\n{R('r')}"),
        ("read_then_if_overwrite", lambda: f"var r = {A}\n{R('r')}\nif c {{ r = {B} }}\n{R('r')}"),
        ("overwrite_in_read_branch", lambda: f"var r = {A}\nif c {{ {R('r')}\nr = {B}\n{R('r')} }} else {{ {R('r')} }}"),
        ("alias_then_overwrite", lambda: f"var r = {A}\nvar s = r\nr = {B}\n{R('s')}\n{R('r')}"),
        ("two_vars", lambda: f"var r: {ty} = {PH}\nvar s: {ty} = {PH}\nr = {A}\ns = {B}\n{R('r')}\n{R('s')}"),
        ("return_after_read", lambda: f"var r = {A}\nif c {{ {R('r')}\nreturn Ok(1) }}\n{R('r')}"),
        ("return_in_branch_other_path_reads", lambda: f"var r = {A}\nif c {{ return Ok(1) }}\n{R('r')}"),
        ("rhs_reads_old", lambda: f"var r = {A}\nr = pass_{CHK[T]}(r)\n{R('r')}"),
        ("placeholder_never_replaced", lambda: f"var r: {ty} = {PH}\n{R('r')}"),
        ("placeholder_only_read_in_branch", lambda: f"var r: {ty} = {PH}\nif c {{ {R('r')} }}"),
        ("placeholder_never_used", lambda: f"var r: {ty} = {PHE}\nif c {{ r = {PH} }}"),
    ]
    bad = [
        ("lose_first_of_two", lambda: f"var r: {ty} = {PH}\nr = {A}\nr = {B}\n{R('r')}"),
        ("lose_init", lambda: f"var r = {A}\nr = {B}\n{R('r')}"),
        ("never_read", lambda: f"let r = {A}"),
        ("var_never_read", lambda: f"var r: {ty} = {PH}\nr = {A}"),
        ("lose_in_else", lambda: f"var r = {A}\nif c {{ {R('r')} }} else {{ r = {B} }}\n{R('r')}"),
        ("lose_in_then_chain", lambda: f"var r = {A}\nif c {{ r = {B} }} else if d {{ {R('r')} }}\n{R('r')}"),
        ("lose_inside_if", lambda: f"var r: {ty} = {PH}\nif c {{ r = {A}\nr = {B} }} else {{ r = {B} }}\n{R('r')}"),
        ("lose_if_no_else", lambda: f"var r: {ty} = {PH}\nif c {{ r = {A} }}\nr = {B}\n{R('r')}"),
        ("lose_in_loop_same_iter", lambda: f"var r: {ty} = {PH}\nvar i = 0\nwhile i < 3 {{\nr = {A}\nr = {B}\n{R('r')}\ni = i + 1\n}}"),
        ("lose_first_before_loop", lambda: f"var r = {A}\nvar i = 0\nwhile i < 3 {{\nr = {B}\n{R('r')}\ni = i + 1\n}}\n{R('r')}"),
        ("lose_for", lambda: f"var r: {ty} = {PH}\nfor k in 0..3 {{\nr = {A}\nr = {B}\n{R('r')}\n}}"),
        ("loop_never_read", lambda: f"var r: {ty} = {PH}\nvar i = 0\nwhile i < 3 {{\nr = {A}\ni = i + 1\n}}"),
        ("lose_by_placeholder", lambda: f"var r = {A}\nr = {PH}\n{R('r')}"),
        ("lose_last_after_read", lambda: f"var r = {A}\n{R('r')}\nr = {B}"),
        ("lose_in_match_arm", lambda: f"var r: {ty} = {PH}\nmatch {B} {{ Ok(m) => {{ r = {A}\nr = {A} }} Err(m) => {{ r = {A} }} }}\n{R('r')}"),
        ("foreach_lose", lambda: f"var r: {ty} = {PH}\nfor x in [\"p\", \"q\"] {{\nr = {A}\nr = {B}\n{R('r')}\n}}"),
        ("let_in_branch_never_read", lambda: f"if c {{ let r = {A} }}"),
        ("lose_via_return_path_only", lambda: f"var r = {A}\nif c {{ return Ok(1) }}\nr = {B}\n{R('r')}"),
        ("param_ignored", lambda: f"IGN\n{A}"),
    ]
    return ok, bad


def build(T, body):
    extra = "".join(f"fn {CHK[x]}(r: Result[{x}]) -> Bool {{\n    match r {{ Ok(q) => {{ return true }} Err(e) => {{ return false }} }}\n}}\n"
                    f"fn pass_{CHK[x]}(r: Result[{x}]) -> Result[{x}] {{\n    return r\n}}\n" for x in CHK)
    if body.startswith("IGN\n"):      # función de usuario que ignora su parámetro Result
        call = body[4:]
        return (f"use io\n{extra}fn ign(x: Result[{T}]) {{\n}}\nfn t(ctx: Ctx) -> Result[Int] {{\n    ign({call})\n    return Ok(1)\n}}\n"
                f"fn main(ctx: Ctx) {{\n    match t(ctx) {{ Ok(q) => {{ }} Err(e) => {{ }} }}\n}}\n")
    return (f"use io\n{extra}fn t(ctx: Ctx, c: Bool, d: Bool) -> Result[Int] {{\n{body}\n    return Ok(0)\n}}\n"
            f"fn main(ctx: Ctx) {{\n    match t(ctx, true, false) {{ Ok(q) => {{ }} Err(e) => {{ }} }}\n}}\n")


def grid():
    tmp = tempfile.mkdtemp(prefix="k55grid-")
    jobs = []
    for T, ops in OPS.items():
        for (A, PH), (B, _) in itertools.product(ops, ops):
            PHE = 'Err("sin escribir")'
            for how in ("match", "try", "chk"):
                R = reader(T, how, itertools.count())
                ok, bad = shapes(T, A, B, PH, PHE, R)
                for nm, mk in ok:
                    jobs.append((f"{T}|{A}|{B}|{how}|{nm}", T, mk(), "OK"))
                for nm, mk in bad:
                    jobs.append((f"{T}|{A}|{B}|{how}|{nm}", T, mk(), "K055"))

    def work(ix_job):
        ix, (nm, T, body, exp) = ix_job
        return nm, exp, check(build(T, body), tmp, f"g{ix}")
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(work, enumerate(jobs)))
    fp = [(n, g) for n, e, g in res if e == "OK" and g != "OK"]
    fn = [(n, g) for n, e, g in res if e == "K055" and g != "K055"]
    nv = sum(1 for _, e, _ in res if e == "OK")
    ni = sum(1 for _, e, _ in res if e == "K055")
    for n, g in fp[:15]:
        print("FALSO POSITIVO", n, g)
    for n, g in fn[:15]:
        print("FALSO NEGATIVO", n, g)
    print(f"rejilla K055: programas {len(res)} (válidos {nv}, con pérdida {ni}) falsos_positivos {len(fp)} falsos_negativos {len(fn)}")
    return 1 if fp or fn else 0


# --------------------------------------------------------------------------------------------- fuzz con oráculo
class G:
    def __init__(self, rnd, T):
        self.rnd, self.T, self.n, self.nsites, self.loops = rnd, T, 0, 0, 0
        self.ops = OPS[T]

    def src(self):
        return self.rnd.choice(self.ops)[0]

    def ph(self):
        return self.rnd.choice([self.ops[0][1], 'Err("x")'])

    def stmt(self, depth, last):
        rnd = self.rnd
        kinds = ["assign", "assign", "read", "read", "ph"]
        if depth < 3:
            kinds += ["if", "if", "ifelse", "match"] + (["while", "for"] if self.loops < 2 else [])
        if last and depth > 0:
            kinds += ["return"]
        k = rnd.choice(kinds)
        v = rnd.choice(["r", "q"])
        if k == "assign":
            self.nsites += 1
            return ("assign", v, self.src(), self.nsites)
        if k == "ph":
            return ("ph", v, self.ph())
        if k == "read":
            self.n += 1
            return ("read", v, rnd.choice(["match", "try", "chk"]), self.n)
        if k == "return":
            return ("return",)
        if k == "if":
            return ("if", self.block(depth + 1), None)
        if k == "ifelse":
            a = self.block(depth + 1)
            b = self.block(depth + 1)
            if a[-1][0] == "return" and b[-1][0] == "return":
                b = b[:-1] + [("ph", "r", self.ph())]
            return ("if", a, b)
        if k in ("while", "for"):
            self.loops += 1
            lid = self.loops
            return (k, self.block(depth + 1), lid)
        if k == "match":
            a = self.block(depth + 1)
            b = self.block(depth + 1)
            if a[-1][0] == "return" and b[-1][0] == "return":
                b = b[:-1] + [("ph", "r", self.ph())]
            self.n += 1
            return ("match", self.src(), a, b, self.n)

    def block(self, depth):
        n = self.rnd.randint(1, 3)
        out = []
        for i in range(n):
            s = self.stmt(depth, i == n - 1)
            out.append(s)
            if s[0] == "return":
                break
            if s[0] == "assign" and self.rnd.random() < 0.6:      # lo habitual: se lee lo que se acaba de asignar
                self.n += 1
                out.append(("read", s[1], self.rnd.choice(["match", "try", "chk"]), self.n))
        return out

    def program(self):
        rnd = self.rnd
        init = {}
        for v in ("r", "q"):
            self.nsites += 1
            init[v] = ("src", self.src(), self.nsites) if rnd.random() < 0.5 else ("ph", self.ph(), 0)
        body = self.block(0)
        if body[-1][0] == "return":
            body[-1] = ("ph", "r", self.ph())
        tail = []
        for v in ("r", "q"):
            if rnd.random() < 0.7:
                self.n += 1
                tail.append(("read", v, rnd.choice(["match", "try", "chk"]), self.n))
        return init, body + tail


def render(T, prog):
    init, body = prog
    ty = f"Result[{T}]"
    lines = [f"    var {v}: {ty} = {init[v][1]}" for v in ("r", "q")]

    def blk(stmts, ind):
        out = []
        for s in stmts:
            out += st(s, ind)
        return out

    def st(s, ind):
        p = "    " * ind
        k = s[0]
        if k in ("assign", "ph"):
            return [f"{p}{s[1]} = {s[2]}"]
        if k == "return":
            return [f"{p}return Ok(1)"]
        if k == "read":
            _, v, how, n = s
            if how == "match":
                return [f"{p}match {v} {{ Ok(q{n}) => {{ }} Err(e{n}) => {{ }} }}"]
            if how == "try":
                return [f"{p}let u{n} = {v}?"]
            return [f"{p}let b{n} = {CHK[T]}({v})"]
        if k == "if":
            out = [f"{p}if c {{"] + blk(s[1], ind + 1)
            if s[2] is not None:
                out += [f"{p}}} else {{"] + blk(s[2], ind + 1)
            return out + [f"{p}}}"]
        if k == "while":
            return [f"{p}while c {{"] + blk(s[1], ind + 1) + [f"{p}}}"]
        if k == "for":
            return [f"{p}for k{s[2]} in 0..3 {{"] + blk(s[1], ind + 1) + [f"{p}}}"]
        if k == "match":
            return ([f"{p}match {s[1]} {{", f"{p}    Ok(m{s[4]}) => {{"] + blk(s[2], ind + 2) + [f"{p}    }}", f"{p}    Err(m{s[4]}) => {{"]
                    + blk(s[3], ind + 2) + [f"{p}    }}", f"{p}}}"])
        raise AssertionError(k)
    return "\n".join(lines + blk(body, 1))


def oracle(prog, maxit):
    """True si hay pérdida. Estado: var -> sitio pendiente o None. Se exploran todos los caminos."""
    init, body = prog
    loss = [False]
    executed, observed = set(), set()

    def run(stmts, i, st, k):
        if i == len(stmts):
            return k(st)
        s = stmts[i]
        nxt = lambda st2: run(stmts, i + 1, st2, k)
        kind = s[0]
        if kind == "assign":
            _, v, _, site = s
            if st[v] is not None:
                loss[0] = True
            executed.add(site)
            return nxt({**st, v: site})
        if kind == "ph":
            _, v, _ = s
            if st[v] is not None:
                loss[0] = True
            return nxt({**st, v: None})
        if kind == "return":
            return
        if kind == "read":
            v = s[1]
            if st[v] is not None:
                observed.add(st[v])
            return nxt({**st, v: None})
        if kind == "if":
            run(s[1], 0, st, nxt)
            if s[2] is not None:
                run(s[2], 0, st, nxt)
            else:
                nxt(st)
            return
        if kind == "match":
            run(s[2], 0, st, nxt)
            run(s[3], 0, st, nxt)
            return
        if kind in ("while", "for"):
            def loop(st2, n):
                nxt(st2)                      # salir tras n vueltas
                if n < maxit:
                    run(s[1], 0, st2, lambda st3: loop(st3, n + 1))
            loop(st, 0)
            return
        raise AssertionError(kind)
    st0 = {}
    for v in ("r", "q"):
        kind, _, site = init[v]
        if kind == "src":
            executed.add(site)
            st0[v] = site
        else:
            st0[v] = None
    run(body, 0, st0, lambda st: None)
    return loss[0], bool(executed - observed)     # (se pierde por sobrescritura, hay un valor que ningún camino lee)


def fuzz(n, seed):
    tmp = tempfile.mkdtemp(prefix="k55fz-")
    cases = []
    for i in range(n):
        rnd = random.Random(seed * 1000003 + i)
        T = rnd.choice(["Int", "Int", "Text", "Maybe[Text]"])
        prog = G(rnd, T).program()
        cases.append((i, T, prog, oracle(prog, 1), oracle(prog, 2)))     # (sobrescritura, nunca leído) con ≤1 y ≤2 vueltas

    def work(c):
        i, T, prog, t1, t2 = c
        src = build(T, render(T, prog))
        return c, src, check(src, tmp, f"z{seed}_{i}")
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(work, cases))
    fp = fnn = hole = bad_gen = valid = loss = shown = 0
    for (i, T, prog, t1, t2), src, got in res:
        if got not in ("OK", "K055"):
            bad_gen += 1
            if shown < 5:
                print(f"--- generador inválido: {got} (caso {i}, semilla {seed})\n{src}")
                shown += 1
            continue
        if not (t2[0] or t2[1]):
            valid += 1
            if got != "OK":
                fp += 1
                if shown < 5:
                    print(f"--- FALSO POSITIVO (caso {i}, semilla {seed})\n{src}")
                    shown += 1
        elif t1[0] or t2[1]:       # sobrescritura con ≤1 vuelta, o un valor que ni con 2 vueltas se lee
            loss += 1
            if got != "K055":
                fnn += 1
                if shown < 5:
                    print(f"--- FALSO NEGATIVO (caso {i}, semilla {seed})\n{src}")
                    shown += 1
        else:
            hole += 1
    print(f"fuzz K055: casos {n} válidos {valid} con_pérdida {loss} solo_arista_de_vuelta {hole} generador_inválido {bad_gen} "
          f"falsos_positivos {fp} falsos_negativos {fnn}")
    return 1 if fp or fnn or bad_gen else 0


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "grid":
        sys.exit(grid())
    if len(sys.argv) >= 4 and sys.argv[1] == "fuzz":
        sys.exit(fuzz(int(sys.argv[2]), int(sys.argv[3])))
    print(__doc__)
    sys.exit(2)
