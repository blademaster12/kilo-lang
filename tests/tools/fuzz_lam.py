#!/usr/bin/env python3
"""(r4) Fuzz K055 con lambdas que capturan Results + condiciones con and/or. Programas válidos por construcción:
cada Result local (let rN = write_line(..)) se lee en su cuerpo (match / ok(r) / capturado por una lambda posterior, en cualquier
profundidad y por map/filter/fold/sort_by, let-lambda o llamada directa). Esperado: OK. Variante «mutante»: se añade un
`let w = write_line(..)` sin leer en un cuerpo cualquiera (función o lambda, a cualquier profundidad); esperado: exactamente
un K055 que nombra `w`. Además, en ningún caso puede salir K90x (error interno), K901 (C inválido) ni rc 3.
uso: fuzz_lam.py SEMILLA_INICIAL N [--build K]   (--build K: compila a binario y ejecuta K de los programas OK)"""
import json, os, random, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TENAXO = os.path.join(ROOT, "tenaxo.py")

HEAD = '''use io
fn ok(r: Result[Int]) -> Bool {
    match r { Ok(n) => { return true } Err(e) => { return false } }
}
'''


class G:
    def __init__(self, seed, mutant):
        self.r = random.Random(seed)
        self.n = 0
        self.mutant = mutant
        self.w_done = False
        self.w_place = self.r.randint(0, 6) if mutant else -1     # en qué cuerpo (por orden de generación) va el `let w`
        self.body_no = 0

    def name(self, p):
        self.n += 1
        return f"{p}{self.n}"

    def read_stmt(self, v, ind):
        pad = "    " * ind
        k = self.r.choice(["match", "okif", "okq", "interp"])
        if k == "match":
            return f"{pad}match {v} {{ Ok(n) => {{ }} Err(e) => {{ }} }}"
        if k == "okif":
            return f"{pad}if ok({v}) {{ }} else {{ }}"
        if k == "okq":
            return f"{pad}let {self.name('b')} = ok({v})"
        return f"{pad}match write_line(ctx, \"\\(ok({v}))\") {{ Ok(n) => {{ }} Err(e) => {{ }} }}"

    def lam_use(self, params, bodyfn, ind, vis):
        pi, pj, pa = self.name("i"), self.name("j"), self.name("a")
        """devuelve (líneas, mención) de una lambda usada de alguna forma; bodyfn genera su cuerpo."""
        pad = "    " * ind
        form = self.r.choice(["let_call", "map", "filter", "fold", "sort_by", "let_map", "direct"])
        out = []
        if form == "let_call":
            f = self.name("f")
            out.append(f"{pad}let {f} = fn({pi}: Int) -> Int {{")
            out += bodyfn(ind + 1, pi, ret="Int", kind="let_call")
            out.append(f"{pad}}}")
            out.append(f"{pad}let {self.name('x')} = {f}(1)")
        elif form == "direct":
            out.append(f"{pad}let {self.name('x')} = (fn({pi}: Int) -> Int {{")
            out += bodyfn(ind + 1, pi, ret="Int", kind="direct")
            out.append(f"{pad}}})(2)")
        elif form in ("map", "filter", "sort_by", "fold", "let_map"):
            xs = f"[{self.r.randint(1, 3)}, {self.r.randint(1, 3)}]"
            if form == "map" or form == "let_map":
                lam_head = f"fn({pi}: Int) -> Int {{"
                call_a, call_b = f"let {self.name('x')} = map({xs}, ", ")"
            elif form == "filter":
                lam_head = f"fn({pi}: Int) -> Bool {{"
                call_a, call_b = f"let {self.name('x')} = filter({xs}, ", ")"
            elif form == "sort_by":
                lam_head = f"fn({pi}: Int, {pj}: Int) -> Bool {{"
                call_a, call_b = f"let {self.name('x')} = sort_by({xs}, ", ")"
            else:
                lam_head = f"fn({pa}: Int, {pi}: Int) -> Int {{"
                call_a, call_b = f"let {self.name('x')} = fold({xs}, 0, ", ")"
            if form == "let_map":
                f = self.name("f")
                out.append(f"{pad}let {f} = {lam_head}")
                inner = bodyfn(ind + 1, pi, ret="Int", kind=form)
                out += inner
                out.append(f"{pad}}}")
                out.append(f"{pad}let {self.name('x')} = map({xs}, {f})")
            else:
                out.append(f"{pad}{call_a}{lam_head}")
                out += bodyfn(ind + 1, pa if form == "fold" else pi, ret=("Bool" if form in ("filter", "sort_by") else "Int"), kind=form)
                out.append(f"{pad}}}{call_b}")
        return out

    def body(self, ind, vis, depth, ret=None, kind=None, rv="0"):
        """Cuerpo de función o lambda. vis = Results inmutables visibles de fuera (capturables). Devuelve líneas."""
        self.body_no += 1
        me = self.body_no
        pad = "    " * ind
        lines, mine = [], []
        for _ in range(self.r.randint(1, 5)):
            c = self.r.random()
            if c < 0.30:
                v = self.name("r")
                lines.append(f"{pad}let {v} = write_line(ctx, \"{v}\")")
                mine.append(v)
            elif c < 0.50 and (mine or vis):
                v = self.r.choice(mine + vis)
                lines.append(self.read_stmt(v, ind))
                if v in mine:
                    mine.remove(v)
            elif c < 0.80 and depth < 3:
                avail = list(mine) + list(vis)
                # las que se capturan dentro cuentan como leídas en este cuerpo
                used = set()

                def bodyfn(ind2, p, ret=None, kind=None, _used=used, _avail=avail):
                    sub = self.body(ind2, _avail, depth + 1, ret, kind, p)
                    for v in _avail:
                        if any(v == t for t in self.tokens(sub)):
                            _used.add(v)
                    return sub
                lines += self.lam_use(None, bodyfn, ind, avail)
                for v in used:
                    if v in mine:
                        mine.remove(v)
            elif c < 0.90 and (mine or vis):
                a = self.r.choice(mine + vis)
                b = self.r.choice(mine + vis)
                op = self.r.choice(["and", "or"])
                lines.append(f"{pad}if ok({a}) {op} ok({b}) {{ }}")
                for v in (a, b):
                    if v in mine:
                        mine.remove(v)
            elif c < 0.95 and (mine or vis):
                a = self.r.choice(mine + vis)
                lines.append(f"{pad}var {self.name('k')} = 0")
                k = self.n
                lines.append(f"{pad}while k{k} < 2 and ok({a}) {{ k{k} = k{k} + 1 }}")
                if a in mine:
                    mine.remove(a)
            else:
                lines.append(f"{pad}let {self.name('z')} = {self.r.randint(0, 9)}")
        # un Result sin leer queda para el mutante en UN cuerpo (el elegido); el resto se lee
        for v in mine:
            lines.append(self.read_stmt(v, ind))
        if self.mutant and not self.w_done and me - 1 == self.w_place % max(1, me):
            lines.insert(0 if self.r.random() < 0.5 else len(lines), f"{pad}let w = write_line(ctx, \"perdido\")")
            self.w_done = True
        if ret == "Bool":
            lines.append(f"{pad}return true")
        elif ret == "Int":
            lines.append(f"{pad}return {rv}")
        return lines

    @staticmethod
    def tokens(lines):
        import re
        out = []
        for l in lines:
            out += re.findall(r"[A-Za-z_][A-Za-z_0-9]*", l)
        return out

    def program(self):
        main = self.body(1, [], 0)
        if self.mutant and not self.w_done:
            main.insert(0, '    let w = write_line(ctx, "perdido")')
            self.w_done = True
        return HEAD + "fn main(ctx: Ctx) {\n" + "\n".join(main) + "\n}\n"


