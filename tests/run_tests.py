#!/usr/bin/env python3
"""Batería de pruebas de Tenaxo.
1) ejemplos con salida exacta (binario endurecido)
2) los mismos ejemplos con ASan+UBSan (cero comportamiento indefinido)
3) errores de compilación: cada archivo tests/errores/KXXX_*.tnax debe dar ese código
4) errores en ejecución: tests/runtime/*.tnax con stderr y código esperados
5) fuzzing del compilador: nunca traza interna, nunca C inválido
Uso: python3 tests/run_tests.py [--fuzz N] [--shard K/N] [--skip a,b] [--only a,b] [--list]
"""
import atexit, json, os, random, shutil, signal, subprocess, sys, tempfile, time

# Todo lo temporal de la batería (y de los tenaxo.py que lanza, vía TMPDIR) va a una sola carpeta que se borra
# al salir, pase lo que pase: fallo de una prueba, excepción, Ctrl-C, SIGTERM, SIGHUP o SIGQUIT.
# SIGKILL no se puede capturar: cada carpeta lleva un archivo .owner con el PID y el instante de arranque del
# proceso dueño, y cada ejecución borra al arrancar las carpetas tenaxo-tests-* cuyo dueño ya no existe.
_OWNER = ".owner"



def stdin_of(spec):
    """Entrada estándar de un caso: "stdin" (texto) o "stdin_rep" ([[texto, veces], ...], para entradas de varios MB)."""
    if "stdin_rep" in spec:
        return b"".join(t.encode() * n for t, n in spec["stdin_rep"])
    return spec.get("stdin", "").encode("utf-8", "surrogateescape")


def _proc_start(pid):
    """Instante de arranque del proceso (campo 22 de /proc/PID/stat) o None si no existe."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _clean_orphans(base):
    try:
        names = os.listdir(base)
    except OSError:
        return
    for n in names:
        d = os.path.join(base, n)
        if not n.startswith("tenaxo-tests-") or os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            with open(os.path.join(d, _OWNER)) as fh:
                pid, start = fh.read().split()
            pid = int(pid)
        except (OSError, ValueError):
            continue                      # sin dueño legible (otra versión o a medio crear): no se toca
        if pid != os.getpid() and _proc_start(pid) != start:
            shutil.rmtree(d, True)        # el dueño murió (o su PID lo reutiliza otro proceso)


_clean_orphans(tempfile.gettempdir())
_TMP_ROOT = tempfile.mkdtemp(prefix="tenaxo-tests-")
with open(os.path.join(_TMP_ROOT, _OWNER), "w") as _fh:
    _fh.write(f"{os.getpid()} {_proc_start(os.getpid())}\n")
atexit.register(shutil.rmtree, _TMP_ROOT, True)
tempfile.tempdir = _TMP_ROOT
os.environ["TMPDIR"] = _TMP_ROOT
# (v0.4) la caché de binarios de los tenaxo.py de la batería va a su carpeta: nada fuera, y cada batería empieza vacía
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP_ROOT, "cache")
# y apagada salvo en v04_cache: muchas pruebas cambian gcc por uno falso o limitan lo que puede escribir, y deben verlo actuar
os.environ["TENAXO_NO_CACHE"] = "1"
# SIGINT también: con nohup o en 2.º plano llega heredada como SIG_IGN, y tenaxo.py respeta esa herencia (no instala
# su handler) → g1_signals vería morir a tenaxo.py sin limpieza. Con un handler aquí, los hijos (exec) la reciben como SIG_DFL.
for _sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
    signal.signal(_sig, lambda n, _f: sys.exit(128 + n))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# TENAXO_TEST_TARGET: probar otra copia de tenaxo.py (p. ej. una versión anterior, para ver qué pruebas la detectan)
TENAXO = [sys.executable, os.environ.get("TENAXO_TEST_TARGET") or os.path.join(ROOT, "tenaxo.py")]
ok = bad = 0


def check(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
    else:
        bad += 1
        print(f"FALLO {name}: {detail}")


def run(args, stdin=b"", timeout=60):
    return subprocess.run(TENAXO + args, input=stdin, capture_output=True, timeout=timeout)


EXPECT = {
    "hola.tnax": ("", "Hola, soy Tenaxo\n", 0),
    "funding.tnax": ("", "BTC  APR: 0.1095 -> pagan los largos\nMOVR APR: -17.96895 -> pagan los cortos\n"
                         "0.1 + 0.2 = 0.3\n", 0),
    "cartera.tnax": ("", "valor total: 55500.325 | posiciones: 2\nSOL: no está en la cartera\n"
                         "no se pudo retirar: saldo insuficiente\nredondeo bancario: 2.0 4.0 -2.0 1.23\n"
                         "lista: [1, 2, 3] texto: hola mundo None\n1/3 = 0.333333333333 | 10/3 entero = 3\n"
                         "BTC      0.5000      48500.12\nETH      2.0000       7000.20\nbtc + eth = 55500.3\n", 0),
    "entrada.tnax": ("1.5\n2.25\nhola\n-0.75\n\n3.\n", "suma: 3.0 | líneas no válidas: 3\n", 0),
    "expresiones.tnax": ("", 'precio * cantidad = 48500.125\n(precio * cantidad - precio * cantidad * comision) = 48451.624875\n1.0 / 3.0 = 0.333333333333\n1.0 / (cantidad - 0.5) -> error: división por cero\n(x + 1.0) -> error: variable desconocida: x\n', 0),
    "funcional.tnax": ("", 'grandes: ["BTC", "ETH"]\ntotal: 57300.325\nneto tras dos comisiones: 57128.54\nordenados por importe: ["SOL", "ETH", "BTC"]\nprimero: Some("btc") None\n', 0),
    "palabras.tnax": ("btc\neth\nbtc\nsol\n\nbtc\neth\n", 'palabras: 6 | distintas: 3\nbtc 3\neth 2\nsol 1\nmás frecuente: Some(Cuenta{palabra: "btc", veces: 3})\n', 0),
    "texto.tnax": ("", 'hola Año: len=4 bytes, n+1=4, ok=true\npar: \'Par{clave: "k", valor: 7}\' lista: \'[1, 2, 3]\' nada: \'None\'\n'
                       '[t]enaxo [a]b\na ñ b €\ntrue true true true true\n["Manzana", "Zorro", "abeja", "pera", "ñu"]\n'
                       'comillas "Año" y barra \\(n)\n', 0),
    "pruebas.tnax": ("", "limita(15, 0, 10) = 10\nmedia([1, 2, 4]) = 2.333333333333\n", 0),
    "io_eco.tnax": ("a\n\nb\r\nñ", "1: a\n2: \n3: b\n4: ñ\n-- 4 líneas\n", 0),
    "io_csv.tnax": ("", "", 0),
    "division_cero.tnax": ("", "", 70),
    "desbordamiento.tnax": ("", "fib 93 no cabe en 64 bits; Tenaxo para en vez de dar basura:\n", 70),
}


EXAMPLE_FLAGS = {"io_eco.tnax": ["--allow", "read", "--allow", "write"]}   # io_csv: lo prueba h6_cli con directorios


def examples():
    for f, (stdin, out, code) in EXPECT.items():
        p = os.path.join(ROOT, "ejemplos", f)
        for san in ([], ["--sanitize"]):
            r = run(["run", p, *san, *EXAMPLE_FLAGS.get(f, [])], stdin.encode())
            tag = f"{f}{' (sanitize)' if san else ''}"
            check(tag, r.returncode == code and r.stdout.decode() == out,
                  f"código {r.returncode}, stdout {r.stdout.decode()!r}, stderr {r.stderr.decode()[:300]!r}")
    r = run(["run", os.path.join(ROOT, "ejemplos", "fibonacci.tnax")])
    check("fib92", r.stdout.decode().endswith("fib 92 = 7540113804746346429\n"), r.stdout.decode()[-80:])


def compile_errors():
    d = os.path.join(ROOT, "tests", "errores")
    for f in sorted(os.listdir(d)):
        want = f.split("_")[0]
        try:
            r = run(["check", os.path.join(d, f), "--json"])
        except subprocess.TimeoutExpired:
            check(f"errores/{f}", False, "no terminó en 60 s")
            continue
        try:
            got = json.loads(r.stdout)["code"]
        except Exception:
            got = f"sin JSON (rc={r.returncode}, {r.stderr.decode()[:120]!r})"
        check(f"errores/{f}", got == want and r.returncode == 1, f"esperado {want}, obtenido {got}")


def runtime_errors():
    d = os.path.join(ROOT, "tests", "runtime")
    for f in sorted(os.listdir(d)):
        if not f.endswith(".tnax"):
            continue
        spec = json.load(open(os.path.join(d, f[:-5] + ".json")))
        if spec.get("max_rss_mb"):
            rss_check(f, os.path.join(d, f), spec)
        for san in ([], ["--sanitize"]):
            if (san and spec.get("no_sanitize")) or spec.get("skip_run"):
                continue
            r = run(["run", os.path.join(d, f), *san, *spec.get("run_flags", [])], stdin_of(spec),
                    timeout=300)
            err = r.stderr.decode()
            if "stdout_sha" in spec:
                import hashlib
                out_ok = len(r.stdout) == spec["stdout_len"] and hashlib.sha256(r.stdout).hexdigest() == spec["stdout_sha"]
            else:
                out_ok = r.stdout.decode() == spec.get("stdout", "")
            check(f"runtime/{f}{' (sanitize)' if san else ''}",
                  r.returncode == spec["code"] and spec["stderr"] in err and out_ok,
                  f"código {r.returncode}, stdout {r.stdout[:200]!r} ({len(r.stdout)} B), stderr {err[:300]!r}")


_MAXRSS = None


def maxrss_tool():
    """Compila tests/tools/maxrss.c una vez: mide el RSS máximo real del programa (sin la memoria de Python)."""
    global _MAXRSS
    if _MAXRSS is None:
        out = os.path.join(tempfile.mkdtemp(prefix="tenaxo-tool-"), "maxrss")
        subprocess.run(["gcc", "-O2", "-o", out, os.path.join(ROOT, "tests", "tools", "maxrss.c")], check=True)
        _MAXRSS = out
    return _MAXRSS


def measure(prog_argv, stdin_bytes=None, stdin_cmd=None, timeout=600):
    """Devuelve (rss_kb, código) del programa. stdin_cmd: comando sh cuya salida va a la entrada."""
    tool = maxrss_tool()
    if stdin_cmd:
        r = subprocess.run(["sh", "-c", f"{stdin_cmd} | {tool} {' '.join(prog_argv_q(prog_argv))} >/dev/null"],
                           capture_output=True, timeout=timeout)
    else:
        r = subprocess.run([tool, *prog_argv], input=stdin_bytes or b"", stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=timeout)
    line = [l for l in r.stderr.decode().splitlines() if l.startswith("maxrss_kb=")]
    if not line:
        return None, None
    kv = dict(x.split("=") for x in line[-1].split())
    return int(kv["maxrss_kb"]), int(kv["exit"])


def prog_argv_q(argv):
    import shlex
    return [shlex.quote(a) for a in argv]


def rss_check(name, path, spec):
    tmp = tempfile.mkdtemp(prefix="tenaxo-rss-")
    b = run(["build", path, "-o", os.path.join(tmp, "p"), *spec.get("build_flags", [])])
    if b.returncode:
        check(f"rss {name}", False, b.stderr.decode()[:200])
        return
    kb, code = measure([os.path.join(tmp, "p")], stdin_of(spec))
    check(f"rss {name}", kb is not None and kb <= spec["max_rss_mb"] * 1024 and code == spec.get("rss_code", spec["code"]),
          f"{kb} KB (máx {spec['max_rss_mb']} MB), código {code}")


def special():
    """Garantías del binario y del compilador que no son 'entrada -> salida'."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-esp-")
    ej = os.path.join(ROOT, "ejemplos")
    # 1) endurecimiento + 2) sin autoridad ambiental: símbolos importados por cada binario
    allowed = {"calloc", "free", "malloc", "realloc", "memcpy", "memmove", "__memmove_chk", "memset", "memcmp", "strlen", "strcpy", "snprintf",
               "__snprintf_chk", "__memcpy_chk", "__memset_chk", "__strcpy_chk", "fwrite", "fflush", "fputc", "fgetc",
               "ferror", "write", "exit", "_exit", "atexit", "__cxa_atexit", "__cxa_finalize", "signal", "sigaction",
               "sigaltstack", "getrlimit", "setrlimit", "__stack_chk_fail", "__libc_start_main", "stdout", "stdin",
               "_ITM_deregisterTMCloneTable", "_ITM_registerTMCloneTable", "__gmon_start__", "__udivti3", "__umodti3",
               "__divti3", "__modti3", "__muloti4", "abort", "__fprintf_chk", "fprintf", "stderr", "isatty", "strcmp", "strncmp",
               "memmem",
               # (v0.4) clang: las mismas funciones con otro nombre (vsnprintf reforzado, memcmp(..)==0 -> bcmp)
               "vsnprintf", "__vsnprintf_chk", "bcmp"}      # H5b: find/split/replace (memmem de glibc, tiempo lineal)
    if os.uname().machine != "x86_64":
        allowed |= {"__stack_chk_guard"}        # el canario de la pila: en x86-64 vive en el TLS; en ARM64 es una variable de glibc
    for f in [x for x in sorted(os.listdir(ej)) if os.path.isfile(os.path.join(ej, x))] + ["finanzas/main.tnax"]:
        out = os.path.join(tmp, f.replace("/", "_") + ".bin")
        b = run(["build", os.path.join(ej, f), "-o", out])
        if b.returncode:
            check(f"build {f}", False, b.stderr.decode()[:200])
            continue
        h = subprocess.run(["readelf", "-hld", "-W", out], capture_output=True, text=True).stdout
        stack = [l for l in h.splitlines() if "GNU_STACK" in l]
        check(f"endurecido {f}", "DYN" in h and "BIND_NOW" in h and "GNU_RELRO" in h and stack and "RWE" not in stack[0],
              "falta PIE/BIND_NOW/RELRO o pila ejecutable")
        syms = subprocess.run(["nm", "-D", "--undefined-only", out], capture_output=True, text=True).stdout.split()
        names = {s.split("@")[0] for s in syms if s not in ("U", "w", "v")}
        extra = sorted(names - allowed - ({"open", "openat", "close", "read", "fstat", "ftruncate", "memchr", "strchr",
                                           "__errno_location", "__read_chk", "__open_2", "__openat_2",   # (v0.4) open/openat reforzados (clang)
                                          
                                           # (r4) write_file: archivo nuevo + renameat; statfs comprueba que /proc es procfs
                                           # (r5) fstatfs sobre /proc abierto con O_PATH (m3), getrandom para el nombre temporal (m4),
                                           # fchown para devolver el grupo del archivo sustituido (m1)
                                           "faccessat", "fchmod", "renameat", "unlinkat", "fstatfs", "getrandom", "fchown"}
                                          if f.startswith(("io_csv", "cli_args")) else set())
                       - ({"clock_gettime"} if f.startswith("cli_args") else set()))   # (r6) cli_args mide el tiempo con now_ms
        check(f"sin autoridad ambiental {f}", not extra, f"importa {extra}")
    # 3) límite de CPU de gcc -> K902 (límite rebajado a 1 s solo para la prueba)
    big = os.path.join(tmp, "grande.tnax")
    open(big, "w").write("fn main() {\n    var x = 1\n" + "".join(f"    x = x + {k} * x - x / 3\n" for k in range(3000 if os.environ.get("TENAXO_CC", "gcc") == "gcc" else 9000))   # clang compila más deprisa: 3 veces más líneas
                         + "    print(x)\n}\n")
    env = dict(os.environ, TENAXO_TEST_GCC_CPU="1")
    r = subprocess.run(TENAXO + ["build", big, "-o", os.path.join(tmp, "g"), "--json"], capture_output=True, env=env,
                       timeout=300)
    check("K902 por CPU de gcc", r.returncode == 1 and b'"K902"' in r.stdout, f"rc={r.returncode} {r.stdout[:200]!r} {r.stderr[:200]!r}")
    # 4) pila ilimitada -> sigue siendo 'desbordamiento de pila' (70)
    pila = os.path.join(tmp, "pila")
    run(["build", os.path.join(ROOT, "tests", "runtime", "pila.tnax"), "-o", pila])
    r = subprocess.run(["sh", "-c", f"ulimit -s unlimited; exec {pila}"], capture_output=True, timeout=120)
    check("pila ilimitada", r.returncode == 70 and b"desbordamiento de pila" in r.stderr, f"rc={r.returncode} {r.stderr[:200]!r}")
    # 5) tubería cerrada -> 74 (no SIGPIPE)
    w = os.path.join(tmp, "w.tnax")
    open(w, "w").write('fn main() {\n    for i in 0..1000000 {\n        print("linea", i)\n    }\n}\n')
    run(["build", w, "-o", os.path.join(tmp, "w")])
    r2 = subprocess.run(["bash", "-c", f"{os.path.join(tmp, 'w')} | head -1 >/dev/null; echo ${{PIPESTATUS[0]}}"],
                        capture_output=True, timeout=120)
    check("tubería cerrada -> 74", r2.stdout.strip() == b"74", f"código {r2.stdout!r} {r2.stderr[:200]!r}")
    # 6) H1: filtro read_line -> print de 3 millones de líneas con memoria constante (RSS real medido)
    cat = os.path.join(tmp, "cat")
    run(["build", os.path.join(ROOT, "tests", "runtime", "g1_cat.tnax"), "-o", cat])
    for n, extra in ((3_000_000, ""), (200_000, "x" * 3000)):
        kb, code = measure([cat], stdin_cmd=f"yes 'linea de prueba 0123456789{extra}' | head -n {n}")
        check(f"H1 filtro {n} líneas RSS", kb is not None and kb <= 8 * 1024 and code == 0, f"{kb} KB, código {code}")
    r3 = subprocess.run(["sh", "-c", f"yes 'abc' | head -n 3000000 | {cat} | wc -l"], capture_output=True, timeout=300)
    check("H1 filtro 3M líneas salida", r3.stdout.strip() == b"3000000", r3.stdout[:100])


def dec_fuzz(n_ops=600, seed=7):
    """Compara * / + - round de Dec contra aritmética exacta de Python (fractions)."""
    from fractions import Fraction
    import math
    rnd = random.Random(seed)
    E = 10 ** 12
    MAXRAW = 2 ** 127 - 1

    def rnd_raw():
        mag = rnd.choice([1, 6, 12, 13, 18, 24, 30, 36, 38])
        v = rnd.randint(1, 10 ** mag)
        return min(v, MAXRAW) * rnd.choice([1, -1])

    def lit(raw):
        sgn = "-" if raw < 0 else ""
        a = abs(raw)
        return f"{sgn}{a // E}.{a % E:012d}"

    def trunc(fr):
        q = abs(fr.numerator) // abs(fr.denominator)
        return q if fr >= 0 else -q

    def ref_round(raw, p):
        unit = 10 ** (12 - p)
        m = abs(raw)
        q, r = divmod(m, unit)
        if r * 2 > unit or (r * 2 == unit and q % 2 == 1):
            q += 1
        return (q * unit) * (1 if raw >= 0 else -1)

    lines, expect = ["fn main() {"], []
    while len(expect) < n_ops:
        a, b = rnd_raw(), rnd_raw()
        op = rnd.choice(["*", "/", "+", "-", "round"])
        if op == "round":
            p = rnd.randint(0, 12)
            res = ref_round(a, p)
            if abs(res) > MAXRAW:
                continue
            expr = f"round({lit(a)}, {p})"
        else:
            fa, fb = Fraction(a, E), Fraction(b, E)
            if op == "/" and b == 0:
                continue
            val = {"*": fa * fb, "/": fa / fb if b else 0, "+": fa + fb, "-": fa - fb}[op]
            res = trunc(val * E)
            if abs(res) > MAXRAW:
                continue
            expr = f"{lit(a)} {op} ({lit(b)})"
        lines.append(f"    print({expr})")
        expect.append(lit(res))
    lines.append("}")
    tmp = tempfile.mkdtemp(prefix="tenaxo-dec-")
    path = os.path.join(tmp, "dec.tnax")
    open(path, "w").write("\n".join(lines) + "\n")
    for san in ([], ["--sanitize"]):
        r = run(["run", path, *san], timeout=600)
        got = r.stdout.decode().splitlines()
        norm = lambda x: x.rstrip("0").rstrip(".") if "." in x else x
        bad_lines = [(i, lines[i + 1].strip(), g, w) for i, (g, w) in enumerate(zip(got, expect)) if norm(g) != norm(w)]
        check(f"dec-fuzz{' (sanitize)' if san else ''}", r.returncode == 0 and len(got) == len(expect) and not bad_lines,
              f"rc={r.returncode} {r.stderr.decode()[:200]!r} primeros fallos: {bad_lines[:3]}")


def v03_fuzz(n_cases=120, seed=11):
    """Fuzz diferencial v0.3: cadenas aleatorias de map/filter/fold/sort/sort_by, Map y lambdas con captura,
    comparadas con Python. Se ejecuta normal y con ASan+UBSan (+ comprobación de fugas)."""
    rnd = random.Random(seed)
    lines = ["fn mitad(x: Int) -> Maybe[Int] {", "    if x % 2 == 0 {", "        return Some(x / 2)", "    }",
             "    return None", "}",
             "fn cadena(x: Int, n: Int) -> Maybe[Int] {", "    var v = x", "    for i in 0..n {",
             "        v = mitad(v)?", "    }", "    return Some(v)", "}", "fn main() {"]
    expect = []
    for case in range(n_cases):
        xs = [rnd.randint(-50, 50) for _ in range(rnd.randint(0, 12))]
        cur = list(xs)
        expr = f"[{', '.join(map(str, xs))}]" if xs else "vacia"
        k, c = rnd.randint(-3, 3), rnd.randint(-5, 5)
        lines.append(f"    let k{case} = {k}" if k >= 0 else f"    let k{case} = 0 - {-k}")
        for _ in range(rnd.randint(1, 4)):
            op = rnd.choice(["map", "filter", "sort", "sort_by", "map_text"])
            if op == "map":
                expr = f"map({expr}, fn(x: Int) -> Int {{ return x * k{case} + {c} }})" if c >= 0 else \
                    f"map({expr}, fn(x: Int) -> Int {{ return x * k{case} - {-c} }})"
                cur = [x * k + c for x in cur]
            elif op == "filter":
                m, r = rnd.randint(2, 4), rnd.randint(0, 1)
                expr = f"filter({expr}, fn(x: Int) -> Bool {{ return x % {m} == {r} or x > 10 }})"
                cur = [x for x in cur if (abs(x) % m) * (1 if x >= 0 else -1) == r or x > 10]
            elif op == "sort":
                expr = f"sort({expr})"
                cur = sorted(cur)
            elif op == "sort_by":
                expr = f"sort_by({expr}, fn(a: Int, b: Int) -> Bool {{ return a % 7 > b % 7 }})"
                key = lambda x: (abs(x) % 7) * (1 if x >= 0 else -1)
                cur = sorted(cur, key=lambda x: -key(x))   # estable, como merge sort
            else:
                expr = f"map(map({expr}, fn(x: Int) -> Text {{ return text(x) + \"!\" }}), fn(t: Text) -> Int {{ return len(t) }})"
                cur = [len(str(x)) + 1 for x in cur]
        lines.append(f"    let r{case} = {expr}")
        lines.append(f"    var m{case}: Map[Int, Int] = {{}}")
        lines.append(f"    for x in r{case} {{")
        lines.append(f"        match get(m{case}, x % 5) {{")
        lines.append(f"            Some(c) => {{")
        lines.append(f"                m{case} = put(m{case}, x % 5, c + 1)")
        lines.append("            }")
        lines.append("            None => {")
        lines.append(f"                m{case} = put(m{case}, x % 5, 1)")
        lines.append("            }")
        lines.append("        }")
        lines.append("    }")
        lines.append(f"    print(r{case}, fold(r{case}, 0, fn(a: Int, x: Int) -> Int {{ return a + x }}), len(m{case}), "
                     f"map(r{case}, fn(x: Int) -> Maybe[Int] {{ return cadena(x, 2) }}))")
        cnt = {}
        for x in cur:
            km = (abs(x) % 5) * (1 if x >= 0 else -1)
            cnt[km] = cnt.get(km, 0) + 1

        def cad(x):
            for _ in range(2):
                if x % 2:
                    return "None"
                x = int(x / 2)
            return f"Some({x})"
        expect.append(f"[{', '.join(map(str, cur))}] {sum(cur)} {len(cnt)} [{', '.join(cad(x) for x in cur)}]")
    lines.insert(14, "    let vacia: List[Int] = []")
    lines.append("}")
    tmp = tempfile.mkdtemp(prefix="tenaxo-v03f-")
    path = os.path.join(tmp, "v03.tnax")
    open(path, "w").write("\n".join(lines) + "\n")
    for san in ([], ["--sanitize"]):
        r = run(["run", path, *san], timeout=600)
        got = r.stdout.decode().splitlines()
        bad_lines = [(i, g, w) for i, (g, w) in enumerate(zip(got, expect)) if g != w]
        check(f"v03-fuzz{' (sanitize)' if san else ''}", r.returncode == 0 and len(got) == len(expect) and not bad_lines,
              f"rc={r.returncode} {r.stderr.decode()[:300]!r} primeros fallos: {bad_lines[:3]}")


def cycle_fuzz(n_cases=60, seed=23):
    """N1: programas generados que guardan en una List o un Map valores que contienen la propia colección
    (capturada en una lambda, como campo de un struct, como variante de un enum, dentro de Maybe), con
    push/set/put/remove en el sitio, por copia (let) y a través de una función. Se comparan con un modelo
    en Python y se ejecutan con --sanitize: ninguna fuga (rc 0)."""
    rnd = random.Random(seed)
    pre = [
        "struct S { id: Int, kids: List[S] }",
        "struct SM { id: Int, m: Map[Int, SM] }",
        "struct W { id: Int, xs: List[Maybe[W]] }",
        "enum J { N(Int), A(List[J]), M(Map[Int, J]) }",
        "fn jv(j: J) -> Int {",
        "    match j {",
        "        N(k) => { return k }",
        "        A(xs) => { return 1000 + len(xs) }",
        "        M(m) => { return 2000 + len(m) }",
        "    }",
        "}",
        "fn addl(fs: List[fn(Int) -> Int]) -> List[fn(Int) -> Int] { return push(fs, fn(x: Int) -> Int { return x + len(fs) }) }",
        "fn adds(xs: List[S], k: Int) -> List[S] { return push(xs, S { id: k, kids: xs }) }",
        "fn adde(xs: List[J]) -> List[J] { return push(xs, A(xs)) }",
        "fn addw(xs: List[Maybe[W]], k: Int) -> List[Maybe[W]] { return push(xs, Some(W { id: k, xs: xs })) }",
        "fn putl(m: Map[Int, fn(Int) -> Int], k: Int) -> Map[Int, fn(Int) -> Int] { return put(m, k, fn(x: Int) -> Int { return x + len(m) }) }",
        "fn puts(m: Map[Int, SM], k: Int) -> Map[Int, SM] { return put(m, k, SM { id: k, m: m }) }",
        "fn putj(m: Map[Int, J], k: Int) -> Map[Int, J] { return put(m, k, M(m)) }",
    ]
    LT = {"lam": "List[fn(Int) -> Int]", "s": "List[S]", "j": "List[J]", "w": "List[Maybe[W]]",
          "mlam": "Map[Int, fn(Int) -> Int]", "ms": "Map[Int, SM]", "mj": "Map[Int, J]"}
    SUM = {"lam": "fold(c, 0, fn(a: Int, f: fn(Int) -> Int) -> Int { return a + f(0) })",
           "s": "fold(c, 0, fn(a: Int, x: S) -> Int { return a + x.id })",
           "j": "fold(c, 0, fn(a: Int, x: J) -> Int { return a + jv(x) })",
           "w": "fold(c, 0, fn(a: Int, x: Maybe[W]) -> Int { return a + map_w(x) })",
           "mlam": "fold(values(c), 0, fn(a: Int, f: fn(Int) -> Int) -> Int { return a + f(0) })",
           "ms": "fold(values(c), 0, fn(a: Int, x: SM) -> Int { return a + x.id + 1000 * len(x.m) })",
           "mj": "fold(values(c), 0, fn(a: Int, x: J) -> Int { return a + jv(x) })"}
    pre.append("fn map_w(x: Maybe[W]) -> Int {")
    pre.append("    match x {")
    pre.append("        Some(w) => { return w.id + 1000 * len(w.xs) }")
    pre.append("        None => { return 0 }")
    pre.append("    }")
    pre.append("}")
    body, expect = [], []
    for case in range(n_cases):
        kind = rnd.choice(list(LT))
        ismap = kind.startswith("m")
        lines = [f"fn caso{case}() {{", f"    var c: {LT[kind]} = {{}}" if ismap else f"    var c: {LT[kind]} = []"]
        model = {} if ismap else []
        for st in range(rnd.randint(1, 8)):
            n = len(model)
            k = rnd.randint(1, 6)
            v = f"v{st}"
            # elemento que contiene la colección actual (o una copia let de ella) y su contribución en el modelo
            if kind in ("lam", "mlam"):
                lines.append(f"    let {v} = c")
                elem, contrib = f"fn(x: Int) -> Int {{ return x + len({v}) }}", n
            elif kind == "s":
                elem, contrib = f"S {{ id: {k}, kids: c }}", k
            elif kind == "j":
                if rnd.random() < 0.3:
                    elem, contrib = f"N({k})", k
                else:
                    elem, contrib = "A(c)", 1000 + n
            elif kind == "w":
                elem, contrib = f"Some(W {{ id: {k}, xs: c }})", k + 1000 * n
            elif kind == "ms":
                elem, contrib = f"SM {{ id: {k}, m: c }}", k + 1000 * n
            else:  # mj
                elem, contrib = ("M(c)", 2000 + n) if rnd.random() < 0.7 else (f"A([M(c)])", 1001)
            op = rnd.choice(["own", "let", "fn", "branch", "mod"])
            if ismap:
                if op == "own":
                    lines.append(f"    c = put(c, {k}, {elem})")
                elif op == "let":
                    lines.append(f"    let t{st} = put(c, {k}, {elem})")
                    lines.append(f"    c = t{st}")
                elif op == "branch":
                    lines.append(f"    let o{st} = c")
                    lines.append(f"    let b{st} = put(o{st}, {k + 10}, {elem})")
                    lines.append(f"    c = put(c, {k}, {elem})")
                    lines.append(f"    print(len(b{st}))")
                    expect.append(str(len(set(model) | {k + 10})))
                elif op == "fn":
                    fnn = {"mlam": "putl", "ms": "puts", "mj": "putj"}[kind]
                    lines.append(f"    c = {fnn}(c, {k})")
                    contrib = {"mlam": n, "ms": k + 1000 * n, "mj": 2000 + n}[kind]
                else:
                    lines.append(f"    c = remove(c, {k})")
                    model.pop(k, None)
                    continue
                model[k] = contrib
            else:
                if op == "own":
                    lines.append(f"    c = push(c, {elem})")
                elif op == "let":
                    lines.append(f"    let t{st} = push(c, {elem})")
                    lines.append(f"    c = t{st}")
                elif op == "branch":
                    lines.append(f"    let o{st} = c")
                    lines.append(f"    let b{st} = push(o{st}, {elem})")
                    lines.append(f"    c = push(c, {elem})")
                    lines.append(f"    print(len(b{st}))")
                    expect.append(str(n + 1))
                elif op == "fn":
                    fnn = {"lam": "addl(c)", "s": f"adds(c, {k})", "j": "adde(c)", "w": f"addw(c, {k})"}[kind]
                    lines.append(f"    c = {fnn}")
                    contrib = {"lam": n, "s": k, "j": 1000 + n, "w": k + 1000 * n}[kind]
                else:
                    if not model:
                        continue
                    i = rnd.randrange(n)
                    lines.append(f"    c = set(c, {i}, {elem})")
                    model[i] = contrib
                    continue
                model.append(contrib)
        lines.append(f"    print(len(c), {SUM[kind]})")
        lines.append("}")
        vals = list(model.values()) if ismap else model
        expect.append(f"{len(vals)} {sum(vals)}")
        body += lines
    src = "\n".join(pre + body + ["fn main() {"] + [f"    caso{i}()" for i in range(n_cases)] + ["}"]) + "\n"
    tmp = tempfile.mkdtemp(prefix="tenaxo-cyc-")
    path = os.path.join(tmp, "ciclos.tnax")
    open(path, "w").write(src)
    for san in ([], ["--sanitize"]):
        r = run(["run", path, *san], timeout=600)
        got = r.stdout.decode().splitlines()
        bad_lines = [(i, g, w) for i, (g, w) in enumerate(zip(got, expect)) if g != w]
        check(f"n1-ciclos-fuzz semilla {seed}{' (sanitize)' if san else ''}",
              r.returncode == 0 and len(got) == len(expect) and not bad_lines,
              f"rc={r.returncode} {r.stderr.decode()[:300]!r} primeros fallos: {bad_lines[:3]} ({path})")


def performance():
    """v0.3 arreglo 3 (M1): pruebas de rendimiento con tiempo límite (tests/rendimiento/*.tnax + .json con
    max_secs). Se compila sin --sanitize y se mide solo la ejecución del binario (la mejor de 2). Una regresión
    cuadrática (copia O(n) por push) tarda decenas de segundos o agota la memoria: sale como fallo."""
    import time
    d = os.path.join(ROOT, "tests", "rendimiento")
    tmp = tempfile.mkdtemp(prefix="tenaxo-perf-")
    for f in sorted(os.listdir(d)):
        if not f.endswith(".tnax"):
            continue
        spec = json.load(open(os.path.join(d, f[:-5] + ".json")))
        exe = os.path.join(tmp, f[:-5])
        b = run(["build", os.path.join(d, f), "-o", exe])
        if b.returncode:
            check(f"rendimiento/{f}", False, b.stderr.decode()[:200])
            continue
        best, last = None, None
        pdir = tempfile.mkdtemp(prefix="tenaxo-perfd-")      # {TMP} en "args": directorio capa de la prueba (H6)
        pargs = [a.replace("{TMP}", pdir) for a in spec.get("args", [])]
        for _ in range(2):
            t0 = time.monotonic()
            try:
                r = subprocess.run([exe, *pargs], capture_output=True, timeout=max(10, 10 * spec["max_secs"]))
            except subprocess.TimeoutExpired:
                last = None
                break
            dt = time.monotonic() - t0
            last = r
            best = dt if best is None else min(best, dt)
        if last is not None and "stdout_sha" in spec:
            out_ok = (len(last.stdout) == spec["stdout_len"]
                      and __import__("hashlib").sha256(last.stdout).hexdigest() == spec["stdout_sha"])
        else:
            out_ok = last is not None and last.stdout.decode() == spec["stdout"]
        ok_ = (last is not None and last.returncode == spec["code"] and out_ok and best <= spec["max_secs"])
        check(f"rendimiento/{f}", ok_,
              "tiempo agotado" if last is None else
              f"código {last.returncode}, {best:.3f} s (máx {spec['max_secs']} s), stdout {last.stdout[:80]!r},"
              f" stderr {last.stderr.decode()[:120]!r}")
        shutil.rmtree(pdir, True)
    shutil.rmtree(tmp, True)


def copy_always_ref(tmp):
    """Versión de referencia de tenaxo.py que nunca modifica en el sitio ni cede: sin x = push/set/put/remove
    en el sitio, sin prefijo compartido y sin cesión por último uso. Semántica de copia pura."""
    src = open(os.path.join(ROOT, "tenaxo.py"), encoding="utf-8").read()
    subs = [('    OWN_UPDATE = {"set": 3, "put": 3, "remove": 2, "push": 2}', "    OWN_UPDATE = {}"),
            ('share = "0" if self.list_may_cycle(t) else "1"', 'share = "0"'),
            ("    CEDE = True ", "    CEDE = False ")]
    for a, b in subs:
        assert src.count(a) == 1, a
        src = src.replace(a, b)
    p = os.path.join(tmp, "tenaxo_copia.py")
    open(p, "w", encoding="utf-8").write(src)
    return p


def mover_fuzz(n_cases=24, seed=0, steps=30):
    """Diferencial de la cesión (move): programas de tests/tools/gen_mover.py, salida y código de tenaxo.py
    (alternando normal y --sanitize, que además detecta fugas con código 71) frente a la versión que copia
    siempre. Cualquier diferencia es un fallo."""
    sys.path.insert(0, os.path.join(ROOT, "tests", "tools"))
    import gen_mover
    tmp = tempfile.mkdtemp(prefix="tenaxo-mv-")
    ref = copy_always_ref(tmp)
    from concurrent.futures import ThreadPoolExecutor

    def one(s):
        f = os.path.join(tmp, f"m{s}.tnax")
        open(f, "w").write(gen_mover.program(s, steps))
        rr = subprocess.run([sys.executable, ref, "run", f, "--mem-limit=512"], capture_output=True, timeout=600)
        san = ["--sanitize"] if s % 2 else []
        ra = run(["run", f, "--mem-limit=512", *san], timeout=600)
        return s, san, rr, ra, f

    with ThreadPoolExecutor(3) as ex:
        res = list(ex.map(one, range(seed, seed + n_cases)))
    for s, san, rr, ra, f in res:
        check(f"mover-fuzz semilla {s}{' (sanitize)' if san else ''}",
              rr.returncode == 0 and (ra.returncode, ra.stdout) == (rr.returncode, rr.stdout),
              f"ref rc={rr.returncode} {rr.stderr.decode()[:200]!r}; tenaxo rc={ra.returncode} "
              f"{ra.stderr.decode()[:300]!r} ({f})")


def v03_fix3():
    """m2: K080 lleva siempre la pista de instancia cuando el error viene de instanciar una genérica."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-fix3-")
    cases = {
        "res_map_maybe": ("fn f[T](x: T) -> Result[Map[T, Int]] {\n    let m: Map[T, Int] = {}\n    return Ok(m)\n}\n"
                          "fn main() {\n    match f(Some(1)) {\n        Ok(m) => { print(len(m)) }\n        Err(e) => { print(e) }\n    }\n}\n",
                          "T = Maybe[Int])"),
        "param_map": ("fn f[T](m: Map[T, Int]) -> Int { return len(m) }\nfn main() {\n    let m: Map[Int, Int] = {}\n"
                      "    print(f(m))\n    print(g(true))\n}\nfn g[T](x: T) -> Int {\n    let m: Map[T, Int] = {}\n    return len(m)\n}\n",
                      "T = Bool)"),
        "lista_map_fn": ("fn f[T](x: T) -> List[Map[T, T]] {\n    let r: List[Map[T, T]] = []\n    return r\n}\n"
                         "fn main() {\n    print(len(f(fn(a: Int) -> Int { return a })))\n}\n", "T = fn(Int) -> Int)"),
    }
    for name, (src, want) in cases.items():
        p = os.path.join(tmp, name + ".tnax")
        open(p, "w").write(src)
        r = run(["check", p, "--json"])
        try:
            j = json.loads(r.stdout)
        except Exception:
            j = {}
        msg = j.get("message", "") + " " + r.stdout.decode()
        check(f"m2/K080 con pista de instancia ({name})", j.get("code") == "K080" and "al usar la función genérica" in msg
              and want in msg, r.stdout.decode()[:300])


def v03_fix4():
    """Arreglo 4: m3 (con --sanitize, la pila desbordada da 70 como el binario normal), m2 (la recursión de cola
    a sí misma es un bucle: 1 M de niveles con acumulador Text y locales gestionados, también con --sanitize),
    M1/m1 (lecturas prestadas y campos de struct: corrección frente a la versión que copia siempre)."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-fix4-")
    progs = {
        "inf": ("fn f(n: Int) -> Int { return 1 + f(n + 1) }\nfn main() { print(f(0)) }\n", 70, "desbordamiento de pila"),
        "inf_text": ("fn f(t: Text) -> Text { return \"a\" + f(t + \"b\") }\nfn main() { print(f(\"\")) }\n", 70,
                     "desbordamiento de pila"),
        "cola_text": ("fn lp(s: Text, n: Int) -> Text {\n    if n == 0 { return s }\n    return lp(s + \"x\", n - 1)\n}\n"
                      "fn main() { print(len(lp(\"\", 1000000))) }\n", 0, "1000000\n"),
        "cola_local": ("fn lp(xs: List[Int], n: Int, label: Text) -> List[Int] {\n    let tag = label + \"x\"\n"
                       "    if n == 0 { return xs }\n    return lp(push(xs, len(tag)), n - 1, label)\n}\n"
                       "fn main() { print(len(lp([], 1000000, \"a\"))) }\n", 0, "1000000\n"),
    }
    for name, (src, code, want) in progs.items():
        f = os.path.join(tmp, name + ".tnax")
        open(f, "w").write(src)
        for san in ([], ["--sanitize"]):
            r = run(["run", f, *san], timeout=600)
            got = r.stderr.decode() if code else r.stdout.decode()
            check(f"fix4/{name}{' --sanitize' if san else ''}", r.returncode == code and want in got,
                  f"rc={r.returncode} {r.stderr.decode()[-300:]!r}")
    ref = copy_always_ref(tmp)
    d = os.path.join(ROOT, "tests", "runtime_fix4")
    for fn_ in sorted(os.listdir(d)):
        f = os.path.join(d, fn_)
        rr = subprocess.run([sys.executable, ref, "run", f], capture_output=True, timeout=600)
        for san in ([], ["--sanitize"]):
            ra = run(["run", f, *san], timeout=600)
            check(f"fix4/{fn_}{' --sanitize' if san else ''}",
                  rr.returncode == 0 and (ra.returncode, ra.stdout) == (rr.returncode, rr.stdout),
                  f"ref rc={rr.returncode}; tenaxo rc={ra.returncode} {ra.stderr.decode()[-300:]!r}")
    shutil.rmtree(tmp, True)


def fuzz(n):
    # TENAXO_FUZZ_SEED: semilla distinta (fuzz nocturno en CI); sin ella, 1234 como siempre (resultado reproducible)
    _seed = int(os.environ.get("TENAXO_FUZZ_SEED") or 1234)
    print(f"fuzz: semilla {_seed}")
    rnd = random.Random(_seed)
    seeds = [open(os.path.join(ROOT, "ejemplos", f), "rb").read() for f in sorted(os.listdir(os.path.join(ROOT, "ejemplos")))
             if os.path.isfile(os.path.join(ROOT, "ejemplos", f))]
    junk = [b"{", b"}", b"(", b")", b"[", b"]", b"\n", b"let ", b"var ", b"match ", b"None", b"Some(", b"\"", b"\\",
            b"..", b".", b"->", b"=>", b"0.5", b"9999999999999999999", b"struct A { a: A }", b"fn ", b"pure ",
            b"\x00", b"\xff", b"\xc3\xa9", b"return ", b"-", b"*", b"%", b"Err(", b"Ok(", b"[]", b"len(",
            b"push(", b"if ", b"else ", b"for i in 0..3 ", b"x", b"main",
            # v0.3: enum, Map, lambdas, genéricos, ?
            b"enum E { A(Int)\n B }\n", b"?", b"fn(x: Int) -> Int { return x }", b"{}", b"{\"a\": 1}",
            b"Map[Text, Int]", b"map(", b"filter(", b"fold(", b"sort(", b"put(", b"get(", b"keys(", b"_",
            b"[T]", b"fn(Int) -> Int", b"pure fn(", b"A(", b"=> {", b"remove(",
            # v0.3 H5/H6: interpolación, recortes, orden de Text, use io / Ctx
            b"\"\\(", b"\\(", b")\"", b"[1..2]", b"[0..x]", b"s[", b"..", b"\"a\" < \"b\"", b"use io\n", b"use ", b"Ctx",
            b"fn main(ctx: Ctx) {\n", b"write_line(ctx, ", b"read_line(ctx)", b"read_file(ctx, ", b"write_file(ctx, ",
            b"\"\\(\\(", b"\"\xc3\xa9\"", b"\"../x\"", b"print(\"\\(1)\")"]
    tmp = tempfile.mkdtemp(prefix="tenaxo-fuzz-")
    compiled = 0
    for i in range(n):
        s = bytearray(rnd.choice(seeds))
        for _ in range(rnd.randint(1, 6)):
            op = rnd.random()
            pos = rnd.randint(0, len(s))
            if op < 0.4:
                s[pos:pos] = rnd.choice(junk)
            elif op < 0.7 and len(s) > 2:
                a = rnd.randint(0, len(s) - 1)
                del s[a:a + rnd.randint(1, 8)]
            else:
                a = rnd.randint(0, max(0, len(s) - 20))
                s[pos:pos] = s[a:a + rnd.randint(1, 20)]
        p = os.path.join(tmp, f"f{i}.tnax")
        open(p, "wb").write(bytes(s))
        r = run(["check", p, "--json"])
        if r.returncode not in (0, 1) or not r.stdout.startswith(b"{"):
            check(f"fuzz {p}", False, f"rc={r.returncode} stderr={r.stderr.decode()[:300]!r}")
            continue
        if r.returncode == 0:
            compiled += 1
            b = run(["build", p, "-o", os.path.join(tmp, f"b{i}")])
            check(f"fuzz-build {p}", b.returncode == 0, b.stderr.decode()[:300])
        else:
            check("fuzz", True)
    print(f"fuzz: {n} casos, {compiled} compilaron")


def v03_fix1():
    """Regresiones de la ronda del árbitro v0.3 H1–H4 (_reports/referee-v03-H1-H4.md)."""
    import time
    tmp = tempfile.mkdtemp(prefix="tenaxo-fix1-")
    # fallo 2: tipos que crecen en anchura / cadenas de instancias -> K072 en < 2 s (antes: 77–113 s y K025)
    for f in sorted(os.listdir(os.path.join(ROOT, "tests", "errores"))):
        if f.startswith("K072_v03_fix_"):
            t0 = time.monotonic()
            r = run(["check", os.path.join(ROOT, "tests", "errores", f), "--json"], timeout=60)
            dt = time.monotonic() - t0
            code = json.loads(r.stdout.decode() or "{}").get("code")
            check(f"fix1/K072 rápido {f}", code == "K072" and dt < 2.0, f"código {code}, {dt:.2f} s")
    # fallo 1: también con --sanitize (las pruebas de runtime ya lo ejecutan normal y con ASan); C sin `x == x`
    r = run(["c", os.path.join(ROOT, "tests", "runtime", "h5_fix_autocomparacion.tnax")])
    csrc = r.stdout.decode()
    import re
    csrc = re.sub(r"/\*.*?\*/", "", csrc, flags=re.S)
    selfcmp = re.findall(r"\b(\w+) (==|!=|<=|>=|<|>) \1\b", csrc)
    check("fix1/sin autocomparación literal en el C generado", r.returncode == 0 and not selfcmp, str(selfcmp[:3]))
    # fallo 3: -o no escribible es error de uso (2), nunca K90x
    src = os.path.join(tmp, "p.tnax")
    open(src, "w").write("fn main() {\n    print(1)\n}\n")
    for out in ["/nonexistent/dir/x", tmp, src, "", "/proc/tenaxo-no"]:
        r = run(["build", src, "-o", out])
        err = r.stderr.decode()
        check(f"fix1/build -o {out!r}", r.returncode == 2 and "K90" not in err and "no se puede escribir" in err,
              f"código {r.returncode}, {err[:200]!r}")
    r = run(["build", src, "-o"])
    check("fix1/build -o sin ruta", r.returncode == 2 and "K90" not in r.stderr.decode(), r.stderr.decode()[:200])
    check("fix1/fuente intacta", open(src).read() == "fn main() {\n    print(1)\n}\n")
    # fallo 7: la pista de set()/push() solo al escribir con set
    open(src, "w").write("fn main() {\n    let xs = [1, 2]\n    print(xs[2])\n}\n")
    r = run(["run", src])
    err = r.stderr.decode()
    check("fix1/leer xs[n] sin pista de set", r.returncode == 70 and "fuera de la lista (tamaño 2)" in err
          and "set()" not in err, err)
    open(src, "w").write("fn main() {\n    let xs = [1, 2]\n    print(set(xs, 2, 5))\n}\n")
    r = run(["run", src])
    err = r.stderr.decode()
    check("fix1/set(xs, n) con pista de push", r.returncode == 70 and "usa push()" in err, err)
    # fallo 4: los límites de anidamiento son los que dice SPEC §1
    def blocks(n):
        body = "".join("    " * (i + 1) + "if true {\n" for i in range(n)) + "    " * (n + 1) + "print(1)\n" + \
            "".join("    " * (i + 1) + "}\n" for i in reversed(range(n)))
        return "fn main() {\n" + body + "}\n"
    for name, srcx, want in [("120 bloques", blocks(120), None), ("121 bloques", blocks(121), "K016"),
                             ("257 paréntesis", "fn main() {\n    print(" + "(" * 257 + "1" + ")" * 257 + ")\n}\n", None),
                             ("258 paréntesis", "fn main() {\n    print(" + "(" * 258 + "1" + ")" * 258 + ")\n}\n", "K016")]:
        open(src, "w").write(srcx)
        r = run(["check", src, "--json"])
        got = json.loads(r.stdout.decode()).get("code")
        check(f"fix1/anidamiento {name}", got == want, f"obtenido {got}")
    # fallo 9: la batería borra sus temporales aunque falle (aquí: un hijo que crea tenaxo-dec-* y sale con error)
    sand = tempfile.mkdtemp(prefix="tenaxo-tmpchk-")
    code = ("import sys, tempfile; sys.path.insert(0, %r); import run_tests; "
            "tempfile.mkdtemp(prefix='tenaxo-dec-'); raise SystemExit(1)" % os.path.join(ROOT, "tests"))
    r = subprocess.run([sys.executable, "-c", code], env={**os.environ, "TMPDIR": sand}, capture_output=True, timeout=60)
    left = os.listdir(sand)
    check("fix1/temporales borrados tras un fallo", r.returncode == 1 and left == [], f"rc={r.returncode} quedan {left}")
    # N4: SIGHUP/SIGQUIT/SIGTERM limpian; tras SIGKILL, la siguiente ejecución borra la carpeta huérfana
    hold = ("import sys, time; sys.path.insert(0, %r); import run_tests; print('ok', flush=True); time.sleep(60)"
            % os.path.join(ROOT, "tests"))
    for sig in (signal.SIGHUP, signal.SIGQUIT, signal.SIGTERM, signal.SIGKILL):
        sand = tempfile.mkdtemp(prefix="tenaxo-sig-")
        p = subprocess.Popen([sys.executable, "-c", hold], env={**os.environ, "TMPDIR": sand}, stdout=subprocess.PIPE)
        p.stdout.readline()
        before = os.listdir(sand)
        p.send_signal(sig)
        p.wait(timeout=30)
        p.stdout.close()
        left = os.listdir(sand)
        if sig == signal.SIGKILL:
            r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import run_tests"
                                % os.path.join(ROOT, "tests")], env={**os.environ, "TMPDIR": sand}, timeout=60)
            ok_ = len(before) == 1 and left == before and os.listdir(sand) == []
        else:
            ok_ = len(before) == 1 and left == []
        check(f"N4/temporales tras {signal.Signals(sig).name}", ok_, f"antes {before} después {left} ahora {os.listdir(sand)}")
        shutil.rmtree(sand, True)
    # una carpeta cuyo dueño sigue vivo no se toca
    sand = tempfile.mkdtemp(prefix="tenaxo-live-")
    live = os.path.join(sand, "tenaxo-tests-vivo")
    os.mkdir(live)
    with open(os.path.join(live, _OWNER), "w") as fh:
        fh.write(f"{os.getpid()} {_proc_start(os.getpid())}\n")
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import run_tests"
                    % os.path.join(ROOT, "tests")], env={**os.environ, "TMPDIR": sand}, timeout=60)
    check("N4/carpeta de una ejecución viva intacta", os.path.isdir(live), str(os.listdir(sand)))
    shutil.rmtree(sand, True)


def _h6_tree(base):
    """Árbol de prueba de H6: base/cap (directorio capa), base/secreto.txt y base/fuera (fuera de la capa)."""
    cap = os.path.join(base, "cap")
    os.makedirs(os.path.join(cap, "sub"))
    os.makedirs(os.path.join(base, "fuera"))
    open(os.path.join(cap, "in.txt"), "wb").write(b"dentro")
    open(os.path.join(cap, "sub", "s.txt"), "wb").write(b"sub")
    open(os.path.join(cap, "vacio.txt"), "wb").write(b"")
    open(os.path.join(cap, "unicode.txt"), "wb").write("héllo".encode())
    open(os.path.join(base, "secreto.txt"), "wb").write(b"secreto\n")
    os.symlink("../secreto.txt", os.path.join(cap, "link.txt"))
    os.symlink("sub", os.path.join(cap, "linkdir"))
    os.mkfifo(os.path.join(cap, "fifo"))
    return cap


H6_EXPECT_RW = [
    "OK  leer in.txt: [dentro] 6", "OK  leer sub/s.txt: [sub] 3", "OK  leer ./sub//s.txt: [sub] 3",
    "OK  leer vacio.txt: [] 0", "OK  leer unicode.txt: [héllo] 6",
    "ERR leer link.txt: K092: enlace simbólico no permitido en la ruta",
    "ERR leer linkdir/s.txt: K092: un componente de la ruta no es una carpeta (o es un enlace simbólico)",
    "ERR leer nope.txt: K092: el archivo o una carpeta de la ruta no existe",
    "ERR leer sub: K092: no es un archivo regular",
    "ERR leer sub/: K091: ruta no permitida: no nombra un archivo (termina en '/')",
    "ERR leer : K091: ruta no permitida: vacía",
    "ERR leer .: K091: ruta no permitida: no nombra un archivo",
    "ERR leer /etc/passwd: K091: ruta no permitida: es absoluta",
    "ERR leer ../secreto.txt: K091: ruta no permitida: contiene '..'",
    "ERR leer sub/../in.txt: K091: ruta no permitida: contiene '..'",
    "ERR leer sub/../../secreto.txt: K091: ruta no permitida: contiene '..'",
    "ERR leer a\0b: K091: ruta no permitida: contiene un byte nulo",
    "ERR leer fifo: K092: no es un archivo regular",
    "OK  escribir nuevo.txt: 6", "OK  escribir nuevo.txt: 9", "OK  escribir sub/n2.txt: 1",
    "OK  escribir vacio_nuevo.txt: 0",
    "ERR escribir linkdir/n3.txt: K092: un componente de la ruta no es una carpeta (o es un enlace simbólico)",
    "ERR escribir link.txt: K092: enlace simbólico no permitido en la ruta",
    "ERR escribir ../fuera.txt: K091: ruta no permitida: contiene '..'",
    "ERR escribir /tmp/fuera_abs.txt: K091: ruta no permitida: es absoluta",
    "ERR escribir nodir/f.txt: K092: el archivo o una carpeta de la ruta no existe",
    "ERR escribir sub: K092: es una carpeta, no un archivo", "ERR escribir fifo: K092: no es un archivo regular",
    "OK  leer nuevo.txt: [reescrito] 9", "OK  leer vacio_nuevo.txt: [] 0",
]


def h6_files():
    """H6: lectura/escritura de archivos solo dentro del directorio capa (path traversal, enlaces simbólicos,
    FIFO, directorios), con las tres combinaciones de capacidades, normal y con --sanitize."""
    prog = os.path.join(ROOT, "tests", "h6", "archivos.tnax")
    for san in ([], ["--sanitize"]):
        tag = " (sanitize)" if san else ""
        base = tempfile.mkdtemp(prefix="tenaxo-h6-")
        cap = _h6_tree(base)
        r = run(["run", prog, *san, "--allow", "write", "--allow", f"read:{cap}", "--allow", f"write:{cap}"])
        lines = r.stdout.decode().split("\n\n")[:0] or r.stdout.decode().split("\n")
        got = [l for l in lines if l]
        check(f"h6/archivos rw{tag}", r.returncode == 0 and got == H6_EXPECT_RW,
              f"rc={r.returncode} stderr={r.stderr.decode()[:200]!r} diff={[ (a, b) for a, b in zip(got, H6_EXPECT_RW) if a != b][:3]} n={len(got)}")
        # efectos en disco: nada fuera de la capa, el enlace simbólico no se siguió, modos privados
        check(f"h6/archivos secreto intacto{tag}", open(os.path.join(base, "secreto.txt"), "rb").read() == b"secreto\n")
        check(f"h6/archivos nada fuera de la capa{tag}", sorted(os.listdir(base)) == ["cap", "fuera", "secreto.txt"]
              and os.listdir(os.path.join(base, "fuera")) == [] and not os.path.exists("/tmp/fuera_abs.txt"),
              str(sorted(os.listdir(base))))
        check(f"h6/archivos contenido y modo{tag}",
              open(os.path.join(cap, "nuevo.txt"), "rb").read() == b"reescrito"
              and open(os.path.join(cap, "sub", "n2.txt"), "rb").read() == b"x"
              and oct(os.stat(os.path.join(cap, "nuevo.txt")).st_mode & 0o777) == "0o600"
              and os.path.islink(os.path.join(cap, "link.txt")))
        shutil.rmtree(base, True)
        # solo lectura: escribir da K090 (valor), leer funciona
        base = tempfile.mkdtemp(prefix="tenaxo-h6-")
        cap = _h6_tree(base)
        r = run(["run", prog, *san, "--allow", "write", "--allow", f"read:{cap}"])
        got = [l for l in r.stdout.decode().split("\n") if l]
        want = [l if l.startswith(("OK  leer", "ERR leer")) else
                ("ERR " + l.split(":")[0][4:] + ": K090: capacidad denegada: el programa no recibió --allow write:DIR")
                for l in H6_EXPECT_RW]
        # los dos últimos 'leer' de archivos creados ya no existen
        want = want[:-2] + ["ERR leer nuevo.txt: K092: el archivo o una carpeta de la ruta no existe",
                            "ERR leer vacio_nuevo.txt: K092: el archivo o una carpeta de la ruta no existe"]
        check(f"h6/archivos solo lectura{tag}", r.returncode == 0 and got == want and
              not os.path.exists(os.path.join(cap, "nuevo.txt")),
              f"rc={r.returncode} {[(a, b) for a, b in zip(got, want) if a != b][:2]}")
        shutil.rmtree(base, True)
        # solo escritura: leer da K090
        base = tempfile.mkdtemp(prefix="tenaxo-h6-")
        cap = _h6_tree(base)
        r = run(["run", prog, *san, "--allow", "write", "--allow", f"write:{cap}"])
        got = [l for l in r.stdout.decode().split("\n") if l]
        check(f"h6/archivos solo escritura{tag}", r.returncode == 0 and
              all("K090: capacidad denegada: el programa no recibió --allow read:DIR" in l for l in got if l.startswith("ERR leer")
                  and "K09" in l and "K091" not in l and "K092" not in l) and
              "OK  escribir nuevo.txt: 6" in got and not any(l.startswith("OK  leer") for l in got),
              f"rc={r.returncode} {got[:3]}")
        shutil.rmtree(base, True)
        # capa de escritura distinta de la de lectura
        base = tempfile.mkdtemp(prefix="tenaxo-h6-")
        cap = _h6_tree(base)
        w = os.path.join(base, "fuera")
        r = run(["run", prog, *san, "--allow", "write", "--allow", f"read:{cap}", "--allow", f"write:{w}"])
        check(f"h6/archivos capas distintas{tag}", r.returncode == 0 and
              open(os.path.join(w, "nuevo.txt"), "rb").read() == b"reescrito" and not os.path.exists(os.path.join(cap, "nuevo.txt")),
              f"rc={r.returncode} {r.stderr.decode()[:200]!r}")
        shutil.rmtree(base, True)


def h6_cli():
    """H6: banderas del binario y de `tenaxo.py run`; sin banderas nunca hay aborto."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-h6cli-")
    io_p = os.path.join(tmp, "eco.tnax")
    open(io_p, "w").write('use io\n\nfn main(ctx: Ctx) {\n    match write_line(ctx, "eco") {\n        Ok(n) => { }\n'
                          '        Err(e) => { }\n    }\n}\n')
    plain = os.path.join(ROOT, "ejemplos", "hola.tnax")
    r = run(["run", io_p])
    check("h6/sin banderas: no escribe y no aborta", r.returncode == 0 and r.stdout == b"" and r.stderr == b"", repr((r.returncode, r.stdout, r.stderr)))
    r = run(["run", io_p, "--allow", "write"])
    check("h6/--allow write", r.returncode == 0 and r.stdout == b"eco\n", repr(r.stdout))
    r = run(["run", io_p, "--allow=write"])
    check("h6/--allow=write", r.returncode == 0 and r.stdout == b"eco\n", repr(r.stdout))
    for name, args, want_msg in [
            ("capacidad inválida", ["--allow", "network"], b"capacidad no v"),   # (v0.4) «net» ya es válida
            ("falta valor", ["--allow"], b"necesita un valor"),
            ("dir vacío", ["--allow", "read:"], b"capacidad no v"),
            ("dos dirs", ["--allow", "read:/tmp", "--allow", "read:/var"], b"solo se admite un directorio"),
            ("dir inexistente", ["--allow", "read:/no/existe/tenaxo"], b"no se puede abrir el directorio")]:
        r = run(["run", io_p, *args])
        # (dir inexistente lo detecta el binario: el programa de eco no usa archivos y no lo abre)
        if name == "dir inexistente":
            fp = os.path.join(tmp, "f.tnax")
            open(fp, "w").write('use io\n\nfn main(ctx: Ctx) {\n    match read_file(ctx, "x") {\n        Ok(t) => { }\n        Err(e) => { }\n    }\n}\n')
            r = run(["run", fp, *args])
        check(f"h6/uso: {name}", r.returncode == 2 and want_msg in r.stderr, repr((r.returncode, r.stderr[:120])))
    r = run(["run", plain, "--allow", "read"])
    check("h6/--allow en programa sin `use io` -> 2", r.returncode == 2 and b"use io" in r.stderr and r.stdout == b"", repr((r.returncode, r.stderr[:100], r.stdout)))
    r = run(["build", io_p, "-o", os.path.join(tmp, "b"), "--allow", "write"])
    check("h6/--allow con build -> 2", r.returncode == 2 and b"solo se usa con `run`" in r.stderr, repr(r.stderr[:100]))
    b = os.path.join(tmp, "eco_bin")
    run(["build", io_p, "-o", b])
    for args, code, out in [([], 0, b""), (["--allow", "write"], 0, b"eco\n"), (["--allow=write"], 0, b"eco\n"),
                            (["--allow", "write", "--allow", "read"], 0, b"eco\n"), (["--bad"], 2, b""),
                            (["x"], 2, b""), (["--allow", "x"], 2, b""), (["--allow"], 2, b"")]:
        r = subprocess.run([b, *args], capture_output=True, timeout=30)
        check(f"h6/binario {args}", r.returncode == code and r.stdout == out, repr((r.returncode, r.stdout, r.stderr[:80])))
    # un binario de un programa SIN `use io` ignora sus argumentos (v0.2): no recibe capacidades
    hb = os.path.join(tmp, "hola_bin")
    run(["build", plain, "-o", hb])
    r = subprocess.run([hb, "--allow", "read"], capture_output=True, timeout=30)
    check("h6/binario sin use io ignora banderas", r.returncode == 0 and r.stdout == b"Hola, soy Tenaxo\n", repr(r.stdout))
    # importaciones: sin archivos no importa open/openat/fstat/...; con archivos, solo las de E/S de archivos
    def imports(binpath):
        syms = subprocess.run(["nm", "-D", "--undefined-only", binpath], capture_output=True, text=True).stdout.split()
        return {x.split("@")[0] for x in syms if x not in ("U", "w", "v")}
    files_only = {"open", "openat", "close", "read", "fstat", "ftruncate", "memchr", "strchr", "__errno_location", "__read_chk"}
    nets = {"socket", "connect", "bind", "listen", "accept", "execve", "execv", "execvp", "system", "popen", "fork",
            "getenv", "time", "clock_gettime", "unlink", "rename", "mkdir", "rmdir", "opendir", "readdir", "chmod", "stat", "lstat"}
    im = imports(b)
    check("h6/imports: io sin archivos no importa open/fstat/...", not (im & (files_only - {"memchr", "strchr", "__errno_location", "close", "read"}))
          and not (im & nets), str(sorted(im & (files_only | nets))))
    fp = os.path.join(ROOT, "tests", "h6", "archivos.tnax")
    fb = os.path.join(tmp, "arch_bin")
    run(["build", fp, "-o", fb])
    im = imports(fb)
    check("h6/imports: io con archivos solo añade E/S de archivos", not (im & nets), str(sorted(im & nets)))
    check("h6/imports: sin socket/exec/entorno/reloj en el binario", not (im & {"socket", "connect", "execve", "getenv", "time", "clock_gettime", "system", "fork"}))
    # ejemplo real: procesar un CSV de un directorio capa y escribir el resumen en otro
    datos, salida = os.path.join(tmp, "datos"), os.path.join(tmp, "salida")
    os.mkdir(datos); os.mkdir(salida)
    open(os.path.join(datos, "cartera.csv"), "w").write("BTC,2,43000.5\nETH,10,2250.25\nSOL,100,98.4\n")
    for san in ([], ["--sanitize"]):
        r = run(["run", os.path.join(ROOT, "ejemplos", "io_csv.tnax"), *san, "--allow", "write", "--allow", f"read:{datos}", "--allow", f"write:{salida}"])
        check(f"h6/ejemplo io_csv{' (sanitize)' if san else ''}", r.returncode == 0 and r.stdout == b"total 118343.5 (89 bytes escritos)\n"
              and open(os.path.join(salida, "resumen.txt")).read() == "BTC,2,43000.5 -> 86001.0\nETH,10,2250.25 -> 22502.5\nSOL,100,98.4 -> 9840.0\ntotal 118343.5\n",
              repr((r.returncode, r.stdout, r.stderr[:100])))
    open(os.path.join(datos, "cartera.csv"), "w").write("BTC,2,43000.5\nmal,formada\n")
    r = run(["run", os.path.join(ROOT, "ejemplos", "io_csv.tnax"), "--allow", "write", "--allow", f"read:{datos}", "--allow", f"write:{salida}"])
    check("h6/ejemplo io_csv línea mal formada -> Err como valor", r.returncode == 0 and r.stdout == "error: línea mal formada: mal,formada\n".encode(), repr(r.stdout))
    r = run(["run", os.path.join(ROOT, "ejemplos", "io_csv.tnax"), "--allow", "write", "--allow", f"read:{os.path.join(tmp, 'nodir')}"])
    check("h6/directorio capa inexistente -> uso (2)", r.returncode == 2 and b"no se puede abrir el directorio" in r.stderr, repr((r.returncode, r.stderr[:100])))
    shutil.rmtree(tmp, True)


def h6_traversal_fuzz(n=300, seed=77):
    """H6: rutas aleatorias contra el directorio capa. Invariantes: el contenido de 'secreto.txt' (fuera de la capa)
    NO aparece nunca; ninguna ruta con '..', absoluta o con enlace simbólico da OK; los archivos legítimos sí."""
    rnd = random.Random(seed)
    base = tempfile.mkdtemp(prefix="tenaxo-h6f-")
    cap = _h6_tree(base)
    comps = ["..", ".", "sub", "in.txt", "s.txt", "link.txt", "linkdir", "", "unicode.txt", "é", "a", "..", "fifo", "vacio.txt"]
    paths = []
    for _ in range(n):
        k = rnd.randint(1, 5)
        paths.append("/".join(rnd.choice(comps) for _ in range(k)))
    paths += ["/etc/passwd", "../secreto.txt", "sub/../../secreto.txt", "link.txt", "linkdir/s.txt", "a\\0b", "in.txt\\0"]
    src = ['use io', '', 'fn rd(ctx: Ctx, p: Text) {', '    match read_file(ctx, p) {',
           '        Ok(t) => { say(ctx, "OK [\\(p)] [\\(t)]") }', '        Err(e) => { say(ctx, "ERR [\\(p)]") }', '    }', '}', '',
           'fn say(ctx: Ctx, s: Text) {', '    match write_line(ctx, s) {', '        Ok(n) => { }', '        Err(e) => { }', '    }', '}', '',
           'fn main(ctx: Ctx) {']
    for pth in paths:
        src.append(f'    rd(ctx, "{pth}")')
    src.append('}')
    kp = os.path.join(base, "trav.tnax")
    open(kp, "w").write("\n".join(src) + "\n")

    def model(pth):
        raw = pth.replace("\\0", "\0")
        parts = [c for c in raw.split("/")]
        if "\0" in raw or raw.startswith("/") or raw == "" or raw.endswith("/"):
            return "bad"
        real = [c for c in parts if c not in ("", ".")]
        if not real or ".." in real:
            return "bad"
        cur = cap
        for i, c in enumerate(real):
            cur = os.path.join(cur, c)
            if os.path.islink(cur):
                return "bad"
        if os.path.isfile(cur):
            return "file"
        return "bad"
    for san in ([], ["--sanitize"]):
        r = run(["run", kp, *san, "--allow", "write", "--allow", f"read:{cap}"], timeout=300)
        out = r.stdout.decode("utf-8", "replace")
        lines = [l for l in out.split("\n") if l.startswith(("OK [", "ERR ["))]
        check(f"h6/traversal fuzz: ejecuta{' (sanitize)' if san else ''}", r.returncode == 0 and len(lines) == len(paths),
              f"rc={r.returncode} lineas={len(lines)}/{len(paths)} {r.stderr.decode()[:200]!r}")
        check(f"h6/traversal fuzz: el secreto no sale{' (sanitize)' if san else ''}", "] [secreto" not in out)
        mism = 0
        for pth, l in zip(paths, lines):
            m = model(pth)
            if (m == "file") != l.startswith("OK ["):
                mism += 1
                print("  discrepancia:", repr(pth), m, l[:60])
        check(f"h6/traversal fuzz: coincide con el modelo{' (sanitize)' if san else ''}", mism == 0, f"{mism} discrepancias")
    shutil.rmtree(base, True)


def h5_fuzz(n=250, seed=5):
    """H5: Text de Unicode aleatorio: s[a..b] y el orden de Text contra Python (bytes UTF-8), e interpolación."""
    rnd = random.Random(seed)
    alpha = ["a", "b", "Z", " ", "é", "ñ", "€", "😀", "ß", "\0", "0", "~"]
    tmp = tempfile.mkdtemp(prefix="tenaxo-h5f-")

    def lit(t):
        return '"' + "".join("\\0" if c == "\0" else c for c in t) + '"'
    texts = ["".join(rnd.choice(alpha) for _ in range(rnd.randint(0, 9))) for _ in range(40)]
    lines = ["fn main() {"]
    want = []
    for i in range(n):
        t = rnd.choice(texts)
        bounds = [0]
        for ch in t:
            bounds.append(bounds[-1] + len(ch.encode()))
        a = rnd.choice(bounds)
        b = rnd.choice([x for x in bounds if x >= a])
        lines.append(f"    let t{i} = {lit(t)}")
        lines.append(f"    print(t{i}[{a}..{b}], \"|\", \"\\(len(t{i}))-\\(t{i}[{a}..{b}])\")")
        sl = t.encode()[a:b].decode()
        want.append(sl.encode() + b" | " + f"{len(t.encode())}-".encode() + sl.encode())
    for i in range(n):
        x, y = rnd.choice(texts), rnd.choice(texts)
        lines.append(f"    print({lit(x)} < {lit(y)}, {lit(x)} <= {lit(y)}, {lit(x)} > {lit(y)}, {lit(x)} >= {lit(y)})")
        xb, yb = x.encode(), y.encode()
        want.append(f"{str(xb < yb).lower()} {str(xb <= yb).lower()} {str(xb > yb).lower()} {str(xb >= yb).lower()}".encode())
    lines.append("}")
    kp = os.path.join(tmp, "h5f.tnax")
    open(kp, "w").write("\n".join(lines) + "\n")
    for san in ([], ["--sanitize"]):
        r = run(["run", kp, *san], timeout=300)
        got = r.stdout.split(b"\n")[:-1]
        bad = [(g, w) for g, w in zip(got, want) if g != w]
        check(f"h5/fuzz slice+orden+interpolación{' (sanitize)' if san else ''}", r.returncode == 0 and len(got) == len(want) and not bad,
              f"rc={r.returncode} {len(got)}/{len(want)} {bad[:2]} {r.stderr.decode()[:200]!r}")
    # cortes inválidos: cada uno debe dar K082 (código 70), nunca un texto
    cnt = 0
    for t in [x for x in texts if any(ord(c) > 127 for c in x)][:6]:
        offs = []
        pos = 0
        for ch in t:
            w = len(ch.encode())
            offs += [pos + k for k in range(1, w)]
            pos += w
        if not offs:
            continue
        a = rnd.choice(offs)
        for hi, lo in ((f"{a}", "0"), ("0", None)):
            pass
        kp2 = os.path.join(tmp, f"c{cnt}.tnax")
        cnt += 1
        open(kp2, "w").write(f"fn main() {{\n    let t = {lit(t)}\n    let i = {a}\n    print(t[0..i])\n}}\n")
        r = run(["run", kp2])
        check(f"h5/corte a mitad de carácter {t!r}[0..{a}]", r.returncode == 70 and b"K082" in r.stderr, repr((r.returncode, r.stderr[:100])))
    shutil.rmtree(tmp, True)


V02 = os.path.join(ROOT, "_backups", "tenaxo.py.v02-final")
# nombres que v0.2 permitía como identificadores y que H5/H6 no pueden quitar en programas sin `use io`
COMPAT_V02 = [
    ('fn main() {\n    let write = 1\n    let use = 2\n    let io = 3\n    var read_file = 4\n    print(write + use + io + read_file)\n}\n'),
    ('fn write(x: Int) -> Int { return x * 2 }\nfn write_line(s: Text) -> Text { return s + "!" }\nfn main() {\n    print(write(4), write_line("a"))\n}\n'),
    ('struct Ctx { a: Int }\nfn use(c: Ctx) -> Int { return c.a }\nfn main() {\n    print(use(Ctx { a: 5 }))\n}\n'),
    ('fn read_file(p: Text) -> Text { return p }\nfn write_file(p: Text, q: Text) -> Int { return len(p) + len(q) }\nfn main() {\n    print(read_file("x"), write_file("ab", "c"))\n}\n'),
    ('fn main() {\n    let s = "a..b"\n    print(s, len(s))\n    for i in 0..3 { print(i) }\n}\n'),
    ('fn main() {\n    let x = 1\n    print("a \\\\(x) b")\n}\n'),
    ('fn main() {\n    let l = [1, 2, 3]\n    print(l[0], l[2])\n    print("x" == "x", "x" != "y")\n}\n'),
]


def v02_diff(n_mut=160, seed=202):
    """Diferencial v0.2 -> v0.3: programas que la v0.2 compila y ejecuta (ejemplos, tests/runtime sin sintaxis nueva,
    compatibilidad de nombres y mutaciones) deben dar la misma salida y el mismo código con el compilador actual,
    salvo los cambios declarados en SPEC §7. Los que v0.2 rechaza solo se cuentan."""
    if not os.path.exists(V02):
        check("diferencial v0.2: referencia presente", False, V02)
        return
    rnd = random.Random(seed)
    corpus = []   # (nombre, bytes, stdin)
    for d in ("ejemplos", os.path.join("tests", "runtime")):
        for f in sorted(os.listdir(os.path.join(ROOT, d))):
            if f.endswith(".tnax") and not (d.endswith("runtime") and f.startswith(("h1_", "h2_", "h3_", "h4_", "n1_", "m1_", "h5_", "h6_", "h5b_", "h6b_", "r2_", "r3_"))):
                spec = os.path.join(ROOT, d, f[:-5] + ".json")
                stdin = stdin_of(json.load(open(spec))) if os.path.exists(spec) else b""
                corpus.append((f"{d}/{f}", open(os.path.join(ROOT, d, f), "rb").read(), stdin))
    for i, src in enumerate(COMPAT_V02):
        corpus.append((f"compat{i}", src.encode(), b""))
    seeds = [c[1] for c in corpus if len(c[1]) < 6000]
    junk = [b"{", b"}", b"(", b")", b"[", b"]", b"\n", b"let ", b"var ", b"match ", b"None", b"Some(", b"\"", b"\\",
            b"..", b".", b"->", b"=>", b"0.5", b"fn ", b"pure ", b"return ", b"-", b"*", b"%", b"Err(", b"Ok(", b"[]",
            b"len(", b"push(", b"if ", b"else ", b"x", b"<", b">", b" < ", b"\"a\"", b"\"\\(1)\"", b"s[0..1]", b"use ", b"io"]
    for i in range(n_mut):
        b = bytearray(rnd.choice(seeds))
        for _ in range(rnd.randint(1, 4)):
            pos = rnd.randint(0, len(b))
            if rnd.random() < 0.5:
                b[pos:pos] = rnd.choice(junk)
            else:
                a = rnd.randint(0, max(0, len(b) - 1))
                del b[a:a + rnd.randint(1, 6)]
        corpus.append((f"mut{i}", bytes(b), b"1\n2\nx\n"))
    tmp = tempfile.mkdtemp(prefix="tenaxo-diff-")
    same = rej = conv = 0
    declared = []
    for name, src, stdin in corpus:
        p = os.path.join(tmp, "p.tnax")
        open(p, "wb").write(src)
        r2 = subprocess.run([sys.executable, V02, "check", p, "--json"], capture_output=True, timeout=120)
        rn = subprocess.run(TENAXO + ["check", p, "--json"], capture_output=True, timeout=120)
        if r2.returncode == 0:
            conv += 1
            o2 = subprocess.run([sys.executable, V02, "run", p], input=stdin, capture_output=True, timeout=120)
            on = subprocess.run(TENAXO + ["run", p], input=stdin, capture_output=True, timeout=120)
            good = (o2.returncode, o2.stdout) == (on.returncode, on.stdout)
            if not good and b"-(-9223372036854775808)" in src:
                # (auditoría global B1, declarado en §7) la v0.2 también descartaba el signo exterior: daba INT64_MIN con código 0.
                # Se exige exactamente ese cambio: hasta ahí la misma salida, y después el error 70 del signo menos
                good = (o2.returncode == 0 and on.returncode == 70 and "desbordamiento en - (Int)" in on.stderr.decode()
                        and o2.stdout.startswith(on.stdout) and o2.stdout[len(on.stdout):].startswith(b"-9223372036854775808"))
            check(f"diferencial v0.2: {name}", good, f"v0.2 rc={o2.returncode} {o2.stdout[:80]!r}; v0.3 rc={on.returncode} {on.stdout[:80]!r} {on.stderr[:120]!r}")
            same += good
        else:
            rej += 1
            try:
                c2 = json.loads(r2.stdout)["code"]
            except Exception:
                c2 = "?"
            cn = "OK" if rn.returncode == 0 else (json.loads(rn.stdout)["code"] if rn.stdout.startswith(b"{") else "?")
            if c2 != cn:
                declared.append((name, c2, cn, any(m in src for m in (b"\\(", b"..", b"use ", b"<", b">", b"Ctx", b"write", b"read_file"))))
    # aceptado ahora y rechazado por v0.2: solo admisible si el programa usa sintaxis nueva de v0.3 (§7). Los cambios de
    # código entre dos errores son informativos (el diagnóstico de un programa inválido no es una garantía).
    new_syntax = (b"\\(", b"..", b"use ", b"<", b">", b"?", b"enum ", b"fn(", b"Map[", b"{\"", b"{}", b"sort", b"map(", b"filter(",
                  b"fold(", b"put(", b"keys(", b"values(", b"remove(", b"has(", b"Ctx", b"]  (", b"id[", b"[T", b"(x:",
                  # H5b: funciones nuevas de la biblioteca de texto (SPEC §4b; en v0.2 daban K043)
                  b"find(", b"split(", b"join(", b"trim(", b"trim_start(", b"trim_end(", b"upper(", b"lower(", b"replace(",
                  b"starts_with(", b"ends_with(", b"chars(", b"bytes(", b"pad_left(", b"pad_right(", b"repeat(", b"fmt_dec(")
    srcs = {n_: s_ for n_, s_, _ in corpus}
    undeclared = [d for d in declared if d[2] == "OK" and not any(m in srcs[d[0]] for m in new_syntax)]
    check("diferencial v0.2: lo que ahora se acepta usa sintaxis nueva declarada (§7)", not undeclared, str(undeclared[:5]))
    print(f"diferencial v0.2: {len(corpus)} programas, {conv} compilan en v0.2 (iguales: {same}), {rej} rechazados por v0.2 "
          f"({len(declared)} con otro diagnóstico en v0.3, declarados en §7)")
    for d in declared[:12]:
        print("   ", d)
    shutil.rmtree(tmp, True)


def gen_v02_program(rnd):
    """Programa aleatorio que solo usa lo que existía en v0.2 (Int/Dec/Bool/Text, listas, struct, Maybe/Result, match,
    bucles, funciones, errores de ejecución)."""
    ints, texts, lists = ["a", "b", "c"], ["s", "t"], ["xs"]
    lines = ["struct P { n: Int, t: Text }", "fn dbl(x: Int) -> Int {", "    return x * 2", "}",
             "fn pos(x: Int) -> Maybe[Int] {", "    if x > 0 {", "        return Some(x)", "    }", "    return None", "}",
             "fn chk(x: Int) -> Result[Int] {", "    if x % 3 == 0 {", "        return Err(\"mult de 3: \" + text(x))", "    }",
             "    return Ok(x + 1)", "}", "fn main() {"]
    lines += ["    var a = %d" % rnd.randint(-5, 50), "    var b = %d" % rnd.randint(0, 9), "    let c = %d" % rnd.randint(1, 7),
              '    var s = "%s"' % rnd.choice(["hola", "añb", "x\\ty", "q\\\\w", "", "a\\\"b", "€uro"]),
              '    let t = "%s"' % rnd.choice(["mundo", "ñ", "é€😀", "\\n"]), "    var xs = [1, 2, 3]"]

    def ie(d=0):
        if d > 2 or rnd.random() < 0.3:
            return rnd.choice(ints + [str(rnd.randint(0, 20))])
        o = rnd.choice(["+", "-", "*", "/", "%"])
        return f"({ie(d + 1)} {o} {ie(d + 1)})"

    def te(d=0):
        r = rnd.random()
        if d > 2 or r < 0.3:
            return rnd.choice(texts + ['"lit"', '"é"', '"a\\nb"'])
        if r < 0.6:
            return f"({te(d + 1)} + {te(d + 1)})"
        if r < 0.8:
            return f"text({ie(d + 1)})"
        return f"text({rnd.choice(lists)})"

    def be():
        r = rnd.random()
        if r < 0.4:
            return f"{ie()} {rnd.choice(['<', '<=', '>', '>=', '==', '!='])} {ie()}"
        if r < 0.8:
            return f"{te()} {rnd.choice(['==', '!='])} {te()}"
        return f"(len({te()}) > {rnd.randint(0, 4)})"
    for _ in range(rnd.randint(4, 12)):
        k = rnd.random()
        if k < 0.2:
            lines.append(f"    print({ie()}, {te()})")
        elif k < 0.3:
            lines.append(f"    a = {ie()}")
        elif k < 0.4:
            lines.append(f"    s = {te()}")
        elif k < 0.5:
            lines.append(f"    print({be()})")
        elif k < 0.6:
            lines.append(f"    if {be()} {{\n        print(\"si\", {ie()})\n    }} else {{\n        print(\"no\", {te()})\n    }}")
        elif k < 0.7:
            lines.append(f"    xs = push(xs, {ie()})\n    print(xs, len(xs), xs[{rnd.randint(0, 3)}])")
        elif k < 0.78:
            lines.append(f"    match pos({ie()}) {{\n        Some(v) => {{ print(\"some\", v) }}\n        None => {{ print(\"none\") }}\n    }}")
        elif k < 0.86:
            lines.append(f"    match chk({ie()}) {{\n        Ok(v) => {{ print(\"ok\", v) }}\n        Err(m) => {{ print(m) }}\n    }}")
        elif k < 0.93:
            lines.append(f"    var i = 0\n    while i < {rnd.randint(0, 4)} {{\n        b = b + dbl(i)\n        i = i + 1\n    }}\n    print(b)")
        else:
            lines.append(f"    print(P {{ n: {ie()}, t: {te()} }}, parse_int({te()}), dec({ie()}) / 3.0)")
    lines.append("}")
    return "\n".join(lines) + "\n"


def v02_gen_diff(n=120, seed=31):
    """Diferencial v0.2 -> actual con programas v0.2 generados: salida y código idénticos (incluidos los errores 70)."""
    if not os.path.exists(V02):
        return
    rnd = random.Random(seed)
    tmp = tempfile.mkdtemp(prefix="tenaxo-gen02-")
    conv = 0
    for i in range(n):
        src = gen_v02_program(rnd)
        p = os.path.join(tmp, f"g{i}.tnax")
        open(p, "w").write(src)
        o2 = subprocess.run([sys.executable, V02, "run", p], capture_output=True, timeout=120)
        if o2.returncode in (1, 3):      # v0.2 no lo compila (error, o K901 interno suyo): no converge, no se compara
            on = subprocess.run(TENAXO + ["check", p, "--json"], capture_output=True, timeout=120)
            continue
        conv += 1
        on = subprocess.run(TENAXO + ["run", p], capture_output=True, timeout=120)
        check(f"diferencial v0.2 generado g{i}", (o2.returncode, o2.stdout) == (on.returncode, on.stdout),
              f"v0.2 rc={o2.returncode} {o2.stdout[:100]!r} {o2.stderr[:100]!r}; actual rc={on.returncode} {on.stdout[:100]!r} {on.stderr[:100]!r}")
    check("diferencial v0.2 generado: converge una parte útil", conv >= n // 3, f"{conv}/{n}")
    print(f"diferencial v0.2 generado: {conv}/{n} programas convergen y son idénticos")
    shutil.rmtree(tmp, True)


def h56_fuzz(n=160, seed=909):
    """Fuzz de H5/H6: mutaciones de los programas de texto y de E/S (ejemplos io_*, texto, tests/h6, tests/runtime/h5_*
    y h6_*). Todo programa debe dar K### limpio (rc 0/1), compilar el C que genera y, si se ejecuta con todas las
    capacidades dentro de un directorio vacío, terminar con 0/70/74 (nunca 71, nunca señal, nunca K901/K9xx)."""
    rnd = random.Random(seed)
    srcs = [os.path.join(ROOT, "ejemplos", f) for f in ("io_eco.tnax", "io_csv.tnax", "texto.tnax")]
    srcs.append(os.path.join(ROOT, "tests", "h6", "archivos.tnax"))
    d = os.path.join(ROOT, "tests", "runtime")
    srcs += [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".tnax") and f.startswith(("h5_", "h6_"))]
    seeds = [open(x, "rb").read() for x in srcs]
    junk = [b"\"\\(", b"\\(", b")\"", b"[1..2]", b"[0..x]", b"[a..b]", b"..", b"\"\\(1 + 1)\"", b"\"a\" < \"b\"", b"use io\n",
            b"Ctx", b"(ctx", b"ctx, ", b"write_line(ctx, ", b"read_line(ctx)", b"read_file(ctx, ", b"write_file(ctx, ",
            b"\"../x\"", b"\"/etc/x\"", b"\"a/b\"", b"\"\\0\"", b"\"\xc3\xa9\"", b"\"\xf0\x9f\x98\x80\"", b"match ", b"Ok(", b"Err(",
            b"Some(", b"None", b"?", b"let ", b"len(", b"text(", b"\n", b"{", b"}", b"(", b")", b"x", b"1", b"-1", b"\"", b","]
    tmp = tempfile.mkdtemp(prefix="tenaxo-h56f-")
    run_dir = os.path.join(tmp, "cap")
    os.mkdir(run_dir)
    compiled = ran = 0
    import re as _re
    tokre = _re.compile(rb'\s+|"(?:[^"\\\n]|\\.)*"|[A-Za-z_][A-Za-z0-9_]*|[0-9]+|.', _re.S)
    for i in range(n):
        raw = rnd.choice(seeds)
        toks = tokre.findall(raw)
        classes = {}
        for k_, t_ in enumerate(toks):
            cl = "s" if t_[:1] == b'"' else "n" if t_[:1].isalpha() or t_[:1] == b"_" else "d" if t_[:1].isdigit() else None
            if cl:
                classes.setdefault(cl, []).append(k_)
        for _ in range(rnd.randint(1, 3)):
            r = rnd.random()
            if r < 0.6 and classes:
                cl = rnd.choice(sorted(classes))
                a_, b_ = rnd.choice(classes[cl]), rnd.choice(classes[cl])
                toks[a_] = toks[b_]                 # sustituye una pieza por otra de su misma clase (compila más a menudo)
            elif r < 0.8:
                pos = rnd.randint(0, len(toks))
                toks[pos:pos] = [rnd.choice(junk)]
            elif len(toks) > 2:
                a_ = rnd.randint(0, len(toks) - 1)
                del toks[a_:a_ + rnd.randint(1, 3)]
        b = bytearray(b"".join(toks))
        p = os.path.join(tmp, f"f{i}.tnax")
        open(p, "wb").write(bytes(b))
        c = run(["check", p, "--json"])
        if c.returncode not in (0, 1) or not c.stdout.startswith(b"{"):
            check(f"h56-fuzz check {i}", False, f"rc={c.returncode} {c.stderr.decode()[:200]!r}")
            continue
        if c.returncode == 1:
            code = json.loads(c.stdout)["code"]
            check(f"h56-fuzz {i}: código de error conocido", code.startswith("K") and code not in ("K900", "K901", "K902"), code)
            continue
        compiled += 1
        e = os.path.join(tmp, f"b{i}")
        bd = run(["build", p, "-o", e])
        check(f"h56-fuzz build {i}", bd.returncode == 0, bd.stderr.decode()[:300])
        if bd.returncode:
            continue
        try:
            r = subprocess.run([e, "--allow", "read", "--allow", "write", "--allow", f"read:{run_dir}", "--allow", f"write:{run_dir}"],
                               input=b"hola\nmundo\n", capture_output=True, timeout=10, cwd=tmp)
            ran += 1
            check(f"h56-fuzz run {i}", r.returncode in (0, 2, 70, 74), f"rc={r.returncode} {r.stderr.decode()[:200]!r}")
        except subprocess.TimeoutExpired:
            pass
    print(f"h56-fuzz: {n} casos, {compiled} compilaron, {ran} ejecutados")
    shutil.rmtree(tmp, True)


def _utf8_len_at(b, i):
    """Modelo de char_len: longitud del carácter UTF-8 estricto (RFC 3629) que empieza en b[i], o None."""
    if not (0 <= i < len(b)):
        return None
    for l in (1, 2, 3, 4):
        try:
            if len(b[i:i + l]) == l and len(b[i:i + l].decode("utf-8")) == 1:
                return l
        except UnicodeDecodeError:
            pass
    return None


def h5_cmp_fuzz(n_prog=8, seed=4242):
    """B1 del árbitro v0.3 H5/H6: comparaciones (< <= > >= == !=), concatenación, claves de Map, interpolación y
    sort de recortes (también vacíos y de longitud calculada) contra Python, con -O2 (normal) y --sanitize. Antes,
    gcc daba K901 (-Werror=stringop-overread en kt_cmp) en ~10 % de estos programas."""
    rnd = random.Random(seed)
    alpha = ["a", "b", "z", "é", "€", "😀", " ", "0", "~", "ñ"]
    tmp = tempfile.mkdtemp(prefix="tenaxo-h5cmp-")
    for pi in range(n_prog):
        bases = ["".join(rnd.choice(alpha) for _ in range(rnd.randint(0, 8))) for _ in range(6)]
        lines = ["fn main() {"]
        vals = []                      # (nombre, bytes)
        for i, bt in enumerate(bases):
            lines.append(f'    let b{i} = "{bt}"')
            vals.append((f"b{i}", bt.encode()))
        out = []
        k = 0
        for _ in range(14):
            nm, bt = rnd.choice(vals)
            bounds = [0]
            for ch in bt.decode():
                bounds.append(bounds[-1] + len(ch.encode()))
            a = rnd.choice(bounds)
            c = rnd.choice([x for x in bounds if x >= a])
            k += 1
            kind = rnd.randrange(3)
            if kind == 0:
                lines.append(f"    let s{k} = {nm}[{a}..{c}]")
                vals.append((f"s{k}", bt[a:c]))
            elif kind == 1:      # índices calculados con len(): gcc no puede plegarlos
                lines.append(f"    let s{k} = {nm}[len({nm}) - len({nm}) + {a}..{c} + len({nm}) - len({nm})]")
                vals.append((f"s{k}", bt[a:c]))
            else:                # vacío al final del texto
                lines.append(f"    let s{k} = {nm}[len({nm})..len({nm})]")
                vals.append((f"s{k}", b""))
        for _ in range(40):
            (x, xb), (y, yb) = rnd.choice(vals), rnd.choice(vals)
            op = rnd.choice(["<", "<=", ">", ">=", "==", "!="])
            lines.append(f"    print({x} {op} {y})")
            r = {"<": xb < yb, "<=": xb <= yb, ">": xb > yb, ">=": xb >= yb, "==": xb == yb, "!=": xb != yb}[op]
            out.append(b"true" if r else b"false")
        for _ in range(10):
            (x, xb), (y, yb) = rnd.choice(vals), rnd.choice(vals)
            lines.append(f'    print(({x} + {y}) < {y}, "[\\({x})\\({y})]")')
            out.append((b"true" if xb + yb < yb else b"false") + b" [" + xb + yb + b"]")
        names = [v[0] for v in vals]
        lines.append("    for t in sort([" + ", ".join(names) + "]) { print(t) }")
        out.extend(sorted(v[1] for v in vals))
        lines.append("    var m: Map[Text, Int] = {}")
        exp_m = {}
        for i, (nm, bb) in enumerate(vals):
            lines.append(f"    m = put(m, {nm}, {i})")
            exp_m[bb] = i
        lines.append('    for key in keys(m) { print("\\(key)=\\(get(m, key))") }')
        for bb in exp_m:
            out.append(bb + b"='Some(" + str(exp_m[bb]).encode() + b")'")
        lines.append("}")
        kp = os.path.join(tmp, f"c{pi}.tnax")
        open(kp, "w").write("\n".join(lines) + "\n")
        want = b"".join(x + b"\n" for x in out)
        for san in ([], ["--sanitize"]) if pi % 2 == 0 else ([],):
            r = run(["run", kp, *san], timeout=300)
            check(f"h5/cmp-fuzz {pi}{' (sanitize)' if san else ''}", r.returncode == 0 and r.stdout == want,
                  f"rc={r.returncode} {r.stderr.decode()[:200]!r} {r.stdout[:80]!r} vs {want[:80]!r}")
    shutil.rmtree(tmp, True)


U8_PLAIN = '''fn cl(m: Maybe[Int]) -> Text {
    match m {
        Some(n) => { return "\\(n)" }
        None => { return "-" }
    }
}

fn main() {
    var seguir = true
    while seguir {
        match read_line() {
            Some(l) => {
                var i = 0 - 1
                var acc = ""
                while i <= len(l) {
                    acc = acc + cl(char_len(l, i)) + "/" + cl(byte_at(l, i)) + " "
                    i = i + 1
                }
                print(acc)
            }
            None => { seguir = false }
        }
    }
}
'''

U8_IO = '''use io

fn say(ctx: Ctx, s: Text) {
    match write_line(ctx, s) {
        Ok(n) => { }
        Err(e) => { }
    }
}

fn bucle(ctx: Ctx) {
    match read_line(ctx) {
        Ok(m) => {
            match m {
                Some(l) => {
                    say(ctx, "ok \\(len(l)) \\(l)")
                    bucle(ctx)
                }
                None => { say(ctx, "fin") }
            }
        }
        Err(e) => {
            say(ctx, "err \\(e)")
            bucle(ctx)
        }
    }
}

fn main(ctx: Ctx) {
    bucle(ctx)
}
'''

OK_IO = '''use io

struct App { c: Ctx, n: Int }

fn aviso(ctx: Ctx, s: Text) {
    match write_line(ctx, s) {
        Ok(n) => { }
        Err(e) => { }
    }
}

fn dos(ctx: Ctx) -> Result[Int] {
    let r = write_line(ctx, "a")
    let q: Result[Int] = write_line(ctx, "b")
    match r {
        Ok(n) => { return q }
        Err(e) => { return Err(e) }
    }
}

fn main(ctx: Ctx) {
    let app = App { c: ctx, n: 1 }
    let h = fn(k: Int) -> Result[Int] { return write_line(app.c, "\\(k)") }
    match dos(ctx) {
        Ok(n) => { aviso(ctx, "ok \\(n) \\(app.n)") }
        Err(e) => { aviso(ctx, e) }
    }
    match h(7) {
        Ok(n) => { aviso(ctx, "h \\(n)") }
        Err(e) => { aviso(ctx, e) }
    }
}
'''

WF_IO = '''use io

fn say(ctx: Ctx, s: Text) {
    match write_line(ctx, s) {
        Ok(n) => { }
        Err(e) => { }
    }
}

fn rd(ctx: Ctx, p: Text) {
    match read_file(ctx, p) {
        Ok(t) => { say(ctx, "R \\(p): [\\(t)]") }
        Err(e) => { say(ctx, "R \\(p): \\(e)") }
    }
}

fn wr(ctx: Ctx, p: Text, t: Text) {
    match write_file(ctx, p, t) {
        Ok(n) => { say(ctx, "W \\(p): \\(n)") }
        Err(e) => { say(ctx, "W \\(p): \\(e)") }
    }
}

fn main(ctx: Ctx) {
    rd(ctx, "xdir/f.txt")
    wr(ctx, "xdir/g.txt", "nuevo")
    wr(ctx, "duro.txt", "PWNED")
    wr(ctx, "fifo", "x")
    wr(ctx, "sub", "x")
    wr(ctx, "link.txt", "x")
}
'''


def h56_fix1():
    """Ronda r1 de H5+H6 (_reports/referee-v03-H5-H6.md): M1 (UTF-8), m1–m6 y observaciones baratas."""
    import threading
    tmp = tempfile.mkdtemp(prefix="tenaxo-h56r1-")
    # ---------- M1: byte_at / char_len y validación de la entrada
    rnd = random.Random(808)
    pieces = [b"a", b"Z", b" ", "é".encode(), "€".encode(), "😀".encode(), b"\xc3", b"\x80", b"\xe2\x82", b"\xf0\x9f\x98",
              b"\xc0\x80", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"\xff", b"\xbf", b"\xe0\x80\x80", b"\xf0\x80\x80\x80",
              b"\xed\x9f\xbf", b"\xf4\x8f\xbf\xbf", b"\xc2\x80", b"\xdf\xbf"]
    lines_in = [b"".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 6))) for _ in range(300)]
    stdin = b"\n".join(lines_in) + b"\n"
    p1 = os.path.join(tmp, "u8.tnax")
    open(p1, "w").write(U8_PLAIN)
    want = []
    for ln in lines_in:
        acc = ""
        for i in range(-1, len(ln) + 1):
            l = _utf8_len_at(ln, i)
            bt = ln[i] if 0 <= i < len(ln) else None
            acc += (str(l) if l else "-") + "/" + (str(bt) if bt is not None else "-") + " "
        want.append(acc.encode())
    for san in ([], ["--sanitize"]):
        r = run(["run", p1, *san], stdin, timeout=300)
        got = r.stdout.split(b"\n")[:-1]
        bad = [(g[:60], w[:60]) for g, w in zip(got, want) if g != w]
        check(f"M1 char_len/byte_at = modelo UTF-8 estricto, 300 líneas con bytes no válidos{' (sanitize)' if san else ''}",
              r.returncode == 0 and len(got) == len(want) and not bad, f"rc={r.returncode} {len(got)}/{len(want)} {bad[:2]} {r.stderr.decode()[:150]!r}")
    p2 = os.path.join(tmp, "u8io.tnax")
    open(p2, "w").write(U8_IO)
    msg93 = "K093: la línea no es UTF-8 válido; se descartó".encode()
    want = []
    for ln in lines_in:
        try:
            ln.decode("utf-8")
            want.append(b"ok " + str(len(ln)).encode() + b" " + ln)
        except UnicodeDecodeError:
            want.append(b"err " + msg93)
    want.append(b"fin")
    for san in ([], ["--sanitize"]):
        r = run(["run", p2, *san, "--allow", "read", "--allow", "write"], stdin, timeout=300)
        got = r.stdout.split(b"\n")[:-1]
        bad = [(g[:60], w[:60]) for g, w in zip(got, want) if g != w]
        check(f"M1 read_line(ctx) valida UTF-8: Err K093 como valor y se sigue{' (sanitize)' if san else ''}",
              r.returncode == 0 and len(got) == len(want) and not bad, f"rc={r.returncode} {len(got)}/{len(want)} {bad[:2]} {r.stderr.decode()[:150]!r}")
    big = b"x" * ((16 << 20) + 1) + b"\nsiguiente\n"
    r = run(["run", p2, "--allow", "read", "--allow", "write"], big, timeout=300)
    check("M1/m3 línea > 16 MiB con use io: Err K094 y la siguiente línea se lee",
          r.returncode == 0 and r.stdout.startswith("err K094: línea de entrada demasiado larga".encode()) and r.stdout.endswith(b"\nok 9 siguiente\nfin\n"),
          f"rc={r.returncode} {r.stdout[:120]!r} {r.stderr[:100]!r}")
    big16 = b"x" * (16 << 20) + b"\r\nok\n"            # exactamente 16 MiB de contenido (el \r final no cuenta): cabe
    r = run(["run", p2, "--allow", "read", "--allow", "write"], big16, timeout=300)
    check("m3 línea de exactamente 16 MiB (+\\r) con use io: Ok", r.returncode == 0 and r.stdout.startswith(b"ok 16777216 xxx") and r.stdout.endswith(b"\nok 2 ok\nfin\n"),
          f"rc={r.returncode} {r.stdout[:40]!r}")
    pl = os.path.join(tmp, "plain_big.tnax")
    open(pl, "w").write('fn main() {\n    match read_line() {\n        Some(l) => { print(len(l)) }\n        None => { print("eof") }\n    }\n}\n')
    r = run(["run", pl], big, timeout=300)
    check("m3 read_line() de v0.2 (sin use io) con línea > 16 MiB: sigue abortando (70)", r.returncode == 70 and b"demasiado larga" in r.stderr, f"{r.returncode} {r.stderr[:100]!r}")
    datos, salida = os.path.join(tmp, "datos"), os.path.join(tmp, "salida")
    os.mkdir(datos); os.mkdir(salida)
    csv = os.path.join(ROOT, "ejemplos", "io_csv.tnax")
    flags = ["--allow", "write", "--allow", f"read:{datos}", "--allow", f"write:{salida}"]
    open(os.path.join(datos, "cartera.csv"), "wb").write("BTC,1,10.5\nSOCIÉTÉ,2,3.0\n😀,1,1.5\n".encode())
    exp_res = "BTC,1,10.5 -> 10.5\nSOCIÉTÉ,2,3.0 -> 6.0\n😀,1,1.5 -> 1.5\ntotal 18.0\n".encode()
    for san in ([], ["--sanitize"]):
        r = run(["run", csv, *san, *flags])
        check(f"M1 io_csv con SOCIÉTÉ y emoji{' (sanitize)' if san else ''}",
              r.returncode == 0 and r.stdout == f"total 18.0 ({len(exp_res)} bytes escritos)\n".encode()
              and open(os.path.join(salida, "resumen.txt"), "rb").read() == exp_res, repr((r.returncode, r.stdout, r.stderr[:100])))
    open(os.path.join(datos, "cartera.csv"), "wb").write(b"BTC,1,10.5\nSOC\xc9T\xc9,2,3.0\n")
    r = run(["run", csv, *flags])
    check("M1 io_csv con un byte no válido: error como valor, sin aborto",
          r.returncode == 0 and r.stdout == "error: K093: el archivo no es UTF-8 válido\n".encode(), repr((r.returncode, r.stdout, r.stderr[:100])))
    open(os.path.join(datos, "cartera.csv"), "wb").write("BTC,1,10.5\nSOCIÉTÉ,dos,3.0\n".encode())
    r = run(["run", csv, *flags])
    check("M1 io_csv: datos malos con nombre no ASCII", r.returncode == 0 and r.stdout == "error: cantidad no válida en SOCIÉTÉ\n".encode(), repr(r.stdout))
    r = run(["run", os.path.join(ROOT, "ejemplos", "io_eco.tnax"), "--allow", "read", "--allow", "write"], b"uno\n\xff\xfe\ndos\n")
    check("M1 io_eco con una línea no válida: la descarta y sigue",
          r.returncode == 0 and r.stdout == "1: uno\n2: <línea descartada: K093: la línea no es UTF-8 válido; se descartó>\n3: dos\n-- 3 líneas\n".encode(),
          repr((r.returncode, r.stdout, r.stderr[:100])))
    # ---------- m5: tenaxo.py rechaza lo que no entiende
    hola = os.path.join(ROOT, "ejemplos", "hola.tnax")
    for name, args in [("argumento suelto", ["run", hola, "extra"]), ("errata --alow=write", ["run", hola, "--alow=write"]),
                       ("opción desconocida en check", ["check", hola, "--verbose"]), ("argumento suelto en check", ["check", hola, "x"]),
                       ("build con argumento suelto", ["build", hola, "-o", os.path.join(tmp, "b"), "x"])]:
        r = run(args)
        check(f"m5 tenaxo.py {name} -> 2", r.returncode == 2 and r.stdout == b"", repr((r.returncode, r.stderr[:80])))
    r = run(["run", hola, "--sanitize"])
    check("m5 las opciones conocidas siguen valiendo", r.returncode == 0 and r.stdout == b"Hola, soy Tenaxo\n")
    # ---------- m6: posiciones y límites
    p = os.path.join(tmp, "neg.tnax")
    open(p, "w").write('fn main() { print("abc"[-1..2]) }\n')
    r = run(["check", p, "--json"])
    check("m6 \"abc\"[-1..2] se rechaza al compilar (K083)", r.returncode == 1 and json.loads(r.stdout)["code"] == "K083", r.stdout[:100])
    p = os.path.join(tmp, "neg2.tnax")
    open(p, "w").write('fn main() { print("abc"[0..-0]) }\n')
    check("m6 \"abc\"[0..-0] (literales con - delante) compila y da vacío", run(["run", p]).stdout == b"\n")
    for n, want_ok in ((33, True), (34, False)):
        src = '"x"'
        for _ in range(n - 1):
            src = '"\\(' + src + ')"'
        p = os.path.join(tmp, f"n{n}.tnax")
        open(p, "w").write(f"fn main() {{\n    print({src})\n}}\n")
        r = run(["check", p, "--json"])
        got = json.loads(r.stdout)
        check(f"m6 K016: {n} textos con interpolación anidados {'compilan' if want_ok else 'dan K016'}",
              r.returncode == 0 if want_ok else (r.returncode == 1 and got["code"] == "K016"), r.stdout[:100])
    body = '"' + "".join("\\(x + x + x + x + x + x + x + x + x + x)" for _ in range(11000)) + '"'
    p = os.path.join(tmp, "tok.tnax")
    open(p, "w").write(f"fn main() {{\n    let x = 1\n    print({body})\n}}\n")
    r = run(["check", p, "--json"])
    got = json.loads(r.stdout) if r.stdout else {}
    check("m6 K024 dentro de una interpolación se señala en su línea (no en 1:1)", got.get("code") == "K024" and got.get("line") == 3, r.stdout[:150])
    # ---------- m1/m2: usos válidos (los errores están en tests/errores/K086_* y K055_*)
    ok_io = os.path.join(tmp, "okio.tnax")
    open(ok_io, "w").write(OK_IO)
    r = run(["run", ok_io, "--allow", "write"])
    check("m2 los Result leídos (match, retorno, captura en lambda) siguen compilando y funcionan",
          r.returncode == 0 and r.stdout == b"a\nb\nok 2 1\n7\nh 2\n", repr((r.returncode, r.stdout, r.stderr[:200])))
    plain = os.path.join(tmp, "plain_res.tnax")
    open(plain, "w").write('fn f() -> Result[Int] { return Ok(1) }\nfn main() {\n    let r = f()\n    print("sin use io, un Result sin leer compila (v0.2)")\n}\n')
    r = run(["run", plain])
    check("m2 sin `use io` un Result sin leer sigue compilando (compatibilidad v0.2)", r.returncode == 0, repr(r.stderr[:100]))
    # ---------- m4 (permiso x), o1 (enlace duro), o3 (FIFO con lector), o2 (O_NOCTTY/O_PATH en el C)
    wf = os.path.join(tmp, "wf.tnax")
    open(wf, "w").write(WF_IO)
    wb = os.path.join(tmp, "wf_bin")
    run(["build", wf, "-o", wb])
    # el árbol de la prueba de «nobody» va en /tmp: el TMPDIR de la batería puede colgar de un /root que nobody no atraviesa
    nt = tempfile.mkdtemp(prefix="tenaxo-nobody-", dir="/tmp")
    os.chmod(nt, 0o755)
    wb2 = os.path.join(nt, "wf_bin")
    shutil.copy(wb, wb2)
    wb = wb2
    base = os.path.join(nt, "t1")
    cap = os.path.join(base, "cap")
    os.makedirs(os.path.join(cap, "xdir")); os.makedirs(os.path.join(cap, "sub"))
    open(os.path.join(base, "secreto.txt"), "wb").write(b"secreto\n")
    open(os.path.join(cap, "xdir", "f.txt"), "wb").write(b"paso")
    os.link(os.path.join(base, "secreto.txt"), os.path.join(cap, "duro.txt"))
    os.mkfifo(os.path.join(cap, "fifo"))
    os.symlink("../secreto.txt", os.path.join(cap, "link.txt"))
    # o3: un lector bloqueado en open(FIFO) NO debe desbloquearse: write_file no abre una FIFO para escribir
    opened = threading.Event()

    def reader():
        try:
            fd = os.open(os.path.join(cap, "fifo"), os.O_RDONLY)
            opened.set()
            os.close(fd)
        except OSError:
            pass
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    time.sleep(0.3)
    as_nobody = os.geteuid() == 0
    pre = None
    if as_nobody:
        for d_ in (base, cap, os.path.join(cap, "sub")):
            os.chmod(d_, 0o755)
        os.chmod(os.path.join(cap, "xdir"), 0o111)       # solo paso: ni lectura ni listado, ni escritura
        os.chmod(os.path.join(cap, "xdir", "f.txt"), 0o644)
        os.chmod(wb, 0o755)
        os.chmod(os.path.join(cap, "fifo"), 0o666)
        os.chmod(os.path.join(base, "secreto.txt"), 0o666)   # el enlace duro comparte inodo: nobody puede abrirlo
        os.chmod(os.path.join(cap, "sub"), 0o777)

        def pre():
            os.setgid(65534); os.setuid(65534)
    r = subprocess.run([wb, "--allow", "write", "--allow", f"read:{cap}", "--allow", f"write:{cap}"], capture_output=True,
                       timeout=60, preexec_fn=pre)
    out = r.stdout.decode()
    time.sleep(0.3)
    check("o3 write_file sobre una FIFO con lector no la abre para escribir (el lector sigue bloqueado)", not opened.is_set(), "el lector recibió EOF")
    check("o3 write_file sobre FIFO -> K092 no es un archivo regular", "W fifo: K092: no es un archivo regular" in out, out[:300])
    check("o1 write_file sobre un enlace duro existente se rechaza y el secreto no cambia",
          "W duro.txt: K092: el archivo tiene varios enlaces duros: no se escribe" in out
          and open(os.path.join(base, "secreto.txt"), "rb").read() == b"secreto\n", out[:300])
    check("write_file sobre carpeta y enlace simbólico se siguen rechazando", "W sub: K092: es una carpeta, no un archivo" in out
          and "W link.txt: K092: enlace simbólico no permitido en la ruta" in out, out[:400])
    if as_nobody:
        check("m4 una carpeta intermedia con solo permiso de paso (x) se atraviesa", "R xdir/f.txt: [paso]" in out, out[:300])
        check("m4 en escritura también se llega a la carpeta (el error es el permiso de la propia carpeta, no el de la ruta)",
              "W xdir/g.txt: K092: permiso denegado" in out, out[:300])
    else:
        print("  (m4 omitido: hace falta ser root para bajar a nobody)")
    try:
        fd = os.open(os.path.join(cap, "fifo"), os.O_WRONLY | os.O_NONBLOCK)
        os.close(fd)
    except OSError:
        pass
    th.join(2)
    shutil.rmtree(nt, True)
    cc = subprocess.run([sys.executable, os.path.join(ROOT, "tenaxo.py"), "c", wf], capture_output=True, text=True).stdout
    check("o2 el C generado abre con O_NOFOLLOW|O_NOCTTY y las carpetas con O_PATH",
          "O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK | O_NOCTTY" in cc and "O_PATH | O_DIRECTORY | O_NOFOLLOW" in cc)
    shutil.rmtree(tmp, True)


def h56_fix2():
    """Ronda r2 de H5+H6 (_reports/referee-v03-H5-H6-r2.md): M1-r2 (K901 en kt_slice: fuzz de recortes y recorridos con
    char_len, más fuzz6 del árbitro), m1-r2 (K055: variable sobrescrita sin leer, parámetro Result sin leer), m2-r2 (read_file sobre
    una FIFO no la abre), opciones repetidas/sin efecto y io_csv con CRLF, líneas vacías y BOM."""
    import threading
    tmp = tempfile.mkdtemp(prefix="tenaxo-h56r2-")
    tools = os.path.join(ROOT, "tests", "tools")
    # ---------- M1-r2: fuzz de recortes y recorridos (modelo de Python), normal y --sanitize; fuzz6 del árbitro
    for nm, args in (("fuzz7 recortes/recorridos con char_len", [os.path.join(tools, "fuzz7.py"), "60", "7000", os.path.join(tmp, "f7")]),
                     ("fuzz6 del árbitro (concat, recortes, sort, Map, byte_at/char_len)", [os.path.join(tools, "fuzz6.py"), "24", "8000", os.path.join(tmp, "f6")])):
        r = subprocess.run([sys.executable, *args], capture_output=True, timeout=1800)
        check(f"r2/{nm}: 0 fallos y 0 K901", r.returncode == 0 and b"fallos 0" in r.stdout and b"k901 0" in r.stdout,
              (r.stdout + r.stderr)[-300:])
    # ---------- m1-r2: K055 (los casos que fallan están en tests/errores/K055_*); usos válidos
    ok_progs = {
        "leída antes de sobrescribirse": 'use io\nfn main(ctx: Ctx) {\n    var r = write_line(ctx, "x")\n    match r {\n        Ok(q) => { }\n        Err(e) => { }\n    }\n'
            '    r = write_line(ctx, "y")\n    match r {\n        Ok(q) => { }\n        Err(e) => { }\n    }\n}\n',
        "la RHS lee el valor anterior": 'use io\nfn sig(ctx: Ctx, r: Result[Int]) -> Result[Int] {\n    match r {\n        Ok(q) => { return write_line(ctx, "y") }\n        Err(e) => { return Err(e) }\n    }\n}\n'
            'fn main(ctx: Ctx) {\n    var r = write_line(ctx, "x")\n    r = sig(ctx, r)\n    match r {\n        Ok(q) => { }\n        Err(e) => { }\n    }\n}\n',
        "parámetro Result leído con match": 'use io\nfn mira(r: Result[Int]) -> Bool {\n    match r {\n        Ok(q) => { return true }\n        Err(e) => { return false }\n    }\n}\n'
            'fn main(ctx: Ctx) {\n    let b = mira(write_line(ctx, "x"))\n    match write_line(ctx, "\\(b)") {\n        Ok(q) => { }\n        Err(e) => { }\n    }\n}\n',
        "sin use io un parámetro Result sin leer compila (v0.2)": 'fn ign(r: Result[Int]) {\n}\nfn main() {\n    ign(Ok(1))\n    print(1)\n}\n',
    }
    for nm, src in ok_progs.items():
        pth = os.path.join(tmp, "k55ok.tnax")
        open(pth, "w").write(src)
        r = run(["check", pth])
        check(f"r2/K055 válido: {nm}", r.returncode == 0, (r.stdout + r.stderr)[:300])
    # ---------- m2-r2: read_file sobre una FIFO no la abre: un escritor bloqueado en open(FIFO, O_WRONLY) no se desbloquea
    wf = os.path.join(tmp, "rf.tnax")
    main_old = ('    rd(ctx, "xdir/f.txt")\n    wr(ctx, "xdir/g.txt", "nuevo")\n    wr(ctx, "duro.txt", "PWNED")\n'
                '    wr(ctx, "fifo", "x")\n    wr(ctx, "sub", "x")\n    wr(ctx, "link.txt", "x")')
    assert main_old in WF_IO
    open(wf, "w").write(WF_IO.replace(main_old, '    rd(ctx, "fifo")\n    rd(ctx, "sub")\n    rd(ctx, "link.txt")\n    rd(ctx, "nada")'))
    cap = os.path.join(tmp, "cap")
    os.makedirs(os.path.join(cap, "sub"))
    os.mkfifo(os.path.join(cap, "fifo"))
    open(os.path.join(tmp, "fuera.txt"), "w").write("fuera")
    os.symlink("../fuera.txt", os.path.join(cap, "link.txt"))
    state = {"opened": False, "epipe": False, "err": None}

    def writer():
        try:
            fd = os.open(os.path.join(cap, "fifo"), os.O_WRONLY)       # bloquea hasta que alguien abra para leer
            state["opened"] = True
            time.sleep(0.2)
            try:
                os.write(fd, b"x")
            except BrokenPipeError:
                state["epipe"] = True
            os.close(fd)
        except OSError as e:
            state["err"] = str(e)
    old_sigpipe = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    th = threading.Thread(target=writer, daemon=True)
    th.start()
    time.sleep(0.4)
    r = run(["run", wf, "--allow", "write", "--allow", f"read:{cap}"])
    out = r.stdout.decode()
    time.sleep(0.4)
    check("r2/m2 read_file sobre FIFO -> K092 no es un archivo regular", "R fifo: K092: no es un archivo regular" in out, out[:300])
    check("r2/m2 read_file sobre FIFO con escritor esperando: el escritor SIGUE bloqueado (no se abre ni un instante)", not state["opened"], str(state))
    check("r2/m2 carpeta, enlace simbólico e inexistente se rechazan con los mensajes de siempre",
          "R sub: K092: no es un archivo regular" in out and "R link.txt: K092: enlace simbólico no permitido en la ruta" in out
          and "R nada: K092: el archivo o una carpeta de la ruta no existe" in out, out[:400])
    # el lector real llega después: el escritor sigue su curso y su write NO recibe EPIPE
    fdr = os.open(os.path.join(cap, "fifo"), os.O_RDONLY | os.O_NONBLOCK)
    th.join(5)
    got = b""
    for _ in range(20):
        try:
            got = os.read(fdr, 10)
            break
        except BlockingIOError:
            time.sleep(0.1)
    os.close(fdr)
    check("r2/m2 el escritor que esperaba termina sin EPIPE cuando llega un lector real", state["opened"] and not state["epipe"] and got == b"x", str((state, got)))
    signal.signal(signal.SIGPIPE, old_sigpipe)
    # ---------- observaciones: opciones repetidas o sin efecto -> 2; io_csv con CRLF/vacías/BOM
    hola = os.path.join(ROOT, "ejemplos", "hola.tnax")
    for nm, a in (("--json repetida", ["check", hola, "--json", "--json"]), ("--sanitize repetida", ["run", hola, "--sanitize", "--sanitize"]),
                  ("--mem-limit repetida (valores distintos)", ["build", hola, "--mem-limit=16", "--mem-limit=32", "-o", os.path.join(tmp, "x")]),
                  ("--debug repetida", ["run", hola, "--debug", "--debug"]),
                  ("check --sanitize (sin efecto)", ["check", hola, "--sanitize"]), ("check --mem-limit=16 (sin efecto)", ["check", hola, "--mem-limit=16"]),
                  ("c --debug (sin efecto)", ["c", hola, "--debug"]), ("--allow repetida", ["run", hola, "--allow", "read", "--allow", "read"])):
        r = run(a)
        check(f"r2/opciones: {nm} -> rc 2 con mensaje", r.returncode == 2 and b"tenaxo:" in r.stderr, repr((r.returncode, r.stderr[:100])))
    r = run(["check", hola, "--json"])
    check("r2/opciones: check --json sigue valiendo", r.returncode == 0 and b'"ok": true' in r.stdout)
    r = run(["build", hola, "--mem-limit=16", "--sanitize", "-o", os.path.join(tmp, "ok1")])
    check("r2/opciones: build --mem-limit --sanitize sigue valiendo", r.returncode == 0, r.stderr[:100])
    datos, salida = os.path.join(tmp, "datos"), os.path.join(tmp, "salida")
    os.mkdir(datos); os.mkdir(salida)
    csv = os.path.join(ROOT, "ejemplos", "io_csv.tnax")
    for nm, data in (("CRLF", b"BTC,2,43000.5\r\nETH,10,2250.25\r\nSOL,100,98.4\r\n"),
                     ("líneas vacías", b"\nBTC,2,43000.5\n\nETH,10,2250.25\n\n\nSOL,100,98.4\n\n"),
                     ("BOM + CRLF + vacías", b"\xef\xbb\xbfBTC,2,43000.5\r\n\r\nETH,10,2250.25\r\nSOL,100,98.4"),
                     ("sin salto final", b"BTC,2,43000.5\nETH,10,2250.25\nSOL,100,98.4")):
        open(os.path.join(datos, "cartera.csv"), "wb").write(data)
        for san in ([], ["--sanitize"]):
            r = run(["run", csv, *san, "--allow", "write", "--allow", f"read:{datos}", "--allow", f"write:{salida}"])
            check(f"r2/io_csv {nm}{' (sanitize)' if san else ''}", r.returncode == 0 and r.stdout == b"total 118343.5 (89 bytes escritos)\n",
                  repr((r.returncode, r.stdout, r.stderr[:100])))
    shutil.rmtree(tmp, True)


def h56_fifo_race(tmp):
    """m1-r3 / m1-r4: carrera FIFO (renameat2 RENAME_EXCHANGE entre un archivo regular y una FIFO con un enlace duro fuera)."""
    import threading
    swap = os.path.join(tmp, "swap")
    if subprocess.run(["gcc", "-O2", "-o", swap, os.path.join(ROOT, "tests", "tools", "swap.c")], capture_output=True).returncode == 0:
        wk = os.path.join(tmp, "rr.tnax")
        open(wk, "w").write('use io\nfn main(ctx: Ctx) {\n    var i = 0\n    var ok = 0\n    while i < 30000 {\n'
                            '        match read_file(ctx, "f.txt") { Ok(t) => { ok = ok + 1 } Err(e) => { } }\n'
                            '        match write_file(ctx, "w.txt", "Q") { Ok(n) => { ok = ok + 1 } Err(e) => { } }\n'
                            '        i = i + 1\n    }\n    match write_line(ctx, "ok \\(ok)") { Ok(q) => { } Err(x) => { } }\n}\n')
        capd, outd = os.path.join(tmp, "C"), os.path.join(tmp, "O")
        os.makedirs(capd); os.makedirs(outd)
        for nm in ("f.txt", "w.txt"):
            open(os.path.join(capd, nm), "w").write("R")
        os.mkfifo(os.path.join(outd, "ff")); os.mkfifo(os.path.join(outd, "wf"))
        os.link(os.path.join(outd, "ff"), os.path.join(capd, "qf"))      # FIFO de lectura (con un escritor bloqueado fuera)
        os.link(os.path.join(outd, "wf"), os.path.join(capd, "qw"))      # FIFO de escritura (con un lector bloqueado fuera)
        st = {"w_open": 0, "r_open": 0, "r_eof": 0, "stop": False}
        sw1 = subprocess.Popen([swap, capd, "f.txt", "qf", "8"], stdout=subprocess.PIPE)
        sw2 = subprocess.Popen([swap, capd, "w.txt", "qw", "8"], stdout=subprocess.PIPE)

        def wthread():
            while not st["stop"]:
                try:
                    fd = os.open(os.path.join(outd, "ff"), os.O_WRONLY)       # bloquea hasta que alguien abre la FIFO para leer
                except OSError:
                    break
                if st["stop"]:          # (m1-r4) liberado por la propia prueba: no cuenta
                    os.close(fd)
                    break
                st["w_open"] += 1
                os.close(fd)

        def rthread():
            while not st["stop"]:
                try:
                    fd = os.open(os.path.join(outd, "wf"), os.O_RDONLY)       # bloquea hasta que alguien abre la FIFO para escribir
                except OSError:
                    break
                if st["stop"]:          # (m1-r4) liberado por la propia prueba: no cuenta
                    os.close(fd)
                    break
                st["r_open"] += 1
                if os.read(fd, 8) == b"":
                    st["r_eof"] += 1
                os.close(fd)
        old = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
        th = [threading.Thread(target=wthread, daemon=True), threading.Thread(target=rthread, daemon=True)]
        for t in th:
            t.start()
        r = run(["run", wk, "--allow", "write", "--allow", f"read:{capd}", "--allow", f"write:{capd}"], timeout=300)
        sw1.wait(); sw2.wait()
        swaps = int(sw1.stdout.read().split()[-1]) + int(sw2.stdout.read().split()[-1])
        # los hilos siguen bloqueados en open(): se liberan abriendo la FIFO al otro lado. (m1-r4) Las cifras se fijan ANTES
        # de liberarlos (y los hilos no cuentan una vez puesto `stop`): la apertura de la propia prueba no se cuenta a sí misma.
        st["stop"] = True
        seen = dict(st)
        for nm, fl in (("ff", os.O_RDONLY | os.O_NONBLOCK), ("wf", os.O_WRONLY | os.O_NONBLOCK)):
            try:
                os.close(os.open(os.path.join(outd, nm), fl))
            except OSError:
                pass
        signal.signal(signal.SIGPIPE, old)
        check(f"r3/m1 carrera FIFO ({swaps} intercambios): el programa termina bien", r.returncode == 0 and r.stdout.startswith(b"ok "), repr((r.returncode, r.stdout[:80], r.stderr[:200])))
        check(f"r3/m1 carrera FIFO: ningún escritor se desbloquea al LEER (0) y ningún lector al ESCRIBIR (0); vistos {seen['w_open']} y {seen['r_open']}",
              seen["w_open"] == 0 and seen["r_open"] == 0, str(seen))


def h56_fix3():
    """Ronda r3 de H5+H6 (_reports/referee-v03-H5-H6-r3.md): M1-r3 (K055 con valores de relleno y con flujo: repros del árbitro
    en tests/k55 + rejilla y fuzz con oráculo), m2-r3 (lambdas con elementos prestados), m1-r3 (carrera FIFO con renameat2 en
    lectura y escritura), opciones (--mem-limit con dígitos no ASCII, --debug en el uso) e io_csv (BOM, desbordes de Dec)."""
    import glob, threading
    tmp = tempfile.mkdtemp(prefix="tenaxo-h56r3-")
    # ---------- M1-r3 / m2-r3: repros del árbitro (nombre = código esperado o `ok`)
    for f in sorted(glob.glob(os.path.join(ROOT, "tests", "k55", "*.tnax"))):
        base = os.path.basename(f)[:-6]
        exp = base.split("_", 1)[0]
        r = run(["check", f, "--json"])
        try:
            j = json.loads(r.stdout)
            got = "ok" if j.get("ok") else j.get("code")
        except Exception:
            got = "?"
        check(f"r3/k55 {base}: {exp}", got == exp, f"{got} {r.stdout[:200]}")
    # ---------- rejilla y fuzz de K055 con oráculo (0 falsos positivos, 0 falsos negativos)
    grid = os.path.join(ROOT, "tests", "tools", "k55grid.py")
    r = subprocess.run([sys.executable, grid, "grid"], capture_output=True, timeout=1800)
    out = r.stdout.decode()
    check("r3/k55 rejilla dirigida: 0 falsos positivos y 0 falsos negativos", r.returncode == 0 and "falsos_positivos 0 falsos_negativos 0" in out, out[-500:])
    for seed in (1, 2, 3):
        r = subprocess.run([sys.executable, grid, "fuzz", "300", str(seed)], capture_output=True, timeout=1800)
        out = r.stdout.decode()
        check(f"r3/k55 fuzz con oráculo (semilla {seed}): 0 falsos positivos, 0 falsos negativos, 0 programas inválidos",
              r.returncode == 0 and "falsos_positivos 0 falsos_negativos 0" in out and "generador_inválido 0" in out, out[-500:])
    h56_fifo_race(tmp)
    # ---------- menudencias: --mem-limit solo ASCII, --debug en el uso
    hola = os.path.join(ROOT, "ejemplos", "hola.tnax")
    for mem in ("--mem-limit=\uff11\uff16", "--mem-limit=\u0661\u0666", "--mem-limit=16\u00b2"):
        r = run(["run", hola, mem])
        check(f"r3/opciones: {mem!r} -> rc 2", r.returncode == 2, repr((r.returncode, r.stderr[:100])))
    r = run(["run", hola, "--mem-limit=16"])
    check("r3/opciones: --mem-limit=16 sigue valiendo", r.returncode == 0 and r.stdout == b"Hola, soy Tenaxo\n", repr(r.stdout[:50]))
    r = run([])
    check("r3/uso: el texto de uso menciona --debug y --json", b"--debug" in r.stdout and b"--json" in r.stdout, r.stdout[-300:].decode())
    # ---------- io_csv: BOM fuera del inicio y desbordes de Dec -> Err limpio (no aborta con 70)
    datos, salida = os.path.join(tmp, "datos"), os.path.join(tmp, "salida")
    os.mkdir(datos); os.mkdir(salida)
    csv = os.path.join(ROOT, "ejemplos", "io_csv.tnax")
    big = b"170141183460469231731687303.0"
    for nm, data, want in (
            ("BOM inicial", b"\xef\xbb\xbfBTC,2,43000.5\n", b"total 86001.0 (39 bytes escritos)\n"),
            ("BOM repetido", b"\xef\xbb\xbf\xef\xbb\xbfBTC,2,43000.5\n", b"error: BOM (EF BB BF) fuera del inicio del archivo\n"),
            ("BOM en medio", b"BTC,2,43000.5\nET\xef\xbb\xbfH,10,2250.25\n", b"error: BOM (EF BB BF) fuera del inicio del archivo\n"),
            ("producto desborda Dec", b"BTC,9223372036854775807," + big + b"\n", b"error: importe demasiado grande en BTC\n"),
            ("producto negativo desborda", b"BTC,-9223372036854775808," + big + b"\n", b"error: importe demasiado grande en BTC\n"),
            ("suma desborda Dec", b"A,1,90000000000000000000000000.0\nB,1,90000000000000000000000000.0\n", b"error: el total es demasiado grande\n"),
            ("justo en el límite", b"A,1,99999999999999999999999999.0\n", b"total 99999999999999999999999999.0 (100 bytes escritos)\n")):
        open(os.path.join(datos, "cartera.csv"), "wb").write(data)
        for san in ([], ["--sanitize"]):
            r = run(["run", csv, *san, "--allow", "write", "--allow", f"read:{datos}", "--allow", f"write:{salida}"])
            check(f"r3/io_csv {nm}{' (sanitize)' if san else ''}", r.returncode == 0 and r.stdout == want, repr((r.returncode, r.stdout[:120], r.stderr[:100])))
    shutil.rmtree(tmp, True)


def h56_fix4():
    """Ronda r4 de H5+H6 (_reports/referee-v03-H5-H6-r4.md): M1-r4 (K055 con lambdas que capturan Results: cada cuerpo con su
    lista de sitios), M2-r4 (la condición del while/if también se evalúa al salir; and/or con lectura en un solo camino),
    M3-r4 (write_file no escribe sobre un enlace duro que se crea y borra en bucle), m2-r4 (lambda guardada en un let) y
    observaciones (/proc tiene que ser procfs; mensajes)."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-h56r4-")
    # ---------- M1-r4: el K055 nombra el sitio correcto (no el de la variable capturada)
    for nm, want, notwant in (("K055_r4_l5_capture_mismark", "'w'", "'r'"), ("K055_r4_l6_capture_mismark2", "'w'", "'r'"),
                              ("K055_r4_nested_inner_lost", "'w'", "'r'")):
        r = run(["check", os.path.join(ROOT, "tests", "k55", nm + ".tnax"), "--json"])
        try:
            msg = json.loads(r.stdout).get("message", "")
        except Exception:
            msg = r.stdout.decode(errors="replace")
        check(f"r4/M1 {nm}: el K055 nombra {want} y no {notwant}", want in msg and notwant not in msg, msg[:200])
    # ---------- M1-r4: fuzz de lambdas con capturas + Results (0 K90x, 0 K901, veredicto OK / K055 con el nombre correcto)
    fz = os.path.join(ROOT, "tests", "tools", "fuzz_lam.py")
    for s0, n, nb in ((1, 240, 8), (5000, 240, 0)):
        r = subprocess.run([sys.executable, fz, str(s0), str(n), "--build", str(nb)], capture_output=True, timeout=1800)
        out = r.stdout.decode()
        check(f"r4/M1 fuzz lambdas con capturas (semillas {s0}..{s0 + n - 1}): 0 K90x, 0 fallos; {nb} compilados y ejecutados",
              r.returncode == 0 and "interno_K90x 0 fallos 0" in out, out[-600:])
    # ---------- M2-r4: oráculo del árbitro (reintentos en while, lambdas en el cuerpo)
    orac = os.path.join(ROOT, "tests", "tools", "orac_ref.py")
    for mode, s0, n in (("fn", 20000, 300), ("lam", 30000, 120)):
        r = subprocess.run([sys.executable, orac, os.path.join(tmp, "orac_" + mode), str(s0), str(n), mode], capture_output=True, timeout=1800)
        out = r.stdout.decode()
        check(f"r4/M2 oráculo del árbitro modo {mode} (semillas {s0}..{s0 + n - 1}): sin falsos positivos ni negativos",
              r.returncode == 0 and "BAD" not in out and "FP" not in out and "FN" not in out and "OTRO" not in out, out[-500:])
    # ---------- M3-r4: enlace duro creado y borrado en bucle contra write_file (PoC del árbitro: 317 reescrituras en 15 s)
    lnk = os.path.join(tmp, "lnk2")
    gcc = subprocess.run(["gcc", "-O2", "-o", lnk, os.path.join(ROOT, "tests", "tools", "lnk2.c")], capture_output=True)
    wo = os.path.join(tmp, "wo.tnax")
    open(wo, "w").write('use io\nfn main(ctx: Ctx) {\n    var i = 0\n    var ok = 0\n    var otros = 0\n    while i < 60000 {\n'
                        '        match write_file(ctx, "n.txt", "PWN") { Ok(n) => { ok = ok + 1 } Err(e) => { otros = otros + 1 } }\n'
                        '        i = i + 1\n    }\n    match write_line(ctx, "ok \\(ok) err \\(otros)") { Ok(q) => { } Err(x) => { } }\n}\n')

    def hl(tenaxo_py, secs):
        base = os.path.join(tmp, "hl"); shutil.rmtree(base, True)
        os.makedirs(os.path.join(base, "C")); os.makedirs(os.path.join(base, "O"))
        open(os.path.join(base, "O", "hsecret"), "w").write("HSECRET")
        at = subprocess.Popen([lnk, os.path.join(base, "C"), "n.txt", os.path.join(base, "O", "hsecret"), str(secs)], stdout=subprocess.PIPE)
        time.sleep(0.2)
        r = subprocess.run([sys.executable, tenaxo_py, "run", wo, "--allow", "write", "--allow", "write:" + os.path.join(base, "C")],
                           capture_output=True, timeout=600)
        o = at.communicate()[0].decode()
        hits = int(o.split()[-1]) if o.split() else -1
        left = [f for f in os.listdir(os.path.join(base, "C")) if f.startswith(".tenaxo-w.")]
        return r, hits, o, left
    if gcc.returncode == 0:
        r, hits, o, left = hl(os.path.join(ROOT, "tenaxo.py"), 8)
        check(f"r4/M3 enlace duro creado y borrado en bucle ({o.split()[1] if o.split() else '?'} ciclos, 8 s): 0 reescrituras de un archivo de fuera",
              r.returncode == 0 and hits == 0, repr((r.returncode, o, r.stderr[:200])))
        check("r4/M3 no quedan archivos temporales .tenaxo-w.* en la capa", not left, str(left))
        old = os.path.join(ROOT, "_backups", "tenaxo.py.v03-H5H6-r4")
        if os.path.exists(old):
            r2, hits2, o2, _ = hl(old, 8)
            check(f"r4/M3 sensibilidad: el tenaxo.py de la ronda 4 del árbitro sí reescribe fuera ({hits2} reescrituras)", hits2 > 0, o2)
    # ---------- M3-r4: semántica de write_file (nuevo diseño: archivo temporal + renameat)
    cap, outd = os.path.join(tmp, "wcap"), os.path.join(tmp, "wout")
    os.makedirs(os.path.join(cap, "sub")); os.makedirs(outd)
    open(os.path.join(cap, "viejo.txt"), "w").write("VIEJO"); os.chmod(os.path.join(cap, "viejo.txt"), 0o640)
    open(os.path.join(cap, "otro.txt"), "w").write("OTRO"); os.link(os.path.join(cap, "otro.txt"), os.path.join(cap, "otro2.txt"))
    open(os.path.join(outd, "fuera.txt"), "w").write("FUERA"); os.link(os.path.join(outd, "fuera.txt"), os.path.join(cap, "dura.txt"))
    os.symlink(os.path.join(outd, "fuera.txt"), os.path.join(cap, "sl.txt"))
    os.mkfifo(os.path.join(cap, "fifo"))
    sem = os.path.join(tmp, "sem.tnax")
    open(sem, "w").write('use io\nfn p(ctx: Ctx, r: Result[Int]) {\n    match r { Ok(n) => { match write_line(ctx, "ok \\(n)") { Ok(q) => { } Err(x) => { } } }\n'
                         '        Err(e) => { match write_line(ctx, e) { Ok(q) => { } Err(x) => { } } } }\n}\n'
                         'fn main(ctx: Ctx) {\n    p(ctx, write_file(ctx, "viejo.txt", "NUEVO"))\n    p(ctx, write_file(ctx, "nuevo.txt", "N"))\n'
                         '    p(ctx, write_file(ctx, "otro.txt", "X"))\n    p(ctx, write_file(ctx, "dura.txt", "X"))\n    p(ctx, write_file(ctx, "sl.txt", "X"))\n'
                         '    p(ctx, write_file(ctx, "fifo", "X"))\n    p(ctx, write_file(ctx, "sub", "X"))\n    p(ctx, write_file(ctx, "sub/a.txt", ""))\n}\n')
    r = run(["run", sem, "--allow", "write", "--allow", "write:" + cap])
    lines = r.stdout.decode().splitlines()
    rd = lambda *a: open(os.path.join(*a), "rb").read()
    st = lambda *a: os.stat(os.path.join(*a))
    check("r4/M3 write_file: sustituye un archivo existente y conserva su modo; crea los nuevos con 0600 (menos el umask)",
          lines[:2] == ["ok 5", "ok 1"] and rd(cap, "viejo.txt") == b"NUEVO" and (st(cap, "viejo.txt").st_mode & 0o777) == 0o640
          and (st(cap, "nuevo.txt").st_mode & 0o777) == (0o600 & ~_umask()), repr((lines, r.stderr[:200])))
    check("r4/M3 write_file: un enlace duro (en la capa o hacia fuera), un enlace simbólico, una FIFO y una carpeta se rechazan sin tocarlos",
          all(x.startswith("K092") for x in lines[2:7]) and rd(cap, "otro.txt") == b"OTRO" and rd(outd, "fuera.txt") == b"FUERA"
          and rd(cap, "otro2.txt") == b"OTRO" and lines[7] == "ok 0" and rd(cap, "sub", "a.txt") == b"", repr(lines))
    check("r4/M3 write_file: no quedan temporales tras las operaciones", not [f for f in os.listdir(cap) + os.listdir(os.path.join(cap, "sub")) if f.startswith(".tenaxo-w.")])
    # ---------- observaciones: /proc tiene que ser procfs (tmpfs que imita /proc/self/fd/N -> archivo de fuera) y mensaje claro
    unshare = shutil.which("unshare")
    if unshare and os.geteuid() == 0:
        rp = os.path.join(tmp, "rp.tnax")
        open(rp, "w").write('use io\nfn p(ctx: Ctx, t: Text) {\n    match write_line(ctx, t) { Ok(q) => { } Err(x) => { } }\n}\n'
                            'fn main(ctx: Ctx) {\n    match read_file(ctx, "viejo.txt") { Ok(t) => { p(ctx, "LEIDO " + t) } Err(e) => { p(ctx, e) } }\n'
                            '    match write_file(ctx, "creado.txt", "W") { Ok(n) => { p(ctx, "escrito \\(n)") } Err(e) => { p(ctx, e) } }\n}\n')
        exe = os.path.join(tmp, "rp")
        run(["build", rp, "-o", exe])
        for nm, prep in (("sin /proc", "mount -t tmpfs none /proc"),
                         ("/proc falso (tmpfs con self/fd/N -> archivo de fuera)",
                          f"mount -t tmpfs none /proc && mkdir -p /proc/self/fd && for n in $(seq 3 40); do ln -s {os.path.join(outd, 'fuera.txt')} /proc/self/fd/$n; done")):
            if os.path.exists(os.path.join(cap, "creado.txt")):
                os.unlink(os.path.join(cap, "creado.txt"))
            r = subprocess.run([unshare, "-m", "--propagation", "private", "sh", "-c", f"{prep} && exec {exe} --allow write --allow read:{cap} --allow write:{cap}"],
                               capture_output=True, timeout=120)
            out = r.stdout.decode()
            check(f"r4/o1 {nm}: leer un archivo existente da Err 'falta /proc (o no es procfs)', sin leer el de fuera; escribir sigue funcionando",
                  "no es procfs" in out and "FUERA" not in out and "escrito 1" in out and rd(outd, "fuera.txt") == b"FUERA", repr((out, r.stderr[:200])))
    shutil.rmtree(tmp, True)


# ======================================================================================================================
# H5b (biblioteca de texto) y H6b (args, write_err, código de salida, reloj) + menores de la ronda 5 (m1–m4, o1/o2)
# ======================================================================================================================
_WS = [0x9, 0xA, 0xB, 0xC, 0xD, 0x20, 0x85, 0xA0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000]
_WSB = [chr(c).encode() for c in _WS]


def _klit(s):
    """literal Tenaxo de un str de Python (solo los escapes que Tenaxo admite; \\( no puede aparecer: la barra va duplicada)"""
    o = ['"']
    for ch in s:
        o.append({"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r", "\0": "\\0"}.get(ch, ch))
    o.append('"')
    return "".join(o)


def _u8clen(b, i):
    for l in (1, 2, 3, 4):
        try:
            b[i:i + l].decode("utf-8")
            return l
        except UnicodeDecodeError:
            pass
    return 1


def _chars_b(b):
    out, i = [], 0
    while i < len(b):
        l = _u8clen(b, i)
        out.append(b[i:i + l]); i += l
    return out


def _ref_trim(b, st=True, en=True):
    i, j = 0, len(b)
    while st and i < j:
        for w in _WSB:
            if b.startswith(w, i) and i + len(w) <= j:
                i += len(w); break
        else:
            break
    while en and j > i:
        for w in _WSB:
            if b[i:j].endswith(w):
                j -= len(w); break
        else:
            break
    return b[i:j]


def _ref_dec(d, n):
    from decimal import Decimal, ROUND_HALF_EVEN, localcontext
    k = 0 if n < 0 else min(n, 12)
    with localcontext() as cx:
        cx.prec = 80
        q = d.quantize(Decimal(1).scaleb(-k), rounding=ROUND_HALF_EVEN)
    s = format(q, "f")
    if q == 0 and s.startswith("-"):
        s = s[1:]
    if n > 12:
        s += "0" * (n - 12)
    return s.encode()


def _ref_pad(b, w, fill, left):
    cps = len(_chars_b(b))
    if w <= cps or not fill:
        return b
    p = w - cps
    fc = _chars_b(fill)
    pad = b"".join(fc[j % len(fc)] for j in range(p))
    return pad + b if left else b + pad


def _ref(fn, a):
    """Referencia en Python (bytes). Devuelve la salida esperada del print del caso, en el formato de Tenaxo."""
    j = lambda x: json.dumps(list(x))
    s = a[0].encode() if isinstance(a[0], str) else a[0]
    enc = lambda x: x.encode() if isinstance(x, str) else x
    if fn == "find":
        i = s.find(enc(a[1])); return "None" if i < 0 else f"Some({i})"
    if fn == "split":
        sep = enc(a[1])
        parts = _chars_b(s) if sep == b"" else s.split(sep)
        return "[" + ", ".join(j(p) for p in parts) + "]"
    if fn == "join":
        return j(enc(a[1]).join(enc(x) for x in a[0]))
    if fn in ("trim", "trim_start", "trim_end"):
        return j(_ref_trim(s, fn != "trim_end", fn != "trim_start"))
    if fn in ("upper", "lower"):
        t = bytes((c - 32 if fn == "upper" and 97 <= c <= 122 else c + 32 if fn == "lower" and 65 <= c <= 90 else c) for c in s)
        return j(t)
    if fn == "replace":
        x, y = enc(a[1]), enc(a[2])
        return j(s if x == b"" else s.replace(x, y))
    if fn == "starts_with":
        return "true" if s.startswith(enc(a[1])) else "false"
    if fn == "ends_with":
        return "true" if s.endswith(enc(a[1])) else "false"
    if fn == "chars":
        return "[" + ", ".join(j(p) for p in _chars_b(s)) + "]"
    if fn == "bytes":
        return j(s)
    if fn in ("pad_left", "pad_right"):
        return j(_ref_pad(s, a[1], enc(a[2]), fn == "pad_left"))
    if fn == "repeat":
        return j(s * max(a[1], 0))
    if fn == "fmt_dec":
        return j(_ref_dec(a[0], a[1]))
    raise AssertionError(fn)


_BS = "fn bs(t: Text) -> List[Int] { return bytes(t) }\nfn bss(xs: List[Text]) -> List[List[Int]] { return map(xs, bs) }\n"
_TEXT_RET = {"join", "trim", "trim_start", "trim_end", "upper", "lower", "replace", "pad_left", "pad_right", "repeat", "fmt_dec"}


def _kexpr(fn, a):
    def arg(x):
        from decimal import Decimal
        if isinstance(x, Decimal):
            t = format(x, "f")
            return t if "." in t else t + ".0"
        if isinstance(x, bool):
            return "true" if x else "false"
        if isinstance(x, int):
            return f"({x})" if x < 0 else str(x)
        if isinstance(x, list):
            return "[" + ", ".join(_klit(e) for e in x) + "]" if x else "[]"
        return _klit(x)
    call = f"{fn}({', '.join(arg(x) for x in a)})"
    if fn in _TEXT_RET:
        return f"bs({call})"
    if fn in ("split", "chars"):
        return f"bss({call})"
    return call


def _text_program(cases, per=25):
    src = [_BS]
    chunks = [cases[i:i + per] for i in range(0, len(cases), per)]
    for k, ch in enumerate(chunks):
        src.append(f"fn c{k}() {{")
        for fn, a in ch:
            e = _kexpr(fn, a)
            if fn == "join" and not a[0]:
                e = f"bs(join(empty(), {_klit(a[1])}))"
            src.append(f"    print({e})")
        src.append("}")
    src.append("fn empty() -> List[Text] {\n    let x: List[Text] = []\n    return x\n}")
    src.append("fn main() {\n" + "".join(f"    c{k}()\n" for k in range(len(chunks))) + "}")
    return "\n".join(src) + "\n"


def _run_cases(tmp, name, cases, sanitize, per=25):
    p = os.path.join(tmp, name + ".tnax")
    open(p, "w", encoding="utf-8").write(_text_program(cases, per))
    r = run(["run", p] + (["--sanitize"] if sanitize else []), timeout=600)
    return r, r.stdout.decode().split("\n")[:-1]


def _fuzz_cases(rnd, n):
    from decimal import Decimal
    ALPHA = ["a", "b", "A", "Z", " ", "\t", "\n", "é", "€", "𝄞", "\u00a0", "\u2003", "\u3000", "\u0085", "\u1680", "\u2028",
             "\u200b", "\u180e", ",", "x", "-", "ß", "İ", "0", "\r", "ñ", "é"]
    SM = ["a", "b", ",", "é", " ", "€", "x", "ab", ", ", "\n", "𝄞"]
    # todos los espacios de Unicode White_Space y casi-espacios que NO lo son (cero ancho, separadores raros, controles 0x1C-0x1F)
    WSALL = [chr(c) for c in _WS]
    NEAR = ["\u200b", "\u180e", "\u2060", "\u2010", "\u3001", "\u00a1", "\u0084", "\u1681", "\u202e", "\u205e", "\x1c", "\x1f", "\ufeff", "\u0009\u200b"]
    ALPHA += WSALL + NEAR

    def rs(mx=12):
        return "".join(rnd.choice(ALPHA) for _ in range(rnd.randint(0, mx)))

    def sub(s):
        if s and rnd.random() < 0.5:
            i = rnd.randrange(len(s)); return s[i:i + rnd.randint(0, 3)]
        return "".join(rnd.choice(SM) for _ in range(rnd.randint(0, 3)))
    names = ["find", "split", "join", "trim", "trim_start", "trim_end", "upper", "lower", "replace", "starts_with", "ends_with",
             "chars", "bytes", "pad_left", "pad_right", "repeat", "fmt_dec"]
    out = []
    for i in range(n):
        fn = names[i % len(names)]
        s = rs()
        if fn in ("find", "starts_with", "ends_with", "split"):
            a = (s, sub(s)) if rnd.random() < 0.85 else (s, "")
            if fn in ("starts_with",) and s and rnd.random() < 0.5:
                a = (s, s[:rnd.randint(0, len(s))])
            if fn in ("ends_with",) and s and rnd.random() < 0.5:
                a = (s, s[rnd.randint(0, len(s)):])
        elif fn == "join":
            a = ([rs(4) for _ in range(rnd.randint(0, 5))], sub(s))
        elif fn == "replace":
            a = (s, sub(s), rs(3))
        elif fn in ("pad_left", "pad_right"):
            a = (s, rnd.randint(-2, 18), "".join(rnd.choice(SM) for _ in range(rnd.randint(0, 3))))
        elif fn == "repeat":
            a = (s[:6], rnd.randint(-2, 6))
        elif fn == "fmt_dec":
            digs = rnd.choice([3, 6, 12, 14, 20, 26])
            raw = rnd.randint(-10 ** digs, 10 ** digs)
            if rnd.random() < 0.4:      # empates: terminan en 5 en el decimal que se corta
                raw = (raw // 10 ** 6) * 10 ** 6 + rnd.choice([0, 5 * 10 ** rnd.randint(0, 5)])
            a = (Decimal(raw).scaleb(-12), rnd.randint(-1, 14))
        else:
            a = (s,)
            if fn.startswith("trim") and rnd.random() < 0.8:       # espacios (y casi-espacios) en los dos bordes
                ws = lambda: "".join(rnd.choice(WSALL + NEAR + ["a", "é"]) for _ in range(rnd.randint(0, 4)))
                a = (ws() + rs(5) + ws(),)
        out.append((fn, a))
    return out


def h5b_text():
    """H5b: biblioteca de texto. ≥6 casos a mano por función (normal y --sanitize, cada caso es una comprobación), errores de
    compilación por función (aridad, tipos, nombre reservado), errores de ejecución (memoria) y fuzz diferencial contra Python."""
    from decimal import Decimal
    tmp = tempfile.mkdtemp(prefix="tenaxo-h5b-")
    D = Decimal
    hand = {
        "find": [("hola mundo", "mundo"), ("hola", "zz"), ("hola", ""), ("", ""), ("", "a"), ("aé€𝄞z", "€"), ("aé€𝄞z", "𝄞z"), ("aaa", "aa"), ("abc", "abcd")],
        "split": [("a,b,c", ","), ("a,,b,", ","), ("", ","), (",", ","), ("abc", ""), ("", ""), ("aé€𝄞", ""), ("a, b, c", ", "), ("sin separador", "|"), ("aaaa", "aa")],
        "join": [(["a", "b", "c"], "-"), ([], ","), (["solo"], ","), (["", ""], ","), (["é", "€", "𝄞"], "→"), (["a", "b"], ""), (["x", "", "y"], "\n")],
        "trim": [("  a b  ", ), ("\t\n x \r\n", ), ("", ), ("   ", ), ("\u00a0\u2003é€\u3000\u0085", ), ("\u200b a \u200b", ), ("a", ), (" \u1680\u2028a\u2029 \u202f\u205f", )],
        "trim_start": [("  a b  ", ), ("\t\n x \r\n", ), ("", ), ("   ", ), ("\u00a0\u2003é€\u3000\u0085", ), ("x  ", ), ("\u3000\u3000€", )],
        "trim_end": [("  a b  ", ), ("\t\n x \r\n", ), ("", ), ("   ", ), ("\u00a0\u2003é€\u3000\u0085", ), ("  x", ), ("€\u3000\u3000", )],
        "upper": [("abc", ), ("ABC", ), ("", ), ("aé€𝄞z", ), ("straße", ), ("zZ09 -_", ), ("ñandú", )],
        "lower": [("ABC", ), ("abc", ), ("", ), ("AÉ€𝄞Z", ), ("İSTANBUL", ), ("Zz09 -_", ), ("ÑANDÚ", )],
        "replace": [("aaaa", "aa", "b"), ("abc", "", "x"), ("abc", "b", ""), ("", "a", "b"), ("aé€é", "é", "e"), ("aaa", "a", "aa"), ("abab", "ab", "ba"), ("x", "xyz", "q")],
        "starts_with": [("hola", "ho"), ("hola", ""), ("", ""), ("", "a"), ("hola", "hola!"), ("é€", "é"), ("é€", "\xc3")],
        "ends_with": [("hola", "la"), ("hola", ""), ("", ""), ("", "a"), ("hola", "!hola"), ("é€", "€"), ("aé", "é")],
        "chars": [("abc", ), ("", ), ("aé€𝄞", ), ("\n\t", ), ("e\u0301", ), ("𝄞𝄞", ), ("x", )],
        "bytes": [("abc", ), ("", ), ("é", ), ("€", ), ("𝄞", ), ("a\0b", ), ("\n\t\r", )],
        "pad_left": [("7", 3, "0"), ("abc", 2, " "), ("é", 4, "€"), ("x", 5, "ab"), ("", 3, "*"), ("abc", 3, "-"), ("a", 4, ""), ("é€", 5, "𝄞"), ("a", -1, "x")],
        "pad_right": [("7", 3, "0"), ("abc", 2, " "), ("é", 4, "€"), ("x", 5, "ab"), ("", 3, "*"), ("abc", 3, "-"), ("a", 4, ""), ("é€", 5, "𝄞"), ("a", 0, "x")],
        "repeat": [("ab", 3), ("x", 0), ("x", -5), ("", 10), ("é€", 2), ("a", 1), ("-", 20), ("𝄞", 3)],
        "fmt_dec": [(D("2.5"), 0), (D("3.5"), 0), (D("-2.5"), 0), (D("1.005"), 2), (D("-0.001"), 2), (D("0.0"), 3), (D("1234.5678"), 2), (D("-12.3456"), 3),
                    (D("1.5"), 14), (D("0.1"), -3), (D("99.995"), 2), (D("170141183460469231731687303.715884105727"), 0),
                    (D("-170141183460469231731687303.715884105727"), 12), (D("0.000000000001"), 12), (D("0.000000000005"), 11), (D("0.000000000015"), 11)],
    }
    cases = [(fn, a) for fn, lst in hand.items() for a in lst]
    for fn, lst in hand.items():
        check(f"h5b/{fn}: ≥6 casos a mano", len(lst) >= 6, str(len(lst)))
    for san in (False, True):
        r, lines = _run_cases(tmp, "hand", cases, san)
        check(f"h5b/casos a mano{' (sanitize)' if san else ''}: compila, rc 0 y una línea por caso",
              r.returncode == 0 and len(lines) == len(cases), repr((r.returncode, r.stderr[:300], len(lines), len(cases))))
        if len(lines) == len(cases):
            for (fn, a), got in zip(cases, lines):
                want = _ref(fn, a)
                check(f"h5b/{fn}{a}{' (sanitize)' if san else ''}", got == want, f"{got!r} != {want!r}")
    # ---- errores de compilación por función
    arity = {"find": 2, "split": 2, "join": 2, "trim": 1, "trim_start": 1, "trim_end": 1, "upper": 1, "lower": 1, "replace": 3,
             "starts_with": 2, "ends_with": 2, "chars": 1, "bytes": 1, "pad_left": 3, "pad_right": 3, "repeat": 2, "fmt_dec": 2}
    for fn, k in arity.items():
        two = ", ".join(['"a"'] * (k + 1))         # (fuera de la f-string: Python < 3.12 no admite \\ dentro)
        bad_arity = f"fn main() {{\n    let x = {fn}({two})\n}}\n"
        bad_type = f"fn main() {{\n    let x = {fn}({', '.join(['true'] * k)})\n}}\n"
        as_var = f"fn main() {{\n    let {fn} = 1\n    print({fn})\n}}\n"
        as_fn = f"fn {fn}(x: Int) -> Int {{\n    return x\n}}\nfn main() {{\n    print({fn}(1))\n}}\n"
        for nm, src, want in (("aridad", bad_arity, "K041"), ("tipos", bad_type, "K042"), ("nombre de variable reservado", as_var, "K023"),
                              ("nombre de función reservado", as_fn, "K011")):
            p = os.path.join(tmp, f"e_{fn}_{nm[:3]}.tnax"); open(p, "w").write(src)
            r = run(["check", p, "--json"])
            try:
                got = json.loads(r.stdout)["code"]
            except Exception:
                got = f"sin JSON {r.stdout[:80]!r}"
            check(f"h5b/{fn}: {nm} -> {want}", got == want, got)
    # ---- v0.2: sin reservar, usar `find` como nombre era válido; ahora es K023 (documentado en §7). Pura: se puede llamar desde pure fn
    p = os.path.join(tmp, "pura.tnax")
    open(p, "w").write('pure fn f(s: Text) -> Text {\n    return upper(trim(s)) + join(chars(s), "-") + fmt_dec(1.5, 2) + pad_left("a", 3, " ")\n}\n'
                       'fn main() {\n    print(f(" ab "))\n}\n')
    r = run(["run", p])
    check("h5b/las funciones de texto son puras (se pueden usar en pure fn)", r.returncode == 0 and r.stdout == b"AB -a-b- 1.50  a\n", repr((r.stdout, r.stderr[:200])))
    # ---- valores: tipos, composición, no ignorar el valor (K055), genéricos y lambdas
    p = os.path.join(tmp, "comp.tnax")
    open(p, "w").write('fn pre[T](x: T, f: fn(T) -> Text) -> Text {\n    return "<" + f(x) + ">"\n}\n'
                       'fn main() {\n    let ws = split("b a c", " ")\n    print(sort(ws), join(map(ws, fn(t: Text) -> Text { return upper(t) }), "+"), find("xyz", "z"), len(chars("é€")), '
                       'pre(" q ", fn(t: Text) -> Text { return trim(t) }), fold(bytes("ab"), 0, fn(a: Int, b: Int) -> Int { return a + b }))\n'
                       '    let m = find("abc", "c")\n    match m { Some(i) => { print(i) } None => { print("no") } }\n    print(filter(split("a1,b,c2", ","), fn(x: Text) -> Bool { return ends_with(x, "2") or starts_with(x, "a") }))\n}\n')
    r = run(["run", p])
    check("h5b/composición con map/sort/fold/filter, genéricos y valores de función", r.returncode == 0 and r.stdout == b'["a", "b", "c"] B+A+C Some(2) 2 <q> 195\n2\n["a1", "c2"]\n',
          repr((r.stdout, r.stderr[:300])))
    p = os.path.join(tmp, "k055.tnax")
    open(p, "w").write('fn main() {\n    trim(" a ")\n}\n')
    r = run(["check", p, "--json"])
    check("h5b/una llamada de texto cuyo valor se ignora es K055", b'"K055"' in r.stdout, repr(r.stdout[:200]))
    # ---- errores de ejecución: memoria (lo único que puede abortar), con código 70 y mensaje claro
    big = {"repeat": 'repeat("abcdefgh", 4000000000)', "repeat_ovf": 'repeat("abcdefgh", 9223372036854775807)',
           "pad": 'pad_left("a", 4000000000, "xy")', "pad_ovf": 'pad_right("a", 9223372036854775807, "xy")',
           "fmt_dec": 'fmt_dec(1.5, 9223372036854775807)', "fmt_dec2": 'fmt_dec(1.5, 4000000000)'}
    for nm, e in big.items():
        p = os.path.join(tmp, f"big_{nm}.tnax")
        open(p, "w").write(f'fn main() {{\n    let t = {e}\n    print(len(t))\n}}\n')
        for san in ([], ["--sanitize"]):
            r = run(["run", p, *san, "--mem-limit=64"] if not san else ["run", p, *san], timeout=300)
            check(f"h5b/memoria agotada {nm}{' (sanitize)' if san else ''}: error 70, sin K9xx", r.returncode == 70 and (b"memoria agotada" in r.stderr or b"texto demasiado grande" in r.stderr),
                  repr((r.returncode, r.stderr[:200])))
    # un join cuyas partes suman más de lo que cabe: error limpio (70)
    p = os.path.join(tmp, "joinbig.tnax")
    open(p, "w").write('fn main() {\n    var s = "0123456789abcdef"\n    for i in 0..22 {\n        s = s + s\n    }\n    let xs = [s, s, s, s, s, s, s, s]\n    let t = join(xs, "-")\n    print(len(t))\n}\n')
    r = run(["run", p, "--mem-limit=64"])
    check("h5b/join que no cabe en memoria: error 70 controlado", r.returncode == 70 and b"memoria agotada" in r.stderr, repr((r.returncode, r.stderr[:200])))
    # ---- rendimiento: split/join/replace/find de un texto de ~8 MiB en tiempo lineal (memmem), también con el peor caso de busca
    p = os.path.join(tmp, "perf.tnax")
    open(p, "w").write('fn main() {\n    var s = "linea de prueba,con campos,y más campos\\n"\n    for i in 0..18 {\n        s = s + s\n    }\n'
                       '    let ls = split(s, "\\n")\n    let t = join(ls, "|")\n    let u = replace(t, "campos", "c")\n'
                       '    var a = "a"\n    for i in 0..19 {\n        a = a + a\n    }\n    let pat = repeat("a", 4000) + "b"\n'
                       '    print(len(s), len(ls), len(t), len(u), find(a, pat), len(trim(s)), len(upper(s)), len(chars("é€𝄞"))) \n}\n')
    unit = "linea de prueba,con campos,y más campos\n".encode()
    S = unit * 2 ** 18
    T = S.replace(b"\n", b"|")[:-1] + b"|"          # split por \n da 2^18 + 1 piezas (la última vacía); join con | las vuelve a unir
    U = T.replace(b"campos", b"c")
    want = f"{len(S)} {2 ** 18 + 1} {len(T)} {len(U)} None {len(S) - 1} {len(S)} 3\n".encode()
    t0 = time.time()
    r = run(["run", p], timeout=300)
    dt = time.time() - t0
    check("h5b/rendimiento: texto de 11 MiB con split/join/replace/find peor caso (tiempo lineal)", r.returncode == 0 and r.stdout == want and dt < 60,
          repr((r.returncode, r.stdout, want, r.stderr[:200], round(dt, 1))))
    shutil.rmtree(tmp, True)


def h5b_fuzz(n=1700, seed=2026):
    """Fuzz diferencial de la biblioteca de texto contra Python (UTF-8 multibyte y espacios Unicode); también con --sanitize."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-h5bf-")
    rnd = random.Random(seed)
    cases = _fuzz_cases(rnd, n)
    multi = sum(1 for fn, a in cases if any(isinstance(x, str) and any(ord(c) > 127 for c in x) for x in a))
    check("h5b/fuzz: ≥500 casos con UTF-8 multibyte", len(cases) >= 500 and multi >= 500, f"{len(cases)} casos, {multi} multibyte")
    for san, part in ((False, cases), (True, cases[:len(cases) // 3])):
        r, lines = _run_cases(tmp, "fz", part, san, per=20)
        check(f"h5b/fuzz{' (sanitize)' if san else ''}: compila y ejecuta {len(part)} casos", r.returncode == 0 and len(lines) == len(part), repr((r.returncode, r.stderr[:300], len(lines))))
        if len(lines) == len(part):
            bad = [(c, g, _ref(*c)) for c, g in zip(part, lines) if g != _ref(*c)]
            check(f"h5b/fuzz{' (sanitize)' if san else ''}: {len(part)} casos idénticos a Python", not bad, repr(bad[:3]))
    # ---- texto que NO es UTF-8 válido (un programa v0.2 con read_line() lo recibe tal cual): bytes inválidos son «caracteres» de 1 byte
    prog = os.path.join(tmp, "inv.tnax")
    open(prog, "w").write(_BS + 'fn main() {\n    while true {\n        match read_line() {\n            Some(l) => {\n'
                          '                print(bss(chars(l)))\n                print(bs(trim(l)), bs(upper(l)), bs(lower(l)), bs(trim_start(l)), bs(trim_end(l)))\n'
                          '                print(find(l, "é"), bss(split(l, ",")), bs(replace(l, ",", "")), bs(pad_left(l, 6, "·")), bs(pad_right(l, 6, "·")))\n'
                          '            }\n            None => { return }\n        }\n    }\n}\n')
    rnd = random.Random(seed + 1)
    pieces = [b"a", b"B", b",", b" ", b"\t", "é".encode(), "€".encode(), "𝄞".encode(), b"\xc0\x80", b"\xff", b"\x80", b"\xe2\x82", b"\xed\xa0\x80", b"\xf4\x90\x80\x80",
              b"\xc2", b"\xa0", "\u00a0".encode(), "\u3000".encode(), b"\xe3\x80", b"\xe2\x80", b"\xf0\x9d\x84"]
    lines_in = [b"".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 9))) for _ in range(150)]
    # una línea no puede llevar \n ni \r (read_line los quita); las piezas no los contienen
    r = run(["run", prog], b"".join(l + b"\n" for l in lines_in), timeout=300)
    out = r.stdout.decode().split("\n")[:-1]
    check("h5b/entrada no UTF-8 (v0.2): compila y ejecuta 150 líneas", r.returncode == 0 and len(out) == 450, repr((r.returncode, r.stderr[:200], len(out))))
    if len(out) == 450:
        bad = []
        for i, l in enumerate(lines_in):
            j = lambda x: json.dumps(list(x))
            e1 = "[" + ", ".join(j(p) for p in _chars_b(l)) + "]"
            low = bytes(c + 32 if 65 <= c <= 90 else c for c in l); up = bytes(c - 32 if 97 <= c <= 122 else c for c in l)
            e2 = " ".join([j(_ref_trim(l)), j(up), j(low), j(_ref_trim(l, True, False)), j(_ref_trim(l, False, True))])
            k = l.find("é".encode())
            e3 = " ".join([("None" if k < 0 else f"Some({k})"), "[" + ", ".join(j(p) for p in l.split(b",")) + "]", j(l.replace(b",", b"")),
                           j(_ref_pad(l, 6, "·".encode(), True)), j(_ref_pad(l, 6, "·".encode(), False))])
            for got, want in zip(out[3 * i:3 * i + 3], (e1, e2, e3)):
                if got != want:
                    bad.append((l, got, want))
        check("h5b/entrada no UTF-8: 450 resultados idénticos a la referencia en bytes", not bad, repr(bad[:2]))
    shutil.rmtree(tmp, True)


def _imports(binpath):
    syms = subprocess.run(["nm", "-D", "--undefined-only", binpath], capture_output=True, text=True).stdout.split()
    return {x.split("@")[0] for x in syms if x not in ("U", "w", "v")}


_P = 'fn p(ctx: Ctx, t: Text) {\n    match write_line(ctx, t) { Ok(q) => { } Err(x) => { } }\n}\n'


def h6b():
    """H6b: args (--allow args), write_err (--allow stderr), main -> Int (código de salida), now_ms (--allow clock)."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-h6b-")
    W = ["--allow", "write"]

    def prog(name, body, head="use io\n" + _P):
        pth = os.path.join(tmp, name + ".tnax")
        open(pth, "w", encoding="utf-8").write(head + body)
        return pth

    def both(name, path, flags, want_rc, want_out, want_err=None, stdin=b"", exact_err=None, label=""):
        for san in ([], ["--sanitize"]):
            r = run(["run", path, *san, *flags], stdin)
            tag = f"h6b/{name}{' (sanitize)' if san else ''}"
            ok_err = True
            if want_err is not None:
                ok_err = want_err.encode() in r.stderr
            if exact_err is not None:
                ok_err = r.stderr == exact_err
            check(tag, r.returncode == want_rc and r.stdout == want_out and ok_err, repr((r.returncode, r.stdout, r.stderr[:200])))
    # ------------------------------------------------------------------ args
    pa = prog("args", 'fn main(ctx: Ctx) {\n    match args(ctx) {\n        Ok(a) => { p(ctx, "\\(len(a)) \\(a)") }\n        Err(e) => { p(ctx, e) }\n    }\n}\n')
    both("args sin --allow args: Err K090 (los argumentos existen pero no se ven)", pa, W + ["--", "a", "b"], 0,
         "K090: capacidad denegada: el programa no recibió --allow args\n".encode())
    both("args sin `--`: lista vacía", pa, W + ["--allow", "args"], 0, b"0 '[]'\n")
    both("args con `--` vacío: lista vacía", pa, W + ["--allow", "args", "--"], 0, b"0 '[]'\n")
    both("args: tres argumentos (UTF-8, espacio y vacío)", pa, W + ["--allow", "args", "--", "a", "é b", ""], 0, '3 \'["a", "é b", ""]\'\n'.encode())
    both("args: --allow=args", pa, W + ["--allow=args", "--", "x"], 0, b"1 '[\"x\"]'\n")
    both("args: lo que parece una opción después de `--` es un argumento (no concede capacidades)", pa,
         W + ["--allow", "args", "--", "--allow", "read:/tmp", "--allow=stderr", "--"], 0, b"4 '[\"--allow\", \"read:/tmp\", \"--allow=stderr\", \"--\"]'\n")
    both("args: 200 argumentos", pa, W + ["--allow", "args", "--"] + [str(i) for i in range(200)], 0,
         ("200 '[" + ", ".join(f'"{i}"' for i in range(200)) + "]'\n").encode())
    both("args: argumento de 100 KB", pa, W + ["--allow", "args", "--", "x" * 100000], 0, f'1 \'["{"x" * 100000}"]\'\n'.encode())
    # los argumentos nunca llegan a una función sin ctx, y el orden con otras capacidades no importa
    both("args con las capacidades en otro orden", pa, ["--allow", "args", "--allow", "write", "--", "z"], 0, b"1 '[\"z\"]'\n")
    # errores de uso de tenaxo.py
    r = run(["check", pa, "--", "x"])
    check("h6b/`--` con check -> 2", r.returncode == 2 and b"solo se usan con `run`" in r.stderr, repr((r.returncode, r.stderr[:150])))
    r = run(["run", os.path.join(ROOT, "ejemplos", "hola.tnax"), "--", "x"])
    check("h6b/argumentos para un programa sin `use io` -> 2", r.returncode == 2 and b"use io" in r.stderr, repr((r.returncode, r.stderr[:150])))
    r = run(["run", pa, "--bogus", "--", "x"])
    check("h6b/opción desconocida antes de `--` sigue siendo 2", r.returncode == 2 and b"desconocida" in r.stderr, repr(r.stderr[:100]))
    r = run(["run", pa, "--allow", "args", "--allow", "args"])
    check("h6b/--allow args repetido -> 2", r.returncode == 2 and b"repetida" in r.stderr, repr(r.stderr[:100]))
    r = run(["run", pa, "--allow", "network"])   # (v0.4) «net» ya es válida
    check("h6b/capacidad inválida lista las nuevas", r.returncode == 2 and b"stderr, args, clock" in r.stderr, repr(r.stderr[:160]))
    # binario construido: mismas banderas, argumentos en bytes crudos (UTF-8 inválido -> Err K093)
    bn = os.path.join(tmp, "args_bin")
    run(["build", pa, "-o", bn])
    r = subprocess.run([bn, "--allow", "write", "--allow", "args", "--", "ok", b"\xff\xfe", "x"], capture_output=True, timeout=30)
    check("h6b/argumento que no es UTF-8: Err K093 (no aborta)", r.returncode == 0 and r.stdout.startswith(b"K093: un argumento no es UTF-8"), repr((r.returncode, r.stdout, r.stderr[:100])))
    r = subprocess.run([bn, "--allow", "write", "--allow", "args", "a"], capture_output=True, timeout=30)
    check("h6b/binario: un argumento sin `--` es un error de uso (2)", r.returncode == 2 and b"no reconocido" in r.stderr, repr((r.returncode, r.stderr[:100])))
    r = subprocess.run([bn, "--allow", "write", "--allow", "args", "--", "a", "b"], capture_output=True, timeout=30)
    check("h6b/binario: --allow args -- a b", r.returncode == 0 and r.stdout == b"2 '[\"a\", \"b\"]'\n", repr(r.stdout))
    # ------------------------------------------------------------------ write_err
    pe = prog("werr", 'fn main(ctx: Ctx) {\n    p(ctx, "uno")\n    match write_err(ctx, "dos\\n") {\n        Ok(n) => { p(ctx, "ok \\(n)") }\n        Err(e) => { p(ctx, e) }\n    }\n    p(ctx, "tres")\n}\n')
    both("write_err sin --allow stderr: Err K090 y nada en stderr", pe, W, 0, "uno\nK090: capacidad denegada: el programa no recibió --allow stderr\ntres\n".encode(), exact_err=b"")
    both("write_err con --allow stderr: va a stderr, no a stdout", pe, W + ["--allow", "stderr"], 0, b"uno\nok 4\ntres\n", exact_err=b"dos\n")
    both("write_err con stderr pero sin write: solo stderr", pe, ["--allow", "stderr"], 0, b"", exact_err=b"dos\n")
    r = subprocess.run(["sh", "-c", f"{sys.executable} {os.path.join(ROOT, 'tenaxo.py')} run {pe} --allow write --allow stderr 2>&1"], capture_output=True, timeout=120)
    check("h6b/write_err: el orden stdout/stderr hacia el mismo destino es el del programa (se vacía stdout antes)", r.stdout == b"uno\ndos\nok 4\ntres\n", repr(r.stdout))
    pf = prog("werr_full", 'fn main(ctx: Ctx) {\n    match write_err(ctx, "x") {\n        Ok(n) => { p(ctx, "ok \\(n)") }\n        Err(e) => { p(ctx, e) }\n    }\n    match write_err(ctx, "") {\n        Ok(n) => { p(ctx, "vacío \\(n)") }\n        Err(e) => { p(ctx, e) }\n    }\n}\n')
    bf = os.path.join(tmp, "werr_full")
    run(["build", pf, "-o", bf])
    for nm, redir, want in (("stderr cerrado (2>&-)", "2>&-", b"K095: no se pudo escribir en la salida de error\nvac\xc3\xado 0\n"),
                            ("stderr lleno (/dev/full)", "2>/dev/full", b"K095: no se pudo escribir en la salida de error\nvac\xc3\xado 0\n")):
        r = subprocess.run(["sh", "-c", f"{bf} --allow write --allow stderr {redir}"], capture_output=True, timeout=30)
        check(f"h6b/write_err con {nm}: Err K095 como valor, no aborta (rc 0)", r.returncode == 0 and r.stdout == want, repr((r.returncode, r.stdout)))
    pbig = prog("werr_big", 'fn main(ctx: Ctx) {\n    var s = "0123456789abcdef"\n    for i in 0..16 {\n        s = s + s\n    }\n    match write_err(ctx, s) {\n        Ok(n) => { p(ctx, "ok \\(n)") }\n        Err(e) => { p(ctx, e) }\n    }\n}\n')
    r = subprocess.run(["sh", "-c", f"{sys.executable} {os.path.join(ROOT, 'tenaxo.py')} run {pbig} --allow write --allow stderr 2>&1 >/dev/null | wc -c"], capture_output=True, timeout=120)
    check("h6b/write_err de 1 MiB: se escribe entero (el lector es una tubería lenta)", r.stdout.strip() == b"1048576", repr(r.stdout))
    r = subprocess.run(["sh", "-c", f"{sys.executable} {os.path.join(ROOT, 'tenaxo.py')} run {pbig} --allow write --allow stderr 2>/dev/null"], capture_output=True, timeout=120)
    check("h6b/write_err de 1 MiB devuelve Ok(1048576)", r.stdout == b"ok 1048576\n", repr(r.stdout))
    # ------------------------------------------------------------------ código de salida
    for nm, code, want_rc, msg in (("0", "0", 0, None), ("1", "1", 1, None), ("2", "2", 2, None), ("63", "63", 63, None), ("64", "64", 70, "K088: main devolvió 64"),
                                   ("-1", "0 - 1", 70, "K088: main devolvió -1"), ("255", "255", 70, "K088"), ("grande", "9223372036854775807", 70, "K088")):
        pm = prog("exit_" + nm.replace("-", "m"), f'fn main(ctx: Ctx) -> Int {{\n    p(ctx, "antes")\n    return {code}\n}}\n')
        both(f"main -> Int devuelve {nm}: código {want_rc}", pm, W, want_rc, b"antes\n", msg)
    pm = prog("exit_cond", 'fn r(ctx: Ctx, n: Int) -> Int {\n    if n > 2 {\n        return 7\n    }\n    return 0\n}\nfn main(ctx: Ctx) -> Int {\n    let k = r(ctx, 5)\n    p(ctx, "k=\\(k)")\n    return k\n}\n')
    both("main -> Int con un valor calculado", pm, W, 7, b"k=7\n")
    pm = prog("exit_plain", 'fn main() -> Int {\n    print("sin use io")\n    return 5\n}\n', head="")
    both("main() -> Int en un programa sin `use io`", pm, [], 5, b"sin use io\n")
    pm = prog("exit_none", 'fn main(ctx: Ctx) {\n    p(ctx, "nada")\n}\n')
    both("main sin valor: código 0 (como antes)", pm, W, 0, b"nada\n")
    for nm, src, code in (("main -> Text", 'fn main(ctx: Ctx) -> Text {\n    return "x"\n}\n', "K013"), ("main -> Int sin return", 'fn main(ctx: Ctx) -> Int {\n    p(ctx, "x")\n}\n', "K061"),
                          ("main -> Maybe[Int]", 'fn main(ctx: Ctx) -> Maybe[Int] {\n    return None\n}\n', "K013"),
                          ("main pure", 'pure fn main(ctx: Ctx) -> Int {\n    return 1\n}\n', "K013")):
        pe_ = prog("bad_" + nm.split()[1].replace("[", "").replace("]", "") + str(len(nm)), src)
        r = run(["check", pe_, "--json"])
        check(f"h6b/{nm} -> {code}", b'"%s"' % code.encode() in r.stdout, repr(r.stdout[:150]))
    # el código de salida del binario construido y el vaciado de stdout antes de salir
    pm = prog("exit_flush", 'fn main(ctx: Ctx) -> Int {\n    for i in 0..5000 {\n        p(ctx, "linea \\(i)")\n    }\n    return 9\n}\n')
    bm = os.path.join(tmp, "exit_flush")
    run(["build", pm, "-o", bm])
    r = subprocess.run([bm, "--allow", "write"], capture_output=True, timeout=30)
    check("h6b/main -> Int: el binario sale con 9 tras vaciar las 5000 líneas", r.returncode == 9 and r.stdout.count(b"\n") == 5000, repr((r.returncode, r.stdout.count(b"\n"))))
    # ------------------------------------------------------------------ now_ms
    pc = prog("clock", 'fn main(ctx: Ctx) {\n    match now_ms(ctx) {\n        Ok(a) => {\n            match now_ms(ctx) {\n                Ok(b) => { p(ctx, "\\(a) \\(b >= a)") }\n                Err(e) => { p(ctx, e) }\n            }\n        }\n        Err(e) => { p(ctx, e) }\n    }\n}\n')
    both("now_ms sin --allow clock: Err K090", pc, W, 0, b"K090: capacidad denegada: el programa no recibi\xc3\xb3 --allow clock\n")
    for san in ([], ["--sanitize"]):
        t0 = time.time() * 1000
        r = run(["run", pc, *san, *W, "--allow", "clock"])
        t1 = time.time() * 1000
        parts = r.stdout.decode().split()
        okv = r.returncode == 0 and len(parts) == 2 and parts[1] == "true" and t0 - 50 <= int(parts[0]) <= t1 + 50
        check(f"h6b/now_ms con --allow clock{' (sanitize)' if san else ''}: ms desde 1970 entre dos lecturas de Python", okv, repr((r.returncode, r.stdout, r.stderr[:100], t0, t1)))
    bc = os.path.join(tmp, "clock_bin")
    run(["build", pc, "-o", bc])
    check("h6b/imports: con now_ms el binario importa clock_gettime", "clock_gettime" in _imports(bc), str(sorted(_imports(bc))))
    check("h6b/imports: sin now_ms no hay clock_gettime ni getrandom (aunque haya args/write_err)",
          not ({"clock_gettime", "getrandom", "time", "gettimeofday"} & (_imports(bn) | _imports(bf))), str(sorted(_imports(bn) | _imports(bf))))
    # sin autoridad ambiental: args no importa getenv/environ; red/procesos/entorno siguen prohibidos
    prohibido = {"socket", "connect", "execve", "execv", "execvp", "system", "popen", "fork", "getenv", "secure_getenv", "setenv", "gethostbyname", "getaddrinfo", "kill", "ptrace"}
    for nm_, b_ in (("args", bn), ("write_err", bf), ("clock", bc), ("exit", bm)):
        check(f"h6b/imports {nm_}: sin red, procesos ni entorno", not (prohibido & _imports(b_)), str(sorted(prohibido & _imports(b_))))
    # un Result sin leer sigue siendo K055 con las funciones nuevas
    for fn_, call in (("args", "args(ctx)"), ("write_err", 'write_err(ctx, "x")'), ("now_ms", "now_ms(ctx)")):
        pk = prog("k055_" + fn_, f'fn main(ctx: Ctx) {{\n    let r = {call}\n}}\n')
        r = run(["check", pk, "--json"])
        check(f"h6b/{fn_}: un Result que nunca se lee es K055", b'"K055"' in r.stdout, repr(r.stdout[:150]))
        pk = prog("k040_" + fn_, f'pure fn f(ctx: Ctx) -> Int {{\n    let r = {call}\n    return 1\n}}\nfn main(ctx: Ctx) {{\n}}\n')
        r = run(["check", pk, "--json"])
        check(f"h6b/{fn_}: en una pure fn es K040", b'"K040"' in r.stdout, repr(r.stdout[:150]))
        pk = prog("k043_" + fn_, f'fn main() {{\n    let r = {call.replace("ctx", "1")}\n}}\n', head="")
        r = run(["check", pk, "--json"])
        check(f"h6b/{fn_}: sin `use io` la función no existe (K043)", b'"K043"' in r.stdout, repr(r.stdout[:150]))
        pk = prog("k023_" + fn_, f'fn main(ctx: Ctx) {{\n    let {fn_} = 1\n    print({fn_})\n}}\n')
        r = run(["check", pk, "--json"])
        check(f"h6b/{fn_}: con `use io` el nombre está reservado (K023)", b'"K023"' in r.stdout, repr(r.stdout[:150]))
    p0 = prog("noio_args", 'fn main() {\n    let args = [1, 2]\n    let now_ms = 3\n    let write_err = 4\n    print(args, now_ms, write_err)\n}\n', head="")
    r = run(["run", p0])
    check("h6b/sin `use io`, args/now_ms/write_err siguen siendo nombres libres", r.returncode == 0 and r.stdout == b"[1, 2] 3 4\n", repr((r.returncode, r.stdout, r.stderr[:100])))
    # ------------------------------------------------------------------ ejemplos reales: cli_args
    d = os.path.join(tmp, "datos"); os.mkdir(d)
    open(os.path.join(d, "funding.csv"), "w").write("# funding por 8 h\nbtc,0.0001\nmovr, -0.01641\n\neth,0.00005\n")
    open(os.path.join(d, "mala.csv"), "w").write("btc,0.0001\neth,abc\n")
    ex = os.path.join(ROOT, "ejemplos", "cli_args.tnax")
    base = ["--allow", "args", "--allow", "write", "--allow", "stderr", "--allow", f"read:{d}"]
    tabla = "símbolo          APR %\n----------------------\nBTC              10.95\nMOVR          -1796.90\nETH               5.48\n(3 activos)\n".encode()
    for san in ([], ["--sanitize"]):
        sfx = " (sanitize)" if san else ""
        r = run(["run", ex, *san, *base, "--", "funding.csv"])
        check(f"h6b/ejemplo cli_args: tabla{sfx}", r.returncode == 0 and r.stdout == tabla and r.stderr == b"", repr((r.returncode, r.stdout, r.stderr[:100])))
        r = run(["run", ex, *san, *base, "--", "funding.csv", "5"])
        check(f"h6b/ejemplo cli_args: filtro por APR mínimo{sfx}", r.returncode == 0 and r.stdout.endswith(b"MOVR          -1796.90\n(1 activos)\n"), repr(r.stdout))
        r = run(["run", ex, *san, *base, "--", "mala.csv"])
        check(f"h6b/ejemplo cli_args: datos malos -> stderr y código 1{sfx}", r.returncode == 1 and r.stdout == b"" and r.stderr == "error: tasa no válida para eth: abc\n".encode(), repr((r.returncode, r.stdout, r.stderr[:100])))
        r = run(["run", ex, *san, *base, "--", "no_existe.csv"])
        check(f"h6b/ejemplo cli_args: archivo inexistente -> código 1{sfx}", r.returncode == 1 and b"no se pudo leer no_existe.csv: K092" in r.stderr, repr((r.returncode, r.stderr[:100])))
        r = run(["run", ex, *san, *base])
        check(f"h6b/ejemplo cli_args: sin argumentos -> uso, código 2{sfx}", r.returncode == 2 and r.stderr == b"error: uso: cli_args ARCHIVO.csv [MIN_APR]\n", repr((r.returncode, r.stderr[:100])))
        r = run(["run", ex, *san, *base, "--", "funding.csv", "x"])
        check(f"h6b/ejemplo cli_args: MIN_APR inválido -> código 2{sfx}", r.returncode == 2 and b"MIN_APR no es un decimal" in r.stderr, repr((r.returncode, r.stderr[:100])))
        r = run(["run", ex, *san, "--allow", "write", "--allow", "stderr", "--", "funding.csv"])
        check(f"h6b/ejemplo cli_args: sin --allow args no ve los argumentos (privacidad){sfx}", r.returncode == 2 and b"K090: capacidad denegada" in r.stderr and r.stdout == b"", repr((r.returncode, r.stderr[:100])))
        r = run(["run", ex, *san, *base, "--", "../funding.csv"])
        check(f"h6b/ejemplo cli_args: la ruta no sale de la capa (K091){sfx}", r.returncode == 1 and b"K091" in r.stderr, repr((r.returncode, r.stderr[:100])))
    shutil.rmtree(tmp, True)


def h56_r5():
    """Menores de la ronda 5 del árbitro (_reports/referee-v03-H5-H6-r5.md): m1 grupo, m2 SIGXFSZ, m3 /proc, m4 nombre temporal."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-r5-", dir="/tmp")
    os.chmod(tmp, 0o755)
    wone = os.path.join(tmp, "w1.tnax")
    open(wone, "w").write('use io\nfn main(ctx: Ctx) {\n    match write_file(ctx, "w1", "PWN") {\n        Ok(n) => { match write_line(ctx, "ok \\(n)") { Ok(q) => { } Err(e) => { } } }\n'
                          '        Err(e) => { match write_line(ctx, e) { Ok(q) => { } Err(x) => { } } }\n    }\n}\n')
    exe = os.path.join(tmp, "w1")
    run(["build", wone, "-o", exe])
    os.chmod(exe, 0o755)
    root = os.geteuid() == 0
    # ---------- m1: grupo del archivo sustituido
    if root and shutil.which("setpriv"):
        import pwd, grp
        nb = pwd.getpwnam("nobody"); ng = grp.getgrnam("nogroup").gr_gid if any(g.gr_name == "nogroup" for g in grp.getgrall()) else nb.pw_gid
        for nm, uid, gid, mode, who, want_mode, want_gid in (
                ("nobody (no pertenece al grupo root): se quitan los bits de grupo", nb.pw_uid, 0, 0o640, "nobody", 0o600, None),
                ("nobody, archivo 0660 de otro grupo: se quitan los bits de grupo", nb.pw_uid, 0, 0o660, "nobody", 0o600, None),
                ("nobody, archivo del mismo grupo que el proceso: se conserva el modo", nb.pw_uid, ng, 0o640, "nobody", 0o640, ng),
                ("root: se conserva el grupo y el modo", 0, 1, 0o660, "root", 0o660, 1)):
            d = os.path.join(tmp, "g_" + str(abs(hash(nm)) % 10 ** 6)); os.mkdir(d); os.chown(d, nb.pw_uid, 0)
            f = os.path.join(d, "w1"); open(f, "w").write("SECRETO"); os.chown(f, uid, gid); os.chmod(f, mode)
            cmd = [exe, "--allow", "write", "--allow", f"write:{d}"]
            if who == "nobody":
                cmd = ["setpriv", f"--reuid={nb.pw_uid}", f"--regid={ng}", "--clear-groups"] + cmd
            r = subprocess.run(cmd, capture_output=True, timeout=30)
            st = os.stat(f)
            ok_ = r.returncode == 0 and r.stdout == b"ok 3\n" and open(f).read() == "PWN" and (st.st_mode & 0o777) == want_mode and (want_gid is None or st.st_gid == want_gid)
            # en ningún caso el archivo nuevo da bits de grupo a un grupo distinto del original
            ok_ = ok_ and (st.st_gid == gid or (st.st_mode & 0o070) == 0)
            check(f"r5/m1 grupo: {nm}", ok_, repr((r.returncode, r.stdout, r.stderr[:100], oct(st.st_mode), st.st_gid)))
    # ---------- m2: RLIMIT_FSIZE -> Err K092 «archivo demasiado grande», sin muerte por señal ni temporal huérfano
    d = os.path.join(tmp, "fz"); os.mkdir(d); open(os.path.join(d, "w1"), "w").write("VIEJO")
    bigp = os.path.join(tmp, "big.tnax")
    open(bigp, "w").write('use io\nfn main(ctx: Ctx) {\n    var s = "0123456789abcdef"\n    for i in 0..16 {\n        s = s + s\n    }\n    match write_file(ctx, "w1", s) {\n'
                          '        Ok(n) => { match write_line(ctx, "ok \\(n)") { Ok(q) => { } Err(e) => { } } }\n        Err(e) => { match write_line(ctx, e) { Ok(q) => { } Err(x) => { } } }\n    }\n}\n')
    bb = os.path.join(tmp, "big"); run(["build", bigp, "-o", bb])
    r = subprocess.run(["sh", "-c", f"ulimit -f 100; {bb} --allow write --allow write:{d}"], capture_output=True, timeout=60)
    check("r5/m2 ulimit -f: Err K092 archivo demasiado grande, rc 0 (no 153)", r.returncode == 0 and r.stdout == "K092: archivo demasiado grande\n".encode(), repr((r.returncode, r.stdout)))
    check("r5/m2 ulimit -f: el archivo viejo queda intacto y no sobra ningún temporal", open(os.path.join(d, "w1")).read() == "VIEJO" and os.listdir(d) == ["w1"], str(os.listdir(d)))
    r = subprocess.run(["sh", "-c", f"ulimit -f 100; {bb} --allow write --allow write:{d}"], capture_output=True, timeout=60)  # también como binario sanitizado
    sb = os.path.join(tmp, "big_san"); run(["build", bigp, "-o", sb, "--sanitize"])
    r = subprocess.run(["sh", "-c", f"ulimit -f 100; {sb} --allow write --allow write:{d}"], capture_output=True, timeout=120)
    check("r5/m2 ulimit -f (sanitize): lo mismo", r.returncode == 0 and r.stdout == "K092: archivo demasiado grande\n".encode() and os.listdir(d) == ["w1"], repr((r.returncode, r.stdout, os.listdir(d))))
    # ---------- m4: nombre temporal sin direcciones de memoria, aleatorio por ejecución, reintento con O_EXCL
    import re, threading
    d = os.path.join(tmp, "nm"); os.mkdir(d)
    cwa = os.path.join(tmp, "cwa.tnax")
    open(cwa, "w").write('use io\nfn main(ctx: Ctx) {\n    var s = "A"\n    for k in 0..20 {\n        s = s + s\n    }\n    var i = 0\n    while i < 400 {\n'
                         '        match write_file(ctx, "c.txt", s) { Ok(n) => { } Err(e) => { } }\n        i = i + 1\n    }\n}\n')
    cb = os.path.join(tmp, "cwa"); run(["build", cwa, "-o", cb])

    def names(prefix):
        seen, stop = set(), threading.Event()

        def peek():
            while not stop.is_set():
                try:
                    for n in os.listdir(d):
                        if n.startswith(".tenaxo-w."):
                            seen.add(n)
                except OSError:
                    pass
        th = threading.Thread(target=peek); th.start()
        subprocess.run(prefix + [cb, "--allow", "write", "--allow", f"write:{d}"], capture_output=True, timeout=300)
        stop.set(); th.join()
        return seen
    n1 = names([]); n2 = names(["setarch", "-R"]) if shutil.which("setarch") else set(); n3 = names(["setarch", "-R"]) if n2 else set()
    allnames = n1 | n2 | n3
    check("r5/m4 nombres temporales: forma .tenaxo-w.<16 hex> (ninguna dirección de pila ni contador) y se vieron ≥ 3",
          len(allnames) >= 3 and all(re.fullmatch(r"\.tenaxo-w\.[0-9a-f]{16}", x) for x in allnames), str(sorted(allnames)[:5]))
    check("r5/m4 nombres temporales distintos en cada ejecución aunque no haya ASLR (setarch -R)", not n2 or not n3 or not (n2 & n3), str((n2 & n3)))
    check("r5/m4 ninguna ejecución deja temporales", [x for x in os.listdir(d) if x.startswith(".tenaxo-w.")] == [], str(os.listdir(d)))
    # reintento: getrandom falsificado (LD_PRELOAD) devuelve siempre la secuencia 1,2,3…; con los primeros nombres ocupados se usa el siguiente libre
    shim = os.path.join(tmp, "shim.c")
    open(shim, "w").write('#include <sys/types.h>\n#include <string.h>\n#include <stdint.h>\nstatic uint64_t c = 0;\n'
                          'ssize_t getrandom(void *b, size_t n, unsigned f) { c++; memset(b, 0, n); memcpy(b, &c, n < 8 ? n : 8); return (ssize_t)n; }\n')
    so = os.path.join(tmp, "shim.so")
    if subprocess.run(["gcc", "-shared", "-fPIC", "-o", so, shim], capture_output=True).returncode == 0:
        for occupied, want_ok in ((10, True), (31, True), (40, False)):
            d2 = os.path.join(tmp, f"ex{occupied}"); os.mkdir(d2)
            for i in range(1, occupied + 1):
                # el nombre que genera el shim: 8 bytes little endian del contador -> %016llx del entero
                open(os.path.join(d2, ".tenaxo-w.%016x" % i), "w").write("ocupado")
            r = subprocess.run([exe, "--allow", "write", "--allow", f"write:{d2}"], capture_output=True, timeout=30, env=dict(os.environ, LD_PRELOAD=so))
            left = sorted(x for x in os.listdir(d2) if x.startswith(".tenaxo-w."))
            okk = (r.stdout == b"ok 3\n" and open(os.path.join(d2, "w1")).read() == "PWN") if want_ok else (r.stdout.startswith(b"K092: no se pudo crear el archivo temporal") and not os.path.exists(os.path.join(d2, "w1")))
            check(f"r5/m4 reintento O_EXCL con {occupied} nombres temporales ocupados: {'Ok' if want_ok else 'Err K092 (32 intentos)'}; no se toca lo ajeno",
                  okk and len(left) == occupied and all(open(os.path.join(d2, x)).read() == "ocupado" for x in left), repr((r.stdout, r.stderr[:100], len(left))))
    # ---------- m3: /proc que no es procfs (tmpfs con self -> otro procfs) se rechaza ANTES de abrir nada con él
    unshare = shutil.which("unshare")
    if unshare and root:
        cap, outd = os.path.join(tmp, "pc"), os.path.join(tmp, "po")
        os.makedirs(cap); os.makedirs(outd)
        open(os.path.join(cap, "f.txt"), "w").write("REG"); open(os.path.join(outd, "out.txt"), "w").write("OUTSIDE")
        rd = os.path.join(tmp, "rd.tnax")
        open(rd, "w").write('use io\nfn main(ctx: Ctx) {\n    match read_file(ctx, "f.txt") {\n        Ok(t) => { match write_line(ctx, "leído: " + t) { Ok(q) => { } Err(e) => { } } }\n'
                            '        Err(e) => { match write_line(ctx, e) { Ok(q) => { } Err(x) => { } } }\n    }\n}\n')
        rb = os.path.join(tmp, "rdb"); run(["build", rd, "-o", rb])
        holder = subprocess.Popen(["bash", "-c", f"exec 3<{outd}/out.txt 4<{outd}/out.txt 5<{outd}/out.txt 6<{outd}/out.txt 7<{outd}/out.txt 8<{outd}/out.txt; sleep 30"])
        time.sleep(0.4)
        sc = (f"mkdir -p /run/rp && mount -t proc proc /run/rp && mount -t tmpfs tmpfs /proc && ln -s /run/rp/{holder.pid} /proc/self && "
              f"{rb} --allow write --allow read:{cap}")
        r = subprocess.run([unshare, "-m", "--propagation", "private", "sh", "-c", sc], capture_output=True, timeout=60)
        holder.kill(); holder.wait()
        check("r5/m3 /proc = tmpfs con `self` -> procfs ajeno: Err 'falta /proc (o no es procfs)' (rechazado sin abrir el fd de otro proceso)",
              b"no es procfs" in r.stdout and b"OUTSIDE" not in r.stdout, repr((r.returncode, r.stdout, r.stderr[:200])))
        r = subprocess.run(["sh", "-c", f"{rb} --allow write --allow read:{cap}"], capture_output=True, timeout=60)
        check("r5/m3 con /proc real la lectura funciona", r.stdout == b"le\xc3\xaddo: REG\n", repr(r.stdout))
    shutil.rmtree(tmp, True)


def _umask():
    m = os.umask(0); os.umask(m); return m


def h56_r6():
    """Ronda r6 de H5b+H6b (_reports/referee-v03-H5b-H6b.md): M1 (K901 con literales, SPEC §5.6), m1 (split/replace lineales con
    --sanitize), m2 (cli_args con --allow clock), o2 (el directorio capa no ocupa los descriptores 0–2)."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-r6-", dir="/tmp")
    tools = os.path.join(ROOT, "tests", "tools")
    # ---------- M1: los programas del árbitro (una llamada con literales) compilan y dan el resultado de Python; normal y --sanitize
    big = 2 ** 63 - 1
    m1 = [
        ('print(trim_end(" "))', "\n", 0), ('print(trim_end("\\n"))', "\n", 0), ('print(trim_end("\\t"))', "\n", 0),
        ('print(trim_start("\\t"))', "\n", 0), ('print(trim_start(" "))', "\n", 0), ('print(trim(" "))', "\n", 0),
        ('let w = " "\n    print(trim_end(w) + "x")', "x\n", 0),
        ('print(pad_left("ab", 3, ""))', "ab\n", 0), ('print(pad_left("é", 3, ""))', "é\n", 0),
        ('print(pad_right("9", 16, ""))', "9\n", 0), ('print(pad_right(" ", 0, ""))', " \n", 0),
        ('print(pad_left("a", 3, "xy"))', "xya\n", 0),
        ('print(trim_start("   bß\x01é𝄞.\x1d  \x0e "))', "bß\x01é𝄞.\x1d  \x0e \n", 0),
        (f'print(pad_left("a", {big}, "x"))', "", 70), (f'print(repeat("ab", {2 ** 62 - 1}))', "", 70),
        (f'print(repeat("\\0", {big}))', "", 70), (f'print(pad_right("a", {big}, "é"))', "", 70),
        (f'print(fmt_dec(1.5, {big}))', "", 70), ('print(repeat("ab", 3))', "ababab\n", 0), ('print(repeat("", 4611686018427387903))', "\n", 0),
    ]
    for i, (body, want, code) in enumerate(m1):
        path = os.path.join(tmp, f"m1_{i}.tnax")
        open(path, "w").write("fn main() {\n    " + body + "\n}\n")
        for san in ([], ["--sanitize"]):
            r = run(["run", path, *san], timeout=300)
            ok = r.returncode == code and (want is None or r.stdout.decode() == want) and b"error interno" not in r.stderr
            if code == 70: ok = ok and b"tenaxo: error" in r.stderr and r.stdout == b""
            check(f"r6/M1 literal {i}: {body[:48]!r}{' (sanitize)' if san else ''}", ok, repr((r.returncode, r.stdout[:60], r.stderr[:160])))
    # ---------- M1: fuzz «una llamada con literales» sobre toda la biblioteca (muestra fija; la verificación completa usa ≥ 2000)
    for nm, args in (("normal, 160 programas", ["7000", "160"]), ("--sanitize, 50 programas", ["8000", "50", "--sanitize"]),
                     ("estricto (avisos de flujo de gcc = error), 120 programas", ["9000", "120", "--strict"])):
        r = subprocess.run([sys.executable, os.path.join(tools, "fuzz_lit.py"), args[0], args[1], os.path.join(tmp, "fl_" + args[0]), *args[2:]],
                           capture_output=True, timeout=3600)
        check(f"r6/M1 fuzz literales {nm}: 0 fallos y 0 K901", r.returncode == 0 and b"fallos 0 k901 0" in r.stdout, (r.stdout + r.stderr)[-400:])
    # las semillas de tfz.py (árbitro) que daban K901: 2025, 2425, 2433, 3186, 3297; y un tramo de 40
    for sd in (2025, 2425, 2433, 3186, 3297):
        r = subprocess.run([sys.executable, os.path.join(tools, "tfz.py"), "lit", str(sd), "1", "1"], capture_output=True, timeout=600,
                           env={**os.environ, "TFZ_OUT": tmp})
        check(f"r6/M1 tfz lit semilla {sd}", r.returncode == 0 and b"diffs=0 K90x=0" in r.stdout, (r.stdout + r.stderr)[-300:])
    # ---------- m1: split/replace/find con ventanas: corrección en los bordes de ventana y tiempo lineal con --sanitize
    prog = os.path.join(tmp, "win.tnax")
    open(prog, "w").write('fn rl() -> Text {\n    match read_line() {\n        Some(t) => { return t }\n        None => { return "" }\n    }\n}\n'
                          'fn main() {\n    while true {\n        let s = rl()\n        let p = rl()\n        if len(p) == 0 {\n            return\n        }\n'
                          '        print(find(s, p))\n        print(join(split(s, p), "|"))\n        print(replace(s, p, "XY"))\n    }\n}\n')
    rnd = random.Random(66)
    cases = []
    for _ in range(160):
        n = rnd.choice([5, 40, 300, 700, 1500, 4000])
        al = rnd.choice(["ab", "abc", "a"])
        s = "".join(rnd.choice(al) for _ in range(n))
        L = rnd.choice([1, 2, 5, 30, 255, 256, 257, 300, 600])
        if rnd.random() < 0.7 and len(s) > L:
            i = rnd.randrange(len(s) - L + 1); p = s[i:i + L]
            if rnd.random() < 0.3: p = p[:-1] + ("c" if p[-1] != "c" else "a")
        else:
            p = "".join(rnd.choice(al + "d") for _ in range(L))
        if rnd.random() < 0.3: s = s + p + s[: rnd.randrange(len(s) + 1)]
        cases.append((s, p))
    inp = "".join(f"{s}\n{p}\n" for s, p in cases).encode() + b"\n\n"
    want = []
    for s, p in cases:
        k = s.find(p)
        want += [("None" if k < 0 else f"Some({k})"), "|".join(s.split(p)), s.replace(p, "XY")]
    for san in ([], ["--sanitize"]):
        r = run(["run", prog, *san], inp, timeout=600)
        got = r.stdout.decode().split("\n")[:-1]
        check(f"r6/m1 find/split/replace en bordes de ventana (160 casos){' (sanitize)' if san else ''}", r.returncode == 0 and got == want,
              repr((r.returncode, r.stderr[:200], len(got), len(want), next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), None))))
    spl = os.path.join(tmp, "spl.tnax")
    open(spl, "w").write('fn main() {\n    match read_line() {\n        Some(s) => {\n            print(len(split(s, "a")))\n            print(len(replace(s, "a", "bb")))\n'
                         '            print(len(split(s, "ab")))\n        }\n        None => { print("x") }\n    }\n}\n')
    exe = os.path.join(tmp, "spl")
    run(["build", spl, "--sanitize", "-o", exe])
    t0 = time.time()
    r = subprocess.run([exe], input=b"a" * 800000 + b"\n", capture_output=True, timeout=120)
    dt = time.time() - t0
    check("r6/m1 split/replace de 800 kB con una coincidencia por byte, con --sanitize, en < 2,5 s (antes 3,3 s; cuadrático)",
          r.returncode == 0 and r.stdout == b"800001\n1600000\n1\n" and dt < 2.5, repr((r.returncode, r.stdout[:40], round(dt, 2))))
    # ---------- m2: cli_args con --allow clock escribe «tiempo: N ms» en stderr; sin la capacidad no escribe nada
    import re
    d = os.path.join(tmp, "datos"); os.mkdir(d)
    open(os.path.join(d, "f.csv"), "w").write("btc,0.0001\n")
    ex = os.path.join(ROOT, "ejemplos", "cli_args.tnax")
    base = ["--allow", "args", "--allow", "write", "--allow", "stderr", "--allow", f"read:{d}"]
    r0 = run(["run", ex, *base, "--", "f.csv"])
    r1 = run(["run", ex, *base, "--allow", "clock", "--", "f.csv"])
    check("r6/m2 cli_args sin --allow clock: stderr vacío", r0.returncode == 0 and r0.stderr == b"", repr(r0.stderr))
    check("r6/m2 cli_args con --allow clock: stderr «tiempo: N ms» y la misma salida", r1.returncode == 0 and r1.stdout == r0.stdout
          and re.fullmatch(rb"tiempo: \d+ ms\n", r1.stderr) is not None, repr((r1.returncode, r1.stderr)))
    # ---------- o2: con stdin/stdout/stderr cerrados el directorio capa no ocupa 0–2
    fd2 = os.path.join(tmp, "fd2.tnax")
    open(fd2, "w").write('use io\nfn main(ctx: Ctx) -> Int {\n    match read_line(ctx) {\n        Ok(l) => { }\n        Err(e) => { return 1 }\n    }\n'
                         '    match read_file(ctx, "f.csv") {\n        Ok(t) => { return 0 }\n        Err(e) => { return 1 }\n    }\n}\n')
    fexe = os.path.join(tmp, "fd2")
    r = run(["build", fd2, "-o", fexe])
    check("r6/o2 compila fd2", r.returncode == 0, repr(r.stderr[:200]))
    for closed in ((2,), (1,), (1, 2)):
        def pre(cl=closed):
            for c in cl: os.close(c)
        pp = subprocess.Popen([fexe, "--allow", "read", "--allow", f"read:{d}"], stdin=subprocess.PIPE, stdout=subprocess.PIPE if 1 not in closed else None,
                              stderr=subprocess.PIPE if 2 not in closed else None, preexec_fn=pre)
        time.sleep(0.5)
        try:
            fds = {int(x): os.readlink(f"/proc/{pp.pid}/fd/{x}") for x in os.listdir(f"/proc/{pp.pid}/fd")}
        except OSError as e:
            fds = {-1: str(e)}
        pp.stdin.close()
        pp.wait(timeout=30)
        check(f"r6/o2 con fd {closed} cerrados: el directorio capa no ocupa 0–2 y los cerrados siguen cerrados",
              d in fds.values() and all(k >= 3 for k, v in fds.items() if v == d) and all(c not in fds for c in closed), repr(fds))
    shutil.rmtree(tmp, True)


# ======================================================================================================================
# H7: módulos (import "ruta.tnax", pub, espacios de nombres, ciclos, ruta confinada)
# ======================================================================================================================
def _h7_tree(base, files):
    """Crea un proyecto: files = {ruta: texto | bytes | ("symlink", destino) | ("dir",) | ("fifo",)}."""
    os.makedirs(base, exist_ok=True)
    for rel, content in files.items():
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if isinstance(content, tuple):
            if content[0] == "symlink":
                os.symlink(content[1], p)
            elif content[0] == "dir":
                os.makedirs(p, exist_ok=True)
            elif content[0] == "fifo":
                os.mkfifo(p)
        else:
            with open(p, "wb") as fh:
                fh.write(content if isinstance(content, bytes) else content.encode())
    return base


def _h7_check(base, main="main.tnax"):
    """check --json de un proyecto; devuelve el dict del JSON (o {'raw': ...})."""
    r = run(["check", os.path.join(base, main), "--json"], timeout=120)
    try:
        d = json.loads(r.stdout)
    except Exception:
        d = {"raw": r.stdout.decode()[:300] + r.stderr.decode()[:300]}
    d["rc"] = r.returncode
    return d


H7_GEO = """pub struct Punto {
    x: Int
    y: Int
}
pub enum Dist {
    Cerca
    Lejos(Int)
}
pure fn sq(a: Int) -> Int { return a * a }
pub pure fn norma2(p: Punto) -> Int { return sq(p.x) + sq(p.y) }
pub fn clasifica(p: Punto) -> Dist {
    if norma2(p) < 10 { return Cerca }
    return Lejos(norma2(p))
}
pub fn id[T](x: T) -> T { return x }
pub fn suma(xs: List[Int]) -> Int { return fold(xs, 0, fn(a: Int, b: Int) -> Int { return a + b }) }
"""

H7_MAIN = """import "lib/geo.tnax"
import "util.tnax" as u

fn main() {
    let p = geo.Punto { x: 3, y: 4 }
    print(geo.norma2(p), u.doble(21), p)
    match geo.clasifica(p) {
        geo.Cerca => { print("cerca") }
        geo.Lejos(d) => { print("lejos", d) }
    }
    print(geo.id("t"), geo.id(7), geo.suma([1, 2, 3]), [geo.Cerca, geo.Lejos(2)])
    let m: Maybe[geo.Punto] = Some(p)
    print(m, map([1, 2], u.doble))
}
"""
H7_MAIN_OUT = "25 42 Punto{x: 3, y: 4}\nlejos 25\nt 7 6 [Cerca, Lejos(2)]\nSome(Punto{x: 3, y: 4}) [2, 4]\n"


def h7_modules():
    base = os.path.join(_TMP_ROOT, "h7")
    n_ok0 = ok

    def proj(name, files):
        return _h7_tree(os.path.join(base, name), files)

    def err(name, files, code, file=None, line=None, text=None, main="main.tnax"):
        b = proj(name, files)
        d = _h7_check(b, main)
        good = d.get("code") == code and d["rc"] == 1
        if file is not None:
            good = good and d.get("file", "").endswith(file) and (d.get("file") == os.path.join(b, main) if file == main else True)
        if line is not None:
            good = good and d.get("line") == line
        if text is not None:
            good = good and text in (d.get("message", "") + d.get("hint", ""))
        check(f"h7/{name}", good, f"esperado {code} {file}:{line} {text!r}, obtenido {d}")
        return d

    # 1. programa multi-módulo: espacios de nombres, enum/struct/genéricos/lambdas entre módulos; normal y --sanitize
    b = proj("ok1", {"main.tnax": H7_MAIN, "lib/geo.tnax": H7_GEO, "util.tnax": "pub fn doble(n: Int) -> Int { return n * 2 }\n"})
    for san in ([], ["--sanitize"]):
        r = run(["run", os.path.join(b, "main.tnax"), *san], timeout=300)
        check(f"h7/ok1{san}", r.returncode == 0 and r.stdout.decode() == H7_MAIN_OUT, f"{r.returncode} {r.stdout!r} {r.stderr[:300]!r}")
    d = _h7_check(b)
    check("h7/check-json-modules", d.get("ok") is True and len(d.get("modules", [])) == 3 and d["modules"][0].endswith("main.tnax"), str(d))
    # build multi-archivo
    r = run(["build", os.path.join(b, "main.tnax"), "-o", os.path.join(b, "prog")], timeout=300)
    r2 = subprocess.run([os.path.join(b, "prog")], capture_output=True)
    check("h7/build", r.returncode == 0 and r2.stdout.decode() == H7_MAIN_OUT, f"{r.stderr[:200]!r} {r2.stdout!r}")
    r = run(["c", os.path.join(b, "main.tnax")])
    check("h7/c", r.returncode == 0 and b"K_MODFILES" in r.stdout and r.stdout.count(b"f_norma2__m1(") >= 2, r.stderr[:200].decode())

    # 1b. mezcla: struct con campo que se llama como un alias, listas/Map/lambdas/sort_by/Result/enum de otros módulos
    b = proj("mezcla", {"main.tnax": 'import "a.tnax"\nimport "b.tnax" as bb\n\nstruct Envoltorio {\n    a: Int\n    bb: List[a.Item]\n}\n\nfn main() {\n    let it = a.mk(3)\n    let e = Envoltorio { a: 1, bb: [it, a.mk(4)] }\n    print(e.bb[1].n, e.a)\n    let m0: Map[Text, a.Item] = {}\n    let m = put(m0, "k", it)\n    print(get(m, "k"))\n    let f = fn(x: Int) -> Int { return a.cuad(x) + bb.fact(4) }\n    print(f(5))\n    print(map([1, 2, 3], a.cuad), bb.fact(10))\n    print(sort_by([a.mk(9), a.mk(2)], fn(i: a.Item, j: a.Item) -> Bool { return i.n < j.n }))\n    match bb.parse("x") {\n        Ok(v) => { print(v) }\n        Err(msg) => { print("err:", msg) }\n    }\n    match bb.dir(3) {\n        bb.Norte(d) => { print("norte", d) }\n        bb.Sur => { print("sur") }\n    }\n}\n', "a.tnax": 'pub struct Item { n: Int }\npub fn mk(n: Int) -> Item { return Item { n: n } }\npub pure fn cuad(x: Int) -> Int { return x * x }\n', "b.tnax": 'import "a.tnax"\npub enum Dir { Norte(Int)\n Sur }\npub fn fact(n: Int) -> Int {\n    if n <= 1 { return 1 }\n    return n * fact(n - 1)\n}\npub fn parse(t: Text) -> Result[Int] {\n    match parse_int(t) {\n        Some(v) => { return Ok(v + a.cuad(2)) }\n        None => { return Err("no es número: \\(t)") }\n    }\n}\npub fn dir(n: Int) -> Dir {\n    if n > 2 { return Norte(n) }\n    return Sur\n}\n'})
    for san in ([], ["--sanitize"]):
        r = run(["run", os.path.join(b, "main.tnax"), *san], timeout=300)
        check(f"h7/mezcla{san}", r.returncode == 0 and r.stdout.decode() == "4 1\nSome(Item{n: 3})\n49\n[1, 4, 9] 3628800\n[Item{n: 2}, Item{n: 9}]\nerr: no es número: x\nnorte 3\n",
              f"{r.returncode} {r.stdout!r} {r.stderr[:300]!r}")
    # 1c. errores en ejecución con el archivo del módulo (división por cero, desbordamiento)
    b = proj("rt-div", {"main.tnax": 'import "lib/m.tnax"\nfn main() { print(m.div(1, 0)) }\n', "lib/m.tnax": "pub fn div(a: Int, b: Int) -> Int {\n    return a / b\n}\n"})
    r = run(["run", os.path.join(b, "main.tnax")])
    check("h7/rt-div", r.returncode == 70 and r.stderr.decode() == "tenaxo: error en lib/m.tnax, línea 2: división por cero\n", f"{r.returncode} {r.stderr!r}")
    # 2. diamante: un módulo importado por varios se compila UNA vez (una sola definición en el C, una sola entrada en la lista)
    b = proj("diamante", {
        "main.tnax": 'import "a.tnax"\nimport "b.tnax"\nimport "c.tnax"\nfn main() { print(a.fa(1), b.fb(1), c.base(1)) }\n',
        "a.tnax": 'import "c.tnax"\npub fn fa(x: Int) -> Int { return c.base(x) + 10 }\n',
        "b.tnax": 'import "c.tnax"\npub fn fb(x: Int) -> Int { return c.base(x) + 20 }\n',
        "c.tnax": "pub fn base(x: Int) -> Int { return x * 2 }\n"})
    r = run(["run", os.path.join(b, "main.tnax")])
    check("h7/diamante-run", r.stdout.decode() == "12 22 2\n", f"{r.stdout!r} {r.stderr[:200]!r}")
    csrc = run(["c", os.path.join(b, "main.tnax")]).stdout.decode()
    defs = [l for l in csrc.splitlines() if l.startswith("static int64_t f_base__m") and l.endswith("{")]
    check("h7/diamante-una-vez", len(defs) == 1 and csrc.splitlines()[0].count('"c.tnax"') == 1, f"{defs} {csrc.splitlines()[0]}")

    # 3. mismo nombre en módulos distintos y en main; nombres adversariales que imitan el nombre interno
    b = proj("colision", {
        "main.tnax": 'import "x/util.tnax" as ux\nimport "y/util.tnax" as uy\n'
                     'struct Punto { v: Int }\nenum Color { Rojo\n Azul }\n'
                     'fn helper() -> Int { return 1 }\n'
                     'fn helper__m1() -> Int { return 100 }\nfn helper__m1_() -> Int { return 200 }\nfn helper__m2() -> Int { return 300 }\n'
                     'fn main() {\n  print(helper(), ux.helper(), uy.helper(), helper__m1(), helper__m1_(), helper__m2())\n'
                     '  print(Punto { v: 1 }, ux.Punto { v: 2, w: 3 }, uy.Punto { v: 9 }, Rojo, ux.Rojo, uy.Rojo)\n}\n',
        "x/util.tnax": "pub fn helper() -> Int { return 2 }\npub struct Punto { v: Int\n w: Int }\npub enum Color { Rojo\n Verde }\n",
        "y/util.tnax": "pub fn helper() -> Int { return 3 }\npub struct Punto { v: Int }\npub enum Color { Rojo }\n"})
    r = run(["run", os.path.join(b, "main.tnax")])
    check("h7/colision", r.stdout.decode() == "1 2 3 100 200 300\nPunto{v: 1} Punto{v: 2, w: 3} Punto{v: 9} Rojo Rojo Rojo\n",
          f"{r.stdout!r} {r.stderr[:300]!r}")

    # 4. un módulo sin `pub` no exporta nada; privado inaccesible incluso escribiendo el nombre interno
    err("priv-fn", {"main.tnax": 'import "m.tnax"\nfn main() { print(m.oculta(1)) }\n', "m.tnax": "fn oculta(x: Int) -> Int { return x }\npub fn visible() -> Int { return 1 }\n"},
        "K078", "main.tnax", 2, "pub")
    err("priv-struct", {"main.tnax": 'import "m.tnax"\nfn main() { print(m.S { a: 1 }) }\n', "m.tnax": "struct S { a: Int }\n"}, "K078", "main.tnax", 2)
    err("priv-variante", {"main.tnax": 'import "m.tnax"\nfn main() { print(m.A) }\n', "m.tnax": "enum E { A }\npub fn f() {}\n"}, "K078", "main.tnax", 2)
    err("priv-forjado", {"main.tnax": 'import "m.tnax"\nfn main() { print(oculta__m1(1)) }\n', "m.tnax": "fn oculta(x: Int) -> Int { return x }\n"}, "K043", "main.tnax", 2)
    err("no-existe-miembro", {"main.tnax": 'import "m.tnax"\nfn main() { print(m.nada(1)) }\n', "m.tnax": "pub fn algo() {}\n"}, "K077", "main.tnax", 2, "algo")
    err("modulo-como-valor", {"main.tnax": 'import "m.tnax"\nfn main() { let a = m\n print(a) }\n', "m.tnax": "pub fn algo() {}\n"}, "K077", "main.tnax", 2)
    err("tipo-privado-en-pub", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "struct P { a: Int }\npub fn f() -> P { return P { a: 1 } }\n"}, "K078", "m.tnax", 2)
    err("variable-como-modulo", {"main.tnax": 'import "m.tnax"\nfn main() { let m = 1\n print(m) }\n', "m.tnax": "pub fn algo() {}\n"}, "K023", "main.tnax", 2)

    # 5. ciclos (la cadena en el mensaje)
    d = err("ciclo-directo", {"main.tnax": 'import "a.tnax"\nfn main() {}\n', "a.tnax": 'import "b.tnax"\npub fn fa() {}\n', "b.tnax": 'import "a.tnax"\npub fn fb() {}\n'},
            "K028", "b.tnax", 1, "a.tnax -> b.tnax -> a.tnax")
    err("ciclo-propio", {"main.tnax": 'import "a.tnax"\nfn main() {}\n', "a.tnax": 'import "a.tnax"\npub fn fa() {}\n'}, "K028", "a.tnax", 1, "a.tnax -> a.tnax")
    err("ciclo-con-main", {"main.tnax": 'import "a.tnax"\nfn main() {}\n', "a.tnax": 'import "main.tnax"\npub fn fa() {}\n'}, "K028", "a.tnax", 1, "main.tnax -> a.tnax -> main.tnax")
    err("ciclo-largo", {"main.tnax": 'import "a.tnax"\nfn main() {}\n', "a.tnax": 'import "d/b.tnax"\n', "d/b.tnax": 'import "c.tnax"\n', "c.tnax": 'import "d/b.tnax"\n'},
        "K028", "c.tnax", 1, "d/b.tnax -> c.tnax -> d/b.tnax")

    # 6. rutas fuera del proyecto
    outside = proj("fuera_dir", {"secreto.tnax": "pub fn s() -> Int { return 1 }\n"})
    for nm, path in [("dotdot", "../fuera_dir/secreto.tnax"), ("dotdot-medio", "lib/../x.tnax"), ("absoluta", outside + "/secreto.tnax"),
                     ("punto", "./x.tnax"), ("vacia", ""), ("doble-barra", "a//x.tnax"), ("sin-ext", "x"), ("solo-ext", ".tnax"),
                     ("barra-inv", "a\\\\x.tnax"), ("nul", "x\\0.tnax"), ("oculto", ".oculto/x.tnax"), ("espacio", "a b.tnax"),
                     ("tilde", "~/x.tnax"), ("final-barra", "lib/"), ("acento", "ñ.tnax")]:
        err("ruta-" + nm, {"main.tnax": f'import "{path}"\nfn main() {{}}\n', "x.tnax": "pub fn f() {}\n"}, "K026", "main.tnax", 1)
    err("ruta-larga", {"main.tnax": 'import "' + "a/" * 150 + 'x.tnax"\nfn main() {}\n'}, "K026", "main.tnax", 1)
    err("ruta-interpolada", {"main.tnax": 'import "a\\(1).tnax"\nfn main() {}\n'}, "K026", "main.tnax", 1)
    err("import-sin-texto", {"main.tnax": 'import util\nfn main() {}\n'}, "K026", "main.tnax", 1)
    # 7. symlinks (todos se rechazan: fuera y dentro) y archivos especiales
    ext = proj("ext_real", {"secreto.tnax": "pub fn s() -> Int { return 1 }\n", "d/x.tnax": "pub fn s() -> Int { return 2 }\n"})
    err("symlink-archivo-fuera", {"main.tnax": 'import "ln.tnax"\nfn main() {}\n', "ln.tnax": ("symlink", ext + "/secreto.tnax")}, "K027", "main.tnax", 1)
    err("symlink-dir-fuera", {"main.tnax": 'import "ld/x.tnax"\nfn main() {}\n', "ld": ("symlink", ext + "/d")}, "K027", "main.tnax", 1)
    err("symlink-relativo-fuera", {"main.tnax": 'import "ln.tnax"\nfn main() {}\n', "ln.tnax": ("symlink", "../ext_real/secreto.tnax")}, "K027", "main.tnax", 1)
    err("symlink-interno", {"main.tnax": 'import "ln.tnax"\nfn main() {}\n', "real.tnax": "pub fn f() {}\n", "ln.tnax": ("symlink", "real.tnax")}, "K027", "main.tnax", 1)
    err("symlink-colgante", {"main.tnax": 'import "ln.tnax"\nfn main() {}\n', "ln.tnax": ("symlink", "no_existe.tnax")}, "K027", "main.tnax", 1)
    err("symlink-bucle", {"main.tnax": 'import "ln.tnax"\nfn main() {}\n', "ln.tnax": ("symlink", "ln.tnax")}, "K027", "main.tnax", 1)
    err("modulo-inexistente", {"main.tnax": 'import "nada.tnax"\nfn main() {}\n'}, "K027", "main.tnax", 1, "no existe")
    err("modulo-carpeta", {"main.tnax": 'import "d.tnax"\nfn main() {}\n', "d.tnax": ("dir",)}, "K027", "main.tnax", 1)
    err("modulo-fifo", {"main.tnax": 'import "p.tnax"\nfn main() {}\n', "p.tnax": ("fifo",)}, "K027", "main.tnax", 1)
    err("modulo-no-utf8", {"main.tnax": 'import "p.tnax"\nfn main() {}\n', "p.tnax": b"pub fn f() {}\n\xff\xfe\n"}, "K000", "main.tnax", 1)
    err("modulo-gigante", {"main.tnax": 'import "p.tnax"\nfn main() {}\n', "p.tnax": b"// " + b"x" * 1_000_001 + b"\n"}, "K000", "main.tnax", 1)
    # main que es un symlink: la raíz es la carpeta del enlace (comportamiento documentado)
    # 8. main/use io en módulos
    err("main-en-modulo", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "fn main() {}\npub fn f() {}\n"}, "K085", "m.tnax", 1)
    err("main-pub-en-modulo", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "pub fn f() {}\n\npub fn main() {}\n"}, "K085", "m.tnax", 3)
    err("use-io-en-modulo", {"main.tnax": 'use io\nimport "m.tnax"\nfn main(ctx: Ctx) {}\n', "m.tnax": "use io\npub fn f() {}\n"}, "K085", "m.tnax", 1)
    err("modulo-sin-ctx", {"main.tnax": 'import "m.tnax"\nfn main() { m.f() }\n', "m.tnax": "pub fn f(c: Ctx) {}\n"}, "K004", "m.tnax", 1)
    err("modulo-print-en-io", {"main.tnax": 'use io\nimport "m.tnax"\nfn main(ctx: Ctx) { m.f() }\n', "m.tnax": 'pub fn f() { print("a") }\n'}, "K087", "m.tnax", 1)
    err("modulo-construye-ctx", {"main.tnax": 'use io\nimport "m.tnax"\nfn main(ctx: Ctx) { m.f() }\n', "m.tnax": 'pub fn f() { let c = Ctx { h: 255 } }\n'}, "K086", "m.tnax", 1)
    # E/S: Ctx llega por parámetro y se respetan las capacidades (--allow) en el módulo
    b = proj("io-ok", {"main.tnax": 'use io\nimport "out.tnax"\nfn main(ctx: Ctx) -> Int {\n  out.say(ctx, "hola")\n  return out.leer(ctx, "no.txt")\n}\n',
                       "out.tnax": 'pub fn say(ctx: Ctx, t: Text) {\n  match write_line(ctx, t) {\n    Ok(n) => { return }\n    Err(e) => { return }\n  }\n}\n'
                                   'pub fn leer(ctx: Ctx, f: Text) -> Int {\n  match read_file(ctx, f) {\n    Ok(t) => { return 0 }\n    Err(e) => { return 3 }\n  }\n}\n'})
    r = run(["run", os.path.join(b, "main.tnax"), "--allow", "write"])
    check("h7/io-con-ctx", r.returncode == 3 and r.stdout.decode() == "hola\n", f"{r.returncode} {r.stdout!r} {r.stderr[:200]!r}")
    r = run(["run", os.path.join(b, "main.tnax")])       # sin --allow write: el módulo no puede escribir (Err K090 ignorado)
    check("h7/io-sin-capacidad", r.returncode == 3 and r.stdout == b"", f"{r.returncode} {r.stdout!r}")

    # 9. pureza entre módulos
    err("pure-llama-impura", {"main.tnax": 'import "m.tnax"\nfn main() { print(m.p(1)) }\n', "m.tnax": "fn imp(x: Int) -> Int { return x }\npub pure fn p(x: Int) -> Int { return imp(x) }\n"}, "K044", "m.tnax", 2)
    err("pure-llama-impura-de-otro-modulo", {"main.tnax": 'import "m.tnax"\npure fn q(x: Int) -> Int { return m.imp(x) }\nfn main() { print(q(1)) }\n',
                                              "m.tnax": "pub fn imp(x: Int) -> Int { return x }\n"}, "K044", "main.tnax", 2)
    b = proj("pure-ok", {"main.tnax": 'import "m.tnax"\npure fn q(x: Int) -> Int { return m.p(x) + 1 }\nfn main() { print(q(1)) }\n',
                         "m.tnax": "pub pure fn p(x: Int) -> Int { return x * 5 }\n"})
    r = run(["run", os.path.join(b, "main.tnax")])
    check("h7/pure-ok", r.stdout == b"6\n", f"{r.stdout!r} {r.stderr[:200]!r}")

    # 9b. un módulo no ve lo que declara el principal ni puede llamar a main (nada global sin importar)
    err("modulo-ve-fn-de-main", {"main.tnax": 'import "m.tnax"\nfn secreto() -> Int { return 1 }\nfn main() { print(m.f()) }\n', "m.tnax": "pub fn f() -> Int { return secreto() }\n"}, "K043", "m.tnax", 1)
    err("modulo-ve-tipo-de-main", {"main.tnax": 'import "m.tnax"\nstruct S { a: Int }\nfn main() { print(m.f()) }\n', "m.tnax": "pub fn f() -> Int {\n let s = S { a: 1 }\n return 1\n}\n"}, "K006", "m.tnax", 2)
    err("modulo-ve-variante-de-main", {"main.tnax": 'import "m.tnax"\nenum E { Uno }\nfn main() { print(m.f()) }\n', "m.tnax": "pub fn f() -> Int {\n let s = Uno\n return 1\n}\n"}, "K020", "m.tnax", 2)
    err("modulo-llama-main", {"main.tnax": 'import "m.tnax"\nfn main() { m.f() }\n', "m.tnax": "pub fn f() { main() }\n"}, "K085", "m.tnax", 1)
    err("modulo-ve-fn-de-otro-modulo", {"main.tnax": 'import "a.tnax"\nimport "b.tnax"\nfn main() { print(a.f()) }\n', "a.tnax": "pub fn f() -> Int { return g() }\n", "b.tnax": "pub fn g() -> Int { return 1 }\n"}, "K043", "a.tnax", 1)
    err("import-main-por-nombre", {"main.tnax": 'import "lib/main.tnax"\nfn main() {}\n', "lib/main.tnax": "pub fn f() {}\n"}, "K079", "main.tnax", 1)
    b = proj("build-pisa-modulo", {"main.tnax": 'import "m.tnax"\nfn main() { print(m.f()) }\n', "m.tnax": "pub fn f() -> Int { return 1 }\n"})
    r = run(["build", os.path.join(b, "main.tnax"), "-o", os.path.join(b, "m.tnax")])
    check("h7/build-no-pisa-modulo", r.returncode == 2 and open(os.path.join(b, "m.tnax")).read().startswith("pub fn f"), f"{r.returncode} {r.stderr[:200]!r}")
    # 10. duplicados y reservados dentro de un módulo; alias
    err("dup-en-modulo", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "pub fn Pt() {}\npub struct Pt { a: Int }\n"}, "K011", "m.tnax", 2)
    err("dup-variante", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "pub enum A { X\n Y }\npub enum B { X }\n"}, "K011", "m.tnax", 3)
    err("modulo-fn-builtin", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "pub fn len(x: Int) -> Int { return x }\n"}, "K011", "m.tnax", 1)
    err("alias-repetido", {"main.tnax": 'import "a/u.tnax"\nimport "b/u.tnax"\nfn main() {}\n', "a/u.tnax": "pub fn f() {}\n", "b/u.tnax": "pub fn g() {}\n"}, "K079", "main.tnax", 2, "as")
    err("import-repetido", {"main.tnax": 'import "u.tnax"\nimport "u.tnax" as v\nfn main() {}\n', "u.tnax": "pub fn f() {}\n"}, "K079", "main.tnax", 2)
    err("alias-choca-con-decl", {"main.tnax": 'import "u.tnax"\nfn u() {}\nfn main() {}\n', "u.tnax": "pub fn f() {}\n"}, "K079", "main.tnax", 1)
    err("alias-reservado", {"main.tnax": 'import "u.tnax" as len\nfn main() {}\n', "u.tnax": "pub fn f() {}\n"}, "K079", "main.tnax", 1)
    err("alias-no-ident", {"main.tnax": 'import "mi-mod.tnax"\nfn main() {}\n', "mi-mod.tnax": "pub fn f() {}\n"}, "K079", "main.tnax", 1)
    b = proj("alias-as", {"main.tnax": 'import "mi-mod.tnax" as mm\nfn main() { print(mm.f()) }\n', "mi-mod.tnax": "pub fn f() -> Int { return 4 }\n"})
    r = run(["run", os.path.join(b, "main.tnax")])
    check("h7/alias-as", r.stdout == b"4\n", f"{r.stdout!r} {r.stderr[:200]!r}")
    err("pub-mal-puesto", {"main.tnax": 'pub let x = 1\nfn main() {}\n'}, "K002", "main.tnax", 1)
    err("pub-import", {"main.tnax": 'pub import "u.tnax"\nfn main() {}\n', "u.tnax": ""}, "K002", "main.tnax", 1)

    # 11. posiciones de error: archivo:línea:columna del módulo correcto (tipos, sintaxis, léxico, anidados)
    d = err("pos-tipo-en-modulo", {"main.tnax": 'import "lib/m.tnax"\nfn main() { print(m.f()) }\n', "lib/m.tnax": "// c\n\npub fn f() -> Int {\n    let x: Text = 5\n    return 1\n}\n"},
            "K052", "lib/m.tnax", 4)
    check("h7/pos-col", d.get("col") == 9, str(d))
    err("pos-sintaxis-en-modulo", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "pub fn f( {\n}\n"}, "K003", "m.tnax", 1)
    err("pos-lexico-en-modulo", {"main.tnax": 'import "m.tnax"\nfn main() {}\n', "m.tnax": "\n\npub fn f() { let a = 'x' }\n"}, "K001", "m.tnax", 3)
    err("pos-anidado", {"main.tnax": 'import "a.tnax"\nfn main() {}\n', "a.tnax": 'import "b.tnax"\npub fn fa() {}\n', "b.tnax": "\n\n\npub fn fb() { let q = 1 + \"x\" }\n"}, "K032", "b.tnax", 4)
    err("pos-main-con-modulos", {"main.tnax": 'import "m.tnax"\n\nfn main() { let a: Int = "x" }\n', "m.tnax": "pub fn f() {}\n"}, "K052", "main.tnax", 3)
    err("pos-uso-privado-en-modulo-intermedio", {"main.tnax": 'import "a.tnax"\nfn main() { a.fa() }\n', "a.tnax": 'import "b.tnax"\npub fn fa() { b.hidden() }\n', "b.tnax": "fn hidden() {}\n"},
        "K078", "a.tnax", 2)
    err("mensaje-nombre-legible", {"main.tnax": 'import "m.tnax"\nfn main() { m.f(1, 2) }\n', "m.tnax": "pub fn f(a: Int) {}\n"}, "K045", "main.tnax", 2, "")
    d = _h7_check(os.path.join(base, "mensaje-nombre-legible"))
    check("h7/sin-nombre-interno", "__m" not in d.get("message", "") + d.get("hint", ""), str(d))

    # 12. errores en ejecución dentro de un módulo (archivo y línea) y en main
    b = proj("rt-err", {"main.tnax": 'import "lib/m.tnax"\nfn main() {\n  print("a")\n  print(m.f([1, 2], 5))\n}\n', "lib/m.tnax": "// x\npub fn f(xs: List[Int], i: Int) -> Int {\n  return xs[i]\n}\n"})
    r = run(["run", os.path.join(b, "main.tnax")])
    check("h7/rt-err-modulo", r.returncode == 70 and r.stdout == b"a\n" and r.stderr.decode().startswith("tenaxo: error en lib/m.tnax, línea 3: índice 5 fuera de la lista"),
          f"{r.returncode} {r.stdout!r} {r.stderr[:200]!r}")
    b = proj("rt-err2", {"main.tnax": 'import "m.tnax"\nfn main() {\n  let xs = [1]\n  print(m.f(1))\n  print(xs[3])\n}\n', "m.tnax": "pub fn f(x: Int) -> Int { return x }\n"})
    r = run(["run", os.path.join(b, "main.tnax")])
    check("h7/rt-err-main", r.returncode == 70 and r.stderr.decode().startswith("tenaxo: error en línea 5:"), f"{r.returncode} {r.stderr[:200]!r}")

    # 13. límites: 64 módulos (incluido el principal) sí; 65 no; cadena de 32 sí; 33 no
    def chain(n):
        f = {"main.tnax": 'import "m1.tnax"\nfn main() { print(m1.f()) }\n'}
        for i in range(1, n + 1):
            f[f"m{i}.tnax"] = (f'import "m{i + 1}.tnax"\n' if i < n else "") + f"pub fn f() -> Int {{ return {'m' + str(i + 1) + '.f() + 1' if i < n else '1'} }}\n"
        return f
    b = proj("cadena-31", chain(31))
    r = run(["run", os.path.join(b, "main.tnax")], timeout=120)
    check("h7/cadena-31", r.stdout == b"31\n", f"{r.stdout!r} {r.stderr[:200]!r}")
    err("cadena-32", chain(32), "K029", None, None, "demasiado larga")
    wide = {"main.tnax": "".join(f'import "w{i}.tnax"\n' for i in range(1, 64)) + "fn main() { print(w1.f()) }\n"}
    for i in range(1, 64):
        wide[f"w{i}.tnax"] = "pub fn f() -> Int { return 1 }\n"
    b = proj("anchos-63", wide)
    r = run(["run", os.path.join(b, "main.tnax")], timeout=120)
    check("h7/modulos-64", r.stdout == b"1\n", f"{r.stdout!r} {r.stderr[:200]!r}")
    wide["main.tnax"] = "".join(f'import "w{i}.tnax"\n' for i in range(1, 65)) + "fn main() {}\n"
    wide["w64.tnax"] = "pub fn f() -> Int { return 1 }\n"
    err("anchos-64", wide, "K029", None, None, "demasiados módulos")

    # 14. import sin archivo en disco / varios módulos desde stdin no aplica; JSON de error incluye el archivo del módulo
    d = _h7_check(os.path.join(base, "pos-sintaxis-en-modulo"))
    check("h7/json-archivo", d.get("file", "").endswith("/m.tnax") and d.get("line") == 1 and "col" in d, str(d))
    # 15. un programa sin imports no cambia (mismo C que antes salvo la versión) y `pub` suelto en un solo archivo es inocuo
    r = run(["run", os.path.join(ROOT, "ejemplos", "hola.tnax")])
    check("h7/una-sola-fuente", r.stdout.decode() == "Hola, soy Tenaxo\n")
    # 16. ejemplo real
    r = run(["run", os.path.join(ROOT, "ejemplos", "finanzas", "main.tnax")])
    r0 = run(["run", os.path.join(ROOT, "ejemplos", "funding.tnax")])
    check("h7/ejemplo-finanzas", r.returncode == 0 and r.stdout.decode() == r0.stdout.decode() + "APR de 0.0002: 0.219\n",
          f"{r.stdout!r} {r.stderr[:200]!r}")
    r = run(["run", os.path.join(ROOT, "ejemplos", "finanzas", "main.tnax"), "--sanitize"], timeout=300)
    check("h7/ejemplo-finanzas-sanitize", r.returncode == 0 and r.stdout.decode().endswith("APR de 0.0002: 0.219\n"), f"{r.stdout!r} {r.stderr[:200]!r}")
    # 17. el main puede ser un archivo con ruta relativa y desde otra carpeta de trabajo
    r = subprocess.run(TENAXO + ["run", "finanzas/main.tnax"], capture_output=True, cwd=os.path.join(ROOT, "ejemplos"))
    check("h7/cwd-relativo", r.returncode == 0 and b"APR de 0.0002" in r.stdout, f"{r.stderr[:200]!r}")
    r = subprocess.run(TENAXO + ["run", "main.tnax"], capture_output=True, cwd=os.path.join(ROOT, "ejemplos", "finanzas"))
    check("h7/cwd-misma-carpeta", r.returncode == 0 and b"APR de 0.0002" in r.stdout, f"{r.stderr[:200]!r}")
    print(f"h7_modules: {ok - n_ok0} comprobaciones OK")


def _h7_graph_case(rnd, idx, base):
    """Un proyecto aleatorio: n módulos con imports (DAG, y a veces una arista que cierra un ciclo). Devuelve
    (dir, esperado) con esperado = ('out', texto) o ('cycle', None)."""
    n = rnd.randint(2, 11)
    dirs = [""] + [f"d{k}/" for k in range(3)] + ["d0/e/"]
    keys = [f"{rnd.choice(dirs)}m{i}.tnax" for i in range(n)]
    deps = {i: sorted(rnd.sample(range(i + 1, n), rnd.randint(0, min(3, n - i - 1)))) for i in range(n)}
    cyc = rnd.random() < 0.4
    if cyc and n >= 3:
        a = rnd.randrange(0, n - 1)
        b = rnd.randrange(a + 1, n)
        deps[b] = sorted(set(deps[b]) | {a})            # arista hacia atrás: ciclo si b es alcanzable desde a
    top = sorted(rnd.sample(range(n), rnd.randint(1, min(3, n))))
    # alcanzabilidad y detección de ciclos de referencia
    seen, state = set(), {}
    found = [False]

    def dfs(u):
        state[u] = 1
        seen.add(u)
        for v in deps[u]:
            if state.get(v) == 1:
                found[0] = True
            elif v not in state:
                dfs(v)
        state[u] = 2
    for t in top:
        if t not in state:
            dfs(t)
    const = [rnd.randint(1, 99) for _ in range(n)]
    for i in range(n):
        imps = "".join(f'import "{keys[j]}"' + (f" as a{j}" if j % 2 else "") + "\n" for j in deps[i])
        calls = "".join(f" + {'a' + str(j) if j % 2 else 'm' + str(j)}.f(x)" for j in deps[i])
        src = (imps + "struct Punto { v: Int }\nenum Color { Rojo\n Azul(Int) }\n"
               f"fn helper(x: Int) -> Int {{ return x + {const[i]} }}\n"
               f"pub struct P{i} {{ v: Int }}\n"
               f"pub fn f(x: Int) -> Int {{\n  let p = Punto {{ v: helper(x){calls} }}\n  match Azul(p.v) {{\n    Rojo => {{ return 0 }}\n    Azul(k) => {{ return k }}\n  }}\n}}\n")
        _h7_tree(os.path.join(base, str(idx)), {keys[i]: src})
    mimps = "".join(f'import "{keys[j]}"\n' for j in top)
    mcalls = "\n".join(f"  print({'m' + str(j)}.f({k + 2}))" for k, j in enumerate(top))
    mains = mimps + "fn main() {\n" + mcalls + "\n}\n"
    _h7_tree(os.path.join(base, str(idx)), {"main.tnax": mains})
    if found[0]:
        return os.path.join(base, str(idx)), ("cycle", None)
    memo = {}

    def fv(i, x):
        if (i, x) not in memo:
            memo[(i, x)] = x + const[i] + sum(fv(j, x) for j in deps[i])
        return memo[(i, x)]
    return os.path.join(base, str(idx)), ("out", "".join(f"{fv(j, k + 2)}\n" for k, j in enumerate(top)))


def h7_fuzz(n_check=160, n_run=36, n_san=6, seed=707):
    """Grafos de módulos al azar: 0 K90x, ciclos detectados exactamente cuando existen, salida igual a la de referencia."""
    rnd = random.Random(seed)
    base = os.path.join(_TMP_ROOT, "h7fz")
    n_ok0, cycles, outs, ran = ok, 0, 0, 0
    for idx in range(n_check):
        d, (kind, out) = _h7_graph_case(rnd, idx, base)
        r = run(["check", os.path.join(d, "main.tnax"), "--json"], timeout=120)
        try:
            j = json.loads(r.stdout)
        except Exception:
            j = {"raw": r.stdout[:200]}
        if kind == "cycle":
            cycles += 1
            check(f"h7fz/{idx}-ciclo", j.get("code") == "K028" and "->" in j.get("message", ""), str(j)[:300])
            continue
        outs += 1
        check(f"h7fz/{idx}-check", j.get("ok") is True, str(j)[:300])
        if idx % max(1, n_check // n_run) == 0 and j.get("ok"):
            ran += 1
            for san in ([["--sanitize"]] if ran % max(1, n_run // n_san) == 0 else []) + [[]]:
                r = run(["run", os.path.join(d, "main.tnax"), *san], timeout=300)
                check(f"h7fz/{idx}-run{san}", r.returncode == 0 and r.stdout.decode() == out and b"K90" not in r.stderr,
                      f"{r.returncode} {r.stdout[:100]!r} {r.stderr[:200]!r} esperado {out[:100]!r}")
    print(f"h7_fuzz: {n_check} grafos ({outs} DAG, {cycles} con ciclo alcanzable), {ran} ejecutados, {ok - n_ok0} comprobaciones OK")


def h7_path_fuzz(n=400, seed=808):
    """Rutas de import hostiles: nunca se lee nada fuera del proyecto. Un archivo `secreto.tnax` fuera de la raíz (y enlaces
    simbólicos hacia él y hacia una carpeta externa) no debe importarse con ninguna ruta."""
    rnd = random.Random(seed)
    base = os.path.join(_TMP_ROOT, "h7pf")
    outside = _h7_tree(os.path.join(base, "fuera"), {"secreto.tnax": "pub fn s() -> Int { return 99 }\n"})
    root = _h7_tree(os.path.join(base, "proy"), {
        "main.tnax": "fn main() {}\n", "lib/ok.tnax": "pub fn s() -> Int { return 1 }\n",
        "ln.tnax": ("symlink", os.path.join(outside, "secreto.tnax")), "ld": ("symlink", outside),
        "lib/ln2.tnax": ("symlink", "../../fuera/secreto.tnax"), "inner": ("symlink", "lib")})
    frag = ["..", ".", "", "lib", "fuera", "proy", "ld", "ln.tnax", "secreto.tnax", "ok.tnax", "ln2.tnax", "inner", "%2e%2e", "\\\\", "~",
            "/", "\\0", "ñ", " ", "...", "-x", "a" * 80]
    n_ok0, good, bad_path = ok, 0, 0
    for k in range(n):
        parts = [rnd.choice(frag) for _ in range(rnd.randint(1, 5))]
        sep = rnd.choice(["/", "/", "/", "\\\\"])
        path = sep.join(parts)
        if rnd.random() < 0.3:
            path = rnd.choice(["../fuera/", "../", "/root/", "/etc/", outside + "/", "lib/../../fuera/", "ld/", "inner/"]) + rnd.choice(["secreto.tnax", "ok.tnax", "ln2.tnax", "passwd"])
        if rnd.random() < 0.8 and not path.endswith(".tnax"):
            path += ".tnax"
        if rnd.random() < 0.06:
            path = "lib/ok.tnax"
        src = f'import "{path}" as q\nfn main() {{}}\n'
        with open(os.path.join(root, "main.tnax"), "w") as fh:
            fh.write(src)
        r = run(["check", os.path.join(root, "main.tnax"), "--json"], timeout=60)
        try:
            j = json.loads(r.stdout)
        except Exception:
            j = {"raw": r.stdout[:200]}
        legit = path == "lib/ok.tnax"
        if j.get("ok"):
            good += 1
            check(f"h7pf/{k}", legit, f"importó {path!r}: {j}")
        else:
            bad_path += 1
            check(f"h7pf/{k}", j.get("code") in ("K026", "K027", "K002", "K014", "K015", "K001") and r.returncode == 1 and "K90" not in str(j), f"{path!r}: {j}")
    print(f"h7_path_fuzz: {n} rutas, {good} válidas, {bad_path} rechazadas, {ok - n_ok0} comprobaciones OK")


def h7_minor():
    """Menores de r2: m-a (gcc con LC_ALL=C: un gcc que traduce su mensaje no rompe el reintento), m-b (memmem directo en normal),
    o-4 (diferencia segura de tiempo en cli_args)."""
    base = os.path.join(_TMP_ROOT, "h7m")
    os.makedirs(base, exist_ok=True)
    real = shutil.which("gcc")
    fake = os.path.join(base, "bin")
    os.makedirs(fake, exist_ok=True)
    log = os.path.join(base, "gcc.log")
    with open(os.path.join(fake, "gcc"), "w") as fh:
        fh.write(f"""#!/bin/sh
# gcc simulado antiguo: no conoce -Wno-error=dangling-pointer ni -Wno-error=use-after-free; traduce el mensaje si LC_ALL no es C
echo "LC_ALL=$LC_ALL LANG=$LANG LANGUAGE=$LANGUAGE" >> {log}
for a in "$@"; do
  case "$a" in
    -Wno-error=dangling-pointer|-Wno-error=use-after-free)
      w="${{a#-Wno-error=}}"
      if [ "$LC_ALL" = "C" ]; then echo "gcc: error: unrecognized command-line option '-Wno-error=$w'; did you mean '-Wno-error'?" >&2
      else echo "gcc: error: «-Wno-error=$w»: no hay ninguna opción «-W$w»" >&2; fi
      exit 1;;
  esac
done
exec {real} "$@"
""")
    os.chmod(os.path.join(fake, "gcc"), 0o755)
    hola = os.path.join(ROOT, "ejemplos", "hola.tnax")
    env = dict(os.environ, PATH=fake + ":" + os.environ["PATH"], LANG="es_ES.UTF-8", LC_ALL="es_ES.UTF-8", LANGUAGE="es", LC_MESSAGES="es_ES.UTF-8")
    r = subprocess.run(TENAXO + ["run", hola], capture_output=True, env=env, timeout=300)
    calls = open(log).read().splitlines()
    check("h7m/m-a-gcc-traducido", r.returncode == 0 and r.stdout == b"Hola, soy Tenaxo\n" and len(calls) == 3
          and all(c.startswith("LC_ALL=C LANG=C LANGUAGE=") and c.endswith("LANGUAGE=") for c in calls),
          f"{r.returncode} {r.stdout!r} {r.stderr[:300]!r} {calls}")
    # sin la corrección (control): el mismo gcc con LC_ALL distinto de C daría K901: lo comprobamos llamando al envoltorio directamente
    r2 = subprocess.run([os.path.join(fake, "gcc"), "-Wno-error=dangling-pointer"], capture_output=True, env=env)
    check("h7m/m-a-control", r2.returncode == 1 and "«-Wno-error=dangling-pointer»".encode() in r2.stderr, str(r2.stderr))
    # m-b: modo normal sin ventanas; --sanitize con ventanas
    p = os.path.join(base, "w.tnax")
    with open(p, "w") as fh:
        fh.write('fn main() {\n  let t = repeat("ab", 5000) + "XYZ" + repeat("ab", 10)\n  print(find(t, "XYZ"), len(split(t, "XYZ")), len(replace(t, "ab", "c")))\n}\n')
    cn = run(["c", p]).stdout.decode()
    check("h7m/m-b-c-normal", "#if defined(__SANITIZE_ADDRESS__) || defined(TENAXO_CHECK_LEAKS)" in cn and "una sola llamada a memmem" in cn, "")
    for san in ([], ["--sanitize"]):
        r = run(["run", p, *san], timeout=300)
        check(f"h7m/m-b-run{san}", r.stdout == b"Some(10000) 2 5013\n", f"{r.stdout!r} {r.stderr[:200]!r}")
    # o-4: sin reloj, o con reloj, nunca «tiempo: -N ms»
    ca = os.path.join(ROOT, "ejemplos", "cli_args.tnax")
    check("h7m/o-4-fuente", "t1 >= t0" in open(ca).read(), "")


# ---------------------------------------------------------------- H7 fix1 (árbitro r1: B1, B2, M1, m1)
def _h7_names(d):
    return {k: d.get(k) for k in ("ok", "code", "message")}


def h7_fix1():
    base = os.path.join(_TMP_ROOT, "h7f1")
    n_ok0 = ok

    def proj(name, files):
        return _h7_tree(os.path.join(base, name), files)

    def err(name, files, code, text=None, main="main.tnax"):
        b = proj(name, files)
        d = _h7_check(b, main)
        good = d.get("code") == code and d["rc"] == 1 and "K90" not in str(d)
        if text is not None:
            good = good and text in (d.get("message", "") + d.get("hint", ""))
        check(f"h7f1/{name}", good, f"esperado {code} {text!r}, obtenido {d}")
        return d

    def out(name, files, expect, main="main.tnax"):
        b = proj(name, files)
        r = run(["run", os.path.join(b, main)], timeout=120)
        check(f"h7f1/{name}", r.returncode == 0 and r.stdout.decode() == expect, f"{r.returncode} {r.stdout!r} {r.stderr[:300]!r}")

    # ---- B1: las declaraciones salen del parser, no de un escáner de líneas
    err("s1-privado-misma-linea", {"lib.tnax": "pub fn f() -> Int { return 1 } fn secret() -> Int { return 42 }\n",
        "main.tnax": 'import "lib.tnax"\nfn main() {\n    print(lib.f())\n    print(secret())\n}\n'}, "K043")
    err("s1-privado-calificado", {"lib.tnax": "pub fn f() -> Int { return 1 } fn secret() -> Int { return 42 }\n",
        "main.tnax": 'import "lib.tnax"\nfn main() {\n    print(lib.secret())\n}\n'}, "K078")
    err("s1c3-modulo-ve-principal", {"m.tnax": "pub fn g() -> Int { return helper() }\n",
        "main.tnax": 'import "m.tnax"\nfn main() { print(m.g()) } fn helper() -> Int { return 7 }\n'}, "K043")
    out("s1c2-privadas-iguales", {"m1.tnax": "pub fn a() -> Int { return dup() } fn dup() -> Int { return 1 }\n",
        "m2.tnax": "pub fn b() -> Int { return dup() } fn dup() -> Int { return 3 }\n",
        "main.tnax": 'import "m1.tnax"\nimport "m2.tnax"\nfn main() { print(m1.a() + m2.b()) }\n'}, "4\n")
    err("s1c4-main-en-modulo", {"m.tnax": "pub fn a() -> Int { return 1 } fn main() { }\n",
        "main.tnax": 'import "m.tnax"\nfn main() { print(m.a()) }\n'}, "K085")
    err("s1c5-struct-misma-linea", {"m.tnax": "pub fn a() -> Int { return 1 } struct Hidden { v: Int } enum Col { Red, Green }\n",
        "main.tnax": 'import "m.tnax"\nfn g(h: Hidden) -> Int { return 1 }\nfn main() {\n    print(m.a())\n}\n'}, "K004")
    err("s1c5-variante-misma-linea", {"m.tnax": "pub fn a() -> Int { return 1 } enum Col { Red, Green }\n",
        "main.tnax": 'import "m.tnax"\nfn main() { print(Red) }\n'}, "K020")
    err("s2-enum-sin-comas", {"m.tnax": "pub enum E { A B }\n",
        "main.tnax": 'import "m.tnax"\nfn main() { print(B) }\n'}, "K020")
    out("s2-enum-sin-comas-ok", {"m.tnax": "pub enum E { A B(Int) }\npub fn mk() -> E { return B(3) }\n",
        "main.tnax": 'import "m.tnax"\nfn main() { print(m.mk(), m.A) }\n'}, "B(3) A\n")
    err("s3-import-tras-llave-ruta", {"m.tnax": "pub fn f() -> Int { return 1 }\n",
        "main.tnax": 'fn main() { print(1) } import "../../etc/passwd"\n'}, "K026")
    out("s3-import-tras-llave-ok", {"m.tnax": "pub fn f() -> Int { return 5 }\n",
        "main.tnax": 'fn main() { print(m.f()) } import "m.tnax"\n'}, "5\n")
    err("s3-import-tras-llave-modulo", {"m.tnax": 'pub fn f() -> Int { return 1 } import "../x.tnax"\n',
        "main.tnax": 'import "m.tnax"\nfn main() { print(m.f()) }\n'}, "K026")
    err("s3-import-en-medio-ciclo", {"a.tnax": 'pub fn f() -> Int { return 1 } import "a.tnax"\n',
        "main.tnax": 'import "a.tnax"\nfn main() { print(a.f()) }\n'}, "K028")
    err("s3-import-y-decl-misma-linea", {"m.tnax": "pub fn f() -> Int { return 1 }\n",
        "main.tnax": 'import "m.tnax" fn main() { }\n'}, "K006")
    err("s3-use-io-tras-llave", {"m.tnax": "pub fn f() -> Int { return 1 }\n",
        "main.tnax": 'import "m.tnax"\nfn main(ctx: Ctx) { print(m.f()) } use io\n'}, "K084") if False else None
    out("use-io-misma-linea-que-llave", {"main.tnax": 'fn main(ctx: Ctx) { } use io\n'}, "")
    # variante igual que un campo/variable en otro módulo + enum anidado en la misma línea
    out("dos-decl-por-linea-ok", {"m.tnax": "pub struct P { v: Int } pub fn mk(n: Int) -> P { return P { v: n } } pub fn getv(p: P) -> Int { return p.v }\n",
        "main.tnax": 'import "m.tnax"\nstruct P { w: Int } fn main() { let a = P { w: 1 }\n let b = m.mk(2)\n print(a.w + m.getv(b)) }\n'}, "3\n")

    # ---- B2: nada de texto del usuario sin escapar en el C
    ok_src = 'import "m.tnax"\nfn main() {\n    print(m.g())\n    print(10 / (m.g() - 5))\n}\n'
    hostile = ['a"b.tnax', 'back\\slash.tnax', 'trig??=.tnax', 'nl\nine.tnax', "q'uote.tnax", "pct%s%n.tnax", "ñandú.tnax", "*_x_*.tnax",
               "__x.tnax", "e\\\n.tnax", "??_.tnax", "t\tab.tnax", "dol$(id).tnax", "bt`id`.tnax", "br{}.tnax", " sp .tnax"]
    for i, nm in enumerate(hostile):
        b = proj(f"inj{i}", {"m.tnax": "pub fn g() -> Int { return 5 }\n", nm: ok_src})
        r = run(["run", os.path.join(b, nm)], timeout=120)
        check(f"h7f1/inj-{i}", r.returncode == 70 and r.stdout.decode() == "5\n" and b"K90" not in r.stderr
              and r.stderr.decode() == "tenaxo: error en línea 4: división por cero\n", f"{nm!r} {r.returncode} {r.stdout!r} {r.stderr[:200]!r}")
        c = run(["c", os.path.join(b, nm)])
        check(f"h7f1/inj-c-{i}", c.returncode == 0 and nm.encode() not in c.stdout and b"K_MODFILES" in c.stdout, f"{nm!r}")
    # no UTF-8 y NUL imposible en nombres de archivo; sí bytes sueltos
    bd = os.path.join(base, "injb")
    os.makedirs(bd, exist_ok=True)
    with open(os.path.join(bd, "m.tnax"), "w") as fh:
        fh.write("pub fn g() -> Int { return 5 }\n")
    with open(os.path.join(os.fsencode(bd), b"bad\xff\xfe\x80.tnax"), "w") as fh:
        fh.write(ok_src)
    r = run(["run", os.path.join(os.fsencode(bd).decode("utf-8", "surrogateescape"), "bad\udcff\udcfe\udc80.tnax")], timeout=120)
    check("h7f1/inj-no-utf8", r.returncode == 70 and r.stdout == b"5\n" and b"K90" not in r.stderr, f"{r.returncode} {r.stdout!r} {r.stderr[:200]!r}")
    # error de compilación con el nombre hostil: el mensaje lo cita (stderr/JSON), el C no existe
    b = proj("inj-err", {"m.tnax": "pub fn g() -> Int { return 5 }\n", 'x"\\y.tnax': 'import "m.tnax"\nfn main() { print(m.zz()) }\n'})
    d = _h7_check(b, 'x"\\y.tnax')
    check("h7f1/inj-err", d.get("code") == "K077" and d["file"].endswith('x"\\y.tnax'), str(d))
    # el escapador único: un texto del programa con todo lo hostil sale igual
    out("texto-hostil", {"main.tnax": 'fn main() {\n    print("a\\"b\\\\c ??= ??/ %s %n */ /* \\n x")\n}\n'}, 'a"b\\c ??= ??/ %s %n */ /* \n x\n')

    # ---- M1: enlace duro, dispositivos, citas
    outside = proj("hl-fuera", {"shadow": "SECRETTOKEN_abc123 root:$6$SALT api_key = \"sk-zzz\"\n"})
    pj = proj("hl", {"main.tnax": 'import "x.tnax"\nfn main() { print(1) }\n'})
    os.link(os.path.join(outside, "shadow"), os.path.join(pj, "x.tnax"))
    d = _h7_check(pj)
    check("h7f1/enlace-duro", d.get("code") == "K027" and "SECRET" not in str(d) and "sk-zzz" not in str(d) and "enlace duro" in d.get("message", ""), str(d))
    for opt in ([], ["--json"]):
        r = run(["run", os.path.join(pj, "main.tnax"), *opt])
        check(f"h7f1/enlace-duro-run{opt}", r.returncode == 1 and b"SECRET" not in r.stderr + r.stdout and b"K027" in r.stderr + r.stdout, f"{r.stderr[:200]!r}")
    # un módulo con enlace duro DENTRO del proyecto tampoco (dos nombres)
    pj2 = proj("hl-int", {"main.tnax": 'import "x.tnax"\nfn main() { print(x.f()) }\n', "x.tnax": "pub fn f() -> Int { return 1 }\n"})
    os.link(os.path.join(pj2, "x.tnax"), os.path.join(pj2, "y.tnax"))
    d = _h7_check(pj2)
    check("h7f1/enlace-duro-interno", d.get("code") == "K027", str(d))
    # dispositivos: se rechazan sin abrirlos
    pj3 = proj("dev", {"main.tnax": 'import "n.tnax"\nfn main() { print(1) }\n'})
    made = False
    for devnode, mode in (("n.tnax", (1, 3)),):
        try:
            os.mknod(os.path.join(pj3, devnode), 0o666 | __import__("stat").S_IFCHR, os.makedev(*mode))
            made = True
        except OSError:
            pass
    if made:
        d = _h7_check(pj3)
        check("h7f1/dispositivo", d.get("code") == "K027" and "regular" in d.get("message", ""), str(d))
    pj4 = proj("fifo", {"main.tnax": 'import "n.tnax"\nfn main() { print(1) }\n', "n.tnax": ("fifo",)})
    d = _h7_check(pj4)
    check("h7f1/fifo", d.get("code") == "K027" and "regular" in d.get("message", ""), str(d))
    # citas: un token largo de un módulo no se copia entero en el mensaje
    big = "A" * 300
    d = err("cita-larga", {"m.tnax": f"pub fn f() -> Int {{ return 1 }}\n{big}\n", "main.tnax": 'import "m.tnax"\nfn main() { print(m.f()) }\n'}, "K002")
    check("h7f1/cita-recortada", big not in d.get("message", "") and "AAAA" in d.get("message", "") and len(d.get("message", "")) < 200, d.get("message", "")[:200])
    d = _h7_check(proj("cita-main", {"main.tnax": f"fn main() {{ }}\n{big}\n"}))
    check("h7f1/cita-principal-intacta", big in d.get("message", ""), d.get("message", "")[:80])

    # ---- m1: la cota de la cadena es el camino más largo
    files = {}
    for i in range(1, 30):
        files[f"d{i}.tnax"] = (f'import "d{i + 1}.tnax"\n' if i < 29 else "") + f"pub fn f() -> Int {{ return {'d' + str(i + 1) + '.f()' if i < 29 else '1'} }}\n"
    files["D.tnax"] = 'import "d1.tnax"\npub fn f() -> Int { return d1.f() }\n'
    for i in range(1, 30):
        files[f"e{i}.tnax"] = (f'import "e{i + 1}.tnax"\n' if i < 29 else 'import "D.tnax"\n') + f"pub fn f() -> Int {{ return {'e' + str(i + 1) + '.f()' if i < 29 else 'D.f()'} }}\n"
    files["main.tnax"] = 'import "D.tnax"\nimport "e1.tnax"\nfn main() { print(D.f(), e1.f()) }\n'
    d = err("m1-diamante-60", files, "K029", "demasiado larga")
    check("h7f1/m1-cadena-completa", "e29.tnax" in d.get("message", "") and "d29.tnax" in d.get("message", ""), d.get("message", "")[-200:])
    files2 = dict(files)
    del files2["e29.tnax"]
    files2["e28.tnax"] = 'import "D.tnax"\npub fn f() -> Int { return D.f() }\n'     # camino main,e1..e28,D,d1..d29 = 59 > 32 igualmente
    err("m1-diamante-59", files2, "K029")
    # justo en el límite por el camino largo: main + e1..e? + D(+d1..)? -> 32 módulos sí
    files3 = {"main.tnax": 'import "D.tnax"\nimport "e1.tnax"\nfn main() { print(D.f(), e1.f()) }\n'}
    # D -> d1..d15 (16 módulos con D); e1..e14 -> D: cadena main,e1..e14,D,d1..d15 = 31 módulos
    for i in range(1, 16):
        files3[f"d{i}.tnax"] = (f'import "d{i + 1}.tnax"\n' if i < 15 else "") + f"pub fn f() -> Int {{ return {'d' + str(i + 1) + '.f()' if i < 15 else '1'} }}\n"
    files3["D.tnax"] = 'import "d1.tnax"\npub fn f() -> Int { return d1.f() }\n'
    for i in range(1, 15):
        files3[f"e{i}.tnax"] = (f'import "e{i + 1}.tnax"\n' if i < 14 else 'import "D.tnax"\n') + f"pub fn f() -> Int {{ return {'e' + str(i + 1) + '.f()' if i < 14 else 'D.f()'} }}\n"
    out("m1-diamante-31-ok", files3, "1 1\n")
    files3["e14.tnax"] = 'import "e15.tnax"\npub fn f() -> Int { return e15.f() }\n'
    files3["e15.tnax"] = 'import "e16.tnax"\npub fn f() -> Int { return e16.f() }\n'
    files3["e16.tnax"] = 'import "D.tnax"\npub fn f() -> Int { return D.f() }\n'
    err("m1-diamante-34", files3, "K029", "demasiado larga")

    # ---- observaciones
    err("o5-k065-modulo", {"m.tnax": "pub enum E {\n    A\n    B\n}\npub fn f() -> Int { return 1 }\npub fn mk() -> E { return A }\n",
        "main.tnax": 'import "m.tnax"\nfn main() {\n    match m.mk() {\n        m.f => { }\n    }\n}\n'}, "K065", "del módulo m.tnax) es una función")
    r = run(["--help"])
    hp = (r.stdout + r.stderr).decode()
    check("h7f1/ayuda-h1-h8", "H1-H8" in hp and "H1-H6" not in hp and "H1-H7)" not in hp, hp[:200])
    sp = open(os.path.join(ROOT, "SPEC.md")).read()
    check("h7f1/spec-estado", "H1–H7" in sp and "H7–H8" not in sp, sp[:600])
    fin = open(os.path.join(ROOT, "ejemplos", "finanzas", "main.tnax")).read()
    check("h7f1/finanzas-comentario", "Misma salida que ejemplos/funding.tnax" not in fin, "")
    print(f"h7_fix1: {ok - n_ok0} comprobaciones OK")


def _h7_gen_module(rnd, i, n, deps, pubs, style):
    """Trozos (texto) de un módulo: devuelve (imports, chunks). Los nombres se repiten en todos los módulos a propósito."""
    c = rnd.randint(1, 50)
    chunks = []
    pub = lambda k: "pub " if pubs[k] else ""
    chunks.append(f"{pub('struct')}struct Punto {{ v: Int }}")
    seps = {0: "\n    ", 1: ", ", 2: " ", 3: ",\n    ", 4: "\t"}
    sp = seps[style["enum"]]
    chunks.append(f"{pub('enum')}enum Color {{ Rojo{sp}Azul(Int){sp}Verde }}")
    chunks.append(f"fn helper(x: Int) -> Int {{ return x + {c} }}")
    calls = "".join(f" + a{j}.f(x)" for j in deps)
    chunks.append(f"pub fn f(x: Int) -> Int {{\n    let p = Punto {{ v: helper(x){calls} }}\n    match Azul(p.v) {{\n        Rojo => {{ return 0 }}\n        Azul(k) => {{ return k }}\n        Verde => {{ return 1 }}\n    }}\n}}")
    imps = [f'import "m{j}.tnax" as a{j}' for j in deps]
    return imps, chunks, c


def _h7_layout(rnd, imps, chunks, mode):
    """mode 'canon': imports primero, un trozo por línea. Otro: separadores al azar, imports en cualquier hueco."""
    if mode == "canon":
        return "".join(i + "\n" for i in imps) + "\n".join(chunks) + "\n"
    seps = ["\n", " ", "  ", "\t", "\n\n", " // c\n", "\n// c\n", "   /* no */\n"] if False else ["\n", " ", "  ", "\t", "\n\n", " // c\n", "\n// c\n"]
    parts = list(chunks)
    slots = [("c", c) for c in parts]
    for im in imps:
        slots.insert(rnd.randint(0, len(slots)), ("i", im))
    out = ""
    for k, (kind, text) in enumerate(slots):
        out += text
        out += "\n" if kind == "i" else (rnd.choice(seps) if k + 1 < len(slots) and slots[k + 1][0] == "c" else rnd.choice(seps))
        if kind == "i" and rnd.random() < 0.3:
            out += rnd.choice(["", "\n", "  "])
    return out if out.endswith("\n") else out + "\n"


def h7_reformat_fuzz(n=120, seed=313):
    """Mismo programa multi-módulo con otro formato (varias declaraciones por línea, enums sin comas, imports en cualquier
    hueco, comentarios, espacios): mismo resultado (ok / código / mensaje) que el formato canónico. Con errores inyectados."""
    rnd = random.Random(seed)
    base = os.path.join(_TMP_ROOT, "h7rf")
    n_ok0, errs, oks, ran, hist = ok, 0, 0, 0, {}
    kinds = [None, None, None, None, None, None, "priv_fn", "bare_fn", "dup", "badimp", "main_in_mod", "privtype", "bare_variant", "bare_struct", "priv_struct", "priv_variant", "cycle"]
    for idx in range(n):
        k_mod = rnd.randint(2, 6)
        deps = {i: sorted(rnd.sample(range(i + 1, k_mod), rnd.randint(0, min(2, k_mod - i - 1)))) for i in range(k_mod)}
        top = sorted(rnd.sample(range(k_mod), rnd.randint(1, min(2, k_mod))))
        kind = rnd.choice(kinds)
        pubs = [{"struct": rnd.random() < 0.6, "enum": rnd.random() < 0.6} for _ in range(k_mod)]
        bad = rnd.randrange(k_mod)
        style = [{"enum": rnd.randrange(5)} for _ in range(k_mod)]
        gen = [_h7_gen_module(rnd, i, k_mod, deps[i], pubs[i], style[i]) for i in range(k_mod)]
        mimps = [f'import "m{j}.tnax" as a{j}' for j in top]
        mchunks = ["fn main() {\n" + "\n".join(f"    print(a{j}.f({q + 2}))" for q, j in enumerate(top)) + "\n}"]
        extra_mod = {i: [] for i in range(k_mod)}
        extra_imp = {i: [] for i in range(k_mod)}
        # inyección de un único error
        t = top[0]
        if kind == "priv_fn":
            mchunks.insert(0, "fn zz() -> Int { return a%d.helper(1) }" % t)
        elif kind == "bare_fn":
            mchunks.insert(0, "fn zz() -> Int { return helper(1) }")
        elif kind == "dup":
            extra_mod[bad].append("fn helper(x: Int) -> Int { return x }")
        elif kind == "badimp":
            extra_imp[bad].append(rnd.choice(['import "../etc/passwd"', 'import "/etc/passwd.tnax"', 'import "a//b.tnax"', 'import "x.txt"']))
        elif kind == "main_in_mod":
            extra_mod[bad].append("fn main() { }")
        elif kind == "privtype":
            extra_mod[t].append("pub fn leak() -> Hidden { return Hidden { v: 1 } }")
            extra_mod[t].append("struct Hidden { v: Int }")
        elif kind == "bare_variant":
            mchunks.insert(0, "fn zz() -> Int {\n    let c = Rojo\n    return 1\n}")
        elif kind == "bare_struct":
            mchunks.insert(0, "fn zz(p: Punto) -> Int { return 1 }")
        elif kind == "priv_struct":
            pubs[t]["struct"] = False
            gen[t] = _h7_gen_module(rnd, t, k_mod, deps[t], pubs[t], style[t])
            mchunks.insert(0, "fn zz() -> Int { let p = a%d.Punto { v: 1 }\n return p.v }" % t)
        elif kind == "priv_variant":
            pubs[t]["enum"] = False
            gen[t] = _h7_gen_module(rnd, t, k_mod, deps[t], pubs[t], style[t])
            mchunks.insert(0, "fn zz() -> Int { match a%d.Rojo { a%d.Rojo => { return 1 }\n a%d.Azul(k) => { return k }\n a%d.Verde => { return 2 } } }" % (t, t, t, t))
        elif kind == "cycle":
            extra_imp[t].append(f'import "m{t}.tnax" as self_')
        # (un módulo no alcanzable no se analiza: la inyección puede quedar fuera del grafo y dar OK en todos los formatos)
        results = []
        for mode in ("canon", "mix1", "mix2"):
            d = os.path.join(base, f"{idx}-{mode}")
            shutil.rmtree(d, True)
            files = {}
            for i in range(k_mod):
                imps, chunks, c = gen[i]
                files[f"m{i}.tnax"] = _h7_layout(rnd if mode != "canon" else rnd, imps + extra_imp[i], chunks + extra_mod[i], mode)
            files["main.tnax"] = _h7_layout(rnd, mimps, mchunks, mode)
            _h7_tree(d, files)
            r = run(["check", os.path.join(d, "main.tnax"), "--json"], timeout=120)
            try:
                j = json.loads(r.stdout)
            except Exception:
                j = {"raw": r.stdout[:200] + r.stderr[:200]}
            j["file"] = os.path.basename(j.get("file", "")) if "code" in j else None
            results.append((mode, j, d))
        base_j = results[0][1]
        hist[(kind, base_j.get("code") or "OK")] = hist.get((kind, base_j.get("code") or "OK"), 0) + 1
        if kind is None:
            check(f"h7rf/{idx}-canonico-valido", base_j.get("ok") is True, str(base_j)[:300])
        if base_j.get("ok"):
            oks += 1
        else:
            errs += 1
        for mode, j, d in results[1:]:
            same = (j.get("ok"), j.get("code"), j.get("message"), j.get("file")) == (base_j.get("ok"), base_j.get("code"), base_j.get("message"), base_j.get("file"))
            check(f"h7rf/{idx}-{kind}-{mode}", same and "K90" not in str(j) and "raw" not in j, f"canónico {base_j} / {mode} {j}")
        if base_j.get("ok") and idx % 6 == 0:
            ran += 1
            outs = []
            for mode, j, d in results:
                r = run(["run", os.path.join(d, "main.tnax")], timeout=120)
                outs.append((r.returncode, r.stdout))
            check(f"h7rf/{idx}-run", len(set(outs)) == 1 and outs[0][0] == 0, str(outs)[:300])
    print(f"h7_reformat_fuzz: {n} programas × 3 formatos, {oks} OK / {errs} con error (mismo diagnóstico en los 3), {ran} ejecutados, {ok - n_ok0} comprobaciones OK")
    print("  (kind, código del canónico): " + ", ".join(f"{k}:{c}={v}" for (k, c), v in sorted(hist.items(), key=str)))


def h7_hostile_names_fuzz(n=60, seed=424):
    """Nombres de archivo hostiles para el principal (y un módulo en una subcarpeta con nombre hostil: K026, nunca K90x)."""
    rnd = random.Random(seed)
    base = os.path.join(_TMP_ROOT, "h7hn")
    alpha = ['"', "\\", "?", "=", "/*", "*/", "//", "%", "$", "`", "'", ";", "{", "}", "#", " ", "\t", "\n", "\r", "(", ")", "<", ">", "|", "&", "!", "~", "ñ", "é", "日", "\udcff", "\udc80", "a", "b", "_", "-", ".", "??/", "??=", "\\\n", "%s", "%n", "\x01", "\x7f"]
    ok_src = 'import "m.tnax"\nfn main() {\n    print(m.g())\n    print(10 / (m.g() - 5))\n}\n'
    n_ok0, k90 = ok, 0
    for idx in range(n):
        nm = "".join(rnd.choice(alpha) for _ in range(rnd.randint(1, 12)))
        if rnd.random() < 0.7:
            nm += ".tnax"
        nm = nm.replace("/", "_") if "/" in nm.replace("/*", "").replace("*/", "").replace("//", "") else nm.replace("/", "_")
        nm = nm.replace("\0", "")
        d = os.path.join(base, str(idx))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "m.tnax"), "w") as fh:
            fh.write("pub fn g() -> Int { return 5 }\n")
        try:
            with open(os.path.join(os.fsencode(d), os.fsencode(nm)), "w") as fh:
                fh.write(ok_src)
        except OSError:
            continue
        r = run(["run", os.path.join(d, nm)], timeout=120)
        good = r.returncode == 70 and r.stdout == b"5\n" and b"K90" not in r.stderr
        if b"K90" in r.stderr:
            k90 += 1
        check(f"h7hn/{idx}", good, f"{nm!r} {r.returncode} {r.stdout!r} {r.stderr[:200]!r}")
        # un módulo con un nombre hostil en la ruta del import: K026/K027, nunca K90x
        bad_imp = "x" + "".join(rnd.choice(alpha) for _ in range(rnd.randint(1, 6))) + ".tnax"
        src2 = 'import "' + bad_imp.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "") + '"\nfn main() { }\n'
        with open(os.path.join(d, "main2.tnax"), "w", errors="surrogateescape") as fh:
            fh.write(src2.encode("utf-8", "surrogateescape").decode("utf-8", "replace"))
        r = run(["check", os.path.join(d, "main2.tnax"), "--json"], timeout=60)
        check(f"h7hn/{idx}-import", r.returncode == 1 and b"K90" not in r.stdout + r.stderr and b"Traceback" not in r.stderr, f"{bad_imp!r} {r.stdout[:200]!r}")
    print(f"h7_hostile_names_fuzz: {n} nombres, {k90} K90x, {ok - n_ok0} comprobaciones OK")


# ---------------------------------------------------------------- H8: herramientas (fmt, test, sugerencias) y menores de H7-r2
H8_SAMPLE = '''// cabecera del archivo
import "util.tnax" as u
struct P { x: Int, y: Int }   // punto
enum Shape { Circle(Dec)
   Sq(Dec, Dec), Nada }
pure fn add(a: Int, b: Int) -> Int { return a+b }
fn main() {
  let p = P{x:1,y:  2}
  var s = "a\\(p.x + (1 - 2))"
  if p.x == 1 { print("x") } else if p.y > 2 { print("y") }
  // antes del else
  else { print("z") }
  // antes de let
  let f = fn(x: Int) -> Int { return x * 2 }  // final
  let g = [1,2,
    3]
  let xs = map(g, fn(x: Int) -> Int {
     return x+1 // inc
  })

  match Circle(1.0) {
    Circle(r) => { print(r) }
    Sq(a, b) => { print(a) }
    Nada => {}
  }
  for i in 0..3 { print(i) }
  while s != "" { s = "" }
  print(u.id(1), -(1+2), not (true and false), "\\(map(g, fn(x: Int) -> Int { return x }))")
  // al final del bloque
}
// al final del archivo
'''


def _h8_fmt(path, *flags):
    return run(["fmt", path, *flags], timeout=120)


def _h8_run_cmp(a, b, extra=(), stdin=b""):
    """Misma salida y código de salida de dos programas (los números de línea de los errores en ejecución se normalizan)."""
    import re as _re
    ra = run(["run", a, *extra], stdin=stdin, timeout=300)
    rb = run(["run", b, *extra], stdin=stdin, timeout=300)
    norm = lambda x: _re.sub(rb"l(?:i|\xc3\xad)nea \d+", b"linea N", x)
    return (ra.returncode == rb.returncode and ra.stdout == rb.stdout and norm(ra.stderr) == norm(rb.stderr)), ra, rb


def h8_minor():
    """Menores de H7-r2: m1 (O_PATH + /proc/self/fd: FIFO y dispositivo nunca se abren), m2 (--json con ruta no UTF-8), m3 (recorte)."""
    base = os.path.join(_TMP_ROOT, "h8m")
    # m1: una FIFO como módulo: K027 y NADIE la abre (un escritor O_NONBLOCK solo entra si hay un lector)
    d = _h7_tree(os.path.join(base, "fifo"), {"main.tnax": 'import "lib/alt.tnax"\nfn main() { }\n', "lib/alt.tnax": ("fifo",)})
    import threading
    stop, opened = [False], [0]
    fifo = os.path.join(d, "lib", "alt.tnax")

    def writer():
        while not stop[0]:
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                opened[0] += 1
                os.close(fd)
            except OSError:
                pass
    th = threading.Thread(target=writer)
    th.start()
    codes = []
    for _ in range(25):
        codes.append(_h7_check(d).get("code"))
    stop[0] = True
    th.join()
    check("h8m/m1-fifo-k027", set(codes) == {"K027"}, str(set(codes)))
    check("h8m/m1-fifo-nunca-abierta", opened[0] == 0, f"un escritor entró {opened[0]} veces: alguien abrió la FIFO")
    # m1: dispositivo
    d = _h7_tree(os.path.join(base, "dev"), {"main.tnax": 'import "lib/alt.tnax"\nfn main() { }\n', "lib": ("dir",)})
    try:
        os.mknod(os.path.join(d, "lib", "alt.tnax"), 0o600 | __import__("stat").S_IFCHR, os.makedev(1, 3))
        j = _h7_check(d)
        check("h8m/m1-dispositivo", j.get("code") == "K027" and "no es un archivo regular" in j.get("message", ""), str(j))
    except (PermissionError, OSError):
        pass
    # m1: enlace simbólico / duro / regular siguen igual
    d = _h7_tree(os.path.join(base, "ok"), {"main.tnax": 'import "m.tnax"\nfn main() { print(m.f()) }\n', "m.tnax": "pub fn f() -> Int { return 4 }\n"})
    r = run(["run", os.path.join(d, "main.tnax")])
    check("h8m/m1-regular", r.stdout == b"4\n", str(r))
    d = _h7_tree(os.path.join(base, "sym"), {"main.tnax": 'import "m.tnax"\nfn main() { }\n', "real.tnax": "pub fn f() -> Int { return 4 }\n", "m.tnax": ("symlink", "real.tnax")})
    check("h8m/m1-symlink", _h7_check(d).get("code") == "K027", "")
    d = _h7_tree(os.path.join(base, "hard"), {"main.tnax": 'import "m.tnax"\nfn main() { }\n', "real.tnax": "pub fn f() -> Int { return 4 }\n"})
    os.link(os.path.join(d, "real.tnax"), os.path.join(d, "m.tnax"))
    check("h8m/m1-enlace-duro", _h7_check(d).get("code") == "K027", "")
    # m2: ruta que no es UTF-8: nunca traza, JSON válido
    nu = os.path.join(os.fsencode(base), b"nu\xff\xfe")
    os.makedirs(nu, exist_ok=True)
    bad = os.path.join(nu, b"e\xff.tnax")
    with open(bad, "wb") as fh:
        fh.write(b"fn main() { let x: Int = \"a\" }\n")
    good = os.path.join(nu, b"g\xff.tnax")
    with open(good, "wb") as fh:
        fh.write(b"fn main() { print(1) }\n")
    for cmd in ("check", "run", "build", "c"):
        extra = ["-o", os.path.join(base, "nu_out")] if cmd == "build" else []
        r = subprocess.run(TENAXO + [cmd, bad, "--json", *extra], capture_output=True, timeout=120)
        try:
            dj = json.loads(r.stdout)
        except Exception:
            dj = {}
        check(f"h8m/m2-json-{cmd}", r.returncode == 1 and b"Traceback" not in r.stderr and dj.get("code") == "K052" and "\\xff" in dj.get("file", ""),
              f"{r.returncode} {r.stdout[:200]!r} {r.stderr[:200]!r}")
    r = subprocess.run(TENAXO + ["check", good, "--json"], capture_output=True, timeout=120)
    check("h8m/m2-check-ok", r.returncode == 0 and b"Traceback" not in r.stderr and json.loads(r.stdout).get("ok") is True, f"{r.stdout!r} {r.stderr[:200]!r}")
    r = subprocess.run(TENAXO + ["check", good], capture_output=True, timeout=120)
    check("h8m/m2-check-ok-texto", r.returncode == 0 and b"Traceback" not in r.stderr, f"{r.stdout!r} {r.stderr[:200]!r}")
    r = subprocess.run(TENAXO + ["fmt", bad, "--json"], capture_output=True, timeout=120)
    check("h8m/m2-fmt", r.returncode == 0 and b"Traceback" not in r.stderr, f"{r.returncode} {r.stdout[:100]!r} {r.stderr[:100]!r}")
    # m3: ningún identificador de más de 40 caracteres en un mensaje de un programa con módulos (tipos incluidos)
    longn = "SECRETXYZ" + "Q" * 230
    d = _h7_tree(os.path.join(base, "clip"), {
        "main.tnax": 'import "m.tnax"\nfn main() {\n    let x: Int = m.make()\n    print(x)\n}\n',
        "m.tnax": f"pub struct {longn} {{ a: Int }}\npub fn make() -> {longn} {{ return {longn} {{ a: 1 }} }}\n"})
    j = _h7_check(d)
    txt = j.get("message", "") + j.get("hint", "")
    import re as _re
    check("h8m/m3-recorte-tipos", j.get("code") == "K052" and not _re.search(r"[A-Za-z0-9_]{41,}", txt) and "SECRETXYZ" in txt, str(j)[:400])
    d = _h7_tree(os.path.join(base, "clip2"), {"main.tnax": 'fn main() {\n    let x: Int = "a"\n    print(' + "z" * 60 + ')\n}\n'})
    r = run(["check", os.path.join(d, "main.tnax"), "--json"])
    check("h8m/m3-un-solo-archivo-igual", json.loads(r.stdout).get("code") == "K052", r.stdout.decode()[:200])
    d = _h7_tree(os.path.join(base, "clip3"), {"main.tnax": "fn main() {\n    print(" + "z" * 60 + ")\n}\n"})
    r = run(["check", os.path.join(d, "main.tnax"), "--json"])
    check("h8m/m3-un-solo-archivo-sin-recorte", ("z" * 60) in json.loads(r.stdout).get("message", ""), r.stdout.decode()[:200])


def h8_fmt():
    base = os.path.join(_TMP_ROOT, "h8f")
    os.makedirs(base, exist_ok=True)
    p = os.path.join(base, "s.tnax")
    with open(p, "w") as fh:
        fh.write(H8_SAMPLE)
    r = _h8_fmt(p)
    out = r.stdout.decode()
    check("h8f/ok", r.returncode == 0 and out.endswith("\n") and "\t" not in out, f"{r.returncode} {r.stderr[:300]!r}")
    q = os.path.join(base, "s2.tnax")
    with open(q, "w") as fh:
        fh.write(out)
    r2 = _h8_fmt(q)
    check("h8f/idempotente", r2.stdout.decode() == out, "fmt(fmt(x)) != fmt(x)")
    import re as _re
    cm = lambda t: sorted(m.group(0).rstrip() for m in _re.finditer(r"//[^\n]*", t))
    check("h8f/comentarios", cm(out) == cm(H8_SAMPLE), f"{cm(out)} {cm(H8_SAMPLE)}")
    check("h8f/forma", "    let p = P { x: 1, y: 2 }\n" in out and "    }\n    // antes del else\n    else {\n" in out
          and "    // antes de let\n" in out and "let f = fn(x: Int) -> Int { return x * 2 }  // final\n" in out, out)
    # --check
    r = _h8_fmt(p, "--check")
    check("h8f/check-sin-formato", r.returncode == 1 and r.stdout == b"" and b"necesita formato" in r.stderr, str(r))
    r = _h8_fmt(q, "--check")
    check("h8f/check-con-formato", r.returncode == 0 and r.stdout == b"", str(r))
    check("h8f/check-no-escribe", open(p).read() == H8_SAMPLE, "")
    r = _h8_fmt(p, "--check", "--write")
    check("h8f/check-y-write", r.returncode == 2, str(r))
    # --write atómico: mismo contenido que stdout, modo conservado, sin temporales, sin tocar si ya está formateado
    w = os.path.join(base, "w.tnax")
    with open(w, "w") as fh:
        fh.write(H8_SAMPLE)
    os.chmod(w, 0o640)
    r = _h8_fmt(w, "--write")
    check("h8f/write", r.returncode == 0 and open(w).read() == out and (os.stat(w).st_mode & 0o777) == 0o640
          and [x for x in os.listdir(base) if ".fmt-" in x] == [], f"{r.returncode} {r.stderr[:200]!r} {os.listdir(base)}")
    ino = os.stat(w).st_ino
    r = _h8_fmt(w, "--write")
    check("h8f/write-sin-cambios", r.returncode == 0 and os.stat(w).st_ino == ino, "")
    # --write no sigue enlaces simbólicos
    tgt = os.path.join(base, "tgt.tnax")
    with open(tgt, "w") as fh:
        fh.write(H8_SAMPLE)
    ln = os.path.join(base, "ln.tnax")
    os.symlink("tgt.tnax", ln)
    r = _h8_fmt(ln, "--write")
    check("h8f/write-symlink", r.returncode != 0 and open(tgt).read() == H8_SAMPLE and os.path.islink(ln), str(r))
    # una FIFO no se abre (no se queda colgado) ni con --write ni sin él
    ff = os.path.join(base, "fifo.tnax")
    os.mkfifo(ff)
    for flags in (["--write"], []):
        try:
            r = _h8_fmt(ff, *flags)
            check(f"h8f/fifo{flags}", r.returncode == 2 and b"no es un archivo regular" in r.stderr, str(r))
        except subprocess.TimeoutExpired:
            check(f"h8f/fifo{flags}", False, "se quedó colgado abriendo la FIFO")
    # entrada inválida: error normal, nada modificado
    inv = os.path.join(base, "inv.tnax")
    src_inv = "fn main() {\n  let x = (1 + \n}\n"
    with open(inv, "w") as fh:
        fh.write(src_inv)
    rc = run(["check", inv, "--json"])
    for flags in ([], ["--write"], ["--check"]):
        r = _h8_fmt(inv, *flags, "--json")
        j = json.loads(r.stdout) if r.stdout.strip() else {}
        check(f"h8f/invalido{flags}", r.returncode == 1 and j.get("code") == json.loads(rc.stdout)["code"] and open(inv).read() == src_inv, str(r))
    # semántica: los ejemplos con el mismo resultado antes y después (normal y --sanitize en el hola)
    ex = os.path.join(ROOT, "ejemplos")
    n_same = 0
    names = [f for f in sorted(os.listdir(ex)) if f.endswith(".tnax") and f not in ("io_csv.tnax",)]
    for f in names:
        src = os.path.join(ex, f)
        dst = os.path.join(base, "e_" + f)
        r = _h8_fmt(src)
        if r.returncode != 0:
            check(f"h8f/ejemplo-{f}", False, r.stderr.decode()[:200])
            continue
        with open(dst, "wb") as fh:
            fh.write(r.stdout)
        flags = EXAMPLE_FLAGS.get(f, [])
        same, ra, rb = _h8_run_cmp(src, dst, flags, stdin=EXPECT.get(f, ("", "", 0))[0].encode())
        idem = _h8_fmt(dst).stdout == r.stdout
        check(f"h8f/ejemplo-{f}", same and idem, f"{ra.returncode} {rb.returncode} {ra.stdout[:80]!r} {rb.stdout[:80]!r} {rb.stderr[:100]!r}")
        n_same += same and idem
    src = os.path.join(ex, "cartera.tnax")
    dst = os.path.join(base, "e_cartera.tnax")
    same, ra, rb = _h8_run_cmp(src, dst, ["--sanitize"])
    check("h8f/ejemplo-sanitize", same, f"{ra.returncode} {rb.returncode} {rb.stderr[:200]!r}")
    # módulos: cada archivo del proyecto se formatea sin tocar `alias.nombre`; mismo resultado
    d = _h7_tree(os.path.join(base, "mods"), {"main.tnax": H7_MAIN, "lib/geo.tnax": H7_GEO, "util.tnax": "pub fn doble(x: Int) -> Int { return x * 2 }\n"})
    d2 = os.path.join(base, "mods2")
    for rel in ("main.tnax", "lib/geo.tnax", "util.tnax"):
        r = _h8_fmt(os.path.join(d, rel))
        os.makedirs(os.path.dirname(os.path.join(d2, rel)), exist_ok=True)
        with open(os.path.join(d2, rel), "wb") as fh:
            fh.write(r.stdout)
        check(f"h8f/modulos-{rel}", r.returncode == 0 and _h8_fmt(os.path.join(d2, rel)).stdout == r.stdout, r.stderr.decode()[:200])
    r = run(["run", os.path.join(d2, "main.tnax")])
    check("h8f/modulos-salida", r.stdout.decode() == H7_MAIN_OUT, str(r))
    check("h8f/modulos-alias", "geo.Punto { x: 3, y: 4 }" in open(os.path.join(d2, "main.tnax")).read()
          and "geo.Cerca =>" in open(os.path.join(d2, "main.tnax")).read(), open(os.path.join(d2, "main.tnax")).read()[:400])
    # contenedores: ancho y comentarios dentro
    wide = "fn main() {\n    let xs = [" + ", ".join(str(1000 + i) for i in range(40)) + "]\n    print(xs)\n}\n"
    w2 = os.path.join(base, "wide.tnax")
    with open(w2, "w") as fh:
        fh.write(wide)
    o1 = _h8_fmt(w2).stdout
    with open(w2, "wb") as fh:
        fh.write(o1)
    check("h8f/ancho", o1.decode().count("\n") > 40 and all(len(x) <= 100 for x in o1.decode().splitlines()) and _h8_fmt(w2).stdout == o1, o1.decode()[:200])
    cm_src = "fn main() {\n    print([\n        1, // uno\n        // antes del dos\n        2,\n    ])\n}\n"
    w3 = os.path.join(base, "cm.tnax")
    with open(w3, "w") as fh:
        fh.write(cm_src)
    o3 = _h8_fmt(w3).stdout.decode()
    check("h8f/comentarios-dentro", o3 == "fn main() {\n    print(\n        [\n            1,  // uno\n            // antes del dos\n            2,\n        ],\n    )\n}\n"
          or ("// uno" in o3 and "// antes del dos" in o3), o3)
    # interpolación con lambda de una línea y paréntesis necesarios
    tr = 'fn main() {\n  let a = 10 - (3 - 2)\n  let b = -(1 + 2) * 3\n  let c = not (1 < 2)\n  let f = (fn(x: Int) -> Int { return x })(3)\n  print("\\(f)", a, b, c)\n}\n'
    w4 = os.path.join(base, "tr.tnax")
    with open(w4, "w") as fh:
        fh.write(tr)
    o4 = _h8_fmt(w4)
    check("h8f/parentesis", o4.returncode == 0 and "10 - (3 - 2)" in o4.stdout.decode() and "-(1 + 2) * 3" in o4.stdout.decode()
          and "not (1 < 2)" in o4.stdout.decode(), o4.stdout.decode() + o4.stderr.decode())
    with open(w4, "wb") as fh:
        fh.write(o4.stdout)
    same, ra, rb = _h8_run_cmp(w4, w4)
    check("h8f/parentesis-ejecuta", ra.returncode == 0 and ra.stdout == b"3 9 -9 false\n", str(ra))
    # regresiones del fuzz: (1) paréntesis redundantes al empezar una instrucción (el `tok` del exprstmt cambia, el programa no);
    # (2) un comentario ANTES de la apertura de un contenedor que se parte no puede quedar dentro de él (la 2.ª pasada lo partiría distinto)
    for nm, src_, want in (("rg1", 'fn main() {\n    rint//x\n("héllo"[0..2])\n}\n', None),
                           ("rg2", 'fn f(a: Int) -> Int { return a }\nfn main() {\n    let x = 1 + // c1\n        f(\n            2 ) + f(1) // c2\n    print(x)\n}\n', "// c1")):
        pp = os.path.join(base, nm + ".tnax")
        with open(pp, "w") as fh:
            fh.write(src_)
        o1 = _h8_fmt(pp)
        with open(pp, "wb") as fh:
            fh.write(o1.stdout)
        o2 = _h8_fmt(pp)
        check(f"h8f/regresion-{nm}", o1.returncode == 0 and o2.stdout == o1.stdout and (want is None or (want in o1.stdout.decode() and "// c2" in o1.stdout.decode())),
              f"{o1.returncode} {o1.stderr[:200]!r} {o1.stdout.decode()!r}")
    # test fn se conserva
    tt = "test fn  uno(){ assert( 1==1 ) }\n"
    w5 = os.path.join(base, "tt.tnax")
    with open(w5, "w") as fh:
        fh.write(tt)
    check("h8f/test-fn", _h8_fmt(w5).stdout == b"test fn uno() {\n    assert(1 == 1)\n}\n", str(_h8_fmt(w5)))
    # opciones desconocidas / repetidas
    r = _h8_fmt(p, "--nope")
    check("h8f/opcion-desconocida", r.returncode == 2, str(r))
    r = run(["fmt", p, "--sanitize"])
    check("h8f/sin-sanitize", r.returncode == 2, str(r))


H8_TESTS = '''fn double(x: Int) -> Int { return x * 2 }

test fn dobla() {
    assert_eq(double(2), 4)
    assert(double(1) == 2)
}

test fn falla() {
    assert_eq(double(2), 5)
}

test fn panico() {
    let z = 0
    print(1 / z)
}

test fn texto() {
    assert_eq("a" + "b", "ab")
    assert_eq("a", "b")
}

fn main() { print("programa") }
'''


def h8_test():
    base = os.path.join(_TMP_ROOT, "h8t")
    os.makedirs(base, exist_ok=True)
    p = os.path.join(base, "t.tnax")
    with open(p, "w") as fh:
        fh.write(H8_TESTS)
    r = run(["test", p], timeout=300)
    o = r.stdout.decode()
    check("h8t/resumen", r.returncode == 1 and o.rstrip().endswith("1 pasados, 3 fallados"), o + r.stderr.decode())
    check("h8t/linea-y-valores", f"{p}:9: assert_eq(double(2), 5): izquierda: 4  derecha: 5" in o
          and f'{p}:19: assert_eq("a", "b"): izquierda: "a"  derecha: "b"' in o, o)
    check("h8t/panico-aislado", "PÁNICO  panico" in o and "división por cero" in o and "ok      dobla" in o, o)
    # run ignora los test fn; check los comprueba
    r = run(["run", p])
    check("h8t/run-ignora", r.stdout == b"programa\n" and r.returncode == 0, str(r))
    bad = os.path.join(base, "bad.tnax")
    with open(bad, "w") as fh:
        fh.write('fn main() { print(1) }\ntest fn x() { let a: Int = "t" }\n')
    check("h8t/run-ignora-tipos", run(["run", bad]).stdout == b"1\n", "")
    j = json.loads(run(["check", bad, "--json"]).stdout)
    check("h8t/check-comprueba", j.get("code") == "K052", str(j))
    r = run(["test", bad, "--json"])
    check("h8t/test-comprueba", r.returncode == 1 and json.loads(r.stdout).get("code") == "K052", str(r))
    # todos pasan: código 0
    ok_ = os.path.join(base, "ok.tnax")
    with open(ok_, "w") as fh:
        fh.write("test fn a() { assert(true) }\ntest fn b() { assert_eq(1 + 1, 2)\n assert_eq(1.5, 1.5)\n assert_eq(true, true) }\n")
    r = run(["test", ok_])
    check("h8t/todos-pasan", r.returncode == 0 and r.stdout.decode().rstrip().endswith("2 pasados, 0 fallados"), str(r))
    r = run(["test", ok_, "--sanitize"], timeout=300)
    check("h8t/sanitize", r.returncode == 0 and r.stdout.decode().rstrip().endswith("2 pasados, 0 fallados"), str(r))
    r = run(["test", ok_, "--filter=b"])
    check("h8t/filter", r.returncode == 0 and r.stdout.decode().rstrip().endswith("1 pasados, 0 fallados") and "ok      b" in r.stdout.decode(), str(r))
    # sin main; contextual: `test` sigue valiendo como nombre
    ctx = os.path.join(base, "ctxual.tnax")
    with open(ctx, "w") as fh:
        fh.write('fn test(x: Int) -> Int { return x + 1 }\nfn main() {\n    let assert = 3\n    var test2 = test(assert)\n    print(test2)\n}\n')
    r = run(["run", ctx])
    check("h8t/contextual", r.stdout == b"4\n", str(r))
    # assert fuera de test fn o dentro de una lambda no existe
    a1 = os.path.join(base, "a1.tnax")
    with open(a1, "w") as fh:
        fh.write("fn main() { assert(true) }\n")
    check("h8t/assert-fuera", json.loads(run(["check", a1, "--json"]).stdout).get("code") == "K043", "")
    a2 = os.path.join(base, "a2.tnax")
    with open(a2, "w") as fh:
        fh.write("test fn t() { let f = fn(x: Int) -> Int { assert(x > 0)\n return x }\n let y = f(1) }\n")
    j = json.loads(run(["check", a2, "--json"]).stdout)
    check("h8t/assert-en-lambda", j.get("code") in ("K043", "K020") and "assert" in j.get("hint", "") + j.get("message", ""), str(j))
    a3 = os.path.join(base, "a3.tnax")
    with open(a3, "w") as fh:
        fh.write("test fn t() { assert(1) }\n")
    check("h8t/assert-tipo", json.loads(run(["check", a3, "--json"]).stdout).get("code") == "K042", "")
    a4 = os.path.join(base, "a4.tnax")
    with open(a4, "w") as fh:
        fh.write("test fn t() { assert_eq(1, 1.5) }\n")
    check("h8t/assert_eq-mezcla", json.loads(run(["check", a4, "--json"]).stdout).get("code") == "K032", "")
    a5 = os.path.join(base, "a5.tnax")
    with open(a5, "w") as fh:
        fh.write("test fn t() { }\ntest fn t() { }\n")
    check("h8t/duplicado", json.loads(run(["check", a5, "--json"]).stdout).get("code") == "K011", "")
    a6 = os.path.join(base, "a6.tnax")
    with open(a6, "w") as fh:
        fh.write("var x = 1\n")
    # módulos: el test usa funciones de un módulo; los test fn de un módulo importado se ignoran
    d = _h7_tree(os.path.join(base, "mod"), {
        "t.tnax": 'import "lib/m.tnax"\ntest fn suma() { assert_eq(m.suma(2, 3), 5) }\ntest fn mal() { assert_eq(m.suma(2, 3), 6) }\n',
        "lib/m.tnax": "pub fn suma(a: Int, b: Int) -> Int { return a + b }\ntest fn interno() { assert(false) }\n"})
    r = run(["test", os.path.join(d, "t.tnax")])
    check("h8t/modulos", r.returncode == 1 and r.stdout.decode().rstrip().endswith("1 pasados, 1 fallados") and "interno" not in r.stdout.decode(), str(r))
    # E/S: sin --allow el test no ve archivos; con --allow read:DIR sí
    dd = _h7_tree(os.path.join(base, "io"), {"datos/a.txt": "hola", "t.tnax": 'use io\ntest fn lee(ctx: Ctx) {\n    match read_file(ctx, "a.txt") {\n        Ok(t) => { assert_eq(t, "hola") }\n        Err(e) => { assert(false) }\n    }\n}\n'})
    r = run(["test", os.path.join(dd, "t.tnax")])
    check("h8t/io-sin-capacidad", r.returncode == 1 and "FALLO   lee" in r.stdout.decode(), str(r))
    r = run(["test", os.path.join(dd, "t.tnax"), "--allow", "read:" + os.path.join(dd, "datos")])
    check("h8t/io-con-capacidad", r.returncode == 0 and r.stdout.decode().rstrip().endswith("1 pasados, 0 fallados"), str(r))
    r = run(["test", ok_, "--allow", "read"])
    check("h8t/allow-sin-io", r.returncode == 2, str(r))
    # un test no puede alterar a otro: estado global no existe; y un fallo no impide el resto
    many = "".join(f"test fn t{i}() {{ assert_eq({i}, {i if i % 3 else i + 1}) }}\n" for i in range(12))
    mp = os.path.join(base, "many.tnax")
    with open(mp, "w") as fh:
        fh.write(many)
    r = run(["test", mp], timeout=300)
    check("h8t/aislados", r.stdout.decode().rstrip().endswith("8 pasados, 4 fallados") and r.returncode == 1, str(r.stdout[-200:]))
    # `c`/`run`/`build` ignoran los tests: el C es idéntico al del programa sin ellos
    p0 = os.path.join(base, "sin_tests.tnax")
    p1 = os.path.join(base, "con_tests.tnax")
    prog0 = "fn dos() -> Int { return 2 }\nfn main() { print(dos()) }\n"
    with open(p0, "w") as fh:
        fh.write(prog0)
    with open(p1, "w") as fh:
        fh.write(prog0 + "test fn a() { assert_eq(dos(), 2) }\ntest fn b() { assert(dos() == 3) }\n")
    c0, c1 = run(["c", p0]), run(["c", p1])
    check("h8t/c-identico", c0.returncode == 0 and c0.stdout == c1.stdout, "")
    r = run(["run", p1])
    check("h8t/run-con-tests", r.stdout == b"2\n" and r.returncode == 0, str(r))
    # un test con el mismo nombre que una función no choca; los tests no se pueden llamar
    p2 = os.path.join(base, "nombres.tnax")
    with open(p2, "w") as fh:
        fh.write("fn dos() -> Int { return 2 }\ntest fn dos() { assert_eq(dos(), 2) }\nfn main() { print(dos()) }\n")
    r = run(["test", p2])
    check("h8t/nombre-de-funcion", r.returncode == 0 and r.stdout.decode().rstrip().endswith("1 pasados, 0 fallados"), str(r))
    p3 = os.path.join(base, "llama.tnax")
    with open(p3, "w") as fh:
        fh.write("test fn t() { }\nfn main() { t() }\n")
    check("h8t/no-se-llama", json.loads(run(["check", p3, "--json"]).stdout).get("code") == "K043", "")
    # test sin cuerpo válido / con retorno
    p4 = os.path.join(base, "ret.tnax")
    with open(p4, "w") as fh:
        fh.write("test fn t() -> Int { return 1 }\n")
    check("h8t/sin-retorno", json.loads(run(["check", p4, "--json"]).stdout).get("code") == "K002", "")
    p5 = os.path.join(base, "pub.tnax")
    with open(p5, "w") as fh:
        fh.write("pub test fn t() { }\n")
    check("h8t/sin-pub", json.loads(run(["check", p5, "--json"]).stdout).get("code") == "K002", "")


def h8_suggest():
    base = os.path.join(_TMP_ROOT, "h8s")
    os.makedirs(base, exist_ok=True)

    def chk(name, src, code, frag, absent=()):
        p = os.path.join(base, name + ".tnax")
        with open(p, "w") as fh:
            fh.write(src)
        j = json.loads(run(["check", p, "--json"]).stdout)
        txt = j.get("message", "") + " | " + j.get("hint", "")
        check(f"h8s/{name}", j.get("code") == code and all(f in txt for f in (frag if isinstance(frag, tuple) else (frag,)))
              and not any(a in txt for a in absent), str(j))
    pre = "struct Punto { x: Int, y: Int }\nenum Color { Rojo\n Verde }\nfn suma(a: Int, b: Int) -> Int { return a + b }\n"
    chk("var", pre + "fn main() { let contador = 1\n print(contado) }\n", "K020", "¿quisiste decir 'contador'?")
    chk("fn", pre + "fn main() { print(sumaa(1, 2)) }\n", "K043", "¿quisiste decir 'suma'?")
    chk("builtin", pre + "fn main() { print(lenn([1])) }\n", "K043", "'len'")
    chk("campo-lit", pre + "fn main() { let p = Punto { x: 1, z: 2 }\n print(p) }\n", "K049", "campos: x, y", ("quisiste",))
    chk("campo-lit-bien", pre + "fn main() { let p = Punto { x: 1, yy: 2 }\n print(p) }\n", "K049", "¿quisiste decir 'y'?")
    chk("campo-acceso", pre + "fn main() { let p = Punto { x: 1, y: 2 }\n print(p.xx) }\n", "K062", "¿quisiste decir 'x'?")
    chk("variante", pre + "fn main() { let c = Rojo\n match c {\n Rojoo => { print(1) }\n Verde => { print(2) }\n } }\n", "K065", "¿quisiste decir 'Rojo'?")
    chk("tipo", pre + "fn main() { let p: Punt = 1\n print(p) }\n", "K004", "¿quisiste decir 'Punto'?")
    chk("tipo-minuscula", "fn main() { let p: bool = true\n print(p) }\n", "K004", "¿quisiste decir 'Bool'?")
    chk("igual", pre + "fn main() { let a = 1\n if a = 1 { print(a) } }\n", "K002", "==")
    chk("let-igual", pre + "fn main() { let a == 1\n print(a) }\n", "K002", "un solo '='")
    chk("exprstmt-igual", pre + "fn main() { var a = 1\n a == 2\n print(a) }\n", "K055", "'==' compara")
    chk("elif", pre + "fn main() { let a = 1\n if a == 1 { print(1) }\n elif a == 2 { print(2) } }\n", "K006", "else if")
    chk("elif-var", pre + "fn main() { let a = 1\n print(elif) }\n", "K020", "else if")
    chk("falta-?", "fn f() -> Result[Int] { return Ok(1) }\nfn main() { let x: Int = f()\n print(x) }\n", "K052", "añade `?`")
    chk("falta-?-arg", "fn f() -> Result[Int] { return Ok(1) }\nfn g(a: Int) -> Int { return a }\nfn main() { print(g(f())) }\n", "K046", "?")
    chk("negacion", "fn main() { let a = true\n print(!a) }\n", "K001", "not")
    chk("and", "fn main() { let a = true\n print(a && a) }\n", "K001", "and")
    chk("firma", pre + "fn main() { print(suma(1)) }\n", "K045", "firma: suma(a: Int, b: Int) -> Int")
    chk("null", pre + "fn main() { let a = null\n print(a) }\n", "K020", "None")
    # módulos: alias mal escrito, nombre exportado mal escrito, y PRIVACIDAD
    d = _h7_tree(os.path.join(base, "mods"), {
        "lib/util.tnax": "pub fn calcula(a: Int) -> Int { return secreto(a) }\nfn secreto(a: Int) -> Int { return a }\npub struct Dato { v: Int }\nstruct Oculto { w: Int }\n"
                         "pub fn dos() -> Int { return secreta(1) }\nfn secreta(a: Int) -> Int { return a }\n",
        "lib/otro.tnax": "pub fn dos() -> Int { return 2 }\nfn clave_privada() -> Int { return 1 }\n",
    })

    def chkm(name, main_src, code, frag, absent=()):
        with open(os.path.join(d, name + ".tnax"), "w") as fh:
            fh.write(main_src)
        j = _h7_check(d, name + ".tnax")
        txt = j.get("message", "") + " | " + j.get("hint", "")
        check(f"h8s/mod-{name}", j.get("code") == code and all(f in txt for f in (frag if isinstance(frag, tuple) else (frag,)))
              and not any(a in txt for a in absent), str(j))
    imps = 'import "lib/util.tnax" as u\nimport "lib/otro.tnax"\n'
    chkm("alias", imps + "fn main() { print(uu.calcula(1)) }\n", "K020", "'u'")
    chkm("export", imps + "fn main() { print(u.calcul(1)) }\n", "K077", "¿quisiste decir 'calcula'?", ("secreto", "secreta"))
    chkm("priv-exacto", imps + "fn main() { print(u.secreto(1)) }\n", "K078", "privado")
    # nombre parecido a uno PRIVADO de otro módulo: NUNCA se sugiere
    chkm("priv-parecido-fn", imps + "fn main() { print(secret(1)) }\n", "K043", "", ("secreto", "secreta", "clave_privada"))
    chkm("priv-parecido-var", imps + "fn main() { print(secreta) }\n", "K020", "", ("secreto", "clave_privada", "quisiste"))
    chkm("priv-parecido-miembro", imps + "fn main() { print(u.secreta(1)) }\n", "K078", "privado")
    chkm("priv-parecido-miembro2", imps + "fn main() { print(u.secretz(1)) }\n", "K077", "", ("secreto", "secreta"))
    chkm("priv-tipo", imps + "fn main() { let o: Oculto = 1\n print(o) }\n", "K004", "", ("quisiste",))
    chkm("priv-tipo2", imps + "fn main() { let o: Ocult = 1\n print(o) }\n", "K004", "", ("Oculto",))
    chkm("priv-otro-modulo-clave", imps + "fn main() { print(clave_privad()) }\n", "K043", "", ("clave_privada",))
    chkm("tipo-pub", imps + "fn main() { let o: u.Dat = 1\n print(o) }\n", "K077", "¿quisiste decir 'Dato'?", ("Oculto",))
    # dentro de su propio módulo sí se sugiere lo suyo (privado incluido)
    with open(os.path.join(d, "lib", "propio.tnax"), "w") as fh:
        fh.write("fn auxiliar() -> Int { return 1 }\npub fn f() -> Int { return auxiliars() }\n")
    with open(os.path.join(d, "m2.tnax"), "w") as fh:
        fh.write('import "lib/propio.tnax"\nfn main() { print(propio.f()) }\n')
    j = _h7_check(d, "m2.tnax")
    check("h8s/mod-propio", j.get("code") == "K043" and "¿quisiste decir 'auxiliar'?" in j.get("hint", ""), str(j))


def h8_fmt_runtime():
    """Ejecución antes/después de `tenaxo fmt` con los programas de tests/runtime (los que no miden RSS ni son enormes): mismo código de
    salida, misma salida estándar y el mismo error en ejecución (los números de línea se normalizan, porque cambian)."""
    import re as _re
    d = os.path.join(ROOT, "tests", "runtime")
    base = os.path.join(_TMP_ROOT, "h8fr")
    os.makedirs(base, exist_ok=True)
    norm = lambda x: _re.sub(rb"l(?:i|\xc3\xad)nea \d+", b"linea N", x)
    n = same = 0
    for f in sorted(os.listdir(d)):
        if not f.endswith(".tnax"):
            continue
        spec = json.load(open(os.path.join(d, f[:-5] + ".json")))
        if spec.get("max_rss_mb") or spec.get("skip_run") or "stdout_sha" in spec or spec.get("no_sanitize"):
            continue
        fm = run(["fmt", os.path.join(d, f)], timeout=120)
        if fm.returncode != 0:
            check(f"h8fr/{f}", False, fm.stderr.decode()[:200])
            continue
        dst = os.path.join(base, f)
        with open(dst, "wb") as fh:
            fh.write(fm.stdout)
        flags = spec.get("run_flags", [])
        inp = stdin_of(spec)
        a = run(["run", os.path.join(d, f), *flags], inp, timeout=300)
        b = run(["run", dst, *flags], inp, timeout=300)
        n += 1
        ok_ = a.returncode == b.returncode and a.stdout == b.stdout and norm(a.stderr) == norm(b.stderr)
        same += ok_
        check(f"h8fr/{f}", ok_, f"{a.returncode} {b.returncode} {a.stderr[:150]!r} {b.stderr[:150]!r}")
    print(f"h8_fmt_runtime: {same}/{n} programas iguales antes y después de fmt")


def h8_reflow_fuzz(n=400, seed=2024):
    """Reparte los programas VÁLIDOS del corpus con saltos de línea y comentarios en sitios al azar donde la gramática los admite
    (tras `,`, `(`, `[`, `{`, tras un operador binario, antes de `)` `]` `}`) y exige: `fmt` no falla ni da K910, es idempotente,
    conserva todos los comentarios (lo comprueba fmt por dentro), y el programa formateado da el mismo diagnóstico que el reformateado."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("tenaxo_reflow", os.path.join(ROOT, "tenaxo.py"))
    K = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(K)
    sys.setrecursionlimit(20000)
    rnd = random.Random(seed)
    files = []
    for top in ("tests", "ejemplos"):
        for dp, _dn, fns in os.walk(os.path.join(ROOT, top)):
            files += [os.path.join(dp, f) for f in fns if f.endswith(".tnax")]
    files.sort()
    binops = {"+", "*", "/", "%", "and", "or"}

    def diag(path, src):
        try:
            K.compile_src(src, path)
            return ("ok",)
        except K.TenaxoError as e:
            return ("err", e.code, e.msg)

    valid = []
    for f in files:
        b = open(f, "rb").read()
        if diag(f, b) == ("ok",) and len(b) < 20000:
            valid.append((f, b))
    stats = dict(variantes=0, validas=0, k910=0, no_idem=0, difiere=0, crash=0)
    stack_open = []
    for _ in range(n):
        f, b = rnd.choice(valid)
        stack_open.clear()
        try:
            toks = K.lex(b.decode(), 0)
        except K.TenaxoError:
            continue
        out, prev, prev2 = [], None, None
        stack, in_hdr, enum_depth = [], False, []      # pila de aperturas: ¿lista/argumentos donde la gramática admite saltos?
        for tk in toks:
            if tk.kind == "eof":
                break
            if tk.kind == "nl":
                out.append("\n")
                prev2, prev = None, None
                continue
            if prev is not None:
                gap = " "
                top = stack[-1] if stack else False
                operand_end = prev2 is not None and (prev2.kind in ("name", "int", "dec", "str") or prev2.val in (")", "]", "}"))
                legal = ((top and (prev.val == "," or prev is stack_open[-1] if stack else False)) or (top and tk.val in (")", "]"))
                         or prev.val in binops or (prev.val == "-" and operand_end))
                if legal and rnd.random() < 0.25:
                    gap = (" // c%d" % rnd.randrange(1000) if rnd.random() < 0.4 else "") + "\n" + " " * rnd.choice([0, 1, 4, 7])
                out.append(gap)
            out.append(tk.val)
            if tk.kind == "kw" and tk.val == "fn":
                in_hdr = True
            if tk.kind == "kw" and tk.val == "enum":
                enum_depth.append(None)
            if tk.val in ("(", "[") and tk.kind == "op":
                pk = prev
                if tk.val == "(":
                    call = (pk is not None and (pk.kind == "name" or pk.val in (")", "]", "?")) and not in_hdr and not enum_depth)
                else:
                    call = (pk is not None and not (pk.kind in ("name", "str") or pk.val in (")", "]", "?", "fn")) and not in_hdr)
                stack.append(call)
                stack_open.append(tk)
            elif tk.val == "{" and tk.kind == "op":
                in_hdr = False
                if enum_depth and enum_depth[-1] is None:
                    enum_depth[-1] = len(stack)
                stack.append(False)
                stack_open.append(tk)
            elif tk.val in (")", "]", "}") and tk.kind == "op":
                if stack:
                    stack.pop()
                    stack_open.pop()
                if tk.val == "}" and enum_depth and enum_depth[-1] == len(stack):
                    enum_depth.pop()
            prev2, prev = prev, tk
        src = "".join(out).encode()
        stats["variantes"] += 1
        tmp = os.path.join(os.path.dirname(f), ".fmt_reflow_tmp.tnax")
        try:
            with open(tmp, "wb") as fh:
                fh.write(src)
            d0 = diag(tmp, src)
            if d0 != ("ok",):
                continue
            stats["validas"] += 1
            try:
                text = K.fmt_source(src)
            except K.TenaxoError as e:
                stats["k910" if e.code == "K910" else "difiere"] += 1
                print("fmt falla", f, e.code, e.msg[:100])
                if os.environ.get("TENAXO_FUZZ_DUMP"):       # (depuración) guarda el programa que falla
                    with open(os.path.join(os.environ["TENAXO_FUZZ_DUMP"], "reflow_fail_%d.tnax" % stats["variantes"]), "wb") as fh:
                        fh.write(src)
                continue
            except Exception as e:
                stats["crash"] += 1
                print("crash", f, repr(e))
                continue
            if K.fmt_source(text.encode()) != text:
                stats["no_idem"] += 1
            with open(tmp, "wb") as fh:
                fh.write(text.encode())
            if diag(tmp, text.encode()) != d0:
                stats["difiere"] += 1
                print("diagnóstico distinto", f)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    check("h8rf/sin-k910-ni-traza", stats["k910"] == 0 and stats["crash"] == 0, str(stats))
    check("h8rf/idempotente", stats["no_idem"] == 0, str(stats))
    check("h8rf/mismo-diagnostico", stats["difiere"] == 0, str(stats))
    check("h8rf/cobertura", stats["validas"] > n // 4, str(stats))
    print(f"h8_reflow_fuzz: {stats}")


def h8_fmt_fuzz(n_mut=200, seed=88):
    """Corpus de tests/ y ejemplos/ más mutaciones: fmt es idempotente, no cambia el diagnóstico de `check` (código y mensaje) y
    nunca da K910 ni traza. Todo en proceso (importa tenaxo.py)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("tenaxo_fmt_fuzz", os.path.join(ROOT, "tenaxo.py"))
    K = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(K)
    sys.setrecursionlimit(20000)
    files = []
    for top in ("tests", "ejemplos"):
        for dp, _dn, fns in os.walk(os.path.join(ROOT, top)):
            files += [os.path.join(dp, f) for f in fns if f.endswith(".tnax")]
    files.sort()
    rnd = random.Random(seed)
    toks = [" ", "\n", "{", "}", "(", ")", "[", "]", ",", "//x\n", "+", "-", "=", "==", ".", "?", "fn ", "let ", "\"", "\\(", "match "]

    def mutate(b):
        b = bytearray(b)
        for _ in range(rnd.randint(1, 3)):
            if not b:
                break
            i = rnd.randrange(len(b))
            op = rnd.randrange(3)
            if op == 0:
                del b[i:i + rnd.randint(1, 4)]
            elif op == 1:
                b[i:i] = rnd.choice(toks).encode()
            else:
                j = rnd.randrange(len(b))
                b[i], b[j] = b[j], b[i]
        return bytes(b)

    def diag(path, src):
        try:
            K.compile_src(src, path)
            return ("ok",)
        except K.TenaxoError as e:
            return ("err", e.code, e.msg)

    stats = dict(ok=0, rechazado=0, k910=0, no_idem=0, difiere=0, crash=0)
    def comment_noise(b):
        """Comentarios (en su línea y al final de línea) y líneas en blanco en sitios al azar, sin tocar el código."""
        lines = b.decode("utf-8", "replace").split("\n")
        for _ in range(rnd.randint(1, 8)):
            i = rnd.randrange(len(lines))
            c = f"// c{rnd.randrange(10 ** 6)} }} fn x() {{"
            r = rnd.random()
            if r < 0.4:
                lines[i] = " " * rnd.choice([0, 2, 4, 9]) + c + "\n" + lines[i]
            elif r < 0.8:
                lines[i] = lines[i] + "  " + c
            else:
                lines[i] = lines[i] + "\n" * rnd.randint(1, 3)
        return "\n".join(lines).encode()
    cases = [(f, open(f, "rb").read()) for f in files]
    cases += [(rnd.choice(files), None) for _ in range(n_mut)]
    cases += [(rnd.choice(files), "comments") for _ in range(n_mut)]
    for f, src in cases:
        if src is None:
            src = mutate(open(f, "rb").read())
        elif src == "comments":
            src = comment_noise(open(f, "rb").read())
        try:
            text = K.fmt_source(src)
        except K.TenaxoError as e:
            stats["rechazado"] += 1
            if e.code == "K910":
                stats["k910"] += 1
                print("K910", f)
            continue
        except Exception as e:
            stats["crash"] += 1
            print("crash", f, repr(e))
            continue
        stats["ok"] += 1
        try:
            if K.fmt_source(text.encode()) != text:
                stats["no_idem"] += 1
                print("no idempotente", f)
        except K.TenaxoError:
            stats["no_idem"] += 1
        tmp = os.path.join(os.path.dirname(f), ".fmt_fuzz_tmp.tnax")
        try:
            with open(tmp, "wb") as fh:
                fh.write(text.encode())
            a, b = diag(f, src), diag(tmp, text.encode())
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        if a != b:
            stats["difiere"] += 1
            print("diagnóstico distinto", f, a, b)
    check("h8ff/sin-k910-ni-traza", stats["k910"] == 0 and stats["crash"] == 0, str(stats))
    check("h8ff/idempotente", stats["no_idem"] == 0, str(stats))
    check("h8ff/mismo-diagnostico", stats["difiere"] == 0, str(stats))
    check("h8ff/cobertura", stats["ok"] > 500, str(stats))
    print(f"h8_fmt_fuzz: {stats}")


def h8_fix1():
    """Ronda 1 del árbitro de H8: M1 (check sin main), M2 (salida acotada), M3 (coste de las sugerencias), m1 (texto del assert),
    m2 (fmt --write: propietario y solo lectura), m3/m4 (README ejecutable + datos), m5 (asert), m6 (fmt no abre FIFOs), o1."""
    import stat as _st
    base = os.path.join(_TMP_ROOT, "h8f1")
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base)

    def w(name, text):
        pth = os.path.join(base, name)
        os.makedirs(os.path.dirname(pth), exist_ok=True)
        with open(pth, "w") as fh:
            fh.write(text)
        return pth
    # ---- M1: check/test de un archivo de tests sin main (sin y con use io, con módulos); run/build/c: K012
    solo = w("m1/solo.tnax", "test fn t() { assert_eq(1, 2) }\n")
    solo_io = w("m1/solo_io.tnax", "use io\ntest fn t(ctx: Ctx) { assert(1 == 1) }\n")
    solo_aux = w("m1/solo_aux.tnax", "fn aux(x: Int) -> Int { return x + 1 }\ntest fn t() { assert_eq(aux(1), 2) }\n")
    w("m1/m.tnax", "pub fn doble(x: Int) -> Int { return x * 2 }\n")
    solo_mod = w("m1/solo_mod.tnax", 'import "m.tnax" as m\ntest fn t() { assert_eq(m.doble(3), 6) }\n')
    for nm, pth in (("solo", solo), ("io", solo_io), ("aux", solo_aux), ("mod", solo_mod)):
        for flag in ([], ["--json"]):
            r = run(["check", pth, *flag])
            check(f"h8f1/M1-check-{nm}{'-json' if flag else ''}", r.returncode == 0 and b"K900" not in r.stdout + r.stderr, repr((r.returncode, r.stdout[:80], r.stderr[:80])))
        for cmd in ("run", "build", "c"):
            r = run([cmd, pth, *(["-o", os.path.join(base, "m1", "out")] if cmd == "build" else [])])
            check(f"h8f1/M1-{cmd}-{nm}-K012", r.returncode == 1 and b"K012" in r.stderr + r.stdout and b"K90" not in r.stderr + r.stdout, repr((r.returncode, r.stderr[:100])))
    r = run(["test", solo_io])
    check("h8f1/M1-test-io", r.returncode == 0 and r.stdout.endswith(b"1 pasados, 0 fallados\n"), repr(r.stdout))
    r = run(["test", solo])
    check("h8f1/M1-test-falla", r.returncode == 1 and r.stdout.endswith(b"0 pasados, 1 fallados\n"), repr(r.stdout))
    nomain = w("m1/nada.tnax", "fn aux() { }\n")
    check("h8f1/M1-check-sin-main-ni-tests-K012", b"K012" in run(["check", nomain, "--json"]).stdout, "")
    # ---- M2: un test que inunda la salida falla solo ese test; memoria acotada; los demás se ejecutan
    flood = w("m2/flood.tnax", 'test fn inunda() {\n    while true {\n        print("' + "x" * 120 + '")\n    }\n}\n\ntest fn despues() { assert(true) }\n')
    t0 = time.time()
    r = subprocess.run(["bash", "-c", "ulimit -v 1500000; exec \"$@\"", "_", *TENAXO, "test", flood], capture_output=True, timeout=120)
    o = r.stdout.decode()
    check("h8f1/M2-flood-falla-solo-ese", r.returncode == 1 and "FALLO   inunda" in o and "inundó la salida" in o and "ok      despues" in o
          and o.rstrip().endswith("1 pasados, 1 fallados") and b"Traceback" not in r.stderr and b"MemoryError" not in r.stderr, o[:300] + r.stderr.decode()[:300])
    check("h8f1/M2-flood-rapido", time.time() - t0 < 60, f"{time.time() - t0:.1f}s")
    check("h8f1/M2-salida-truncada-marcada", "salida truncada en stdout" in o and o.count("| xxx") == 10, o[-400:])
    big = w("m2/big.tnax", 'use io\ntest fn pasa(ctx: Ctx) {\n    var i = 0\n    while i < 30000 {\n        match write_line(ctx, "' + "y" * 100 + '") { Ok(n) => { } Err(e) => { } }\n        i = i + 1\n    }\n}\n'
             'test fn falla_tras_mucho_stderr(ctx: Ctx) {\n    var i = 0\n    while i < 30000 {\n        match write_err(ctx, "' + "e" * 100 + '\\n") { Ok(n) => { } Err(e) => { } }\n        i = i + 1\n    }\n    assert_eq(1, 2)\n}\n'
             'test fn final() { assert(true) }\n')
    r = run(["test", big, "--allow", "write", "--allow", "stderr"], timeout=120)
    o = r.stdout.decode()
    check("h8f1/M2-3MB-pasa-y-el-registro-del-assert-sobrevive", r.returncode == 1 and "ok      pasa" in o and f"{big}:" in o and "assert_eq(1, 2): izquierda: 1  derecha: 2" in o
          and "ok      final" in o and "2 pasados, 1 fallados" in o and "salida truncada en stderr" in o, o[:600])
    ctl = w("m2/ctl.tnax", 'use io\ntest fn t(ctx: Ctx) {\n    match write_line(ctx, "uno\\rdos") { Ok(n) => { } Err(e) => { } }\n    assert(false)\n}\n')
    r = run(["test", ctl, "--allow", "write"])
    check("h8f1/o4-controles-escapados", b"\r" not in r.stdout and b"\\x0d" in r.stdout, repr(r.stdout))
    # ---- M3: el coste del camino de error no depende del tamaño de los nombres
    a, b = "a" * 20000, "b" * 20000
    two = w("m3/two.tnax", f"fn {a}() -> Int {{ return 1 }}\nfn main() {{\n    print({b}())\n}}\n")
    t0 = time.time()
    r = run(["check", two, "--json"], timeout=120)
    check("h8f1/M3-dos-nombres-de-20000", time.time() - t0 < 5 and b"K043" in r.stdout, f"{time.time() - t0:.1f}s")
    longs = "".join(f"fn {chr(97 + i % 26) * 600}{i}() -> Int {{ return {i} }}\n" for i in range(700))
    lg = w("m3/long.tnax", longs + "fn main() {\n    print(" + "z" * 600 + "99())\n}\n")
    t0 = time.time()
    r = run(["check", lg, "--json"], timeout=120)
    check("h8f1/M3-700-funciones-de-600-car", time.time() - t0 < 10 and b"K043" in r.stdout, f"{time.time() - t0:.1f}s")
    sys.path.insert(0, ROOT)
    import importlib
    kmod = importlib.import_module("tenaxo")
    rnd = random.Random(5)

    def ref(x, y, cap):          # OSA completa (la versión anterior de tenaxo.py)
        if abs(len(x) - len(y)) > cap:
            return cap + 1
        p2, p1 = None, list(range(len(y) + 1))
        for i in range(1, len(x) + 1):
            cur = [i] + [0] * len(y)
            for j in range(1, len(y) + 1):
                c = 0 if x[i - 1] == y[j - 1] else 1
                cur[j] = min(p1[j] + 1, cur[j - 1] + 1, p1[j - 1] + c)
                if i > 1 and j > 1 and x[i - 1] == y[j - 2] and x[i - 2] == y[j - 1]:
                    cur[j] = min(cur[j], p2[j - 2] + 1)
            p2, p1 = p1, cur
        return min(p1[-1], cap + 1)
    bad_pairs = 0
    for _ in range(20000):
        al = "ab" if rnd.random() < .5 else "abcd"
        x = "".join(rnd.choice(al) for _ in range(rnd.randint(0, 12)))
        y = "".join(rnd.choice(al) for _ in range(rnd.randint(0, 12)))
        cap = rnd.randint(1, 4)
        if kmod.osa_distance(x, y, cap) != ref(x, y, cap):
            bad_pairs += 1
    check("h8f1/M3-osa-con-banda-igual-a-osa-completa", bad_pairs == 0, str(bad_pairs))
    # ---- m1: el texto del assert es el del autor (sin __mN)
    w("m1t/m.tnax", "pub fn doble(x: Int) -> Int { return x * 2 }\n")
    mt = w("m1t/main.tnax", 'import "m.tnax" as u\ntest fn t() {\n    assert_eq(u.doble(3), 7)\n}\ntest fn t2() { assert(u.doble( 1 ) == 3) }\n')
    r = run(["test", mt])
    o = r.stdout.decode()
    check("h8f1/m1-assert-sin-nombres-internos", "__m" not in o and "assert_eq(u.doble(3), 7): izquierda: 6  derecha: 7" in o and "assert(u.doble( 1 ) == 3) falló" in o, o)
    # ---- m5: asert -> assert dentro de un test
    a5 = w("m5/a.tnax", "test fn t() { asert(true) }\n")
    j = json.loads(run(["check", a5, "--json"]).stdout)
    check("h8f1/m5-asert", j.get("code") == "K043" and "'assert'" in j.get("hint", ""), str(j))
    a5 = w("m5/b.tnax", "test fn t() { asert_eq(1, 1) }\n")
    j = json.loads(run(["check", a5, "--json"]).stdout)
    check("h8f1/m5-asert_eq", j.get("code") == "K043" and "'assert_eq'" in j.get("hint", ""), str(j))
    a5 = w("m5/c.tnax", "fn f() { asert(true) }\nfn main() { }\n")
    j = json.loads(run(["check", a5, "--json"]).stdout)
    check("h8f1/m5-fuera-de-test-no-sugiere-assert", j.get("code") == "K043" and "'assert'" not in j.get("hint", ""), str(j))
    # ---- m2 / m6 / o1: tenaxo fmt
    src = "fn main() {\nprint( 1 )\n}\n"
    ro = w("fm/ro.tnax", src)
    os.chmod(ro, 0o444)
    r = run(["fmt", ro, "--write"])
    check("h8f1/m2-solo-lectura-no-se-reescribe", r.returncode == 2 and b"solo lectura" in r.stderr and open(ro).read() == src, repr((r.returncode, r.stderr[:120])))
    check("h8f1/m2-solo-lectura-sin-write-si-formatea", run(["fmt", ro]).returncode == 0, "")
    if os.geteuid() == 0:
        ow = w("fm/own.tnax", src)
        os.chown(ow, 65534, 65533)
        os.chmod(ow, 0o640)
        r = run(["fmt", ow, "--write"])
        st = os.stat(ow)
        check("h8f1/m2-conserva-propietario-grupo-modo", r.returncode == 0 and (st.st_uid, st.st_gid) == (65534, 65533) and _st.S_IMODE(st.st_mode) == 0o640
              and open(ow).read() == "fn main() {\n    print(1)\n}\n", repr((r.returncode, st.st_uid, st.st_gid, oct(st.st_mode))))
        # un usuario sin privilegios no puede conservar el propietario de un archivo ajeno (0666 de root): se rechaza sin tocar nada
        pubdir = tempfile.mkdtemp(prefix="tenaxo-pub-", dir="/tmp")     # fuera de /root: el usuario sin privilegios debe poder leer tenaxo.py
        os.chmod(pubdir, 0o777)
        shutil.copy(os.path.join(ROOT, "tenaxo.py"), os.path.join(pubdir, "tenaxo.py"))
        os.chmod(os.path.join(pubdir, "tenaxo.py"), 0o644)
        aj = os.path.join(pubdir, "ajeno.tnax")
        with open(aj, "w") as fh:
            fh.write(src)
        os.chmod(aj, 0o666)
        r = subprocess.run(["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", sys.executable, os.path.join(pubdir, "tenaxo.py"), "fmt", aj, "--write"],
                           capture_output=True, stdin=subprocess.DEVNULL)
        check("h8f1/m2-no-conservable-se-rechaza", r.returncode == 2 and b"propietario" in r.stderr and open(aj).read() == src and os.stat(aj).st_uid == 0,
              repr((r.returncode, r.stderr[:160])))
        shutil.rmtree(pubdir, ignore_errors=True)
    long_name = w("fm/" + "x" * 245 + ".tnax", src)
    r = run(["fmt", long_name, "--write"])
    check("h8f1/o1-nombre-de-245-caracteres", r.returncode == 0 and open(long_name).read() == "fn main() {\n    print(1)\n}\n", repr((r.returncode, r.stderr[:100])))
    check("h8f1/o1-sin-temporales", not [f for f in os.listdir(os.path.join(base, "fm")) if f.endswith(".tmp")], "")
    fifo = os.path.join(base, "fm", "f.tnax")
    os.mkfifo(fifo)
    import threading
    stop, opened = [False], [0]

    def wr():
        while not stop[0]:
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                opened[0] += 1
                os.close(fd)
            except OSError:
                time.sleep(0.001)
    th = threading.Thread(target=wr)
    th.start()
    rcs = []
    for flag in ([], ["--check"], ["--json"], ["--write"]):
        for _ in range(5):
            rcs.append(run(["fmt", fifo, *flag]).returncode)
    stop[0] = True
    th.join()
    check("h8f1/m6-fmt-nunca-abre-una-fifo", set(rcs) == {2} and opened[0] == 0, f"{set(rcs)} aperturas del escritor: {opened[0]}")
    check("h8f1/m6-dispositivo", run(["fmt", "/dev/null"]).returncode == 2 and run(["fmt", "/dev/null", "--check"]).returncode == 2, "")
    lk = os.path.join(base, "fm", "l.tnax")
    os.symlink(ro, lk)
    check("h8f1/m6-fmt-sigue-un-enlace-sin-write", run(["fmt", lk]).stdout == b"fn main() {\n    print(1)\n}\n" and run(["fmt", lk, "--write"]).returncode == 2, "")
    r = run(["test", os.path.join(ROOT, "ejemplos", "pruebas.tnax"), "--filter=zzz"])
    check("h8f1/o3-filtro-sin-coincidencias-avisa", r.returncode == 0 and r.stdout == b"0 pasados, 0 fallados\n" and b"ningun" not in r.stderr.lower().replace("ningún".encode(), b"ningun")[:0]
          and "ningún test contiene 'zzz'".encode() in r.stderr, repr(r.stderr))
    h8_readme()


def h8_fix2():
    """Ronda 2 del árbitro de H8 (APROBADO con n1–n3 y observaciones): n1 (el diagnóstico de PÁNICO sale de un canal del runtime, no de
    stderr), n2 (fmt en una carpeta 0711 y --write sin permiso en la carpeta), n3 (README ejecutable), o1 (sugerencias deterministas),
    o2 (identificadores enormes recortados también sin módulos)."""
    import importlib.util, random, re as _re
    base = os.path.join(_TMP_ROOT, "h8f2")
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base)
    T = os.path.join(ROOT, "tests", "h8")

    def w(name, text):
        pth = os.path.join(base, name)
        os.makedirs(os.path.dirname(pth), exist_ok=True)
        with open(pth, "w") as fh:
            fh.write(text)
        return pth
    # ---------------------------------------------------------------- n1
    rapido = os.path.join(T, "fix2_panico_rapido.tnax")
    r = run(["test", rapido, "--allow", "stderr"], timeout=120)
    exp = ("  PÁNICO  sin_salto\n          tenaxo: error en línea 15: división por cero\n"
           "  PÁNICO  progreso\n          tenaxo: error en línea 24: división por cero\n"
           "  PÁNICO  falsifica\n          tenaxo: error en línea 31: división por cero\n"
           "  ok      final\n1 pasados, 3 fallados\n")
    check("h8f2/n1-panico-tras-stderr-sin-salto-ni-progreso-ni-falsificacion", r.returncode == 1 and r.stdout.decode() == exp, r.stdout.decode()[:700])
    grande = os.path.join(T, "fix2_panico_grande.tnax")
    r = run(["test", grande, "--allow", "stderr"], timeout=300)
    o = r.stdout.decode()
    check("h8f2/n1-pila-y-memoria-tras-stderr-sin-salto",
          "  PÁNICO  pila_tras_stderr\n          tenaxo: error: desbordamiento de pila (recursión demasiado profunda)\n" in o
          and "  PÁNICO  memoria_tras_stderr\n          tenaxo: error: memoria agotada (límite de Tenaxo)\n" in o and "qqqq" not in o and "mmmm" not in o, o[:900])
    check("h8f2/n1-salida-truncada-por-el-tope",
          _re.search(r"PÁNICO  truncado_tras_3mib\n          tenaxo: error en línea \d+: división por cero\n          \(salida truncada en stderr: 31\d{5} bytes escritos", o)
          and _re.search(r"FALLO   truncado_assert\n          " + _re.escape(grande) + r":\d+: assert_eq\(1, 2\): izquierda: 1  derecha: 2\n          \(salida truncada en stderr", o)
          and "wwww" not in o, o[-700:])
    r = subprocess.run(["sh", "-c", 'exec "$@" 2>&-', "_", *TENAXO, "test", grande, "--allow", "stderr", "--filter=memoria"], capture_output=True, timeout=120)
    check("h8f2/n1-con-stderr-del-invocador-cerrado", b"tenaxo: error: memoria agotada (l" in r.stdout and r.stdout.endswith(b"0 pasados, 1 fallados\n"), repr(r.stdout[-300:]))
    r = run(["test", grande, "--allow", "stderr", "--sanitize", "--filter=pila"], timeout=300)
    check("h8f2/n1-pila-con-sanitize", b"desbordamiento de pila (recursi" in r.stdout and b"qqqq" not in r.stdout, r.stdout.decode()[:300])
    try:
        # el canal en sí: un «binario» que cierra su stderr, escribe basura sin salto de línea y falla; el diagnóstico solo viene del canal
        spec = importlib.util.spec_from_file_location("tenaxo_h8f2", TENAXO[1])
        km = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(km)
        script = ('exec 2>&-; printf "tenaxo: error en línea 9: mensaje del runtime\\n" >&"$TENAXO_TEST_CHAN"; exit 70')
        rc, out_b, err_b, info = km.run_capped(["bash", "-c", script], dict(os.environ), chan=True)
        check("h8f2/n1-canal-con-stderr-cerrado", rc == 70 and err_b == b"" and info["chan"] == "tenaxo: error en línea 9: mensaje del runtime\n".encode(), repr((rc, err_b, info)))
        script = ('printf "tenaxo: error en línea 1: FALSO\\n" >&2; test "$TENAXO_TEST_CHAN" -ge 10 || exit 3; head -c 200000 /dev/zero >&"$TENAXO_TEST_CHAN"; exit 70')
        rc, out_b, err_b, info = km.run_capped(["bash", "-c", script], dict(os.environ), chan=True)
        check("h8f2/n1-canal-acotado-y-fd-alto", rc == 70 and len(info["chan"]) == km.TEST_CHAN_CAP and b"FALSO" not in info["chan"] and b"FALSO" in err_b, repr((rc, len(info["chan"]))))
        rc, out_b, err_b, info = km.run_capped(["bash", "-c", "echo $TENAXO_TEST_CHAN; exit 0"], dict(os.environ))
        check("h8f2/n1-run_capped-sin-canal-como-antes", rc == 0 and out_b == b"\n" and "chan" not in info, repr((rc, out_b, info)))
        # el C: solo los binarios de `tenaxo test` llevan el canal; run/build/c no cambian
        tf = w("c/t.tnax", "fn main() { print(1) }\ntest fn t() { assert(1 == 1) }\n")
        csrc = run(["c", tf]).stdout.decode()
        check("h8f2/n1-el-C-de-run-build-no-lleva-canal", "k_chan" not in csrc and "TENAXO_TEST_CHAN" not in csrc and "k_write_raw" not in csrc, "")
        prog = km.compile_src(open(tf, "rb").read(), tf, tests="run")
        check("h8f2/n1-el-C-de-test-si-lo-lleva", "k_chan_init();" in prog and "TENAXO_TEST_CHAN" in prog and prog.count("k_write_raw(k_chan") == 1, "")
        check("h8f2/n1-solo-cambia-k_write_all", km.PRELUDE_TESTRUN.replace(km._KWA_NEW, km._KWA_OLD) == km.PRELUDE, "")
    except Exception as e_:       # una versión sin canal (anterior a fix2) no tiene run_capped(chan=...) ni PRELUDE_TESTRUN
        check("h8f2/n1-canal-del-runtime", False, repr(e_))
    forja = w("forja.tnax", 'use io\n\ntest fn forja(ctx: Ctx) {\n    match write_file(ctx, "10", "tenaxo: error en línea 1: FORJADO\\n") {\n        Ok(n) => { assert_eq(1, 2) }\n        Err(e) => { assert_eq(e, "x") }\n    }\n}\n')
    for cap in ("/proc/self/fd", "/dev/fd"):
        r = run(["test", forja, "--allow", "write:" + cap])
        check(f"h8f2/n1-un-test-no-puede-escribir-en-el-canal-via-{cap.replace('/', '_')}", b"K092: enlace simb" in r.stdout and b"FORJADO" not in r.stdout, r.stdout.decode()[:300])
    # ---------------------------------------------------------------- n2
    src = "fn main() {\nprint( 1 )\n}\n"
    good = "fn main() {\n    print(1)\n}\n"
    if os.geteuid() == 0 and shutil.which("setpriv"):
        pub = tempfile.mkdtemp(prefix="tenaxo-fix2-", dir="/tmp")      # fuera de /root: el usuario sin privilegios debe poder atravesarlo
        try:
            os.chmod(pub, 0o755)
            shutil.copy(TENAXO[1], os.path.join(pub, "tenaxo.py"))
            os.chmod(os.path.join(pub, "tenaxo.py"), 0o644)
            uid = 65534

            def mk(name, mode, owner):
                d = os.path.join(pub, name)
                os.mkdir(d)
                f = os.path.join(d, "f.tnax")
                with open(f, "w") as fh:
                    fh.write(src)
                os.chmod(f, 0o644)
                if owner:
                    os.chown(f, uid, uid)
                    os.chown(d, uid, uid)
                os.chmod(d, mode)
                return d, f

            def nob(*args):
                return subprocess.run(["setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", sys.executable, os.path.join(pub, "tenaxo.py"), *args],
                                      capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
            d, f = mk("solopaso", 0o711, False)           # root, 0711: solo paso
            check("h8f2/n2-check-en-carpeta-0711", nob("check", f).returncode == 0, "")
            r = nob("fmt", f)
            check("h8f2/n2-fmt-en-carpeta-0711", r.returncode == 0 and r.stdout.decode() == good, repr((r.returncode, r.stderr[:100])))
            r = nob("fmt", f, "--check")
            check("h8f2/n2-fmt-check-en-carpeta-0711", r.returncode == 1 and b"necesita formato" in r.stderr, repr((r.returncode, r.stderr[:100])))
            r = nob("fmt", f, "--write")
            check("h8f2/n2-write-archivo-ajeno-solo-lectura-claro", r.returncode == 2 and b"solo lectura" in r.stderr and open(f).read() == src, repr((r.returncode, r.stderr[:160])))
            d, f = mk("propio_sin_w", 0o711, False)       # carpeta de root sin escritura; archivo del usuario
            os.chown(f, uid, uid)
            r = nob("fmt", f, "--write")
            check("h8f2/n2-write-sin-permiso-en-la-carpeta", r.returncode == 2 and b"permiso de escritura en la carpeta" in r.stderr and open(f).read() == src
                  and os.listdir(d) == ["f.tnax"], repr((r.returncode, r.stderr[:200], os.listdir(d))))
            check("h8f2/n2-ese-mismo-check-y-sin-write-van", nob("fmt", f).returncode == 0 and nob("fmt", f, "--check").returncode == 1, "")
            d, f = mk("propio_wx", 0o300, True)           # del usuario, wx sin r: se puede crear y renombrar, no listar
            r = nob("fmt", f, "--write")
            os.chmod(d, 0o700)
            check("h8f2/n2-write-en-carpeta-wx-sin-r", r.returncode == 0 and open(f).read() == good and sorted(os.listdir(d)) == ["f.tnax"], repr((r.returncode, r.stderr[:200], os.listdir(d))))
            d, f = mk("propio_rwx", 0o755, True)
            r = nob("fmt", f, "--write")
            check("h8f2/n2-write-normal-sigue-funcionando", r.returncode == 0 and open(f).read() == good and os.listdir(d) == ["f.tnax"], repr((r.returncode, r.stderr[:200])))
        finally:
            shutil.rmtree(pub, ignore_errors=True)
    else:
        print("  (n2 omitido: hace falta ser root con setpriv para ejecutar como otro usuario)")
    # ---------------------------------------------------------------- n3: cada bloque ```tenaxo del README se puede pegar y comprobar
    text = open(os.path.join(ROOT, "README.es.md"), encoding="utf-8").read()
    blocks = _re.findall(r"```tenaxo\n(.*?)```", text, _re.S)
    check("h8f2/n3-hay-bloques-tenaxo", len(blocks) >= 4, str(len(blocks)))
    for i, b in enumerate(blocks):
        d = os.path.join(base, f"readme{i}")
        os.makedirs(d)
        parts = _re.split(r"(?m)^// (\S+\.tnax)\n", b)
        if len(parts) > 1:             # varios archivos en un bloque: `// util.tnax` y `// main.tnax`
            files = {parts[j]: parts[j + 1] for j in range(1, len(parts), 2)}
            mainf = "main.tnax" if "main.tnax" in files else list(files)[-1]
        else:
            files, mainf = {"x.tnax": b}, "x.tnax"
        for nm, body in files.items():
            with open(os.path.join(d, nm), "w") as fh:
                fh.write(body)
        r = run(["check", os.path.join(d, mainf)])
        check(f"h8f2/n3-bloque-{i}-del-README-se-comprueba", r.returncode == 0, (r.stdout + r.stderr).decode()[:200])
    check("h8f2/n3-README-sin-la-frase-falsa-del-ancho", "no reajusta por ancho" not in text and "100 columnas" in text, "")
    long_list = "fn main() {\n    let xs = [" + ", ".join(str(i) for i in range(1, 31)) + "]\n    print(xs)\n}\n"
    fo = run(["fmt", w("fmt/l.tnax", long_list)]).stdout.decode()
    check("h8f2/n3-fmt-si-reajusta-listas-por-ancho", fo.count("\n") > 30 and all(len(x) <= 100 for x in fo.splitlines()), fo[:200])
    check("h8f2/n3-README-datos-de-ejemplo", "funding.csv` y `finanzas.csv` son los CSV" not in text and "los mismos datos" not in
          open(os.path.join(ROOT, "ejemplos", "funding.tnax"), encoding="utf-8").read(), "")
    fin = open(os.path.join(ROOT, "ejemplos", "datos", "finanzas.csv")).read()
    check("h8f2/n3-finanzas.csv-es-el-de-funding.tenaxo-y-finanzas", fin in open(os.path.join(ROOT, "ejemplos", "funding.tnax")).read().replace("\\n", "\n")
          and fin in open(os.path.join(ROOT, "ejemplos", "finanzas", "main.tnax")).read().replace("\\n", "\n"), repr(fin))
    r = run(["run", os.path.join(ROOT, "ejemplos", "cli_args.tnax"), "--allow", "args", "--allow", "write", "--allow", "read:" + os.path.join(ROOT, "ejemplos", "datos"), "--", "funding.csv"])
    check("h8f2/n3-funding.csv-tiene-3-activos-con-comentario-y-ETH", b"(3 activos)" in r.stdout and b"ETH" in r.stdout, r.stdout.decode()[:200])
    tmpb = os.path.join(base, "fund")
    run(["build", os.path.join(ROOT, "ejemplos", "funding.tnax"), "-o", tmpb])
    kb = _re.search(r"binario nativo \(~(\d+) KB\)", text)
    check("h8f2/n3-README-tamano-del-binario", kb and abs(os.path.getsize(tmpb) / 1024 - int(kb.group(1))) <= 0.2 * int(kb.group(1)), f"{kb and kb.group(1)} KB frente a {os.path.getsize(tmpb) / 1024:.1f} KB")
    # ---------------------------------------------------------------- o1: sugerencias deterministas aunque se agote el tope de celdas
    rnd = random.Random(2026)
    pre = "fjefiahdacbfhdgibjda"
    typo = pre + "mwqz"
    names = set(pre + "mwq" + c for c in "abcdefghijklmnopqrst")      # 20 vecinos a distancia 1 de la errata
    while len(names) < 16000:                                          # ... y 16.000 candidatos parecidos: se agota el tope de celdas
        names.add(pre + "".join(rnd.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(4)))
    names.discard(typo)
    body = "".join(f"fn {n}() {{ }}\n" for n in sorted(names))
    sug = w("sug/s24.tnax", body + f"fn main() {{\n    {typo}()\n}}\n")
    outs = []
    for seed in ("1", "2", "5"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        outs.append(subprocess.run(TENAXO + ["check", sug], capture_output=True, env=env, timeout=120).stderr)
    check("h8f2/o1-sugerencias-iguales-con-cualquier-PYTHONHASHSEED", len(set(outs)) == 1 and b"quisiste decir" in outs[0], repr([o[-160:] for o in outs]))
    # ---------------------------------------------------------------- o2: un identificador enorme no se repite entero en el mensaje (sin módulos)
    big = "x" * 490000
    for kind, code, srcx in (("var", "K020", f"fn main() {{\n    print({big})\n}}\n"), ("fn", "K043", f"fn main() {{\n    print({big}(1))\n}}\n")):
        pth = w(f"big/{kind}.tnax", srcx)
        r = run(["check", pth])
        e = r.stderr.decode()
        check(f"h8f2/o2-{kind}-mensaje-corto-con-ubicacion", r.returncode == 1 and len(e) < 2600 and e.startswith(f"{pth}:2:11: error {code}:") and "…" in e, e[:200] + f" [{len(e)}]")
        j = json.loads(run(["check", pth, "--json"]).stdout)
        check(f"h8f2/o2-{kind}-json", j["code"] == code and j["line"] == 2 and j["col"] == 11 and len(j["message"]) + len(j["hint"]) < 2600, str(j)[:200])
    mid = "y" * 900
    j = json.loads(run(["check", w("big/mid.tnax", f"fn main() {{\n    print({mid})\n}}\n"), "--json"]).stdout)
    check("h8f2/o2-un-nombre-de-900-caracteres-se-cita-entero", mid in j["message"] and "…" not in j["message"], j["message"][:200])


def h8_readme():
    """m3/m4: cada línea `./tenaxo.py ...` de los bloques ```sh del README se ejecuta (en una copia del repositorio, para que build y
    --write no toquen nada) con código 0, y lo que su comentario entre «» promete aparece en la salida."""
    import re as _re
    tmp = os.path.join(_TMP_ROOT, "h8readme")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    shutil.copy(os.path.join(ROOT, "tenaxo.py"), tmp)
    shutil.copytree(os.path.join(ROOT, "ejemplos"), os.path.join(tmp, "ejemplos"))
    text = open(os.path.join(ROOT, "README.es.md"), encoding="utf-8").read()
    blocks = _re.findall(r"```sh\n(.*?)```", text, _re.S)
    cmds = [ln for b in blocks for ln in b.splitlines() if ln.startswith(("./tenaxo.py ", "mkdir -p /tmp/tenaxo-salida"))]
    check("h8readme/hay-comandos", len(cmds) >= 14, str(len(cmds)))
    shutil.rmtree("/tmp/tenaxo-salida", ignore_errors=True)
    for ln in cmds:
        cmd, _, com = ln.partition("   #") if "   #" in ln else ln.partition(" #")
        env = dict(os.environ)
        r = subprocess.run(["bash", "-c", cmd.replace("./tenaxo.py", sys.executable + " ./tenaxo.py", 1) if cmd.startswith("./tenaxo.py") else cmd],
                           cwd=tmp, capture_output=True, stdin=subprocess.DEVNULL, timeout=300, env=env)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        want = _re.findall(r"«([^»]+)»", com)
        # la promesa de un comentario («...») debe cumplirse: el texto aparece en la salida (salvo las explicaciones de frase larga)
        miss = [x for x in want if len(x) < 30 and x not in out and not x.startswith("solo ")]
        check(f"h8readme/{cmd[:70]}", r.returncode == 0 and not miss and b"Traceback" not in r.stderr, repr((r.returncode, miss, out[:200])))
    for f in ("funding.csv", "finanzas.csv", "cartera.csv"):
        check(f"h8readme/datos/{f}", os.path.isfile(os.path.join(ROOT, "ejemplos", "datos", f)), "")
    shutil.rmtree("/tmp/tenaxo-salida", ignore_errors=True)


# ---------------------------------------------------------------- auditoría global r1 (B1, B2, M1–M4, m1–m7, o1–o6)
# Cada sección falla con la versión auditada (md5 447fbb1b…): TENAXO_TEST_TARGET=/ruta/tenaxo.py python3 tests/run_tests.py --only g1_...
G1_ENVFAIL = 69


def _g1_dir(name):
    d = os.path.join(_TMP_ROOT, name)
    shutil.rmtree(d, True)
    os.makedirs(d)
    return d


def _g1_write(path, data, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())
    if mode is not None:
        os.chmod(path, mode)
    return path


def _g1_notrace(r):
    return b"Traceback" not in r.stderr and b"Traceback" not in r.stdout


def _g1_temps(d):
    return sorted(x for x in os.listdir(d) if x.startswith("tenaxo-"))


def _g1_json(b):
    """El objeto JSON de una salida, o {} si no lo es (un fallo de la prueba, no una excepción)."""
    try:
        return json.loads(b.decode())
    except ValueError:
        return {}


def _g1_out(cmd, **kw):
    """stdout de un programa, o el error si no se puede ejecutar."""
    try:
        return subprocess.run(cmd, capture_output=True, **kw).stdout
    except OSError as e:
        return repr(e).encode()


HOLA = 'fn main() { print("hola ñ") }\n'


def g1_const():
    """B1: literales contra variables contra un modelo exacto, y los casos a mano."""
    d = _g1_dir("g1const")
    for i, (src, rc, out, err) in enumerate([
            ("print(-(-9223372036854775808))", 70, "", "línea 2: desbordamiento en - (Int)"),
            ("print(0 < - -9223372036854775808)", 70, "", "línea 2: desbordamiento en - (Int)"),
            ("let xs = [-((-9223372036854775808))]\n    print(xs)", 70, "", "línea 2: desbordamiento en - (Int)"),
            ('print("\\(-(-9223372036854775808))")', 70, "", "línea 2: desbordamiento en - (Int)"),
            ('print("abc"[-(-9223372036854775808)..3])', 70, "", "línea 2: desbordamiento en - (Int)"),
            ("print(-9223372036854775808, -(-9223372036854775807), - - -5, -(0))", 0, "-9223372036854775808 9223372036854775807 -5 0\n", ""),
            ("print(-(-170141183460469231731687303.715884105727))", 0, "170141183460469231731687303.715884105727\n", ""),
            ('print("abc"[-(-1)..3])', 0, "bc\n", "")]):
        p = _g1_write(f"{d}/m{i}.tnax", "fn main() {\n    " + src + "\n}\n")
        r = run(["run", p])
        check(f"g1/B1/{src[:50]}", r.returncode == rc and r.stdout.decode() == out and err in r.stderr.decode(), repr((r.returncode, r.stdout, r.stderr[:200])))
        r = run(["fmt", p])
        check(f"g1/B1/fmt/{src[:50]}", r.returncode == 0, repr(r.stderr[:200]))
    for args in (["20261", "1500"], ["20262", "300", "--sanitize"]):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tools", "fuzz_const.py"), *args, "--tenaxo", TENAXO[1]], capture_output=True)
        check(f"g1/B1/diferencial {' '.join(args)}", r.returncode == 0, r.stdout.decode()[-1500:])


def g1_pure():
    """M1: la rejilla de pureza y los dos programas de la auditoría."""
    d = _g1_dir("g1pure")
    p = _g1_write(f"{d}/p.tnax", """fn grita(x: Int) -> Int {
    print("EFECTO", x)
    return x
}
pure fn usa(g: pure fn(Int) -> Int) -> Int { return g(7) }
pure fn aplica[T](x: T, f: pure fn(T) -> Int) -> Int { return f(x) }
pure fn pura(h: fn(Int) -> Int) -> Int { return aplica(h, usa) }
fn main() { print(pura(grita)) }
""")
    r = run(["check", p, "--json"])
    check("g1/M1/auditoría", r.returncode == 1 and b'"K046"' in r.stdout, repr((r.returncode, r.stdout, r.stderr)))
    # las dos formas de un tipo comparten representación: su texto no depende de cuál apareció antes
    a = 'fn f(g: fn(Int) -> Int) -> Int { return g(1) }\npure fn h(g: pure fn(Int) -> Int) -> Int { return g(1) }\n'
    p = _g1_write(f"{d}/t.tnax", a + "fn main() {\n    print(h)\n    print(f)\n}\n")
    r = run(["run", p])
    check("g1/M1/texto de un tipo función", r.stdout == b"fn(fn(Int) -> Int) -> Int\n" * 2, repr((r.returncode, r.stdout, r.stderr)))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tools", "pure_grid.py"), "--tenaxo", TENAXO[1]], capture_output=True)
    check("g1/M1/rejilla", r.returncode == 0, r.stdout.decode()[-3000:] + r.stderr.decode()[-500:])


def g1_names():
    """M2: ningún nombre del usuario puede coincidir con uno generado."""
    d = _g1_dir("g1names")
    names = ["test_0", "test_1", "test_2", "ft0", "ft1", "t0", "t1", "fl_1", "l_1", "fa_main", "a_main", "a_f_x", "fi1_id", "i1_id", "k_init", "k_env",
             "k_top", "k_r", "k_old", "printf", "malloc", "type", "bsize", "int64_t", "bool", "INT64_MIN", "NULL", "errno", "unix", "linux", "asm",
             "e1", "d1", "i1", "ka1", "h", "b", "xs", "live", "ok_", "main_", "f_", "v_x", "hold_x"]
    ids = "".join(f"fn {n}(x: Int) -> Int {{ return x + {i} }}\n" for i, n in enumerate(names))
    fields = ", ".join(f"{n}: Int" for n in names)
    lits = ", ".join(f"{n}: {i}" for i, n in enumerate(names))
    calls = " + ".join(f"{n}(0)" for n in names)
    gen = "fn id[T](x: T) -> T { return x }\n"
    val = sum(range(len(names)))
    p = _g1_write(f"{d}/a.tnax", ids + gen + f"struct Campos {{ {fields} }}\nfn total() -> Int {{ return {calls} }}\n"
                  "test fn a() { assert_eq(total(), " + str(val) + ") }\ntest fn b() { assert_eq(test_1(2), 3) }\ntest fn test_0() { assert(true) }\n"
                  "test fn main() { assert(true) }\n"
                  f"fn main() {{\n    let s = Campos {{ {lits} }}\n    let g = [test_0, fa_main, k_init]\n    let l = fn(q: Int) -> Int {{ return q + s.k_env }}\n"
                  "    print(total(), id(map([1], g[1])), l(1), id(s.b))\n}\n")
    r = run(["test", p], timeout=120)
    check("g1/M2/tenaxo test", r.returncode == 0 and b"4 pasados, 0 fallados" in r.stdout, repr((r.returncode, r.stdout, r.stderr)))
    r = run(["run", p], timeout=120)
    want = f"{val} [{1 + names.index('fa_main')}] {1 + names.index('k_env')} {names.index('b')}\n"
    check("g1/M2/tenaxo run", r.returncode == 0 and r.stdout.decode() == want, repr((r.returncode, r.stdout, want, r.stderr)))
    # los mismos nombres como variables, parámetros y capturas
    body = "".join(f"    let {n} = p{i} + 1\n" for i, n in enumerate(names))
    p = _g1_write(f"{d}/b.tnax", "fn t(" + ", ".join(f"p{i}: Int" for i in range(len(names))) + ") -> Int {\n" + body
                  + f"    let suma = fn() -> Int {{ return {' + '.join(names)} }}\n    return suma()\n}}\n"
                  + "".join(f"fn u{i}({n}: Text) -> Text {{ return {n} + \"x\" }}\n" for i, n in enumerate(names))
                  + "fn main() { print(t(" + ", ".join(["1"] * len(names)) + "), u0(\"a\")) }\n")
    r = run(["run", p], timeout=120)
    check("g1/M2/variables", r.stdout.decode() == f"{2 * len(names)} ax\n", repr((r.returncode, r.stdout, r.stderr[:300])))


def g1_dos():
    """M3 y m3: tipos en forma de DAG y programas repetitivos, con tiempo límite (la versión auditada tarda minutos o no termina)."""
    d = _g1_dir("g1dos")

    def dag(kind, n):
        if kind == "enum":
            return ("enum E0 { A0(Int) }\n" + "".join(f"enum E{i} {{ A{i}(E{i - 1}, E{i - 1}) }}\n" for i in range(1, n + 1)) + "fn main() {\n    let s0 = A0(1)\n"
                    + "".join(f"    let s{i} = A{i}(s{i - 1}, s{i - 1})\n" for i in range(1, n + 1)) + "    print(1)\n}\n")
        leaf, wrap = {"Int": ("Int", "{}"), "Text": ("Text", "{}"), "Maybe": ("Int", "Maybe[{}]"), "List": ("Int", "List[{}]"),
                      "fn": ("Int", "fn({0}) -> {0}")}[kind]
        return (f"struct S0 {{ x: {leaf} }}\n" + "".join(f"struct S{i} {{ a: {wrap.format(f'S{i - 1}')}, b: {wrap.format(f'S{i - 1}')} }}\n" for i in range(1, n + 1))
                + "fn main() { print(1) }\n")
    big = {"Int": 17, "Text": 15, "Maybe": 15}      # último nivel que cabe en 1 MiB por valor
    for kind in ("Int", "Text", "Maybe", "List", "fn", "enum"):
        for n in (12, 18, 22, 40):
            p = _g1_write(f"{d}/{kind}{n}.tnax", dag(kind, n))
            try:
                r = run(["run", p], timeout=60)
            except subprocess.TimeoutExpired:
                check(f"g1/M3/DAG {kind} {n}", False, "no terminó en 60 s")
                continue
            ok_ = (r.returncode == 1 and b"error K036" in r.stderr if n > big.get(kind, 99) else r.returncode == 0 and r.stdout == b"1\n")
            check(f"g1/M3/DAG {kind} {n}", ok_ and _g1_notrace(r), repr((r.returncode, r.stdout, r.stderr[:300])))
    s0 = "\n    let s0 = S0 { x: 3 }\n"
    p = _g1_write(f"{d}/uso.tnax", dag("Int", 10).replace("print(1)", s0 + "".join(f"    let s{i} = S{i} {{ a: s{i - 1}, b: s{i - 1} }}\n" for i in range(1, 11))
                                                          + "    print(s10.a.b.a.b.a.b.a.b.a.b.x, len(text(s10)))\n"))
    r = run(["run", p, "--sanitize"], timeout=120)
    want = 5
    for i in range(1, 11):
        want = 2 * want + (13 if i > 0 else 0)
    check("g1/M3/DAG usado", r.returncode == 0 and r.stdout.startswith(b"3 "), repr((r.returncode, r.stdout, r.stderr[:300])))
    m = "fn main(ctx: Ctx) {\n"
    g = "use io\nfn g() -> Result[Int] { return Ok(1) }\n"
    read = lambda n: "".join(f"match r{i} {{\n Ok(q) => {{}}\n Err(e) => {{}} }}\n" for i in range(n))
    cases = {"let lambda × 4000": "use io\n" + m + "".join(f"let f{i} = fn(x: Int) -> Int {{ return x }}\n" for i in range(4000)) + "}\n",
             "Result y and × 2500": g + m + "let t = true\n" + "".join(f"let r{i} = g()\n" for i in range(2500))
             + "".join(f"let c{i} = t and t and t and t\n" for i in range(2500)) + read(2500) + "}\n",
             "Result y for × 2500": g + m + "".join(f"let r{i} = g()\n" for i in range(2500)) + "".join(f"for i{i} in 0..1 {{ let z = {i} }}\n" for i in range(2500))
             + read(2500) + "}\n",
             "Result y while con and × 1500": g + m + "var n = 0\n" + "".join(f"let r{i} = g()\n" for i in range(1500))
             + "".join(f"while n < 0 and n > {i} {{ n = n + 1 }}\n" for i in range(1500)) + read(1500) + "}\n"}
    for name, src in cases.items():
        p = _g1_write(f"{d}/c.tnax", src)
        t0 = os.times()
        try:
            r = run(["check", p], timeout=120)
            cpu = os.times().children_user - t0.children_user
            check(f"g1/m3/{name}", r.returncode == 0 and cpu < 25, repr((r.returncode, cpu, r.stderr[:200])))
        except subprocess.TimeoutExpired:
            check(f"g1/m3/{name}", False, "no terminó en 120 s")
    # llamada directa + map: la lambda no está exenta (§3 d); la versión auditada la aceptaba
    p = _g1_write(f"{d}/directa.tnax", 'use io\nfn main(ctx: Ctx) {\n    let f = fn(r: Result[Int]) -> Bool { return true }\n    let rs = [write_line(ctx, "a")]\n'
                  '    let n = filter(rs, f)\n    let b = f(write_line(ctx, "b"))\n}\n')
    r = run(["check", p])
    check("g1/m3/lambda llamada y pasada a filter", r.returncode == 1 and b"K055" in r.stderr, repr((r.returncode, r.stderr)))


FAKE_GCC = """#!/bin/sh
{ echo "CWD=$(pwd -P)"; for a in "$@"; do printf 'ARG=%s\\n' "$a"; done; env | sed 's/^/ENV=/'; echo "LIM=$(ulimit -v) $(ulimit -t)"; } >> LOGFILE
exec REALGCC "$@"
"""


def g1_gcc_input():
    """B2: qué recibe gcc (argumentos, carpeta, entorno) y nombres hostiles de archivo y de carpeta en run, build, c y test."""
    real = shutil.which("gcc")
    names = [b"@a", b"-x", b"-wrapper", b"a b", b"a\nb", b"\xff\xfe", b"@@", b"a,b", b"$(touch PWNED)", b"a;b", b"@f\xc3\xb1", b"\x1b[31mr", b"a'b\"c"]
    trap = b"prog -wrapper ./w.sh\n"
    src = 'fn main() { print("ok") }\ntest fn t() { assert(true) }\n'
    for nm in names:
        for where in ("archivo", "carpeta"):
            d = _g1_dir("g1in").encode()
            pwn = os.path.join(d, b"PWNED")
            base = d if where == "archivo" else os.path.join(d, nm)
            os.makedirs(base, exist_ok=True)
            rel = nm + b".tnax" if where == "archivo" else os.path.join(nm, b"app.tnax")
            _g1_write(os.path.join(d, rel), src)
            # el archivo que gcc leería como @archivo de opciones, y el «envoltorio» que ejecutaría
            bait = rel[1:-5]
            if bait and not bait.startswith(b"/") and not os.path.lexists(os.path.join(d, bait)):
                try:
                    _g1_write(os.path.join(d, bait), trap)
                except OSError:
                    pass
            _g1_write(os.path.join(d, b"w.sh"), b'#!/bin/sh\necho x > "' + pwn.replace(b"$", b"\\$") + b'"\nexec "$@"\n', 0o755)
            for cmd in ("run", "build", "c", "test"):
                before = set(os.listdir(d))
                r = subprocess.run([*TENAXO, cmd, rel], cwd=d, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
                exe = os.path.join(d, rel[:-5])
                good = {"run": r.stdout == b"ok\n", "build": r.stdout.startswith(b"binario: "), "c": b"int main" in r.stdout, "test": b"1 pasados" in r.stdout}[cmd]
                if cmd == "build" and good:
                    good = _g1_out([exe]) == b"ok\n"
                new = set(os.listdir(d)) - before - {rel[:-5]}
                check(f"g1/B2/{where} {nm!r} {cmd}", r.returncode == 0 and good and not new and not os.path.exists(pwn) and _g1_notrace(r)
                      and b"\x1b" not in r.stdout + r.stderr, repr((r.returncode, r.stdout[-200:], r.stderr[-300:], new, os.path.exists(pwn))))
    # -o con esos mismos nombres
    d = _g1_dir("g1o").encode()
    _g1_write(d + b"/f.tnax", src)
    _g1_write(d + b"/s", trap)
    _g1_write(d + b"/w.sh", b"#!/bin/sh\ntouch PWNED\nexec \"$@\"\n", 0o755)
    for out in (b"@s", b"-s", b"s t", b"s\nt", b"\xfe\xff"):
        r = subprocess.run([*TENAXO, "build", b"f.tnax", b"-o", out], cwd=d, capture_output=True, timeout=60)
        check(f"g1/B2/-o {out!r}", r.returncode == 0 and os.path.isfile(d + b"/" + out) and not os.path.exists(d + b"/PWNED")
              and _g1_out([d + b"/" + out]) == b"ok\n", repr((r.returncode, r.stdout, r.stderr[:300])))
    # entorno: nada del usuario llega a gcc, salvo las carpetas absolutas de PATH
    d = _g1_dir("g1env")
    log, fake, evil, proj = f"{d}/log", f"{d}/bin", f"{d}/evil", f"{d}/proyecto secreto"
    _g1_write(f"{fake}/gcc", FAKE_GCC.replace("LOGFILE", log).replace("REALGCC", real), 0o755)
    for inc in ("stdint.h", "stdio.h", "string.h"):
        _g1_write(f"{evil}/{inc}", "#error CABECERA AJENA\n")
    for tool in ("cc1", "as", "ld", "collect2"):
        _g1_write(f"{evil}/{tool}", f"#!/bin/sh\ntouch {d}/PWNED\nexit 1\n", 0o755)
    _g1_write(f"{proj}/f.tnax", src)
    _g1_write(f"{proj}/gcc", f"#!/bin/sh\ntouch {d}/PWNED\nexec {real} \"$@\"\n", 0o755)
    hostile = {k: evil for k in ("CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "OBJC_INCLUDE_PATH", "LIBRARY_PATH", "COMPILER_PATH", "LD_RUN_PATH",
                                 "LD_LIBRARY_PATH", "GCC_ROOT")}
    hostile.update({"GCC_EXEC_PREFIX": evil + "/", "CC": f"{proj}/gcc", "CFLAGS": "-wrapper x", "DEPENDENCIES_OUTPUT": f"{d}/deps", "SUNPRO_DEPENDENCIES": f"{d}/deps2",
                    "GCC_COMPARE_DEBUG": "-gtoggle", "COLLECT_GCC_OPTIONS": "'-wrapper'", "LDFLAGS": "-x", "SECRETO": "no", "GCC_COLORS": "x", "SOURCE_DATE_EPOCH": "1",
                    "LANG": "es_ES.UTF-8", "TMPDIR": _TMP_ROOT})
    for cmd in (["run"], ["build"], ["test"], ["run", "--sanitize"]):
        if os.path.exists(log):
            os.unlink(log)
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("LD_")}, **hostile, "PATH": f".::rel:{fake}:{os.environ['PATH']}"}
        r = subprocess.run([*TENAXO, cmd[0], "f.tnax", *cmd[1:]], cwd=proj, capture_output=True, env=env, timeout=120)
        lines = open(log, errors="surrogateescape").read().split("\n") if os.path.exists(log) else []
        envs = {ln[4:].split("=", 1)[0] for ln in lines if ln.startswith("ENV=")}
        args = [ln[4:] for ln in lines if ln.startswith("ARG=")]
        path = next((ln[9:] for ln in lines if ln.startswith("ENV=PATH=")), "")
        tag = "g1/B2/entorno " + " ".join(cmd)
        check(tag, r.returncode == 0 and lines and envs <= {"PATH", "LC_ALL", "LANG", "TMPDIR", "PWD", "OLDPWD", "SHLVL", "_"}
              and all(p.startswith("/") for p in path.split(":")), repr((r.returncode, r.stderr[:300], sorted(envs), path[:100])))
        check(tag + ": argumentos sin rutas", args[-3:] == ["-o", "prog", "prog.c"] and not any("/" in a or a.startswith("@") for a in args)
              and "CWD=" + proj not in lines, repr(args))
        check(tag + ": nada ajeno se ejecuta ni se escribe", not os.path.exists(f"{d}/PWNED") and not os.path.exists(f"{d}/deps"), "")
        lim = next((ln[4:].split() for ln in lines if ln.startswith("LIM=")), ["?", "?"])
        want = ["2097152", "240"] if "--sanitize" in cmd else ["1048576", "120"]
        check(tag + ": límites", lim == want, repr(lim))


def g1_build_out():
    """B2/o1: lo que `build` promete sobre el archivo de salida, ahora que lo coloca Tenaxo y no gcc."""
    import stat
    d = _g1_dir("g1out")
    f = _g1_write(f"{d}/f.tnax", HOLA)
    b = lambda *a, **k: subprocess.run([*TENAXO, "build", *a], capture_output=True, cwd=d, timeout=60, **k)
    _g1_write(f"{d}/dato", "importante")
    os.symlink("dato", f"{d}/enlace")
    r = b("f.tnax", "-o", "enlace")
    check("g1/out/enlace simbólico: se sustituye el enlace", r.returncode == 0 and not os.path.islink(f"{d}/enlace") and open(f"{d}/dato").read() == "importante", repr(r))
    os.symlink("f.tnax", f"{d}/alfuente")
    r = b("f.tnax", "-o", "alfuente")
    check("g1/out/enlace al fuente", r.returncode == 2 and open(f).read() == HOLA and "propio archivo fuente" in r.stderr.decode(), repr(r))
    os.link(f, f"{d}/duro")
    r = b("f.tnax", "-o", "duro")
    check("g1/out/enlace duro al fuente", r.returncode == 2 and open(f).read() == HOLA, repr(r))
    for um, mode in ((0o022, 0o755), (0o077, 0o700), (0, 0o777)):
        r = b("f.tnax", "-o", "um", preexec_fn=lambda: os.umask(um))
        check(f"g1/out/umask {um:03o}", r.returncode == 0 and stat.S_IMODE(os.stat(f"{d}/um").st_mode) == mode, oct(os.stat(f"{d}/um").st_mode))
    r = b("f.tnax", "-o", "/dev/null")
    check("g1/out//dev/null", r.returncode == 0 and stat.S_ISCHR(os.stat("/dev/null").st_mode), repr(r))
    os.mkfifo(f"{d}/fifo")
    r = b("f.tnax", "-o", "fifo")
    check("g1/out/FIFO", r.returncode == 2 and stat.S_ISFIFO(os.stat(f"{d}/fifo").st_mode), repr(r))
    # sobre un binario en marcha (ETXTBSY si se escribiera dentro)
    w = _g1_write(f"{d}/w.tnax", "fn main() { match read_line() {\n Some(x) => { print(x) }\n None => { } } }\n")
    b("w.tnax")
    p = subprocess.Popen([f"{d}/w"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    r = b("w.tnax")
    o, _ = p.communicate(b"sigo\n")
    check("g1/out/binario en marcha", r.returncode == 0 and o == b"sigo\n", repr((r, o)))
    # o1
    _g1_write(f"{d}/datos.csv", "a,b\n")
    _g1_write(f"{d}/datos.csv.tnax", HOLA)
    r = b("datos.csv.tnax")
    check("g1/o1/no pisa datos.csv", r.returncode == 2 and open(f"{d}/datos.csv").read() == "a,b\n" and "-o" in r.stderr.decode(), repr(r))
    r = b("datos.csv.tnax", "-o", "datos.csv")
    check("g1/o1/con -o sí", r.returncode == 0 and open(f"{d}/datos.csv", "rb").read(4) == b"\x7fELF", repr(r))
    r = b("datos.csv.tnax")
    check("g1/o1/reconstruir sobre un binario", r.returncode == 0, repr(r))
    check("g1/out/sin restos", not [x for x in os.listdir(d) if ".tmp" in x], repr(os.listdir(d)))
    # o5: el binario de --sanitize no lleva la carpeta temporal ni la de trabajo
    for fl in ([], ["--sanitize"]):
        r = b("f.tnax", "-o", "san", *fl)
        data = open(f"{d}/san", "rb").read()
        check(f"g1/o5/rutas en el binario {fl}", r.returncode == 0 and _TMP_ROOT.encode() not in data and d.encode() not in data and b"tenaxo-tests" not in data, "")
    # sin ser root: carpeta sin escritura pero archivo escribible; carpeta sin escritura
    if os.geteuid() == 0:
        import tempfile as _tf
        pub = _tf.mkdtemp(prefix="tenaxo-pub-", dir="/tmp")
        try:
            os.chmod(pub, 0o755)
            shutil.copy(TENAXO[1], f"{pub}/tenaxo.py")
            os.chmod(f"{pub}/tenaxo.py", 0o755)
            _g1_write(f"{pub}/ro/f.tnax", HOLA)
            _g1_write(f"{pub}/ro/f", b"\x7fELFviejo", 0o666)
            os.chmod(f"{pub}/ro", 0o555)
            env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
            as_nobody = lambda *a: subprocess.run([sys.executable, f"{pub}/tenaxo.py", *a], capture_output=True, cwd=pub, env=env, user=65534, group=65534, extra_groups=[])
            r = as_nobody("build", "ro/f.tnax", "-o", "ro/nuevo")
            check("g1/out/nobody: carpeta de solo lectura", r.returncode == 2 and _g1_notrace(r) and "carpeta" in r.stderr.decode(), repr(r))
            r = as_nobody("run", "ro/f.tnax")
            check("g1/out/nobody: run", r.returncode == 0 and r.stdout.decode() == "hola ñ\n", repr(r))
        finally:
            shutil.rmtree(pub, True)


def g1_env():
    """M4: situaciones del equipo -> mensaje claro y código propio, sin trazas."""
    d = _g1_dir("g1envs")
    f = _g1_write(f"{d}/h.tnax", 'fn main() { print("hola ñ") }\ntest fn t() { assert(true) }\n')
    bad = _g1_write(f"{d}/ñ€.tnax", 'fn main() { let x = "ñ€" + 1 }\n')
    base = {k: v for k, v in os.environ.items() if not k.startswith("LC_") and k not in ("LANG", "LANGUAGE", "PYTHONUTF8", "PYTHONIOENCODING")}
    have = subprocess.run(["locale", "-a"], capture_output=True).stdout.decode("latin-1").split()
    locs = [{"LC_ALL": "C"}, {"LC_ALL": "POSIX"}, {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"},
            {"LC_ALL": "POSIX", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}, {"PYTHONIOENCODING": "ascii", "LC_ALL": "C"}, {"PYTHONIOENCODING": "latin-1"}]
    iso = [l for l in ("es_ES.iso88591", "es_ES", "en_US.iso88591", "de_DE", "fr_FR", *have) if l in have
           and subprocess.run(["locale", "charmap"], capture_output=True, env={**base, "LC_ALL": l}).stdout.startswith(b"ISO-8859")][:1]
    if not iso:
        print("aviso: el sistema no tiene ningún locale ISO-8859; no se prueba")
    locs += [{"LC_ALL": l, "PYTHONUTF8": "0"} for l in iso]
    for i, loc in enumerate(locs):
        env = {**base, **loc}
        tag = "g1/M4/" + " ".join(f"{k}={v}" for k, v in loc.items())
        go = lambda *a: subprocess.run([*TENAXO, *a], capture_output=True, env=env, cwd=d, timeout=60)
        r = go("run", f)
        check(tag + " run", r.returncode == 0 and r.stdout.decode("utf-8", "replace") == "hola ñ\n" and not r.stderr, repr(r))
        r = go("build", f, "-o", f"{d}/s{i}")
        check(tag + " build", r.returncode == 0 and os.path.exists(f"{d}/s{i}"), repr(r))
        r = go("test", f)
        check(tag + " test", r.returncode == 0 and b"1 pasados" in r.stdout, repr(r))
        r = go("c", f)
        check(tag + " c", r.returncode == 0 and "línea" in r.stdout.decode("utf-8", "replace"), repr(r)[:300])
        r = go("check", bad)
        check(tag + " error con ñ€", r.returncode == 1 and "ñ€.tnax:1:26: error K032" in r.stderr.decode("utf-8", "replace"), repr(r))
        r = go("check", bad, "--json")
        check(tag + " --json con ñ€", r.returncode == 1 and str(_g1_json(r.stdout).get("file")).endswith("ñ€.tnax"), repr(r))
        r = go("fmt", bad)
        check(tag + " fmt con ñ€", r.returncode == 0 and "ñ€" in r.stdout.decode("utf-8", "replace"), repr(r))
    # sin gcc
    os.makedirs(f"{d}/b")
    os.symlink(sys.executable, f"{d}/b/python3")
    go = lambda a, **k: subprocess.run([*TENAXO, *a], capture_output=True, cwd=d, timeout=60, **k)
    for cmd in ("run", "build", "test"):
        r = go([cmd, f], env={**os.environ, "PATH": f"{d}/b"})
        check(f"g1/M4/sin gcc {cmd}", r.returncode == G1_ENVFAIL and _g1_notrace(r) and "K903" in r.stderr.decode("utf-8", "replace") and "gcc" in r.stderr.decode("utf-8", "replace"), repr(r))
    r = go(["run", f, "--json"], env={**os.environ, "PATH": f"{d}/b"})
    check("g1/M4/sin gcc --json", r.returncode == G1_ENVFAIL and _g1_json(r.stdout).get("code") == "K903", repr(r))
    r = go(["check", f], env={**os.environ, "PATH": f"{d}/b"})
    check("g1/M4/check no necesita gcc", r.returncode == 0, repr(r))
    # stdout cerrado, lleno o tubería rota; stderr cerrado
    sh = lambda c: subprocess.run(["bash", "-c", c, "x", *TENAXO, f], capture_output=True, cwd=d, timeout=60)
    for cmd in ("check", "test", "c", "fmt", "build", "run"):
        for red, name in ((">&-", "cerrado"), (">/dev/full", "lleno")):
            r = sh(f'"$1" "$2" {cmd} "$3" {red}')
            check(f"g1/M4/stdout {name} {cmd}", r.returncode == 74 and _g1_notrace(r) and "error al escribir la salida" in r.stderr.decode("utf-8", "replace"), repr(r))
        r = sh(f'"$1" "$2" {cmd} "$3" 2>&-')
        check(f"g1/M4/stderr cerrado {cmd}", r.returncode == 0, repr(r)[:300])
    r = sh('"$1" "$2" check no_existe.tnax 2>&-')
    check("g1/M4/stderr cerrado: el error no sale por stdout", r.returncode == 1 and r.stdout == b"", repr(r))
    r = sh('"$1" "$2" c "$3" | { exec <&-; sleep 3; }; echo "${PIPESTATUS[0]}"')
    check("g1/M4/tubería cerrada", r.stdout.endswith(b"74\n") and _g1_notrace(r), repr(r))
    r = sh('"$1" "$2" run "$3" <&- >&- 2>&-; echo $? >&2')
    check("g1/M4/todo cerrado", r.stderr == b"74\n", repr(r))
    # m7 y otras opciones
    for v in ("1" * 5000, "²", "", "-5", "1e3", "0", "15", "1025", "99999999999999999999"):
        r = go(["run", f, f"--mem-limit={v}"])
        check(f"g1/m7/--mem-limit={v[:12]}", r.returncode == 2 and _g1_notrace(r), repr(r)[:300])
    r = go(["run", f, "--mem-limit=" + "0" * 5000 + "64"])
    check("g1/m7/ceros a la izquierda", r.returncode == 0, repr(r)[-300:])
    r = go(["run", f], env={**os.environ, "TENAXO_TEST_GCC_CPU": "²"})
    check("g1/m7/TENAXO_TEST_GCC_CPU no ASCII", r.returncode == 0, repr(r)[:300])
    # límite duro menor que el de Tenaxo (sin root, subirlo falla) y ulimit -f
    r = subprocess.run(["bash", "-c", 'ulimit -Hv 900000; ulimit -Ht 60; exec "$@"', "x", *TENAXO, "run", f], capture_output=True, timeout=60)
    check("g1/M4/límites duros heredados", r.returncode == 0, repr(r)[:400])
    r = subprocess.run(["bash", "-c", 'ulimit -f 4; exec "$@"', "x", *TENAXO, "run", f], capture_output=True, timeout=60)
    check("g1/M4/ulimit -f", r.returncode == G1_ENVFAIL and _g1_notrace(r), repr(r)[:400])
    # carpeta temporal noexec / llena (hace falta poder montar)
    if os.geteuid() == 0:
        for opts, name, cmds in (("noexec,size=50m", "noexec", ("run", "test")), ("size=20k", "llena", ("run", "build", "test")), ("size=40k", "llena al compilar", ("run",))):
            mp = f"{d}/mnt"
            os.makedirs(mp, exist_ok=True)
            if subprocess.run(["mount", "-t", "tmpfs", "-o", opts, "tmpfs", mp], capture_output=True).returncode:
                print("aviso: sin permiso para montar; no se prueba TMPDIR", name)
                continue
            try:
                for cmd in cmds:
                    r = go([cmd, f, *(["-o", f"{d}/mm"] if cmd == "build" else [])], env={**os.environ, "TMPDIR": mp})
                    check(f"g1/M4/TMPDIR {name} {cmd}", r.returncode == G1_ENVFAIL and _g1_notrace(r) and "TMPDIR" in r.stderr.decode("utf-8", "replace") and not _g1_temps(mp), repr((r, os.listdir(mp))))
            finally:
                subprocess.run(["umount", mp])
    r = go(["run", f], env={**os.environ, "TMPDIR": f"{d}/no-existe"})
    check("g1/M4/TMPDIR inexistente (se usa /tmp)", r.returncode == 0, repr(r)[:300])
    # o6 + última barrera
    _g1_write(f"{d}/roto/gcc", "#!/bin/sh\necho 'prog.c:1: error: raro' >&2\nexit 1\n", 0o755)
    r = go(["run", f, "--json"], env={**os.environ, "PATH": f"{d}/roto:{os.environ['PATH']}"})
    check("g1/o6/K901 con --json", r.returncode == 3 and _g1_json(r.stdout).get("code") == "K901", repr(r))


def _g1_wait(cond, secs=20):
    t0 = time.time()
    while time.time() - t0 < secs:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _g1_pids(mark):
    """Procesos vivos (no zombis) con `mark` en su línea de órdenes o como carpeta actual."""
    out = []
    for p in os.listdir("/proc"):
        if not p.isdigit() or int(p) == os.getpid():
            continue
        try:
            if open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[0] == "Z":
                continue
            if mark in open(f"/proc/{p}/cmdline", "rb").read() or mark in os.fsencode(os.readlink(f"/proc/{p}/cwd")):
                out.append(int(p))
        except OSError:
            pass
    return out


def g1_signals():
    """M4 (Ctrl-C), m4 y m5: una señal o un plazo vencido matan al programa, a gcc y a sus hijos, y borran la carpeta temporal."""
    d = _g1_dir("g1sig")
    loop = _g1_write(f"{d}/loop.tnax", "fn main() {\n    var i = 0\n    while i >= 0 { i = (i + 1) % 1000 }\n}\n")
    tst = _g1_write(f"{d}/t.tnax", "test fn a() {\n    var i = 0\n    while i >= 0 { i = (i + 1) % 1000 }\n}\n")
    _g1_write(f"{d}/lento/gcc", "#!/bin/sh\ntrap '' TERM INT HUP\nsleep 300 &\nsleep 300\n", 0o755)      # gcc con un hijo que no atiende señales
    slow = {**os.environ, "PATH": f"{d}/lento:{os.environ['PATH']}"}
    n = 0
    for args, env, what in ((["run", loop], None, "programa"), (["test", tst], None, "test"), (["run", loop], slow, "gcc"), (["build", loop], slow, "gcc build"),
                            (["run", loop, "--sanitize"], slow, "gcc --sanitize")):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
            if what not in ("programa", "gcc") and sig != signal.SIGTERM:
                continue
            n += 1
            tmp = _g1_dir(f"g1sig/tmp{n}")
            p = subprocess.Popen([*TENAXO, *args], env={**(env or os.environ), "TMPDIR": tmp}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/", start_new_session=True)
            busy = (lambda: any(b"sleep" in open(f"/proc/{x}/cmdline", "rb").read() for x in _g1_pids(tmp.encode()))) if env else \
                   (lambda: any(os.readlink(f"/proc/{x}/exe").endswith("/prog") for x in _g1_pids(tmp.encode())))

            def ready():
                try:
                    return busy()
                except OSError:
                    return False
            started = _g1_wait(ready)
            os.kill(p.pid, sig)
            try:
                _, err = p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                _, err = b"", b"(no termina)"
            clean = _g1_wait(lambda: not _g1_pids(tmp.encode()), 3)
            left = _g1_pids(tmp.encode())
            check(f"g1/m4/{what} {sig.name}", started and clean and p.returncode == 128 + sig and not os.listdir(tmp) and b"Traceback" not in err
                  and "interrumpido".encode() in err, repr((started, p.returncode, left, os.listdir(tmp), err[-200:])))
            for x in left:
                os.kill(x, signal.SIGKILL)
    # nohup: una SIGHUP ignorada se sigue ignorando
    tmp = _g1_dir("g1sig/nohup")
    corto = _g1_write(f"{d}/corto.tnax", 'fn main() { match read_line() {\n Some(x) => { print("sigo") }\n None => { } } }\n')
    p = subprocess.Popen(["bash", "-c", "trap '' HUP; exec \"$@\"", "x", *TENAXO, "run", corto], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env={**os.environ, "TMPDIR": tmp})
    _g1_wait(lambda: any(x != p.pid for x in _g1_pids(tmp.encode())))
    os.kill(p.pid, signal.SIGHUP)
    o, _ = p.communicate(b"x\n", timeout=20)
    check("g1/m4/nohup", p.returncode == 0 and o == b"sigo\n", repr((p.returncode, o)))
    # plazo de gcc (rebajado a 2 s solo para la prueba): K902 y ningún descendiente vivo, también con --sanitize
    for fl in ([], ["--sanitize"]):
        tmp = _g1_dir("g1sig/plazo")
        r = subprocess.run([*TENAXO, "run", loop, "--json", *fl], env={**slow, "TMPDIR": tmp, "TENAXO_TEST_GCC_CPU": "1"}, capture_output=True, timeout=60)
        left = _g1_pids(tmp.encode())
        check(f"g1/m5/plazo de gcc {fl}", r.returncode == 1 and b'"K902"' in r.stdout and not left and not os.listdir(tmp), repr((r, left)))
        for x in left:
            os.kill(x, signal.SIGKILL)


def g1_text():
    """m1 y m2: nada del fuente llega a la terminal sin filtrar, ni parte el registro de un assert."""
    d = _g1_dir("g1text")
    ctl = [chr(c) for c in [*range(1, 10), *range(11, 32), *range(127, 160), 0x61c, 0x200e, 0x200f, 0x2028, 0x2029, *range(0x202a, 0x202f), *range(0x2066, 0x206a), 0xfeff]]
    raw = lambda b: [hex(ord(c)) for c in b.decode() if c in ctl]
    alltext = "".join(ctl)
    srcs = {"K002 cadena": 'fn main() { let x "%s" }\n', "K010": 'fn main() { let x = 1 + ) "%s" }\n', "K014": 'fn main() { let x = "\\%s" }\n', "K001": "fn main() { let x = %s }\n",
            "K026": 'import "a%s.tnax"\nfn main() { }\n', "K091": 'use io\nfn main(ctx: Ctx) { match read_file(ctx, "/%s") {\n Ok(a) => {}\n Err(e) => {} } }\n',
            "comentario": "// %s\nfn main() { let x = 1 + true }\n"}
    for name, tpl in srcs.items():
        for piece in ([alltext] if name not in ("K014", "K001") else [c for c in ctl if c not in "\t\r"][::7]):
            p = _g1_write(f"{d}/a.tnax", tpl.replace("%s", piece))
            for cmd in (["check", p], ["check", p, "--json"], ["fmt", p, "--check"], ["test", p]):
                r = run(cmd)
                check(f"g1/m2/{name} {cmd[0]} {cmd[2:]}", not raw(r.stdout) and not raw(r.stderr.replace(b"\t", b" ")) and _g1_notrace(r), repr((raw(r.stdout), raw(r.stderr), r.stderr[:200])))
    p = _g1_write(f"{d}/j.tnax", 'fn main() { let x "\x1b[31m‮" }\n')
    r = run(["check", p, "--json"])
    check("g1/m2/--json conserva el valor", "\x1b[31m‮" in str(_g1_json(r.stdout).get("message")), repr(r.stdout))
    p = _g1_write(f"{d}/ruta\x1b[31m‮.tnax", "fn main() { let x = 1 + true }\n")
    for cmd in ("check", "run", "fmt", "test", "build"):
        r = run([cmd, p, *(["--check"] if cmd == "fmt" else [])])
        check(f"g1/m2/ruta {cmd}", not raw(r.stdout) and not raw(r.stderr), repr(r))
    # el registro del assert
    long = "ñ€😀" * 60
    p = _g1_write(f"{d}/t.tnax", f'test fn a() {{ assert_eq("a\t2\tx", "b\t3") }}\ntest fn b() {{ assert_eq("{alltext.replace(chr(10), "")}", "") }}\n'
                  f'test fn c() {{ assert_eq("{long}", "{long}x") }}\ntest fn d() {{ print("\u009b31m‮\x1b[0m") \n assert(false) }}\n')
    r = run(["test", p])
    out = r.stdout.decode()
    check("g1/m1/tabulador en el assert", 't.tnax:1: assert_eq("a\\t2\\tx", "b\\t3"): izquierda: "a\\t2\\tx"  derecha: "b\\t3"' in out, out[:400])
    check("g1/m2/tenaxo test sin controles", r.returncode == 1 and not raw(r.stdout), repr(raw(r.stdout)))
    check("g1/m1/no se parten caracteres", "�" not in out and "0 pasados, 4 fallados" in out, out[-900:])


def g1_spec():
    """m6: afirmaciones concretas de SPEC §1–§5c, ejecutadas (las que no tenían prueba propia, y los ejemplos del texto)."""
    d = _g1_dir("g1spec")
    src_tenaxo = open(TENAXO[1], encoding="utf-8").read()
    spec = open(os.path.join(ROOT, "SPEC.md"), encoding="utf-8").read()

    def code(src, cmd="check"):
        p = _g1_write(f"{d}/x.tnax", src)
        r = run([cmd, p, "--json"], timeout=300)
        j = _g1_json(r.stdout)
        return ("OK", None, None) if j.get("ok") else (j.get("code"), j.get("line"), j.get("col"))

    def is_(name, got, want):
        check("g1/spec/" + name, got == want, f"{got!r}, la SPEC dice {want!r}")
    m = lambda b: "fn main() {\n    " + b + "\n}\n"
    # §1
    is_("§1 1.000.000 bytes", code("fn main() { }\n//" + "x" * (1_000_000 - 16))[0], "OK")
    is_("§1 1.000.001 bytes", code("fn main() { }\n//" + "x" * (1_000_001 - 16))[0], "K000")
    base = 9        # fn main ( ) { } nl … eof
    is_("§1 120.000 piezas con líneas en blanco", code("fn main() { }\n" + "\n" * (120_000 - base + 1))[0], "OK")
    is_("§1 120.001 piezas", code("fn main() { }\n" + "// c\n" * (120_000 - base + 2)), ("K024", 1, 1))
    nest = lambda n: '"\\(' * n + "1" + ')"' * n
    is_("§1 33 interpolaciones", code(m(f"print({nest(33)})"))[0], "OK")
    is_("§1 34 interpolaciones", code(m(f"print({nest(34)})"))[0], "K016")
    is_("§1 257 paréntesis", code(m("print(" + "(" * 257 + "1" + ")" * 257 + ")"))[0], "OK")
    is_("§1 258 paréntesis", code(m("print(" + "(" * 258 + "1" + ")" * 258 + ")"))[0], "K016")
    blk = lambda n: "fn main() " + "{\nif true " * (n - 1) + "{ }" + "\n}" * (n - 1) + "\n"
    is_("§1 120 bloques en el cuerpo", code(blk(121))[0], "OK")
    is_("§1 121 bloques en el cuerpo", code(blk(122))[0], "K016")
    is_("§1 500 operaciones", code(m("print(1" + " + 1" * 500 + ")"))[0], "OK")
    is_("§1 501 operaciones", code(m("print(1" + " + 1" * 501 + ")"))[0], "K016")
    is_("§1 cadena else if", code(m("if false { }" + " else if false { }" * 2000))[0], "OK")
    is_("§1 Dec máximo", code(m("print(170141183460469231731687303.715884105727)"))[0], "OK")
    is_("§1 Dec máximo + 1", code(m("print(170141183460469231731687303.715884105728)"))[0], "K009")
    is_("§1 13 decimales", code(m("print(0.1234567890123)"))[0], "K009")
    is_("§1 Int", code(m("print(9_223_372_036_854_775_807)"))[0], "OK")
    is_("§1 struct de 1 MiB", code("struct S {\n" + "\n".join(f"a{i}: Dec" for i in range(8192)) + "\n}\nstruct T { " + ", ".join(f"a{i}: S" for i in range(8)) + " }\nfn main() { }\n")[0], "OK")
    is_("§1 struct de 1 MiB + 16", code("struct S {\n" + "\n".join(f"a{i}: Dec" for i in range(8192)) + "\n}\nstruct T { " + ", ".join(f"a{i}: S" for i in range(8))
                                      + ", b: Bool }\nfn main() { }\n")[0], "K036")
    for n in ("import", "pub", "as", "use", "test", "args", "write_err", "now_ms", "write_file", "Ctx"[:0] or "write"):
        is_(f"§1 '{n}' como nombre", code(m(f"let {n} = 1\n    print({n})"))[0], "OK")
    for n in "put remove has keys values map filter fold sort sort_by byte_at char_len find split join trim trim_start trim_end upper lower replace starts_with ends_with chars bytes pad_left pad_right repeat fmt_dec".split():
        is_(f"§1 '{n}' reservado", (code(m(f"let {n} = 1"))[0], code(f"fn {n}() {{ }}\nfn main() {{ }}\n")[0]), ("K023", "K011"))
    # §2–§4b: cada afirmación es un test de Tenaxo
    t = {
        "division": 'assert_eq(-7 / 2, -3)\nassert_eq(-7 % 2, -1)\nassert_eq(7 % -2, 1)',
        "dec trunca": 'assert_eq(1.0 / 3.0, 0.333333333333)\nassert_eq(-1.0 / 3.0, -0.333333333333)\nassert_eq(0.000001 * 0.0000001, 0.0)\nassert_eq(round(2.5, 0), 2.0)\nassert_eq(round(3.5, 0), 4.0)',
        "precedencia": 'assert_eq(10 - 3 - 2, 5)\nassert_eq(2 + 3 * 4 % 5, 4)\nassert_eq(not true == false, true)\nassert_eq(true or false and false, true)\nassert_eq(-2 * 3, -6)\nassert_eq(100 / 10 / 5, 2)\nassert_eq(1 + 2 < 4 and not false, true)',
        "menos postfijo": 'assert_eq(-[5, 6][1], -6)\nassert_eq(-len("abc"), -3)',
        "textos": 'assert_eq(text([1, 2, 3]), "\'[1, 2, 3]\'")\nassert_eq(text(Some(5)), "\'Some(5)\'")\nlet n: Maybe[Int] = None\nassert_eq(text(n), "\'None\'")\n'
                  'assert_eq(text({"a": 1}), "\'{\\"a\\": 1}\'")\nlet v: Map[Text, Int] = {}\nassert_eq(text(v), "\'{}\'")\nassert_eq(text(uno), "\'fn(Int) -> Int\'")\nassert_eq(text(B(2)), "\'B(2)\'")\n'
                  'assert_eq(text(["a\\0b\\r\\t\\n\\\\\\""]), "\'[\\"a\\\\x00b\\\\x0d\\\\t\\\\n\\\\\\\\\\\\\\"\\"]\'")',
        "map orden": 'var m = {1: 1, 2: 2, 3: 3}\nm = put(m, 1, 9)\nassert_eq(text(keys(m)), "\'[1, 2, 3]\'")\nm = put(remove(m, 1), 1, 0)\nassert_eq(text(keys(m)), "\'[2, 3, 1]\'")',
        "parse": 'assert_eq(text([parse_int("007"), parse_int("+1"), parse_int(" 1"), parse_int("-0"), parse_int("9223372036854775808"), parse_int("-9223372036854775808")]),'
                 ' "\'[Some(7), None, None, Some(0), None, Some(-9223372036854775808)]\'")\nassert_eq(text([parse_dec("1"), parse_dec("1."), parse_dec(".5"), parse_dec("-01.50"), parse_dec("1e3")]), "\'[Some(1.0), None, None, Some(-1.5), None]\'")',
        "recortes": 'let s = "año"\nassert_eq(s[0..1] + s[1..3], "añ")\nassert_eq(text([byte_at(s, 1), byte_at(s, 9), char_len(s, 1), char_len(s, 2)]), "\'[Some(195), None, Some(2), None]\'")',
        "find": 'assert_eq(text([find("abc", "c"), find("", ""), find("abc", ""), find("abc", "x")]), "\'[Some(2), Some(0), Some(0), None]\'")',
        "split": 'assert_eq(text(split("a,,b,", ",")), "\'[\\"a\\", \\"\\", \\"b\\", \\"\\"]\'")\nassert_eq(len(split("", ",")), 1)\nassert_eq(len(split(",", ",")), 2)\nassert_eq(len(split("", "")), 0)\nassert_eq(len(split("aé", "")), 2)',
        "join y trim": 'let v: List[Text] = []\nassert_eq(join(v, ","), "")\nassert_eq(join(["a", "b"], ""), "ab")\nassert_eq(trim(" \\t a b\\n"), "a b")\nassert_eq(trim_start("  a ") + "|", "a |")',
        "upper": 'assert_eq(upper("straße"), "STRAßE")\nassert_eq(lower("ÁB"), "Áb")',
        "replace": 'assert_eq(replace("aaaa", "aa", "b"), "bb")\nassert_eq(replace("abc", "", "x"), "abc")\nassert_eq(replace("abc", "b", ""), "ac")',
        "chars y bytes": 'assert_eq(text(chars("aé€𝄞")), "\'[\\"a\\", \\"é\\", \\"€\\", \\"𝄞\\"]\'")\nassert_eq(text(bytes("é")), "\'[195, 169]\'")\nassert(starts_with("a", "") and ends_with("a", "") and not starts_with("a", "ab"))',
        "pad": 'assert_eq(pad_right("x", 5, "ab"), "xabab")\nassert_eq(pad_left("abc", 2, " "), "abc")\nassert_eq(pad_left("é", 3, "·"), "··é")\nassert_eq(pad_left("a", 9, ""), "a")\nassert_eq(repeat("ab", 3) + repeat("x", -1), "ababab")',
        "fmt_dec": 'assert_eq(fmt_dec(2.5, 0), "2")\nassert_eq(fmt_dec(3.5, 0), "4")\nassert_eq(fmt_dec(1.005, 2), "1.00")\nassert_eq(fmt_dec(-12.3456, 3), "-12.346")\nassert_eq(fmt_dec(1.5, 14), "1.50000000000000")\n'
                   'assert_eq(fmt_dec(-0.001, 2), "0.00")\nassert_eq(fmt_dec(1.5, -3), "2")\nassert_eq(fmt_dec(170141183460469231731687303.715884105727, 0), "170141183460469231731687304")',
        "hof": 'assert_eq(text(sort_by([B(3), A, B(1)], fn(x: E, y: E) -> Bool { return false })), "\'[B(3), A, B(1)]\'")\nassert_eq(fold([1, 2, 3], 0, fn(a: Int, x: Int) -> Int { return a * 10 + x }), 123)',
        "orden de evaluación": 'assert_eq(text(E2 { b: 1, a: 2 }), "\'E2{a: 2, b: 1}\'")\nassert_eq(text(opcional(None)), "\'None\'")\nassert_eq(text(opcional(Some(4))), "\'Some(-4)\'")',
        "sin alias de lista": 'let xs = [1, 2]\nlet ys = push(xs, 3)\nlet zs = push(xs, 4)\nassert_eq(text([xs, ys, zs]), "\'[[1, 2], [1, 2, 3], [1, 2, 4]]\'")',
    }
    body = "enum E { A, B(Int) }\nstruct E2 { a: Int, b: Int }\nfn uno(x: Int) -> Int { return x }\nfn opcional(m: Maybe[Int]) -> Maybe[Int] { return Some(-m?) }\n"
    body += "".join(f"test fn t{i}() {{\n{b}\n}}\n" for i, b in enumerate(t.values()))
    p = _g1_write(f"{d}/t.tnax", body)
    r = run(["test", p], timeout=120)
    out = r.stdout.decode()
    for i, n in enumerate(t):
        check(f"g1/spec/§2–§4b {n}", f"  ok      t{i}\n" in out, out[-1500:] + r.stderr.decode()[-500:])
    is_("§3 [f, p] sin tipo común", code("fn f(x: Int) -> Int { return x }\npure fn g(x: Text) -> Int { return 1 }\nfn main() { let x = [f, g] }\n")[0], "K048")
    is_("§2 límites literales de un recorte", (code(m('print("año"[0..2])'))[0], code(m('print("a"[0..2])'))[0]), ("K082", "K083"))
    is_("§2 0 - 9223372036854775808", code(m("print(0 - 9223372036854775808)"))[0], "K008")
    is_("§5d parámetros en varias líneas", code("fn f(a: Int,\n b: Int) { }\nfn main() { }\n")[0], "K003")
    # §5.6: los avisos
    ns = {}
    exec(src_tenaxo[src_tenaxo.index("CFLAGS = ["):src_tenaxo.index("STRICT_C = ")], ns)
    is_("§5.6 avisos desactivados y de flujo", (sum(f.startswith("-Wno-") for f in ns["CFLAGS"]), len(ns["FLOW_WARNINGS"])), (7, 15))
    # §5.7: importaciones por tipo de programa
    P = "fn p(r: Result[Int]) {\n    match r {\n        Ok(a) => { }\n        Err(e) => { }\n    }\n}\n"
    io = lambda b: "use io\n" + P + "fn main(ctx: Ctx) {\n    " + b + "\n}\n"
    progs = {"sin use io": m('print("a")'), "io sin archivos": io('p(write_line(ctx, "a"))'), "args": io("match args(ctx) {\n        Ok(a) => { p(write_line(ctx, text(len(a)))) }\n        Err(e) => { }\n    }"),
             "stderr": io('p(write_err(ctx, "a"))'), "reloj": io("p(now_ms(ctx))"), "archivos": io('p(write_file(ctx, "a", "b"))\n    match read_file(ctx, "a") {\n        Ok(a) => { }\n        Err(e) => { }\n    }')}
    imp = {}
    for n, s in progs.items():
        p = _g1_write(f"{d}/i.tnax", s)
        r = run(["build", p, "-o", f"{d}/i"])
        imp[n] = _imports(f"{d}/i") if r.returncode == 0 else {"no compila " + r.stderr.decode()[:200]}
    never = {"socket", "connect", "execve", "system", "fork", "getenv", "time", "gettimeofday", "unlink", "rename", "chmod", "stat", "statfs", "getpid", "ftruncate", "poll"}
    files = {"open", "openat", "close", "read", "fstat", "memchr", "strchr", "__errno_location", "faccessat", "fchmod", "renameat", "unlinkat", "fstatfs", "getrandom", "fchown"}
    for n, x in imp.items():
        check(f"g1/spec/§5.7 {n}: prohibidas", not x & never and len(x) > 5, repr(x & never or x))
        check(f"g1/spec/§5.7 {n}: clock_gettime", ("clock_gettime" in x) == (n == "reloj"), "")
        if n != "archivos":
            check(f"g1/spec/§5.7 {n}: sin archivos", not x & {"open", "openat", "fstat"}, repr(x & files))
    norm = lambda x: {re_.sub("", y) for y in x}
    import re as _re
    re_ = _re.compile(r"^__|_chk$|64$|_2$")
    more = norm(imp["archivos"]) - norm(imp["io sin archivos"]) - norm(imp["args"]) - norm(files) - {"errno_location"}
    is_("§5.7 archivos: solo añade lo que dice", sorted(more), [])
    # §5c
    mods = _g1_dir("g1spec/mods")
    for i in range(63):
        _g1_write(f"{mods}/m{i}.tnax", f"pub fn f() -> Int {{ return {i} }}\n")
    imps = lambda n: "".join(f'import "m{i}.tnax"\n' for i in range(n))
    r = run(["check", _g1_write(f"{mods}/main.tnax", imps(63) + "fn main() { print(m62.f()) }\n"), "--json"])
    is_("§5c 64 módulos", (r.returncode, len(_g1_json(r.stdout).get("modules", []))), (0, 64))
    _g1_write(f"{mods}/m63.tnax", "pub fn f() -> Int { return 1 }\n")
    r = run(["check", _g1_write(f"{mods}/main.tnax", imps(64) + "fn main() { }\n"), "--json"])
    is_("§5c 65 módulos", _g1_json(r.stdout).get("code"), "K029")
    for n, want in ((31, 0), (32, 1)):
        for i in range(n):
            _g1_write(f"{mods}/c{i}.tnax", (f'import "c{i + 1}.tnax"\n' if i + 1 < n else "") + "pub fn f() -> Int { return 1 }\n")
        r = run(["check", _g1_write(f"{mods}/main.tnax", 'import "c0.tnax"\nfn main() { }\n')])
        is_(f"§5c cadena de {n} + principal", r.returncode, want)
    # frases que la auditoría encontró falsas: no vuelven al documento
    for bad_ in ("`write_file` no es atómico", "mientras se escribe no se detecta", "no se pidieron", "entorno ni reloj, y los archivos"):
        check(f"g1/spec/m6 «{bad_}»", bad_ not in spec, "sigue en SPEC.md")


# ---------------------------------------------------------------- corrección de la auditoría global r2 (secciones g2_*)
def g2_prop():
    """M1/m1: la regla de propiedad de los temporales. Diferencial de tests/tools/gen_prop.py contra «copia siempre» (tres de cada cuatro
    con --sanitize y recuento de fugas, el resto con -O2). La pasada larga y los mutantes se lanzan a mano (prop_diff.py, prop_mutantes.py)."""
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tools", "prop_diff.py"), "0", "60", "--tenaxo", TENAXO[1], "--dir", _g1_dir("g2prop")],
                       capture_output=True, text=True, timeout=1800)
    q = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tools", "prop_lineal.py"), "--tenaxo", TENAXO[1]], capture_output=True, text=True, timeout=1800)
    check("g2/M1/rejilla de coste (56 formas)", q.returncode == 0 and "formas: 56, no lineales: 0" in q.stdout, (q.stdout + q.stderr)[-1500:])
    check("g2/M1/diferencial de propiedad", r.returncode == 0 and "resumen:" in r.stdout, (r.stdout + r.stderr)[-1500:])


def g2_tail():
    """Llamadas de cola entre dos funciones con 1 millón de niveles: ni la regla de propiedad las pierde ni el struct recién construido
    (que antes agotaba la memoria) las impide."""
    d = _g1_dir("g2tail")
    head = "struct S { xs: List[Int], n: Int }\nstruct T { xs: List[Int], t: Text }\n"
    for name, ty, ini, pre, arg in (
            ("List", "List[Int]", "[]", "", "push(x, len(x))"), ("Map", "Map[Int, Int]", "{}", "", "put(x, n % 9, n)"), ("Maybe", "Maybe[List[Int]]", "Some([1])", "", "x"),
            ("let List", "List[Int]", "[]", "let y = push(x, n)", "y"), ("struct nuevo", "S", "S { xs: [], n: 0 }", "", "S { xs: push(x.xs, n), n: x.n }"),
            ("let struct", "S", "S { xs: [], n: 0 }", "let y = S { xs: push(x.xs, n), n: x.n }", "y"), ("struct con Text", "T", 'T { xs: [], t: "a" + "b" }', "", "T { xs: push(x.xs, n), t: x.t }"),
            ("condición con temporal", "List[Int]", "[]", 'if len("a" + "\\(n)") > 100 { return x }', "push(x, 1)"),
            ("asignación con temporal", "List[Int]", "[]", 'var m = 0\n    m = len("a" + "\\(n)")', "push(x, m)")):
        fs = "".join(f"fn {a}(x: {ty}, n: Int) -> {ty} {{\n    if n <= 0 {{ return x }}\n    {pre}\n    return {b}({arg}, n - 1)\n}}\n" for a, b in (("ida", "vuelta"), ("vuelta", "ida")))
        r = run(["run", _g1_write(f"{d}/a.tnax", head + fs + f'fn main() {{\n    let r = ida({ini}, 1000000)\n    print("fin")\n}}\n')], timeout=120)
        check(f"g2/M1/cola mutua: {name}", r.stdout == b"fin\n", repr((r.returncode, r.stderr[-150:])))


def g2_types():
    """m4 y o3: el tipo común no depende del orden en que se escriben los elementos, los valores o los argumentos."""
    import itertools
    d = _g1_dir("g2types")
    head = ("pure fn p(x: Int) -> Int { return x }\nfn f(x: Int) -> Int { return x + 1 }\nfn id[T](x: T) -> T { return x }\n"
            "fn dos[T](x: T, y: T) -> List[T] { return [x, y] }\nfn tres[T](x: T, y: T, z: T) -> List[T] { return [x, y, z] }\n")
    sets = [(["p", "f", "id"], "List[fn(Int) -> Int]", 1), (["[p]", "[f]", "[]"], "List[List[fn(Int) -> Int]]", 1), (["None", "Some(p)", "Some(f)"], "List[Maybe[fn(Int) -> Int]]", 1),
            (["Err(\"x\")", "Ok([])", "Ok([1])"], "List[Result[List[Int]]]", 1), (["{}", "{1: [p]}", "{2: [f]}"], "List[Map[Int, List[fn(Int) -> Int]]]", 1),
            (["[[]]", "[[], [Some(1)]]", "[[None]]"], "List[List[List[Maybe[Int]]]]", 1), (["[1]", "[\"a\"]", "[]"], "", 0), (["None", "None", "None"], "", 0),
            (["[p]", "[None]", "[]"], "", 0)]
    for els, t, good in sets:
        got = {}
        for q in itertools.permutations(els):
            for form in ("[{}, {}, {}]", "values({{1: {}, 2: {}, 3: {}}})", "tres({}, {}, {})"):
                src = head + f"fn main() {{\n    let r = {form.format(*q)}\n    " + (f"let s: {t} = r\n    print(len(s))\n}}\n" if good else "print(len(r))\n}\n")
                r = run(["check", _g1_write(f"{d}/a.tnax", src), "--json"])
                got.setdefault(_g1_json(r.stdout).get("code", "OK" if r.returncode == 0 else "?"), []).append(form.format(*q))
        check(f"g2/m4/{els}", (set(got) == {"OK"}) if good else "OK" not in got and len(got) <= 2, repr({k: v[:2] for k, v in got.items()}))
    # el orden de evaluación sigue siendo el del código aunque el tipo de un elemento se decida después
    src = ("fn e(x: Text) -> Text {\n    print(x)\n    return x\n}\nfn n(x: Int) -> Result[Int] {\n    print(x)\n    return Ok(x)\n}\n"
           'fn main() {\n    print([Err(e("a")), n(1), Err(e("b"))])\n    print({len(e("k")): Err(e("c")), 2: n(2)})\n}\n')
    r = run(["run", _g1_write(f"{d}/orden.tnax", src)])
    check("g2/m4/orden de evaluación", r.stdout.decode() == 'a\n1\nb\n[Err("a"), Ok(1), Err("b")]\nk\nc\n2\n{1: Err("c"), 2: Ok(2)}\n', repr(r))
    # o3: fold con un inicial `pure`; y lo que sigue siendo un error
    for ini, body, rc in (("p", "fn(a: fn(Int) -> Int, x: Int) -> fn(Int) -> Int { return f }", 0), ("f", "fn(a: fn(Int) -> Int, x: Int) -> pure fn(Int) -> Int { return p }", 0),
                          ("f", "fn(a: pure fn(Int) -> Int, x: Int) -> pure fn(Int) -> Int { return a }", 1), ("p", "fn(a: pure fn(Int) -> Int, x: Int) -> fn(Int) -> Int { return f }", 1)):
        r = run(["check", _g1_write(f"{d}/fold.tnax", head + f"fn main() {{\n    let g = fold([1], {ini}, {body})\n    print(g(1))\n}}\n"), "--json"])
        check(f"g2/o3/fold({ini}, {body[:44]}…)", r.returncode == rc and (rc == 0 or b"K046" in r.stdout), repr(r.stdout))


def _g2_mount(mp, opts):
    os.makedirs(mp, exist_ok=True)
    if os.geteuid() != 0 or subprocess.run(["mount", "-t", "tmpfs", "-o", opts, "tmpfs", mp], capture_output=True).returncode:
        print("aviso: sin permiso para montar; se salta", mp)
        return False
    return True


def g2_build():
    """`build` no pierde ni deja a medias el archivo anterior, no escribe a través de un enlace duro y no abre FIFO ni dispositivos (m3)."""
    d = _g1_dir("g2build")
    f = _g1_write(f"{d}/f.tnax", HOLA)
    elf = b"\x7fELF" + b"viejo" * 1000
    b = lambda *a, **k: subprocess.run([*TENAXO, "build", *a], capture_output=True, cwd=k.pop("cwd", d), timeout=20, **k)

    def intact(name, r, path, want, ino, where):
        got = open(path, "rb").read()
        check(f"g2/build/{name}", r.returncode == 2 and got == want and os.lstat(path).st_ino == ino and _g1_notrace(r)
              and not [x for x in os.listdir(where) if x.endswith(".tmp")], repr((r, len(got), os.listdir(where))))
    # disco lleno: con un programa anterior ejecutable, uno que no lo es y uno con otro nombre
    mp = f"{d}/lleno"
    if _g2_mount(mp, "size=24k"):
        try:
            for mode, name in ((0o755, "ejecutable"), (0o644, "no ejecutable")):
                p = _g1_write(f"{mp}/prog", elf, mode)
                intact(f"disco lleno, destino {name}", b("f.tnax", "-o", p), p, elf, os.stat(p).st_ino, mp)
        finally:
            subprocess.run(["umount", mp])
    # enlace duro: el otro nombre conserva su contenido
    _g1_write(f"{d}/uno", elf, 0o755)
    os.link(f"{d}/uno", f"{d}/dos")
    r = b("f.tnax", "-o", "uno")
    check("g2/build/enlace duro", r.returncode == 0 and open(f"{d}/dos", "rb").read() == elf and _g1_out([f"{d}/uno"]).decode() == "hola ñ\n", repr(r))
    # m3: el destino es (un enlace a) una FIFO o un dispositivo; no se abre
    os.mkfifo(f"{d}/fifo")
    os.symlink("fifo", f"{d}/a")
    _g1_write(f"{d}/a.tnax", HOLA)
    for args, rc in ((["a.tnax"], 2), (["a.tnax", "-o", "fifo"], 2), (["a.tnax", "-o", "a"], 0)):
        try:
            r = b(*args)
        except subprocess.TimeoutExpired:
            r = subprocess.CompletedProcess(args, "colgado", b"", b"")
        check(f"g2/m3/{' '.join(args)}", r.returncode == rc and not os.path.islink(f"{d}/fifo") and __import__("stat").S_ISFIFO(os.stat(f"{d}/fifo").st_mode), repr(r))
    os.symlink("/dev/zero", f"{d}/z")
    _g1_write(f"{d}/z.tnax", HOLA)
    r = b("z.tnax")
    check("g2/m3/enlace a un dispositivo", r.returncode == 2 and os.path.islink(f"{d}/z"), repr(r))
    # como otro usuario: carpeta sin escritura, archivo ajeno en una carpeta «sticky», enlace suyo a un archivo ajeno (o1)
    if os.geteuid() == 0:
        pub = tempfile.mkdtemp(prefix="tenaxo-pub-", dir="/tmp")
        try:
            os.chmod(pub, 0o755)
            shutil.copy(TENAXO[1], f"{pub}/tenaxo.py")
            os.chmod(f"{pub}/tenaxo.py", 0o755)
            src = _g1_write(f"{pub}/f.tnax", HOLA)
            env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
            as_nobody = lambda *a: subprocess.run([sys.executable, f"{pub}/tenaxo.py", "build", src, *a], capture_output=True, cwd=pub, env=env, user=65534, group=65534, extra_groups=[])
            for mode, name in ((0o666, "no ejecutable"), (0o777, "ejecutable")):
                p = _g1_write(f"{pub}/ro/{name[:2]}", elf)
                os.chmod(p, mode)
                os.chmod(f"{pub}/ro", 0o555)
                intact(f"carpeta sin escritura, destino {name}", as_nobody("-o", p), p, elf, os.stat(p).st_ino, f"{pub}/ro")
                os.chmod(f"{pub}/ro", 0o755)
            p = _g1_write(f"{pub}/st/ajeno", elf)
            os.chmod(p, 0o666)
            os.chmod(f"{pub}/st", 0o1777)
            intact("archivo ajeno en carpeta sticky", as_nobody("-o", p), p, elf, os.stat(p).st_ino, f"{pub}/st")
            os.makedirs(f"{pub}/suya")
            _g1_write(f"{pub}/ajeno.txt", "no tocar", 0o600)
            os.symlink("../ajeno.txt", f"{pub}/suya/enlace")
            os.chown(f"{pub}/suya", 65534, 65534)
            r = as_nobody("-o", f"{pub}/suya/enlace")
            check("g2/o1/enlace a un archivo ajeno en carpeta propia", r.returncode == 0 and not os.path.islink(f"{pub}/suya/enlace") and open(f"{pub}/ajeno.txt").read() == "no tocar", repr(r))
        finally:
            shutil.rmtree(pub, True)


def g2_fmt_race(secs=None):
    """m2: otro proceso cambia sin parar la carpeta `d` por un enlace a otra (renameat2). `fmt --write d/x.tnax` lee y escribe en la
    MISMA carpeta: el contenido de una no llega nunca a la otra. TENAXO_TEST_RACE_SECS alarga la prueba."""
    secs = secs or float(os.environ.get("TENAXO_TEST_RACE_SECS", "6"))
    d = _g1_dir("g2race")
    swap = f"{d}/swap"
    subprocess.run(["gcc", "-O2", "-o", swap, os.path.join(ROOT, "tests", "tools", "swap.c")], check=True)
    os.makedirs(f"{d}/w")
    A, B = "fn main() { print(  \"atacante\") }\n", "fn main() { print(  \"victima\") }\n"
    _g1_write(f"{d}/w/d/x.tnax", A)
    _g1_write(f"{d}/otra/x.tnax", B)
    os.symlink("../otra", f"{d}/w/e")
    prog = f"""
import importlib.util, sys, time, io, json
sp = importlib.util.spec_from_file_location('k', {TENAXO[1]!r}); k = importlib.util.module_from_spec(sp); sp.loader.exec_module(k)
A, B = {A!r}, {B!r}
import os
base = {d!r}
real = os.stat(base + '/w/d/x.tnax').st_ino, 0
dirs = {{}}
for n in ('d', 'e'):
    try:
        if not os.path.islink(base + '/w/' + n): dirs['A'] = os.open(base + '/w/' + n, os.O_RDONLY)
    except OSError: pass
dirs['B'] = os.open(base + '/otra', os.O_RDONLY)
def put(who, t):
    fd = os.open('n', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644, dir_fd=dirs[who]); os.write(fd, t.encode()); os.close(fd)
    os.rename('n', 'x.tnax', src_dir_fd=dirs[who], dst_dir_fd=dirs[who])
def get(who):
    fd = os.open('x.tnax', os.O_RDONLY, dir_fd=dirs[who]); r = os.read(fd, 999).decode(); os.close(fd); return r
sys.stderr = io.StringIO()
import subprocess
p = subprocess.Popen([{swap!r}, base + '/w', 'd', 'e', str({secs})], stdout=subprocess.DEVNULL)
n = bad = wrote = 0
while p.poll() is None:
    k.run_fmt(base + '/w/d/x.tnax', {{'--write'}}, ['--write'], [], None); n += 1
    a, b = get('A'), get('B')
    bad += 'victima' in a or 'atacante' in b
    wrote += a != A or b != B
    if a != A: put('A', A)
    if b != B: put('B', B)
left = [x for w in dirs for x in os.listdir(dirs[w]) if x.endswith('.tmp')]
print(json.dumps(dict(n=n, bad=bad, wrote=wrote, left=left)))
"""
    r = subprocess.run([sys.executable, "-c", prog], capture_output=True, timeout=secs + 120)
    j = _g1_json(r.stdout)
    check(f"g2/m2/carrera de {secs:.0f} s", j.get("bad") == 0 and j.get("wrote", 0) > 20 and j.get("left") == [], repr((j, r.stderr[-300:])))
    print(f"  (fmt --write con atacante, {secs:.0f} s: {j})")
    # un cambio del archivo entre la lectura y el rename no se pierde
    x = _g1_write(f"{d}/c.tnax", A)
    prog = f"""
import importlib.util, os, sys
sp = importlib.util.spec_from_file_location('k', {TENAXO[1]!r}); k = importlib.util.module_from_spec(sp); sp.loader.exec_module(k)
old = k.fmt_source
def f(src):
    open({x!r}, 'a').write('// edición\\n')
    return old(src)
k.fmt_source = f
sys.exit(k.run_fmt({x!r}, {{'--write'}}, ['--write'], [], None))
"""
    r = subprocess.run([sys.executable, "-c", prog], capture_output=True)
    check("g2/m2/el archivo cambia mientras se formatea", r.returncode == 2 and "edición" in open(x).read() and "cambió" in r.stderr.decode(), repr((r, open(x).read())))


def g2_usage():
    """m5: el binario no copia a la terminal los controles de sus argumentos."""
    d = _g1_dir("g2usage")
    f = _g1_write(f"{d}/f.tnax", 'use io\nfn main(ctx: Ctx) {\n    match read_file(ctx, "a") {\n        Ok(t) => { }\n        Err(e) => { }\n    }\n}\n')
    exe = f"{d}/f"
    run(["build", f])
    evil = "a\x1b[31m\t\n\x07\x7f\u009b\u202e\u2028\ufeff\u200fñ€😀".encode() + b"\xff\xc3"
    shown = "a\\x1b[31m\\t\\n\\x07\\x7f\\x9b\\u202e\\u2028\\ufeff\\u200fñ€😀\\xff\\xc3"
    for args, what in (([b"--allow", b"read:" + evil], "directorio capa"), ([evil], "argumento"), ([b"--allow", evil], "capacidad"), ([b"--allow=" + evil], "capacidad con ="),
                       ([b"--allow", b"read:/", b"--allow", b"read:" + evil], "capacidad repetida")):
        r = subprocess.run([os.fsencode(exe), *args], capture_output=True)
        err = r.stderr.decode("utf-8", "replace")
        bad_ = [c for c in err.replace("\nuso:", " uso:").rstrip("\n") if ord(c) < 32 or 127 <= ord(c) < 160 or c in "\u202e\u2028\ufeff\u200f\ufffd"]
        check(f"g2/m5/{what}", r.returncode == 2 and not bad_ and shown in err, repr(r.stderr))
        if what != "argumento":
            r = subprocess.run([*map(os.fsencode, TENAXO), b"run", os.fsencode(f), *args], capture_output=True)
            check(f"g2/m5/tenaxo run: {what}", r.returncode == 2 and b"\x1b" not in r.stderr and b"\xc2\x9b" not in r.stderr, repr(r.stderr))


def g2_start_signals():
    """m6: una señal durante el arranque. (1) Con las importaciones detenidas a propósito; (2) barrido de instantes; (3) una excepción que
    Python se traga (en un finalizador) no convierte la señal en un final normal."""
    def fresh():        # la batería puede correr en segundo plano, con SIGINT ignorada; tenaxo.py respetaría esa herencia
        for x in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            signal.signal(x, signal.SIG_DFL)
    d = _g1_dir("g2sig")
    # (r5: tenaxo.py ya no importa módulos de su carpeta, así que la parada va en la copia, justo delante de su primera importación)
    code = open(TENAXO[1], encoding="utf-8").read()
    check("g2/m6/sitio de la parada", code.count("\nimport json, os, re,") == 1, "la primera importación de tenaxo.py ha cambiado: actualiza esta prueba")
    _g1_write(f"{d}/tenaxo.py", code.replace("\nimport json, os, re,", f"\nimport time\nopen({d + '/ya'!r}, 'w').close()\ntime.sleep(20)\nimport json, os, re,", 1))
    t = _g1_write(f"{d}/t.tnax", "test fn a() { assert(1 == 1) }\n")
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        p = subprocess.Popen([sys.executable, f"{d}/tenaxo.py", "test", t], stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=fresh)
        ready = _g1_wait(lambda: os.path.exists(f"{d}/ya"))
        p.send_signal(sig)
        _, err = p.communicate(timeout=25)
        check(f"g2/m6/{sig.name} al importar", ready and p.returncode == 128 + sig and b"Traceback" not in err and "interrumpido por la señal".encode() in err, repr((p.returncode, err[-200:])))
        os.unlink(f"{d}/ya")
    seen = {}
    for i in range(60):
        sig = (signal.SIGINT, signal.SIGTERM)[i % 2]
        p = subprocess.Popen([*TENAXO, "test", t], stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, preexec_fn=fresh)
        time.sleep(0.04 + i * 0.012)
        p.send_signal(sig)
        _, err = p.communicate(timeout=60)
        # (mientras Python lee tenaxo.py, antes de ejecutar su primera línea, el proceso muere por la propia señal: la shell ve 128+N)
        # y antes aún, mientras arranca el propio intérprete, es Python quien falla («Fatal Python error: init…»): SPEC §6
        good = (p.returncode in (0, 128 + sig, -sig) and b"Traceback" not in err) or b"Fatal Python error: init" in err
        seen.setdefault((p.returncode, good), []).append((i, err[-100:]))
    check("g2/m6/barrido de instantes", all(g for _, g in seen), repr({k: v[:2] for k, v in seen.items() if not k[1]}))
    prog = f"""
import importlib.util, os, signal, sys
sp = importlib.util.spec_from_file_location('k', {TENAXO[1]!r}); k = importlib.util.module_from_spec(sp); sp.loader.exec_module(k)
class X:
    def __del__(self): os.kill(os.getpid(), signal.SIGINT)
def main(argv):
    x = X(); del x
    return 1
k.main = main
sys.unraisablehook = lambda *a: None
sys.exit(k.entry(['tenaxo', 'test', 'x']))
"""
    r = subprocess.run([sys.executable, "-c", prog], capture_output=True, preexec_fn=fresh)
    check("g2/m6/señal tragada por un finalizador", r.returncode == 130 and _g1_notrace(r), repr(r))


def g3_state():
    """B1 (r3) y hermanos: ningún campo del generador ni del formateador que sea de la instrucción de fuera cambia al pasar por una
    expresión, una lambda o una función (tests/tools/gen_state.py, con todos los .tnax del proyecto y 60 programas de gen_prop.py)."""
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tools", "gen_state.py"), "--tenaxo", TENAXO[1]], capture_output=True, text=True, timeout=1800)
    check("g3/B1/estado en curso", r.returncode == 0 and " 0 con fallos" in r.stdout, (r.stdout + r.stderr)[-1500:])
    r = run(["test", os.path.join(ROOT, "tests", "h8", "r3_upd_en_test.tnax")])
    check("g3/B1/tenaxo test", r.returncode == 0 and "1 pasados, 0 fallados" in r.stdout.decode(), repr(r))


def p1_fortify():
    """Ubuntu 22.04: su gcc ya define _FORTIFY_SOURCE=2; sin -U, el -D de Tenaxo es un aviso de redefinición y con -Werror daba K901 en todo."""
    d = _g1_dir("p1fortify")
    real = shutil.which("gcc")
    g = _g1_write(f"{d}/bin/gcc", f'#!/bin/sh\nexec {real} -D_FORTIFY_SOURCE=2 "$@"\n')
    os.chmod(g, 0o755)
    for flags in ([], ["--sanitize"]):
        r = subprocess.run([sys.executable, TENAXO[1], "run", os.path.join(ROOT, "ejemplos", "hola.tnax"), *flags], capture_output=True, timeout=120,
                           env=dict(os.environ, PATH=f"{d}/bin:" + os.environ["PATH"]))
        check(f"p1/fortify ya definida {flags}", r.returncode == 0 and r.stdout == b"Hola, soy Tenaxo\n", repr(r)[:400])


def g3_fail_safe():
    """B1 (r3): si la operación no ve la marca de la actualización en curso, el resultado se asigna igual (con una copia)."""
    d = _g1_dir("g3safe")
    src = open(TENAXO[1], encoding="utf-8").read()
    old = "self.upd[0] == id(node):"
    if src.count(old) != 1:
        return check("g3/B1/fallo seguro", False, "own_or_copy ha cambiado: actualiza esta prueba")
    p = _g1_write(f"{d}/tenaxo_sin_marca.py", src.replace(old, "self.upd[0] == -1:"))
    f = os.path.join(ROOT, "tests", "runtime", "r3_upd_anidada.tnax")
    for san in ([], ["--sanitize"]):
        r = subprocess.run([sys.executable, p, "run", f, *san], capture_output=True, timeout=300)
        check(f"g3/B1/fallo seguro {san}", r.returncode == 0 and r.stdout.decode() == json.load(open(f[:-5] + ".json"))["stdout"], repr(r)[:600])


def g3_fmt():
    """m1 (r3): un comentario en cualquier hueco junto a lambdas de varias líneas y contenedores partidos."""
    d = _g1_dir("g3fmt")
    for name, src, out in (
            ("operador y lambda", "fn main() {\n    let t = 1 + // la suma\n        fold(xs, 0, fn(a: Int, b: Int) -> Int {\n            return a + b\n        })\n}\n",
             "fn main() {\n    let t = 1 + fold(xs, 0, fn(a: Int, b: Int) -> Int {\n        return a + b\n    })  // la suma\n}\n"),
            ("lambda dentro de lambda", "fn main() {\n    h(fn() -> Int {\n        let k = 1 + // dentro\n            h(fn() -> Int {\n                return 1\n            })\n        return k\n    })\n}\n",
             # con un comentario dentro, fmt parte los argumentos de fuera (ya lo hacía antes de r3 con el comentario tras `})`)
             "fn main() {\n    h(\n        fn() -> Int {\n            let k = 1 + h(fn() -> Int {\n                return 1\n            })  // dentro\n            return k\n        },\n    )\n}\n")):
        r = run(["fmt", _g1_write(f"{d}/a.tnax", src)])
        check(f"g3/m1/{name}", r.returncode == 0 and r.stdout.decode() == out, repr(r))
    for flags in (["--pares", "1"], ["--pares", "0", "--ancho"]):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tools", "fmt_grid.py"), "--tenaxo", TENAXO[1], *flags], capture_output=True, text=True, timeout=1800)
        check(f"g3/m1/rejilla de comentarios {flags}", r.returncode == 0 and "'ok'" in r.stdout, (r.stdout + r.stderr)[-800:])


def g3_tools():
    """o3 (r3): las herramientas de prueba usan el tenaxo.py de su árbol o el que se les diga, nunca una ruta fija."""
    td = os.path.join(ROOT, "tests", "tools")
    fijas = [f for f in sorted(os.listdir(td)) if f.endswith(".py") and "/root/" in open(os.path.join(td, f), encoding="utf-8").read()]
    check("g3/o3/sin rutas fijas", not fijas, repr(fijas))
    d = _g1_dir("g3tools")
    os.makedirs(f"{d}/tests/tools")
    for f in ("fuzz6.py", "orac_ref.py"):
        shutil.copy(os.path.join(td, f), f"{d}/tests/tools/{f}")
    for name, code, env in (("copia del árbol", 41, {}), ("TENAXO", 42, {"TENAXO": f"{d}/otro.py"}), ("TENAXO_TEST_TARGET", 42, {"TENAXO_TEST_TARGET": f"{d}/otro.py"})):
        _g1_write(f"{d}/tenaxo.py", "import sys\nprint('{\"code\": \"X41\"}')\nsys.exit(41)\n")
        _g1_write(f"{d}/otro.py", "import sys\nprint('{\"code\": \"X42\"}')\nsys.exit(42)\n")
        e = {k: v for k, v in os.environ.items() if k not in ("TENAXO", "TENAXO_TEST_TARGET")} | env
        r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {d + '/tests/tools'!r}); import orac_ref, fuzz6, subprocess\n"
                            "print(orac_ref.check('x')[0], subprocess.run([sys.executable, fuzz6.K], capture_output=True).returncode)"], capture_output=True, text=True, env=e)
        check(f"g3/o3/{name}", r.stdout == f"X{code} {code}\n", repr(r))


def g3_doc():
    """o2 (r3): el encabezado de la SPEC cita las tres auditorías globales y sus correcciones; o4: el límite de anidar literales genéricos."""
    spec = open(os.path.join(ROOT, "SPEC.md"), encoding="utf-8").read()
    head = spec.split("\n## ", 1)[0]
    for x in ("auditoria-global-v03.md", "auditoria-global-v03-r2.md", "auditoria-global-v03-r3.md", "builder-v03-global-fix1.md", "builder-v03-global-fix2.md",
              "builder-v03-global-fix3.md", "auditoria-global-v03-r6.md", "aprobada"):
        check(f"g3/o2/encabezado: {x}", x in head, "falta en el encabezado de SPEC.md")


def g4_names():
    """B1 (r4) y hermanos: `_` en un patrón o en un for no declara nada, igual en el análisis de vida que en el generador. tests/tools/decl_vida.py
    compara las declaraciones de ambos y repite el análisis con nombres únicos (todos los .tnax, gen_prop.py y programas con cuatro nombres). Los
    controles quitan la regla de un lado: la herramienta tiene que verlo. El resultado en ejecución: tests/runtime/r4_guion_bajo.tnax."""
    tool = os.path.join(ROOT, "tests", "tools", "decl_vida.py")
    r = subprocess.run([sys.executable, tool, "--tenaxo", TENAXO[1], "--semillas", "150", "--prop", "20"], capture_output=True, text=True, timeout=1800)
    check("g4/B1/vida y generador declaran lo mismo", r.returncode == 0 and " 0 con fallos;" in r.stdout and "'cesiones': 0" not in r.stdout, (r.stdout + r.stderr)[-1500:])
    d = _g1_dir("g4names")
    src = open(TENAXO[1], encoding="utf-8").read()
    f = os.path.join(ROOT, "tests", "runtime", "r4_guion_bajo.tnax")
    for name, old, new in (("for", ' or (s["k"] in ("for", "foreach") and not discards(s["name"]))', ' or s["k"] in ("for", "foreach")'),
                           ("patrón", 'for b in a["binds"] or [] if not discards(b.val)}', 'for b in a["binds"] or []}'),
                           ("generador", "            if discards(name):\n                continue\n", "            if False:\n                continue\n")):
        if src.count(old) != 1:
            check(f"g4/B1/control {name}", False, "el código ha cambiado: actualiza esta prueba")
            continue
        p = _g1_write(f"{d}/tenaxo_mal.py", src.replace(old, new))
        r = subprocess.run([sys.executable, tool, "--tenaxo", p, f] if name != "generador" else [sys.executable, p, "check", f], capture_output=True, text=True, timeout=600)
        check(f"g4/B1/control {name}", r.returncode == 1 and ("FALLO" if name != "generador" else "K021") in r.stdout + r.stderr, (r.stdout + r.stderr)[-600:])
    for name, body, code, hint in (
            ("leer _ de un patrón", "    match Some(1) {\n        Some(_) => { print(_) }\n        None => { }\n    }", "K020", "en un patrón o en un for descarta el valor"),
            ("leer _ de un for", "    for _ in 0..2 { print(_) }", "K020", "en un patrón o en un for descarta el valor"),
            ("dos let _", "    let _ = 1\n    let _ = 2\n    print(_)", "K021", ""),
            ("lambda con dos _", "    let f = fn(_: Int, _: Int) -> Int { return 1 }\n    print(f(1, 2))", "K021", "")):
        r = run(["check", _g1_write(f"{d}/e.tnax", "fn main() {\n" + body + "\n}\n"), "--json"])
        j = json.loads(r.stdout)
        check(f"g4/B1/{name}", j.get("code") == code and hint in (j.get("hint") or ""), repr(j))
    # K055: un Result en una variable `_` también se tiene que leer; un patrón `_` no lo lee
    for name, body, want in (("let _ sin leer", '    let _ = write_line(ctx, "x")\n    match Some(1) {\n        Some(_) => { }\n        None => { }\n    }\n    for _ in 0..1 { }', "K055"),
                             ("let _ leído", '    let _ = write_line(ctx, "x")\n    for _ in 0..1 { }\n    match _ {\n        Ok(_) => { }\n        Err(_) => { }\n    }', None)):
        j = json.loads(run(["check", _g1_write(f"{d}/k.tnax", "use io\nfn main(ctx: Ctx) {\n" + body + "\n}\n"), "--json"]).stdout)
        check(f"g4/B1/K055 {name}", j.get("code") == want, repr(j))
    # hermano: con módulos, un `_` de patrón chocaba (K023) con una función o un módulo llamados `_`; sin módulos, no
    _g1_write(f"{d}/m.tnax", "pub fn uno() -> Int { return 1 }\n")
    body = "fn main() {\n    print(%s)\n    match Some(5) {\n        Some(_) => { print(%s) }\n        None => { }\n    }\n    for _ in 0..1 { print(%s) }\n}\n"
    for name, head, call in (("función sin módulos", "fn _() -> Int { return 1 }\n", "_()"), ("función con módulos", 'import "m.tnax"\nfn _() -> Int { return m.uno() }\n', "_()"),
                             ("alias", 'import "m.tnax" as _\n', "_.uno()")):
        p = _g1_write(f"{d}/h.tnax", head + body % (call, call, call))
        r, q = run(["run", p]), run(["fmt", p])
        check(f"g4/B1/{name}", r.returncode == 0 and r.stdout == b"1\n1\n1\n" and q.returncode == 0, repr((r, q.returncode)))
    j = json.loads(run(["check", _g1_write(f"{d}/h.tnax", 'import "m.tnax" as _\nfn main() {\n    let _ = 1\n    print(_.uno())\n}\n'), "--json"]).stdout)
    check("g4/B1/let _ con un módulo _", j.get("code") == "K023", repr(j))
    r = run(["fmt", f])
    check("g4/B1/fmt no cambia la prueba", r.returncode == 0 and r.stdout == open(f, "rb").read(), repr(r.stdout[-300:]))


def g4_root():
    """Menor (r4): los tests de un módulo en una subcarpeta que importa otro se ejecutan con --root DIR; sin la opción nada cambia (K027)."""
    d = _g1_dir("g4root")
    for sub in ("proy/lib", "fuera"):
        os.makedirs(f"{d}/{sub}", exist_ok=True)
    _g1_write(f"{d}/proy/main.tnax", 'import "lib/a.tnax"\nfn main() { print(a.doble(4)) }\n')
    _g1_write(f"{d}/proy/lib/b.tnax", "pub fn dos() -> Int { return 2 }\n")
    _g1_write(f"{d}/fuera/b.tnax", "pub fn dos() -> Int { return 3 }\n")
    a = _g1_write(f"{d}/proy/lib/a.tnax", 'import "lib/b.tnax"\npub fn doble(x: Int) -> Int { return x * b.dos() }\ntest fn va() { assert_eq(doble(4), 8) }\n')
    r = run(["test", a, "--json"])
    check("g4/root/sin la opción", r.returncode == 1 and json.loads(r.stdout)["code"] == "K027" and "--root" in json.loads(r.stdout)["hint"], repr(r))
    for flags in (["--root", f"{d}/proy"], [f"--root={d}/proy/"], ["--root", f"{d}/proy/lib/.."]):
        r = run(["test", a, *flags])
        check(f"g4/root/{flags[0][:7]}", r.returncode == 0 and "1 pasados, 0 fallados" in r.stdout.decode(), repr(r))
    r = subprocess.run([*TENAXO, "test", "lib/a.tnax", "--root", "."], cwd=f"{d}/proy", capture_output=True)
    check("g4/root/relativa", r.returncode == 0 and b"1 pasados, 0 fallados" in r.stdout, repr(r))
    r = run(["check", a, "--root", f"{d}/proy", "--json"])
    check("g4/root/check", r.returncode == 0 and json.loads(r.stdout)["modules"] == [a, f"{d}/proy/lib/b.tnax"], repr(r))
    for name, args in (("archivo fuera de la raíz", ["test", a, "--root", f"{d}/fuera"]), ("no es carpeta", ["test", a, "--root", a]), ("vacía", ["test", a, "--root="]),
                       ("sin valor", ["test", a, "--root"]), ("repetida", ["test", a, "--root", d, f"--root={d}"]), ("con run", ["run", f"{d}/proy/main.tnax", "--root", d]),
                       ("con fmt", ["fmt", a, "--root", d])):
        r = run(args)
        check(f"g4/root/{name}", r.returncode == 2 and b"--root" in r.stderr and not r.stdout, repr(r))
    # la raíz explícita no relaja nada: ni `..`, ni enlaces, ni ciclos que pasen por el propio archivo
    for name, imp, code in (("..", "../fuera/b.tnax", "K026"), ("enlace", "lib/enl.tnax", "K027"), ("carpeta enlazada", "ext/b.tnax", "K027"), ("ciclo", "lib/c.tnax", "K028")):
        for ln, dst in (("lib/enl.tnax", "b.tnax"), ("ext", f"{d}/fuera")):
            if not os.path.lexists(f"{d}/proy/{ln}"):
                os.symlink(dst, f"{d}/proy/{ln}")
        _g1_write(f"{d}/proy/lib/c.tnax", 'import "lib/z.tnax"\npub fn c() -> Int { return 1 }\n')
        z = _g1_write(f"{d}/proy/lib/z.tnax", f'import "{imp}" as q\ntest fn t() {{ assert(true) }}\n')
        j = json.loads(run(["test", z, "--root", f"{d}/proy", "--json"]).stdout)
        check(f"g4/root/confinamiento: {name}", j["code"] == code, repr(j))


def g5_generic():
    """r5a M1 y m3: dentro de una genérica se deduce lo mismo que fuera (tests/tools/generic_grid.py: el mismo cuerpo con un tipo concreto y con T,
    y un oráculo por unificación). El control confunde a propósito el T del llamante con el del llamado: la rejilla tiene que verlo."""
    tool = os.path.join(ROOT, "tests", "tools", "generic_grid.py")
    r = subprocess.run([sys.executable, tool, "--tenaxo", TENAXO[1], "--n", "1500"], capture_output=True, text=True, timeout=1800)
    check("g5/M1/rejilla", r.returncode == 0 and r.stdout.rstrip().endswith(" 0 fallos"), (r.stdout + r.stderr)[-1500:])
    src, old = open(TENAXO[1], encoding="utf-8").read(), "        return not hole or len(t) == 2\n"
    check("g5/M1/control: sitio", src.count(old) == 1, "has_var ha cambiado: actualiza esta prueba")
    if src.count(old) == 1:
        p = _g1_write(f"{_g1_dir('g5generic')}/tenaxo_mal.py", src.replace(old, "        return True\n"))
        r = subprocess.run([sys.executable, tool, "--tenaxo", p, "--n", "100", "--sin-gcc"], capture_output=True, text=True, timeout=1800)
        check("g5/M1/control", r.returncode == 1 and "genérica K047" in r.stdout, (r.stdout + r.stderr)[-800:])


def g5_front():
    """r5a m1, m2 y m4: nombres repetidos, errores en una firma y fmt con cadenas partidas por paréntesis."""
    d = _g1_dir("g5front")
    _g1_write(f"{d}/m.tnax", "pub struct P { a: Int }\npub fn z() -> Int { return 1 }\n")

    def verdict(src, cmd="check"):
        j = _g1_json(run([cmd, _g1_write(f"{d}/a.tnax", src), "--json"]).stdout)
        return ("OK",) if j.get("ok") else (j.get("code"), j.get("line"), j.get("col"))
    # m1: con y sin imports, el mismo veredicto (la línea del import es la 1 en los dos)
    decl = {"fn": "fn X(a: Int) -> Int { return a }", "struct": "struct X { a: Int }", "enum": "enum X { Zz, Yy }", "variante": "enum Eee { X, Www }"}
    for a, b in [(a, b) for a in decl for b in decl if (a, b) != ("variante", "variante")]:
        src = decl[a].replace("X", "Foo") + "\n" + decl[b].replace("X", "Foo").replace("Zz", "Zy").replace("Yy", "Yz") + "\nfn main() { }\n"
        got = verdict("\n" + src), verdict('import "m.tnax"\n' + src)
        # (una variante que choca con lo de detrás: sin imports se señala la variante; con ellos, lo de detrás)
        check(f"g5/m1/{a} y {b}", got[0][0] == got[1][0] == "K011" and (a == "variante" or got[0] == got[1]), repr(got))
    for io, name, kind in ((io, n, k) for io in (0, 1) for n in ("Ctx", "write", "args", "put", "None", "Map", "Foo") for k in decl):
        src = ("use io\n" if io else "\n") + decl[kind].replace("X", name) + "\nfn main(" + ("ctx: Ctx" if io else "") + ") { }\n"
        got = verdict("\n" + src), verdict('import "m.tnax"\n' + src)
        check(f"g5/m1/{kind} {name}{' con use io' if io else ''}", got[0] == got[1] and (name != "Ctx" or (got[0][0] == "K011") == bool(io)), repr(got))
    # m2: el error es el de la firma, haya lo que haya delante; y si delante hay otro error de verdad, ese
    for name, src, want in (
            ("struct después", "fn main() {\n    let x = S { a: 1 }\n    print(x)\n}\nfn mal(x Int) { }\nstruct S { a: Int }\n", ("K002", 5, 10)),
            ("struct pub después", "fn main() {\n    print(S { a: 1 })\n}\nfn mal(x: ) { }\npub struct S { a: Int }\n", ("K003", 4, 11)),
            ("import después", 'fn main() {\n    let x = m.P { a: 1 }\n    print(x, m.z())\n}\nfn mal(x Int) { }\nimport "m.tnax"\n', ("K002", 5, 10)),
            ("import después, tipo", 'fn f(p: m.P) -> Int { return p.a }\nfn main() { }\nfn mal(x Int) { }\nimport "m.tnax"\n', ("K002", 3, 10)),
            ("error anterior", "fn main() {\n    let x = \n}\nfn mal(x Int) { }\nstruct S { a: Int }\n", ("K010", 2, 13)),
            ("error anterior con struct", "fn main() {\n    let x = S { a 1 }\n}\nfn mal(x Int) { }\nstruct S { a: Int }\n", ("K002", 2, 19)),
            ("minúscula tras if", "fn main() {\n    if s { }\n}\nfn mal(x Int) { }\nstruct S { a: Int }\n", ("K002", 4, 10))):
        got = verdict(src), verdict(src, "fmt")
        check(f"g5/m2/{name}", got[0] == want and got[1] == want, f"{got}, se esperaba {want}")
    # m4: los paréntesis que parten una cadena larga se conservan; los demás se quitan
    plus = lambda n, x="1": x + " + 1" * n
    acc = lambda n, x="s": x + ".a" * n
    for name, e, out in (("300 y 300", f"({plus(300)}){' + 1' * 300}", f"({plus(500)}){' + 1' * 100}"), ("250 y 250", f"({plus(250)}){' + 1' * 250}", plus(500)),
                         ("250 y 251", f"({plus(250)}){' + 1' * 251}", f"({plus(500)}) + 1"), ("tres", f"(({plus(500)}){' + 1' * 500}){' + 1' * 400}", None),
                         ("resta", f"(1{' - 1' * 400}){' + 1' * 400}", None), ("productos", f"(1{' * 1' * 400}){' * 1' * 400}", None),
                         ("y", f"(true{' and true' * 400}){' and true' * 400}", None), ("sumas de productos", f"(1{' * 1' * 400}){' + 1' * 400}", f"1{' * 1' * 400}{' + 1' * 400}"),
                         ("en una interpolación", f'"\\(({plus(300)}){" + 1" * 300})"', None)):
        f = _g1_write(f"{d}/f.tnax", f"fn main() {{\n    let x = {e}\n}}\n")
        r = run(["fmt", f])
        g = _g1_write(f"{d}/g.tnax", r.stdout)
        check(f"g5/m4/{name}", r.returncode == 0 and (out is None or r.stdout.decode() == f"fn main() {{\n    let x = {out}\n}}\n") and run(["fmt", g, "--check"]).returncode == 0
              and run(["c", g]).stdout == run(["c", f]).stdout != b"", repr(r)[:400])
    for name, n, m, par in (("accesos, 499", 250, 249, False), ("accesos, 500", 250, 250, True), ("accesos, 800", 400, 400, True)):
        r = run(["fmt", _g1_write(f"{d}/f.tnax", f"fn main() {{\n    let x = {acc(m, '(' + acc(n) + ')')}\n}}\n")])
        check(f"g5/m4/{name}", r.returncode == 0 and (b"(s" in r.stdout) == par and run(["fmt", _g1_write(f"{d}/g.tnax", r.stdout), "--check"]).returncode == 0, repr(r)[:400])


def g5_cli():
    """r5b m1-m4 y o5: la clave del principal, la carpeta borrada, Python sin módulos del proyecto, carpetas 0711 y --json sin archivo."""
    d = _g1_dir("g5cli")
    _g1_write(f"{d}/p/main.tnax", 'import "a.tnax"\nfn main() { }\n')
    _g1_write(f"{d}/p/a.tnax", 'import "main.tnax" as mm\npub fn f() -> Int { return 1 }\n')
    _g1_write(f"{d}/p/lib/c1.tnax", 'import "lib/c2.tnax"\ntest fn t() { assert(true) }\n')
    _g1_write(f"{d}/p/lib/c2.tnax", 'import "lib/c1.tnax"\npub fn f() -> Int { return 1 }\n')
    at = lambda f, l, chain: (f, l, 8, "K028", "ciclo de importaciones: " + chain)
    for f, cmd, root, opts, want in (
            ("main.tnax", "check", [], [["--json"]], at("a.tnax", 1, "main.tnax -> a.tnax -> main.tnax")),
            ("main.tnax", "run", [], [["--json"], ["--json", "--sanitize"], ["--mem-limit=64", "--json"], ["--json", "--debug"]], at("a.tnax", 1, "main.tnax -> a.tnax -> main.tnax")),
            ("lib/c1.tnax", "test", ["--root", "."], [["--json"], ["--json", "--filter=t"], ["--filter=t", "--json", "--sanitize"]], at("lib/c2.tnax", 1, "lib/c1.tnax -> lib/c2.tnax -> lib/c1.tnax"))):
        for o in opts:
            r = subprocess.run([*TENAXO, cmd, f, *root, *o], cwd=f"{d}/p", capture_output=True)
            j = _g1_json(r.stdout)
            check(f"g5/m1b/{cmd} {f} {o}", (os.path.normpath(j.get("file", "")), j.get("line"), j.get("col"), j.get("code"), j.get("message")) == want, repr(r.stdout))
    # m2: la carpeta actual ya no existe
    os.makedirs(f"{d}/ida")
    for args, rc in ((["check", "x.tnax", "--root", "."], 2), (["test", "x.tnax", "--root", "."], 2), (["check", "x.tnax", "--root", d], 2), (["check", "x.tnax"], 1), (["fmt", "x.tnax"], 1), (["build", "x.tnax"], 1)):
        os.makedirs(f"{d}/ida", exist_ok=True)
        r = subprocess.run(["sh", "-c", 'cd "$0" && rmdir "$0" && exec "$@"', f"{d}/ida", *TENAXO, *args], capture_output=True)
        check(f"g5/m2b/{args}", r.returncode == rc and b"K900" not in r.stderr and b"Traceback" not in r.stderr and r.stderr.startswith(b"tenaxo: "), repr(r))
    # m3: módulos plantados en la carpeta actual y en la de tenaxo.py
    h, k = f"{d}/hostil", f"{d}/k"
    _g1_write(f"{h}/p.tnax", "test fn a() { assert(true) }\nfn main() { print(7) }\n")
    os.makedirs(k)
    shutil.copy(TENAXO[1], f"{k}/tenaxo.py")
    os.chmod(f"{k}/tenaxo.py", 0o755)
    std = sorted(n for n in sys.stdlib_module_names if n not in sys.builtin_module_names)
    early = {"encodings", "sitecustomize", "usercustomize"}     # los carga Python antes de la primera línea: solo ./tenaxo.py se libra (SPEC §5.5)
    hit = "import posix\nposix.write(2, b'PLANTADO ' + __name__.encode() + b'\\n')\nposix._exit(99)\n"
    lib = f"{sys.base_prefix}/{sys.platlibdir}/python%d.%d" % sys.version_info[:2]
    for n in std:
        if n not in early and not n.startswith("_"):
            _g1_write(f"{h}/{n}.py", hit)
    for n in ("json", "re", "tempfile", "subprocess"):
        shutil.copy(f"{h}/{n}.py", f"{k}/{n}.py")
        for name in (f"{n}/__init__", n):       # PYTHONPYCACHEPREFIX: un .pyc sin comprobar, en el sitio donde Python lo buscaría
            if os.path.exists(f"{lib}/{name}.py"):
                import importlib.util, py_compile
                out = f"{h}/pyc{lib}/{os.path.dirname(name)}/{os.path.basename(name)}.{sys.implementation.cache_tag}.pyc"
                os.makedirs(os.path.dirname(out), exist_ok=True)
                py_compile.compile(f"{h}/{n}.py", cfile=out, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    base = {x: v for x, v in os.environ.items() if not x.startswith("PYTHON")}
    envs = [("PYTHONPATH vacía al principio", {"PYTHONPATH": ":/x"}), ("PYTHONPATH vacía al final", {"PYTHONPATH": "/x:"}), ("PYTHONPATH=.", {"PYTHONPATH": "."}), ("PYTHONPATH absoluta", {"PYTHONPATH": h}),
            ("PYTHONSTARTUP", {"PYTHONSTARTUP": f"{h}/json.py"}), ("PYTHONPYCACHEPREFIX", {"PYTHONPYCACHEPREFIX": f"{h}/pyc"}), ("PYTHONPYCACHEPREFIX relativa", {"PYTHONPYCACHEPREFIX": "pyc"}), ("nada", {})]
    ways = [("python3 tenaxo.py", [sys.executable, f"{k}/tenaxo.py"]), ("./tenaxo.py", [f"{k}/tenaxo.py"])]
    for (en, env), (wn, way) in ((e, w) for e in envs for w in ways):
        for args, out in ((["check", "p.tnax"], b"p.tnax: OK\n"), (["fmt", "p.tnax", "--check"], b"")) + (((["run", "p.tnax"], b"7\n"), (["test", "p.tnax"], None)) if en.endswith("principio") else ()):
            r = subprocess.run([*way, *args], cwd=h, env=base | env, capture_output=True)
            check(f"g5/m3/{en}, {wn} {args[0]}", r.returncode == (1 if args[0] == "fmt" else 0) and b"PLANTADO" not in r.stderr and (out is None or args[0] == "fmt" or r.stdout == out), repr(r)[:400])
    for n in sorted(early):             # y lo que solo cubre ./tenaxo.py
        _g1_write(f"{h}/{n}.py", hit)
    _g1_write(f"{h}/home/lib/python%d.%d/encodings/__init__.py" % sys.version_info[:2], hit)
    for en, env in [*envs[:4], ("PYTHONHOME", {"PYTHONHOME": f"{h}/home"}), ("PYTHONWARNINGS", {"PYTHONWARNINGS": "error::json.X", "PYTHONPATH": h}), ("PYTHONUSERBASE", {"PYTHONUSERBASE": h})]:
        r = subprocess.run([f"{k}/tenaxo.py", "check", "p.tnax"], cwd=h, env=base | env, capture_output=True)
        check(f"g5/m3/antes de la primera línea, {en}", r.returncode == 0 and r.stdout == b"p.tnax: OK\n", repr(r)[:400])
    # m4: basta el permiso de paso en la raíz y en las carpetas intermedias; sin él, el mensaje lo dice
    if os.geteuid() == 0 and shutil.which("setpriv"):
        nt = tempfile.mkdtemp(prefix="tenaxo-nobody-", dir="/tmp")
        try:
            shutil.copy(TENAXO[1], f"{nt}/tenaxo.py")
            _g1_write(f"{nt}/p/main.tnax", 'import "lib/a.tnax"\nfn main() { print(a.f()) }\n')
            _g1_write(f"{nt}/p/lib/a.tnax", 'import "lib/sub/b.tnax"\npub fn f() -> Int { return b.f() }\n')
            _g1_write(f"{nt}/p/lib/sub/b.tnax", "pub fn f() -> Int { return 1 }\n")
            for p in (nt, f"{nt}/p", f"{nt}/p/lib", f"{nt}/p/lib/sub"):
                os.chmod(p, 0o755)
            for p in ("p/main.tnax", "p/lib/a.tnax", "p/lib/sub/b.tnax", "tenaxo.py"):
                os.chmod(f"{nt}/{p}", 0o644)
            for name, sub, mode, want in (("raíz 0711", "p", 0o711, "OK"), ("lib 0711", "p/lib", 0o711, "OK"), ("sub 0711", "p/lib/sub", 0o711, "OK"), ("lib 0744", "p/lib", 0o744, "sin permiso de paso (x)"),
                                          ("archivo 0600", "p/lib/a.tnax", 0o600, "sin permiso de lectura")):
                was = os.stat(f"{nt}/{sub}").st_mode & 0o777
                os.chmod(f"{nt}/{sub}", mode)
                r = subprocess.run(["setpriv", "--reuid=nobody", "--regid=65534", "--clear-groups", sys.executable, f"{nt}/tenaxo.py", "check", f"{nt}/p/main.tnax", "--json"], cwd="/", capture_output=True)
                os.chmod(f"{nt}/{sub}", was)
                j = _g1_json(r.stdout)
                check(f"g5/m4b/{name}", j.get("ok") if want == "OK" else j.get("code") == "K027" and want in j.get("message", ""), repr(r)[:400])
        finally:
            shutil.rmtree(nt, True)
    for cmd in ("check", "run", "test", "fmt", "c", "build"):
        r = run([cmd, f"{d}/nohay.tnax", "--json"])
        check(f"g5/o5/{cmd}", r.returncode == 1 and _g1_json(r.stdout).get("code") == "K000" and r.stderr.startswith(b"tenaxo: no se puede leer "), repr(r))


def g2_doc():
    """o2 y o1: lo que dice la SPEC sobre la salida cerrada y sobre `build` es lo que pasa."""
    d = _g1_dir("g2doc")
    f = _g1_write(f"{d}/f.tnax", "fn main() {\n    for i in 0..200000 { print(i) }\n}\n")
    run(["build", f])
    r = subprocess.run(["bash", "-c", f"{d}/f | head -1; echo ${{PIPESTATUS[0]}}"], capture_output=True)
    check("g2/o2/el programa avisa y sale con 74", r.stdout == b"0\n74\n" and r.stderr.decode() == "tenaxo: error al escribir la salida\n", repr(r))
    g = _g1_write(f"{d}/g.tnax", "// relleno de cien columnas " + "x" * 70 + "\n" + "fn main() {\n" + "    // relleno de cien columnas %s\n" % ("y" * 60) * 6000 + "}\n")
    r = subprocess.run(["bash", "-c", f'"$@" | head -1 >/dev/null; echo ${{PIPESTATUS[0]}}', "x", *TENAXO, "fmt", g], capture_output=True)
    check("g2/o2/tenaxo.py calla y sale con 74", r.stdout == b"74\n" and r.stderr == b"", repr(r))
    spec = open(os.path.join(ROOT, "SPEC.md"), encoding="utf-8").read()
    for frase in ("con la tubería cerrada, `tenaxo.py` no escribe mensaje; un programa compilado sí", "nunca se abre ni se modifica el archivo anterior"):
        check(f"g2/o2/SPEC «{frase[:40]}…»", frase in spec, "no está en SPEC.md")


# ---------------------------------------------------------------- v0.4
_V04_JSON_MAIN = """import "lib/json.tnax"

fn main() {
    var r = read_line()
    while true {
        match r {
            Some(l) => {
                match json.parse(l) {
                    Ok(j) => {
                        print("OK " + json.stringify(j))
                    }
                    Err(e) => {
                        print("ERR " + e)
                    }
                }
            }
            None => {
                return
            }
        }
        r = read_line()
    }
}
"""


def _v04_json_project(tmp):
    os.makedirs(os.path.join(tmp, "lib"))
    shutil.copy(os.path.join(ROOT, "std", "json.tnax"), os.path.join(tmp, "lib", "json.tnax"))
    with open(os.path.join(tmp, "main.tnax"), "w") as fh:
        fh.write(_V04_JSON_MAIN)
    return os.path.join(tmp, "main.tnax")


def _py_json_verdict(doc):
    """Lo que debe decir std/json.tnax: la lista ordenada de pares (para comparar el orden de las claves) o None si no es JSON
    estricto (RFC 8259): NaN/Infinity, claves repetidas y sustitutos sueltos se rechazan."""
    def pairs(ps):
        ks = [k for k, _ in ps]
        if len(set(ks)) != len(ks):
            raise ValueError("dup")
        return ("obj", ps)

    def bad_const(_):
        raise ValueError("const")
    try:
        v = json.loads(doc, object_pairs_hook=pairs, parse_constant=bad_const)
    except (ValueError, RecursionError):
        return None

    def surrogate(x):            # sin recursión: hay documentos de 511 niveles
        todo = [x]
        while todo:
            y = todo.pop()
            if isinstance(y, str) and any(0xD800 <= ord(c) <= 0xDFFF for c in y):
                return True
            if isinstance(y, list):
                todo.extend(y)
            elif isinstance(y, tuple):
                todo.extend(k for k, _ in y[1])
                todo.extend(w for _, w in y[1])
        return False
    return None if surrogate(v) else v


def v04_json(n=400, seed=404):
    """v0.4: std/json.tnax (escrito en Tenaxo) contra el json de Python. (1) documentos canónicos aleatorios: stringify(parse(x)) ==
    x byte a byte; (2) mutaciones: se acepta exactamente lo que acepta Python en modo estricto y, si se acepta, el resultado
    significa lo mismo (mismos valores, mismo orden de claves); (3) casos a mano, también con --sanitize."""
    rnd = random.Random(seed)
    tmp = tempfile.mkdtemp(prefix="tenaxo-json-")
    main = _v04_json_project(tmp)
    exe = os.path.join(tmp, "j")
    b = run(["build", main, "-o", exe])
    check("v04/json: el módulo compila", b.returncode == 0, b.stderr.decode()[:300])
    if b.returncode:
        return
    pieces = ["a", "é", "€", "𝄞", " ", "\"", "\\", "\n", "\t", "\x01", "\x1f", "/", "\u2028", "ab c"]

    def gen(d):
        k = rnd.randrange(8 if d < 4 else 5)
        if k == 0:
            return None
        if k == 1:
            return rnd.choice([True, False])
        if k == 2:
            return rnd.choice([0, -1, 7, 2**63, -(2**70), 123456789])
        if k == 3:
            return rnd.choice([0.5, -2.25, 1e-07, 3.0e21, 0.1])
        if k == 4:
            return "".join(rnd.choice(pieces) for _ in range(rnd.randrange(5)))
        if k == 5:
            return [gen(d + 1) for _ in range(rnd.randrange(4))]
        return {"".join(rnd.choice(pieces) for _ in range(rnd.randrange(1, 4))) + str(i): gen(d + 1) for i in range(rnd.randrange(4))}
    canon = [json.dumps(gen(0), ensure_ascii=False, separators=(",", ":")) for _ in range(n)]
    junk = ["{", "}", "[", "]", ",", ":", "\"", "\\", "\\u", "\\ud800", "\\udc00", "0", "-", ".", "e", "+", "01", "tru", "nul",
            " ", "\t", "\r", "\x00", "é", "NaN", "Infinity", "1e", "\\x", "\"a\":1", "\x7f"]
    muts = []
    for c in canon:
        m = c
        for _ in range(rnd.randrange(1, 4)):
            i = rnd.randrange(len(m) + 1)
            op = rnd.randrange(3)
            if op == 0:
                m = m[:i] + rnd.choice(junk) + m[i:]
            elif op == 1 and m:
                m = m[:i] + m[i + 1:]
            else:
                m = m[:i] + rnd.choice(junk) + m[i + 1:]
        muts.append(m)
    hand = ["  {\"a\" : [1 , 2] }\t\r ", "\"\\ud834\\udd1e\"", "\"\\uD834\\uDD1E\"", "{\"a\":1,\"a\":1}", "[]", "{}", "\"\"", "-0", "0e0",
            "1E+2", "[1,]", "{,}", "\"\\/\"", "\"\\u0000\"", "[" * 511 + "]" * 511, "[" * 512 + "]" * 512, "", " ", "nulll", "\"\x7f\""]
    docs = canon + muts + hand
    r = subprocess.run([exe], input="\n".join(docs).encode() + b"\n", capture_output=True, timeout=120)
    out = r.stdout.decode("utf-8", "replace").split("\n")[:-1]
    check("v04/json: una línea por documento", r.returncode == 0 and len(out) == len(docs), (r.returncode, len(out), len(docs), r.stderr[:200]))
    if len(out) != len(docs):
        return
    bad_canon = [(d, o) for d, o in zip(canon, out) if o != "OK " + d]
    check(f"v04/json: {len(canon)} documentos canónicos vuelven igual byte a byte", not bad_canon, repr(bad_canon[:3]))
    wrong = []
    acc = 0
    for d, o in zip(muts + hand, out[len(canon):]):
        want = _py_json_verdict(d) if ("\x7f" not in d or d.startswith("\"")) else _py_json_verdict(d)
        if want is None:
            if not o.startswith("ERR JSON: "):
                wrong.append(("debía rechazarse", d, o))
        else:
            acc += 1
            got = _py_json_verdict(o[3:]) if o.startswith("OK ") else None
            if got is None or got != want:
                wrong.append(("debía aceptarse igual", d, o))
    check(f"v04/json: {len(muts) + len(hand)} mutaciones y casos a mano: aceptación y significado como Python estricto ({acc} aceptados)",
          not wrong, repr(wrong[:3]))
    hs = subprocess.run([*TENAXO, "run", main, "--sanitize"], input="\n".join(hand + canon[:40]).encode() + b"\n", capture_output=True, timeout=300)
    check("v04/json: --sanitize sin fallos ni fugas", hs.returncode == 0 and hs.stdout.decode().split("\n")[:-1] == out[len(canon) + len(muts):] + out[:40]
          and not hs.stderr, repr((hs.returncode, hs.stderr[-300:])))
    print(f"v04_json: {len(canon)} canónicos, {len(muts)} mutaciones ({acc} aceptados en total), {len(hand)} a mano")
    fm = run(["fmt", os.path.join(ROOT, "std", "json.tnax"), "--check"])
    check("v04/json: std/json.tnax está en formato canónico", fm.returncode == 0, fm.stdout[:200])


def v04_from_code():
    """v0.4: from_code(cp) -> Maybe[Text] contra chr() de Python en todos los bordes (y valores al azar), normal y --sanitize."""
    rnd = random.Random(77)
    cps = [-(2**63), -1, 0, 1, 0x7F, 0x80, 0x7FF, 0x800, 0xD7FF, 0xD800, 0xDBFF, 0xDC00, 0xDFFF, 0xE000, 0xFFFF, 0x10000, 0x10FFFF,
           0x110000, 2**63 - 1] + [rnd.randrange(0, 0x110000) for _ in range(150)]
    body = "\n".join(f"    p({c})" if c >= 0 else f"    p(-{-c})" for c in cps)
    prog = ("fn p(c: Int) {\n    match from_code(c) {\n        Some(t) => {\n            print(\"S\", bytes(t), char_len(t, 0))\n"
            "        }\n        None => {\n            print(\"N\")\n        }\n    }\n}\n\nfn main() {\n" + body + "\n}\n")
    tmp = tempfile.mkdtemp(prefix="tenaxo-fc-")
    f = os.path.join(tmp, "fc.tnax")
    open(f, "w").write(prog)
    want = []
    for c in cps:
        if 0 <= c <= 0x10FFFF and not (0xD800 <= c <= 0xDFFF):
            bs = list(chr(c).encode())
            want.append(f"S [{', '.join(map(str, bs))}] Some({len(bs)})")
        else:
            want.append("N")
    for extra in ([], ["--sanitize"]):
        r = run(["run", f, *extra], timeout=300)
        got = r.stdout.decode().split("\n")[:-1]
        check(f"v04/from_code {' '.join(extra) or 'normal'}: {len(cps)} puntos de código como chr()", r.returncode == 0 and got == want and not r.stderr,
              repr((r.returncode, r.stderr[:200], [(c, g, w) for c, g, w in zip(cps, got, want) if g != w][:3])))
    for src, code in (("fn main() {\n    print(from_code(\"a\"))\n}\n", "K042"), ("fn main() {\n    print(from_code(1, 2))\n}\n", "K041"),
                      ("fn main() {\n    let from_code = 1\n    print(from_code)\n}\n", "K023"),
                      ("pure fn f() -> Maybe[Text] {\n    return from_code(65)\n}\n\nfn main() {\n    print(f())\n}\n", "OK")):
        open(f, "w").write(src)
        r = run(["check", f, "--json"])
        got = json.loads(r.stdout or b"{}")
        check(f"v04/from_code {code}: {src.splitlines()[1].strip()[:40]}", (got.get("ok") is True) if code == "OK" else got.get("code") == code, repr(got))


def v04_cache():
    """v0.4: caché de binarios. Un acierto da la misma salida y no llama a gcc; cambiar el programa, las opciones o el compilador
    cambia la clave; la carpeta debe ser privada; TENAXO_NO_CACHE y la falta de HOME la apagan; nunca hace fallar una compilación."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-cache-")
    cache = os.path.join(tmp, "xdg")
    fake = os.path.join(tmp, "bin")
    os.makedirs(fake)
    import shutil as _sh
    real = _sh.which("gcc")
    count = os.path.join(tmp, "count")
    with open(os.path.join(fake, "gcc"), "w") as fh:
        fh.write(f"#!/bin/sh\necho x >> {count}\nexec {real} \"$@\"\n")
    os.chmod(os.path.join(fake, "gcc"), 0o755)
    env = dict(os.environ, XDG_CACHE_HOME=cache, PATH=fake + os.pathsep + os.environ.get("PATH", ""))
    env.pop("TENAXO_NO_CACHE", None)
    f = os.path.join(tmp, "p.tnax")
    open(f, "w").write("fn main() {\n    print(\"uno\")\n}\n")

    def go(*a, e=None):
        return subprocess.run([*TENAXO, *a], capture_output=True, env=e or env, timeout=120)

    def calls():
        return open(count).read().count("x") if os.path.exists(count) else 0
    r1, n1 = go("run", f), calls()
    r2, n2 = go("run", f), calls()
    check("v04/cache: el segundo run no llama a gcc y da lo mismo", r1.stdout == r2.stdout == b"uno\n" and n1 == 1 and n2 == 1, (r1, r2, n1, n2))
    d = os.path.join(cache, "tenaxo")
    st = os.lstat(d)
    check("v04/cache: carpeta 0700", (st.st_mode & 0o777) == 0o700, oct(st.st_mode))
    go("run", f, "--fast")
    check("v04/cache: otra opción (--fast) es otra entrada", calls() == 2, calls())
    open(f, "w").write("fn main() {\n    print(\"dos\")\n}\n")
    r3 = go("run", f)
    check("v04/cache: otro programa es otra entrada", r3.stdout == b"dos\n" and calls() == 3, (r3, calls()))
    r4 = go("run", f, e=dict(env, TENAXO_NO_CACHE="1"))
    check("v04/cache: TENAXO_NO_CACHE=1 compila siempre", r4.stdout == b"dos\n" and calls() == 4, calls())
    e5 = {k: v for k, v in env.items() if k not in ("HOME", "XDG_CACHE_HOME")}
    go("run", f, e=e5); go("run", f, e=e5)
    check("v04/cache: sin HOME ni XDG_CACHE_HOME no hay caché", calls() == 6, calls())
    os.chmod(d, 0o755)
    go("run", f); go("run", f)
    check("v04/cache: carpeta abierta a otros: no se usa", calls() == 8, calls())
    os.chmod(d, 0o700)
    for n in os.listdir(d):
        p = os.path.join(d, n)
        os.chmod(p, 0o666)
    r6 = go("run", f)
    check("v04/cache: una entrada escribible por otros no se usa (se compila y se rehace)", r6.stdout == b"dos\n" and calls() == 9, calls())
    for n in os.listdir(d):
        p = os.path.join(d, n)
        os.unlink(p)
        os.symlink("/bin/true", p)
    r7 = go("run", f)
    check("v04/cache: una entrada que es un enlace no se sigue", r7.stdout == b"dos\n" and calls() == 10, (r7, calls()))
    b1 = go("build", f, "-o", os.path.join(tmp, "out1"))
    o1 = subprocess.run([os.path.join(tmp, "out1")], capture_output=True)
    check("v04/cache: build desde la caché da un binario que funciona", b1.returncode == 0 and o1.stdout == b"dos\n" and calls() == 10, (b1, o1, calls()))
    os.chmod(d, 0o500)
    for n in os.listdir(d):
        pass
    _sh.rmtree(d, True) if os.geteuid() != 0 else None
    open(f, "w").write("fn main() {\n    print(\"tres\")\n}\n")
    r8 = go("run", f)
    check("v04/cache: carpeta sin permiso de escritura: compila igual", r8.returncode == 0 and r8.stdout == b"tres\n", r8)
    os.chmod(d, 0o700) if os.path.isdir(d) else None
    bad = go("run", f, e=dict(env, TENAXO_CC="/bin/sh"))
    check("v04/TENAXO_CC: una ruta no se acepta (K903, 69)", bad.returncode == 69 and b"TENAXO_CC" in bad.stderr, bad)
    bad = go("run", f, e=dict(env, TENAXO_CC="tcc"))
    check("v04/TENAXO_CC: un nombre fuera de la lista no se acepta", bad.returncode == 69, bad)
    if _sh.which("clang"):
        cl = go("run", f, e=dict(env, TENAXO_CC="clang"))
        check("v04/TENAXO_CC=clang compila y ejecuta", cl.returncode == 0 and cl.stdout == b"tres\n", cl)


def v04_clang_examples():
    """v0.4: con TENAXO_CC=clang, los ejemplos dan exactamente la salida y el código esperados (si hay clang)."""
    import shutil as _sh
    if not _sh.which("clang"):
        print("  (v04_clang_examples omitido: no hay clang)")
        return
    env = dict(os.environ, TENAXO_CC="clang")
    for f, (stdin, out, code) in sorted(EXPECT.items()):
        path = os.path.join(ROOT, "ejemplos", f)
        if not os.path.exists(path) or "use io" in open(path, encoding="utf-8").read():
            continue            # (los de `use io` necesitan --allow: los cubre examples() con gcc)
        r = subprocess.run([*TENAXO, "run", path], input=stdin.encode(), capture_output=True, env=env, timeout=120)
        check(f"v04/clang/{f}", r.returncode == code and r.stdout.decode() == out, repr((r.returncode, r.stdout[-200:], r.stderr[-200:])))


def v04_http():
    """v0.4: http_get/http_post (libcurl) contra un servidor local: Ok solo con 2xx, el host debe estar en --allow net:HOST (el
    mismo análisis de la URL para comprobar y conectar: userinfo y fragmentos no engañan), sin redirecciones, límites de tamaño,
    UTF-8, cabeceras sin saltos de línea, y --sanitize sin fugas. Se omite si no hay cabeceras de libcurl."""
    import http.server, threading
    probe = tempfile.mkdtemp(prefix="tenaxo-http-")
    pc = os.path.join(probe, "c.c")
    open(pc, "w").write("#include <curl/curl.h>\nint main(void) { return curl_version() == 0; }\n")
    if subprocess.run(["gcc", pc, "-o", os.path.join(probe, "c"), "-lcurl"], capture_output=True).returncode:
        print("  (v04_http omitido: no hay libcurl para compilar)")
        return

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body, extra=()):
            self.send_response(code)
            for k, v in extra:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/ok":
                self.reply(200, "hola €".encode())
            elif self.path == "/vacio":
                self.reply(204, b"")
            elif self.path == "/redir":
                self.reply(302, b"", [("Location", "http://127.0.0.1:1/ok")])
            elif self.path == "/grande":
                self.reply(200, b"a" * ((16 << 20) + 1))
            elif self.path == "/bytes":
                self.reply(200, b"\xff\xfe")
            else:
                self.reply(404, b"no")

        def do_POST(self):
            d = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.reply(201, (self.headers.get("Content-Type", "-") + "|").encode() + d)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    cases = [("get", f"{base}/ok", "OK hola €"), ("get", f"{base}/vacio", "OK "), ("get", f"{base}/nada", "ERR K097: HTTP 404"),
             ("get", f"{base}/redir", "ERR K097: HTTP 302"), ("get", f"{base}/grande", "ERR K097: respuesta demasiado grande (máx. 16 MiB)"),
             ("get", f"{base}/bytes", "ERR K093: la respuesta no es UTF-8 válido"),
             ("get", f"http://localhost:{port}/ok", "ERR K097: capacidad denegada para el host localhost"),
             ("get", f"http://127.0.0.1@evil.example:{port}/ok", "ERR K097: capacidad denegada para el host evil.example"),
             ("get", f"http://evil.example:{port}/ok#@127.0.0.1", "ERR K097: capacidad denegada para el host evil.example"),
             ("get", f"ftp://127.0.0.1:{port}/ok", "ERR K097: solo se admiten URLs http:// y https://"),
             ("get", "file:///etc/passwd", "ERR K097: URL no válida"), ("get", "", "ERR K097: URL o tipo de contenido no válidos"),
             ("get", "http://127.0.0.1:1/ok", None),
             ("post", f"{base}/echo", "OK application/json|{\"a\": 1}"),
             ("post_crlf", f"{base}/echo", "ERR K097: URL o tipo de contenido no válidos")]
    calls = []
    for i, (kind, url, _) in enumerate(cases):
        u = json.dumps(url)
        if kind == "get":
            e = f"http_get(ctx, {u})"
        elif kind == "post":
            e = f"http_post(ctx, {u}, \"{{\\\"a\\\": 1}}\", \"application/json\")"
        else:
            e = f"http_post(ctx, {u}, \"x\", \"text/plain\\r\\nX-Evil: 1\")"
        calls.append(f"    show(ctx, {e})")
    prog = ("use io\n\nfn show(ctx: Ctx, r: Result[Text]) {\n    var line = \"\"\n    match r {\n        Ok(t) => {\n            line = \"OK \" + t\n"
            "        }\n        Err(e) => {\n            line = \"ERR \" + e\n        }\n    }\n    match write_line(ctx, line) {\n        Ok(_) => {\n"
            "        }\n        Err(_) => {\n        }\n    }\n}\n\nfn main(ctx: Ctx) {\n" + "\n".join(calls) + "\n}\n")
    f = os.path.join(probe, "h.tnax")
    open(f, "w").write(prog)
    try:
        for extra in ([], ["--sanitize"]):
            r = run(["run", f, "--allow", "write", "--allow", "net:127.0.0.1", *extra], timeout=300)
            got = r.stdout.decode("utf-8", "replace").split("\n")[:-1]
            ok_all = r.returncode == 0 and len(got) == len(cases) and not r.stderr
            diffs = [(c[1], g, c[2]) for c, g in zip(cases, got) if (g != c[2] if c[2] is not None else not g.startswith("ERR K097: "))]
            check(f"v04/http {' '.join(extra) or 'normal'}: {len(cases)} casos (Ok, códigos, host, esquema, límites, UTF-8, cabeceras)",
                  ok_all and not diffs, repr((r.returncode, r.stderr[-300:], diffs[:4], len(got))))
        r = run(["run", f, "--allow", "write"])
        got = r.stdout.decode().split("\n")[:-1]
        check("v04/http sin --allow net: todo es K090", r.returncode == 0 and len(got) == len(cases) and all(g.startswith("ERR K090: ") for g in got), got[:3])
        r = run(["run", f, "--allow", "write", "--allow", "net"])
        got = r.stdout.decode().split("\n")[:-1]
        check("v04/http --allow net (cualquier host): localhost también vale", len(got) == len(cases) and got[6] == "OK hola €", got[6:7])
        for bad in ("net:", "net:a b", "net:x/y", "net:" + "a" * 254):
            r = run(["run", f, "--allow", "write", "--allow", bad])
            check(f"v04/http --allow {bad[:20]!r}: uso incorrecto (2)", r.returncode == 2 and b"capacidad no v" in r.stderr, r.stderr[:200])
        exe = os.path.join(probe, "hb")
        b = run(["build", f, "-o", exe])
        many = [x for i in range(17) for x in ("--allow", f"net:h{i}.example")]
        r = subprocess.run([exe, "--allow", "write", *many], capture_output=True, timeout=60)
        check("v04/http: más de 16 --allow net:HOST en el binario es uso incorrecto (2)", b.returncode == 0 and r.returncode == 2 and b"16" in r.stderr, (b.returncode, r.returncode, r.stderr[:200]))
        plain = os.path.join(probe, "p.tnax")
        open(plain, "w").write("use io\n\nfn main(ctx: Ctx) {\n    match write_line(ctx, \"x\") {\n        Ok(_) => {\n        }\n        Err(_) => {\n        }\n    }\n}\n")
        c = run(["c", plain])
        check("v04/http: un programa sin http no lleva libcurl", c.returncode == 0 and b"curl" not in c.stdout, c.returncode)
        r = run(["check", plain + "x"])
        nm = os.path.join(probe, "n.tnax")
        open(nm, "w").write("fn main() {\n    let http_get = 1\n    print(http_get)\n}\n")
        r = run(["check", nm, "--json"])
        check("v04/http: sin `use io`, http_get es un nombre libre (compatibilidad)", json.loads(r.stdout).get("ok") is True, r.stdout[:200])
    finally:
        srv.shutdown()


def v04_jobs():
    """v0.4: tenaxo test --jobs=N. Mismo informe y mismo código que uno tras otro (en el orden del archivo), de verdad a la vez,
    valores fuera de 1..64 o no ASCII -> 2, solo con `test`, y una señal a mitad no deja procesos de test vivos."""
    tmp = tempfile.mkdtemp(prefix="tenaxo-jobs-")
    f = os.path.join(tmp, "par.tnax")
    src = "fn lento(n: Int) -> Int {\n    var a = 0\n    for i in 0..n { a = (a + i * 7) % 1000003 }\n    return a\n}\n\n"
    for k in range(6):
        src += f"test fn t{k}() {{\n    assert(lento({20000000 + k}) >= 0)\n}}\n\n"
    src += "test fn falla() {\n    assert_eq(1, 2)\n}\n\ntest fn panico() {\n    let xs = [1]\n    print(xs[3])\n}\n\nfn main() {\n}\n"
    open(f, "w").write(src)
    a = run(["test", f])
    b = run(["test", f, "--jobs=4"])
    check("v04/jobs: mismo informe y código que sin --jobs", a.returncode == 1 and b.returncode == 1 and a.stdout == b.stdout
          and b"6 pasados, 2 fallados" in b.stdout, repr((a.returncode, b.returncode, a.stdout[-200:], b.stdout[-200:])))
    c = run(["test", f, "--jobs=3", "--filter=t"])
    check("v04/jobs: con --filter", c.returncode == 0 and b"6 pasados, 0 fallados" in c.stdout, repr(c.stdout[-120:]))
    for bad in ("0", "65", "x", "\u0663", "", "-1"):
        r = run(["test", f, "--jobs=" + bad])
        check(f"v04/jobs: --jobs={bad!r} -> 2", r.returncode == 2 and b"--jobs" in r.stderr, repr(r.stderr[:120]))
    r = run(["test", f, "--jobs=2", "--jobs=2"])
    check("v04/jobs: repetida -> 2", r.returncode == 2 and b"repetida" in r.stderr, repr(r.stderr[:120]))
    r = run(["run", f, "--jobs=2"])
    check("v04/jobs: solo con test", r.returncode == 2 and b"desconocida" in r.stderr, repr(r.stderr[:120]))
    # concurrencia real: hasta 4 hijos a la vez; y SIGINT a mitad -> 130, sin procesos de test vivos
    slow = os.path.join(tmp, "lento.tnax")
    open(slow, "w").write(src.replace("20000000", "400000000"))
    p = subprocess.Popen(TENAXO + ["test", slow, "--jobs=4"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    mx, t0 = 0, time.time()
    while p.poll() is None and time.time() - t0 < 4:
        kids = subprocess.run(["pgrep", "-c", "-P", str(p.pid)], capture_output=True, text=True).stdout.strip()
        mx = max(mx, int(kids or 0))
        if mx >= 4:
            break
        time.sleep(0.05)
    kids = subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()
    p.send_signal(signal.SIGINT)
    _, err = p.communicate(timeout=30)
    time.sleep(0.3)
    alive = [k for k in kids if os.path.exists(f"/proc/{k}")]
    check("v04/jobs: 4 tests a la vez", mx == 4, mx)
    check("v04/jobs: SIGINT a mitad -> 130 y sin hijos vivos", p.returncode == 130 and not alive, repr((p.returncode, alive, err[-120:])))
    shutil.rmtree(tmp, True)


def v04_wasm():
    """v0.4: build --wasm (wasm32-wasi). Los ejemplos sin `use io` dan bajo Node exactamente la misma salida y el mismo código que
    el binario nativo; una recursión sin fin es un trap (70) y no escribe nada raro; `use io`, --sanitize y run --wasm se rechazan."""
    import shutil as _sh
    tmp = tempfile.mkdtemp(prefix="tenaxo-wasm-")
    hello = os.path.join(ROOT, "ejemplos", "hola.tnax")
    probe = run(["build", hello, "--wasm", "-o", os.path.join(tmp, "h.wasm")])
    if probe.returncode or not _sh.which("node"):
        print("  (v04_wasm omitido: falta clang con wasm32-wasi/wasi-libc o node)", probe.stderr[-200:])
        return
    runner = os.path.join(ROOT, "tools", "run-wasm.mjs")
    n = 0
    for f, (stdin, out, code) in sorted(EXPECT.items()):
        path = os.path.join(ROOT, "ejemplos", f)
        if not os.path.exists(path) or "use io" in open(path, encoding="utf-8").read():
            continue
        w = os.path.join(tmp, f + ".wasm")
        b = run(["build", path, "--wasm", "-o", w])
        r = subprocess.run(["node", "--no-warnings", runner, w], input=stdin.encode(), capture_output=True, timeout=120)
        nat = run(["run", path], stdin=stdin.encode())
        check(f"v04/wasm/{f}", b.returncode == 0 and r.returncode == code and r.stdout.decode() == out and r.stderr == nat.stderr,
              repr((b.returncode, r.returncode, r.stdout[-200:], r.stderr[-200:], nat.stderr[-200:])))
        n += 1
    rec = os.path.join(tmp, "rec.tnax")
    open(rec, "w").write("fn f(n: Int) -> Int {\n    return f(n + 1) + 1\n}\n\nfn main() {\n    print(f(0))\n}\n")
    b = run(["build", rec, "--wasm", "-o", os.path.join(tmp, "rec.wasm")])
    r = subprocess.run(["node", "--no-warnings", runner, os.path.join(tmp, "rec.wasm")], capture_output=True, timeout=120)
    check("v04/wasm: recursión sin fin = trap, código 70, sin salida", b.returncode == 0 and r.returncode == 70 and r.stdout == b"", repr((b, r)))
    for args, why in ((["build", os.path.join(ROOT, "ejemplos", "io_eco.tnax"), "--wasm", "-o", os.path.join(tmp, "x.wasm")], "use io"),
                      (["build", hello, "--wasm", "--sanitize", "-o", os.path.join(tmp, "y.wasm")], "--sanitize"),
                      (["run", hello, "--wasm"], "run")):
        r = run(args)
        check(f"v04/wasm: {why} con --wasm es uso incorrecto (2)", r.returncode == 2, repr(r)[:300])
    d = os.path.join(tmp, "def")
    os.makedirs(d)
    shutil.copy(hello, os.path.join(d, "hola.tnax"))
    r = run(["build", os.path.join(d, "hola.tnax"), "--wasm"])
    check("v04/wasm: sin -o, el binario es hola.wasm", r.returncode == 0 and os.path.exists(os.path.join(d, "hola.wasm")), repr(r))
    r = run(["build", os.path.join(d, "hola.tnax"), "--wasm"])
    check("v04/wasm: se puede volver a construir encima de un .wasm de Tenaxo", r.returncode == 0, repr(r))
    print(f"v04_wasm: {n} ejemplos iguales en WebAssembly")


# Orden de la batería completa. --list las muestra; --shard K/N ejecuta solo las secciones de índice ≡ K-1 (mód N)
# (reparto para CI en paralelo: la unión de los N trozos es exactamente la batería completa, sin el fuzz final).
SUITE = [
    ("examples", examples),
    ("compile_errors", compile_errors),
    ("runtime_errors", runtime_errors),
    ("special", special),
    ("dec_fuzz", dec_fuzz),
    ("v03_fuzz", v03_fuzz),
    ("v03_fix1", v03_fix1),
    ("cycle_fuzz_23", lambda: cycle_fuzz(60, 23)),
    ("cycle_fuzz_24", lambda: cycle_fuzz(60, 24)),
    ("cycle_fuzz_25", lambda: cycle_fuzz(60, 25)),
    ("performance", performance),
    ("mover_fuzz", mover_fuzz),
    ("v03_fix3", v03_fix3),
    ("v03_fix4", v03_fix4),
    ("h5_fuzz", h5_fuzz),
    ("v02_diff", v02_diff),
    ("v02_gen_diff", v02_gen_diff),
    ("h6_files", h6_files),
    ("h6_cli", h6_cli),
    ("h6_traversal_fuzz", h6_traversal_fuzz),
    ("h56_fuzz", h56_fuzz),
    ("h5_cmp_fuzz", h5_cmp_fuzz),
    ("h56_fix1", h56_fix1),
    ("h56_fix2", h56_fix2),
    ("h56_fix3", h56_fix3),
    ("h56_fix4", h56_fix4),
    ("h5b_text", h5b_text),
    ("h5b_fuzz", h5b_fuzz),
    ("h6b", h6b),
    ("h56_r5", h56_r5),
    ("h56_r6", h56_r6),
    ("h7_modules", h7_modules),
    ("h7_minor", h7_minor),
    ("h7_path_fuzz", h7_path_fuzz),
    ("h7_fuzz", h7_fuzz),
    ("h7_fix1", h7_fix1),
    ("h7_reformat_fuzz", h7_reformat_fuzz),
    ("h7_hostile_names_fuzz", h7_hostile_names_fuzz),
    ("h8_minor", h8_minor),
    ("h8_fmt", h8_fmt),
    ("h8_test", h8_test),
    ("h8_suggest", h8_suggest),
    ("h8_fmt_fuzz", h8_fmt_fuzz),
    ("h8_reflow_fuzz", h8_reflow_fuzz),
    ("h8_fmt_runtime", h8_fmt_runtime),
    ("h8_fix1", h8_fix1),
    ("h8_fix2", h8_fix2),
    ("g1_const", g1_const),
    ("g1_pure", g1_pure),
    ("g1_names", g1_names),
    ("g1_dos", g1_dos),
    ("g1_gcc_input", g1_gcc_input),
    ("g1_build_out", g1_build_out),
    ("g1_env", g1_env),
    ("g1_signals", g1_signals),
    ("g1_text", g1_text),
    ("g1_spec", g1_spec),
    ("g2_prop", g2_prop),
    ("g2_tail", g2_tail),
    ("g2_types", g2_types),
    ("g2_build", g2_build),
    ("g2_fmt_race", g2_fmt_race),
    ("g2_usage", g2_usage),
    ("g2_start_signals", g2_start_signals),
    ("g2_doc", g2_doc),
    ("g3_state", g3_state),
    ("g3_fail_safe", g3_fail_safe),
    ("p1_fortify", p1_fortify),
    ("g3_fmt", g3_fmt),
    ("g3_tools", g3_tools),
    ("g3_doc", g3_doc),
    ("g4_names", g4_names),
    ("g4_root", g4_root),
    ("g5_generic", g5_generic),
    ("g5_front", g5_front),
    ("g5_cli", g5_cli),
    ("v04_json", v04_json),
    ("v04_from_code", v04_from_code),
    ("v04_cache", v04_cache),
    ("v04_clang_examples", v04_clang_examples),
    ("v04_http", v04_http),
    ("v04_wasm", v04_wasm),
    ("v04_jobs", v04_jobs),
]


if __name__ == "__main__":
    if "--list" in sys.argv:
        print("\n".join(n for n, _ in SUITE))
        sys.exit(0)
    if "--only" in sys.argv:       # solo las funciones nombradas (coma): python3 tests/run_tests.py --only h5b_text,h6b
        _named = dict(SUITE)
        for _nm in sys.argv[sys.argv.index("--only") + 1].split(","):
            (_named.get(_nm) or globals()[_nm])()
        if "--fuzz" in sys.argv:
            fuzz(int(sys.argv[sys.argv.index("--fuzz") + 1]))
        print(f"tests: {ok} OK, {bad} fallos")
        sys.exit(1 if bad else 0)
    _sel = SUITE
    if "--shard" in sys.argv:
        _k, _n = map(int, sys.argv[sys.argv.index("--shard") + 1].split("/"))
        if not (_n >= 1 and 1 <= _k <= _n):
            sys.exit("--shard K/N con 1 <= K <= N")
        _sel = SUITE[_k - 1::_n]
    if "--skip" in sys.argv:       # p. ej. en CI: v02_diff,v02_gen_diff necesitan _backups/ (no está en el repo público)
        _skip = set(sys.argv[sys.argv.index("--skip") + 1].split(","))
        _unknown = _skip - {n for n, _ in SUITE}
        if _unknown:
            sys.exit(f"--skip: secciones desconocidas: {sorted(_unknown)}")
        _sel = [(n, f) for n, f in _sel if n not in _skip]
    for _nm, _fn in _sel:
        _fn()
    n = int(sys.argv[sys.argv.index("--fuzz") + 1]) if "--fuzz" in sys.argv else 0
    if n:
        fuzz(n)
    print(f"tests: {ok} OK, {bad} fallos")
    sys.exit(1 if bad else 0)