def check(path):
    p = subprocess.run([sys.executable, TENAXO, "check", path, "--json"], capture_output=True, text=True, timeout=120)
    try:
        j = json.loads(p.stdout)
    except Exception:
        return "NOJSON", p.stdout + p.stderr, p.returncode
    if j.get("ok"):
        return "OK", "", p.returncode
    errs = j.get("errors") or [j]
    return ",".join(sorted(set(e.get("code", "?") for e in errs))), json.dumps(errs), p.returncode


def main():
    s0, n = int(sys.argv[1]), int(sys.argv[2])
    nb = int(sys.argv[sys.argv.index("--build") + 1]) if "--build" in sys.argv else 0
    tmp = tempfile.mkdtemp(prefix="fuzz-lam-")
    stats, bad, built = {}, [], 0
    for seed in range(s0, s0 + n):
        mutant = seed % 3 == 0
        g = G(seed, mutant)
        src = g.program()
        path = os.path.join(tmp, f"p{seed}.tnax")
        open(path, "w").write(src)
        got, raw, rc = check(path)
        want = "K055" if (mutant and g.w_done) else "OK"
        verdict = "ok"
        if "K90" in got or "K90" in raw or rc == 3 or got in ("NOJSON",):
            verdict = "INTERNO"
        elif got != want:
            verdict = "FALLO"
        elif want == "K055" and "'w'" not in raw:
            verdict = "SITIO_EQUIVOCADO"
        stats[(want, got, verdict)] = stats.get((want, got, verdict), 0) + 1
        if verdict != "ok":
            bad.append((seed, want, got, verdict, raw[:300]))
            keep = os.path.join(tmp, f"BAD{seed}.tnax")
            os.replace(path, keep)
        elif want == "OK" and built < nb:
            built += 1
            exe = os.path.join(tmp, f"b{seed}")
            p = subprocess.run([sys.executable, TENAXO, "build", path, "-o", exe], capture_output=True, text=True, timeout=300)
            if p.returncode != 0 or "K90" in p.stdout + p.stderr:
                bad.append((seed, "build", p.returncode, "BUILD", (p.stdout + p.stderr)[:300]))
            else:
                q = subprocess.run([exe, "--allow", "write"], capture_output=True, text=True, timeout=60)
                if q.returncode != 0:
                    bad.append((seed, "run", q.returncode, "RUN", (q.stdout + q.stderr)[:300]))
        else:
            os.remove(path)
    for k, v in sorted(stats.items()):
        print(k, v)
    print("compilados_y_ejecutados", built)
    print("interno_K90x", sum(1 for b in bad if b[3] == "INTERNO"), "fallos", len(bad))
    for b in bad[:20]:
        print("BAD", b)
    print("dir", tmp)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
