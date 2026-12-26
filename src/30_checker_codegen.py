# ---------------------------------------------------------------- checker + codegen
IMPURE_BUILTINS = {"print", "read_line"}
BUILTINS = {"print", "read_line", "text", "dec", "int", "len", "get", "push", "set", "parse_int",
            "parse_dec", "round", "Some", "Ok", "Err",
            "put", "remove", "has", "keys", "values", "map", "filter", "fold", "sort", "sort_by", "byte_at", "char_len",
            # v0.4: el carácter de un punto de código (para decodificar \uXXXX, p. ej. en std/json.tnax)
            "from_code",
            # H5b: biblioteca de texto (puras)
            "find", "split", "join", "trim", "trim_start", "trim_end", "upper", "lower", "replace", "starts_with",
            "ends_with", "chars", "bytes", "pad_left", "pad_right", "repeat", "fmt_dec"}
RESERVED |= BUILTINS
# H5b: nombre -> (tipos de los argumentos, tipo del resultado). Todas puras; solo abortan por memoria agotada.
_LT, _LI, _MI = ("List", "Text"), ("List", "Int"), ("Maybe", "Int")
TEXT_FNS = {
    "find": (["Text", "Text"], _MI), "split": (["Text", "Text"], _LT), "join": ([_LT, "Text"], "Text"),
    "trim": (["Text"], "Text"), "trim_start": (["Text"], "Text"), "trim_end": (["Text"], "Text"),
    "upper": (["Text"], "Text"), "lower": (["Text"], "Text"), "replace": (["Text", "Text", "Text"], "Text"),
    "starts_with": (["Text", "Text"], "Bool"), "ends_with": (["Text", "Text"], "Bool"),
    "chars": (["Text"], _LT), "bytes": (["Text"], _LI),
    "pad_left": (["Text", "Int", "Text"], "Text"), "pad_right": (["Text", "Int", "Text"], "Text"),
    "repeat": (["Text", "Int"], "Text"), "fmt_dec": (["Dec", "Int"], "Text"),
}
IO_FNS = {"write", "write_line", "read_file", "write_file", "write_err", "args", "now_ms",
          "http_get", "http_post"}   # solo existen (y se reservan) con `use io`; http_* desde v0.4
IO_ARITY = {"read_line": 1, "write": 2, "write_line": 2, "read_file": 2, "write_file": 3, "write_err": 2, "args": 1, "now_ms": 1,
            "http_get": 2, "http_post": 4}
IO_CAP_BITS = {"read": 1, "write": 2, "readdir": 4, "writedir": 8, "args": 16, "stderr": 32, "clock": 64, "net": 128}
CMP_NAME = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}
MAX_INSTANCES = 1000
MAX_TYPE_DEPTH = 24     # anidamiento máximo de un tipo deducido al instanciar una función genérica
MAX_TYPE_SIZE = 256     # nodos máximos (contando repeticiones) de un tipo deducido al instanciar
MAX_STRUCT_BYTES = 1 << 20      # tamaño por valor de un struct (K036)
WRITTEN_CAP = 1 << 40   # tope de conteo para tipos escritos en el código (acotados por el tamaño del fuente)
MAX_INSTANCE_NODES = 20_000   # suma de nodos de los tipos deducidos de todas las instancias


def path_problem(b):
    """Por qué una ruta (bytes) no sirve dentro de un directorio capa; None si es aceptable. Las mismas reglas
    las aplica en ejecución k_open_in (C): las rutas son relativas, sin '..', sin '/' inicial ni final."""
    if not b:
        return "vacía"
    if len(b) > 4096:
        return "demasiado larga (máx. 4096 bytes)"
    if b"\0" in b:
        return "contiene un byte nulo"
    if b[:1] == b"/":
        return "es absoluta"
    if b.endswith(b"/"):
        return "no nombra un archivo (termina en '/')"
    comps = [c for c in b.split(b"/") if c not in (b"", b".")]
    if any(c == b".." for c in comps):
        return "contiene '..'"
    if not comps:
        return "no nombra un archivo"
    return None


def _type_kids(t):
    if t is None or isinstance(t, str) or t[0] in ("Struct", "Enum", "Var"):
        return ()
    if t[0] == "Fn":
        return (*t[1], t[2])
    if t[0] == "Map":
        return (t[1], t[2])
    return (t[1],)


def type_measure(t, cap=MAX_TYPE_SIZE, memo=None):
    """(profundidad, nodos) de un tipo visto como árbol, sin recorrer el árbol entero: los tipos son DAG
    (subst comparte subárboles), así que se memoiza por identidad y el tamaño se satura en cap + 1.
    Coste O(nodos distintos del DAG), nunca exponencial."""
    if memo is None:
        memo = {}
    r = memo.get(id(t))
    if r is not None:
        return r
    kids = _type_kids(t)
    if not kids:
        r = (0, 1)
    else:
        d, n = 0, 1
        for k in kids:
            kd, kn = type_measure(k, cap, memo)
            d = max(d, kd)
            n = min(n + kn, cap + 1)
        r = (d + 1, n)
    memo[id(t)] = r     # los tipos medidos siguen vivos (los sostiene quien llama): los id no se reutilizan
    return r


def type_depth(t):
    return type_measure(t)[0]


def is_num(t):
    return t in ("Int", "Dec")


def opaque(name):
    """El parámetro de tipo de la genérica cuyo cuerpo se comprueba (pasada paramétrica): un tipo como otro cualquiera, del que no se
    sabe nada. No es lo mismo que ("Var", nombre), el parámetro de la función LLAMADA, que se deduce en cada llamada: las dos
    pueden llamarse igual, y ser la misma función."""
    return ("Var", name, "opaco")


def has_var(t, hole=False):
    """¿Contiene un parámetro de tipo? Con hole=True, solo cuentan los que están por deducir (no los opacos)."""
    if t is None or isinstance(t, str):
        return False
    k = t[0]
    if k == "Var":
        return not hole or len(t) == 2
    if k in ("List", "Maybe", "Result"):
        return has_var(t[1], hole)
    if k == "Map":
        return has_var(t[1], hole) or has_var(t[2], hole)
    if k == "Fn":
        return any(has_var(x, hole) for x in t[1]) or has_var(t[2], hole)
    return False


def subst(t, sub):
    if t is None or isinstance(t, str):
        return t
    k = t[0]
    if k == "Var":
        return sub.get(t[1], t)
    if k in ("List", "Maybe", "Result"):
        return (k, subst(t[1], sub))
    if k == "Map":
        return (k, subst(t[1], sub), subst(t[2], sub))
    if k == "Fn":
        return (k, tuple(subst(x, sub) for x in t[1]), subst(t[2], sub), t[3])
    return t


def assignable(got, want):
    """¿Un valor de tipo 'got' sirve donde se espera 'want'? Igualdad, salvo que una pure fn sirve donde se
    espera una fn (al revés no), también dentro de List/Maybe/Result/Map, que son inmutables, y en el retorno de una función.
    En los PARÁMETROS de una función la relación se invierte (contravarianza): `fn(fn(Int) -> Int)` sirve como
    `fn(pure fn(Int) -> Int)`, porque quien la llame le dará una pure; al revés no: recibiría una impura creyéndola pura (M1)."""
    if got == want:
        return True
    if not (isinstance(got, tuple) and isinstance(want, tuple)) or got[0] != want[0]:
        return False
    k = got[0]
    if k == "Fn":
        return (len(got[1]) == len(want[1]) and all(assignable(b, a) for a, b in zip(got[1], want[1]))
                and assignable(got[2], want[2]) and (got[3] or not want[3]))
    if k in ("List", "Maybe", "Result"):
        return assignable(got[1], want[1])
    if k == "Map":
        return got[1] == want[1] and assignable(got[2], want[2])
    return False


def merge_types(a, b, up=True):
    """El menor tipo al que se pueden asignar a y b (up) o el mayor asignable a los dos (not up); None si no hay. Solo difieren en `pure`."""
    if a == b:
        return a
    if not (isinstance(a, tuple) and isinstance(b, tuple)) or a[0] != b[0]:
        return None
    k = a[0]
    if k == "Fn":
        if len(a[1]) != len(b[1]) or (a[2] is None) != (b[2] is None):
            return None
        ps = tuple(merge_types(x, y, not up) for x, y in zip(a[1], b[1]))
        r = merge_types(a[2], b[2], up)
        if None in ps or (r is None and a[2] is not None):
            return None
        return (k, ps, r, (a[3] and b[3]) if up else (a[3] or b[3]))
    if k in ("List", "Maybe", "Result"):
        v = merge_types(a[1], b[1], up)
        return None if v is None else (k, v)
    if k == "Map":
        v = merge_types(a[2], b[2], up)
        return None if v is None or a[1] != b[1] else (k, a[1], v)
    return None


def no_pure(t):
    """El tipo sin ningún `pure`, a cualquier profundidad: las dos formas comparten representación C (y su texto al imprimirse)."""
    if not isinstance(t, tuple):
        return t
    if t[0] == "Fn":
        return ("Fn", tuple(no_pure(x) for x in t[1]), no_pure(t[2]), False)
    if t[0] in ("List", "Maybe", "Result"):
        return (t[0], no_pure(t[1]))
    if t[0] == "Map":
        return (t[0], t[1], no_pure(t[2]))
    return t


TAIL = "<tail>"    # marca: la llamada de cola ya emitió su propio return


OWNED_STRUCTS = frozenset()   # structs con referencias del programa que se compila (Gen.__init__)


def owned_type(t):
    """Tipos que se pasan CON propiedad (+1) a las funciones y que se pueden ceder (mover): List y Map (tienen
    operaciones en el sitio: push/set/put/remove) y, desde el arreglo 4, los struct con referencias (para poder
    ceder un campo List/Map de un struct muerto). Su valor cero ({0}) es el vacío y soltarlo no hace nada."""
    return isinstance(t, tuple) and (t[0] in ("List", "Map") or (t[0] == "Struct" and t[1] in OWNED_STRUCTS))


class Liveness:
    """Análisis de último uso (v0.3 arreglo 3, estilo Perceus): para cada expresión de nivel de instrucción
    (inicializador de let, lado derecho de una asignación, return, condición de if/while, límites y lista de
    for, sujeto de match, instrucción-expresión) calcula el conjunto de variables que se pueden CEDER en ella:
    las que tienen un solo uso completo en esa expresión (las lecturas prestadas anteriores a la cesión no
    cuentan, ver occ; arreglo 4: también campos 'v.c' de un struct v) y no están vivas después (ningún camino las vuelve
    a leer antes de reasignarlas o de salir de su ámbito). Hacia atrás sobre el árbol estructurado (Tenaxo no
    tiene break/continue; return y ? solo acortan caminos, así que no añaden vida).
    Bucles (conservador, en una pasada): al final del cuerpo y en la cabeza está vivo todo lo que el bucle
    (condición + cuerpo) lee y no declara dentro, más lo vivo tras el bucle; una variable que se lee en la
    siguiente iteración nunca se cede. Una lambda cuenta como dos lecturas de lo que nombra (captura)."""

    def __init__(self):
        self.mv = {}          # id(expresión) -> frozenset de nombres cedibles
        self._sn = {}         # id(instrucción) -> (nombres leídos, nombres declarados)

    # -- nombres
    def expr_counts(self, e):
        cnt = {}
        stack = [e]
        while stack:
            x = stack.pop()
            if isinstance(x, dict):
                k = x.get("k")
                if k == "lambda":
                    used, _ = self.block_names(x["body"])
                    for n in used:
                        cnt[n] = cnt.get(n, 0) + 2
                    continue
                if k in ("var", "call") and isinstance(x.get("name"), str):
                    cnt[x["name"]] = cnt.get(x["name"], 0) + 1
                for key, v in x.items():
                    if key != "tok" and isinstance(v, (dict, list, tuple)):
                        stack.append(v)
            elif isinstance(x, (list, tuple)):
                stack.extend(y for y in x if isinstance(y, (dict, list, tuple)))
        return cnt

    def stmt_exprs(self, s):
        k = s["k"]
        if k in ("let", "assign", "exprstmt"):
            return [s["expr"]]
        if k == "return":
            return [s["expr"]] if s["expr"] is not None else []
        if k == "if":
            return [c for c, _, _ in s["branches"]]
        if k == "while":
            return [s["cond"]]
        if k == "for":
            return [s["from"], s["to"]]
        if k == "foreach":
            return [s["list"]]
        if k == "match":
            return [s["subj"]]
        return []

    def stmt_blocks(self, s):
        k = s["k"]
        if k == "if":
            return [b for _, b, _ in s["branches"]] + ([s["else"]] if s["else"] is not None else [])
        if k in ("while", "for", "foreach"):
            return [s["body"]]
        if k == "match":
            return [a["body"] for a in s["arms"]]
        return []

    @staticmethod
    def declared(s):
        """Variables que declara la propia instrucción (sin sus bloques): las mismas que Gen.declare."""
        return {s["name"]} if s["k"] == "let" or (s["k"] in ("for", "foreach") and not discards(s["name"])) else set()

    @staticmethod
    def arm_names(a):
        """Variables que declara el patrón de un caso de match: las mismas que Gen.sub_block."""
        return {b.val for b in a["binds"] or [] if not discards(b.val)}

    def stmt_names(self, s):
        key = id(s)
        r = self._sn.get(key)
        if r is not None:
            return r
        used, decl = set(), set()
        for e in self.stmt_exprs(s):
            used.update(self.expr_counts(e))
        if s["k"] == "assign":
            used.add(s["name"])
        decl.update(self.declared(s))
        if s["k"] == "match":
            for a in s["arms"]:
                decl |= self.arm_names(a)
        for b in self.stmt_blocks(s):
            u, d = self.block_names(b)
            used |= u
            decl |= d
        r = (frozenset(used), frozenset(decl))
        self._sn[key] = r
        return r

    def block_names(self, stmts):
        used, decl = set(), set()
        for s in stmts:
            u, d = self.stmt_names(s)
            used |= u
            decl |= d
        return used, decl

    # -- lecturas prestadas (v0.3 arreglo 4)
    @staticmethod
    def read_base(x):
        """Si x es una LECTURA PRESTADA de una variable (len(v), v[i], get(v, k), has(v, k)), devuelve el nodo
        'var' de v. Su resultado es un valor independiente: Int/Bool, o un elemento que el generador retiene
        aparte (Gen.hold_read). Los nombres len/get/has están reservados: no pueden ser variables ni funciones."""
        k = x.get("k")
        if k == "index":
            b = x["e"]
        elif k == "call" and ((x["name"] == "len" and len(x["args"]) == 1)
                              or (x["name"] in ("get", "has") and len(x["args"]) == 2)):
            b = x["args"][0]
        else:
            return None
        return b if Liveness.akey(b) is not None else None

    @staticmethod
    def akey(x):
        """Clave de un camino cedible: 'v' para la variable v, 'v.c' para su campo c, 'v.c.d' para el campo d de ese campo..."""
        fs = []
        while x.get("k") == "field":
            fs.append(x["field"])
            x = x["e"]
        return ".".join([x["name"], *reversed(fs)]) if x.get("k") == "var" else None

    @staticmethod
    def prefixes(key):
        """Caminos que contienen a `key` ('v.c.d' -> 'v', 'v.c'), sin él mismo."""
        return [key[:i] for i, ch in enumerate(key) if ch == "."]

    @staticmethod
    def kids(x):
        """Hijos de una expresión en el orden en que Gen._ex los evalúa."""
        k = x.get("k")
        if k in ("field", "un", "try"):
            return [x["e"]]
        if k == "index":
            return [x["e"], x["idx"]]
        if k == "slice":
            return [x["e"], x["lo"], x["hi"]]
        if k == "interp":
            return list(x["items"])
        if k == "bin":
            return [x["l"], x["r"]]
        if k == "callv":
            return [x["e"], *x["args"]]
        if k == "call":
            return list(x["args"])
        if k == "list":
            return list(x["items"])
        if k == "structlit":
            return [f[1] for f in x["fields"]]
        if k == "map":
            return [y for pr in x["pairs"] for y in pr]
        if k in ("int", "dec", "bool", "str", "var", "lambda"):
            return []
        raise AssertionError(f"Liveness.kids: {k}")

    def occ(self, e):
        """Recorre e en el orden en que el C la evalúa (forma A-normal: post-orden, hijos de izquierda a
        derecha según 'kids', que el parser guarda en orden de evaluación). Devuelve (nombres, cedibles):
        nombres = todo lo que e lee; cedibles = variables con exactamente UN uso completo, sin lambda que las
        capture, y cuyas lecturas prestadas terminan ANTES del nodo que recibe el uso completo (el padre del
        nodo 'var': las llamadas que ceden -pass_args, push/set/put/remove, fold- evalúan todos sus
        argumentos antes de ceder; si el uso es la expresión entera, la cesión es al final)."""
        INF = float("inf")
        post = {}
        full, reads, blocked, names = {}, {}, set(), set()
        n_post = 0
        # pila iterativa: (nodo, padre, fase)
        stack = [(e, None, 0)]
        while stack:
            x, parent, ph = stack.pop()
            if ph == 1:
                post[id(x)] = n_post
                n_post += 1
                continue
            k = x.get("k")
            if k == "lambda":
                used, _ = self.block_names(x["body"])
                names |= used
                blocked |= used          # capturada: nunca se cede (equivale a dos lecturas)
                post[id(x)] = n_post
                n_post += 1
                continue
            if k == "var":
                names.add(x["name"])
                full.setdefault(x["name"], []).append(parent)
                post[id(x)] = n_post
                n_post += 1
                continue
            key = self.akey(x) if k == "field" else None
            if key is not None:
                # v.c.d: uso completo del camino 'v.c.d' y lectura prestada (en este instante) de los que lo contienen ('v', 'v.c')
                names |= self.live_path(key)
                post[id(x)] = n_post
                n_post += 1
                for q in self.prefixes(key):
                    reads.setdefault(q, []).append(id(x))
                full.setdefault(key, []).append(parent)
                continue
            if k == "call" and isinstance(x.get("name"), str):
                names.add(x["name"])
                if x["name"] not in ("len", "get", "has"):
                    full.setdefault(x["name"], []).append(None)
            rb = self.read_base(x)
            stack.append((x, parent, 1))
            for c in reversed(self.kids(x)):
                if c is rb:
                    key = self.akey(rb)
                    names |= self.live_path(key)
                    for q in (key, *self.prefixes(key)):
                        reads.setdefault(q, []).append(id(x))
                    continue
                if isinstance(c, dict):
                    stack.append((c, id(x), 0))
        mv = set()
        for n, us in full.items():
            v = n.split(".")[0]
            if len(us) != 1 or v in blocked or any(q in full for q in self.prefixes(n)):
                continue
            t_use = INF if us[0] is None else post[us[0]]
            if all(post[r] < t_use for r in reads.get(n, ())):
                mv.add(n)
        return names, mv

    # -- vida (hacia atrás). El conjunto vivo tiene caminos: 'v' (se lee v entera), 'v.c' (solo ese campo) y la marca 'v*' (se lee algo
    # de dentro de v). Un camino se puede ceder si no se lee después ni él, ni lo que lo contiene, ni nada de lo que contiene.
    @staticmethod
    def live_path(key):
        return {key, *(q + "*" for q in Liveness.prefixes(key))}

    @staticmethod
    def kill(out, names):
        """`out` sin las variables `names` (declaradas o reasignadas aquí) ni ninguno de sus campos."""
        out = out - names
        deep = {n for n in names if n + "*" in out}
        return {p for p in out if p.split(".")[0].rstrip("*") not in deep} if deep else out

    def ex(self, e, out):
        names, mv = self.occ(e)
        self.mv[id(e)] = frozenset(n for n in mv if n not in out and n + "*" not in out and not any(q in out for q in self.prefixes(n)))
        return set(out) | names

    def block(self, stmts, out):
        live = set(out)
        for s in reversed(stmts):
            live = self.stmt(s, live)
        return live

    def stmt(self, s, out):
        k = s["k"]
        if k in ("let", "assign"):
            return self.ex(s["expr"], self.kill(out, {s["name"]}))
        if k == "exprstmt":
            return self.ex(s["expr"], out)
        if k == "return":
            return self.ex(s["expr"], set()) if s["expr"] is not None else set()
        if k == "if":
            x = self.block(s["else"], out) if s["else"] is not None else set(out)
            for cond, body, _ in reversed(s["branches"]):
                x = self.ex(cond, self.block(body, out) | x)
            return x
        if k == "match":
            u = set()
            for a in s["arms"]:
                u |= self.kill(self.block(a["body"], out), self.arm_names(a))
            return self.ex(s["subj"], u)
        if k in ("while", "for", "foreach"):
            used, decl = self.stmt_names(s)
            head = set(out) | (set(used) - set(decl))
            if k == "while":
                self.block(s["body"], head)
                return self.ex(s["cond"], head)
            self.block(s["body"], head)
            if k == "for":
                return self.ex(s["from"], self.ex(s["to"], head))
            return self.ex(s["list"], head)
        return set(out)


CLASH_HINT = "funciones, structs, enums y variantes comparten nombres: cada uno se declara una sola vez en el archivo"


class Gen:
    """Comprobador de tipos + generador de C plano (forma A-normal).
    Cada subexpresión con trabajo se guarda en un temporal en su propia línea de C, en orden de
    izquierda a derecha: el orden de evaluación es el del código Tenaxo y el C no anida expresiones."""

    def __init__(self, items, files=None, test_mode=None):
        self.test_mode = test_mode      # (H8) None: sin tests; "check": se comprueban los `test fn`; "run": además se genera el ejecutor de tests
        self.tests = [it for it in items if it["k"] == "test"] if test_mode else []
        items = [it for it in items if it["k"] != "test"]
        self.files = files              # (H7) rutas de los módulos por índice (solo si hay más de uno): errores en ejecución
        self.structs, self.fns, self.enums, self.variants = {}, {}, {}, {}
        self.types = {}
        self.mangle_memo = {}
        self.reach_memo, self.reach_order = {}, [0]
        self.tmp = 0
        self.uses_io = self.uses_parse = self.uses_from_code = False
        self.upd = None                 # x = push(x, ...) en curso: [id del nodo x, variable C, ¿ya hecha?]; ver own_update
        self.live = Liveness()          # análisis de último uso (cesión de List/Map)
        self.tail_node = None           # id de la llamada en 'return f(...)' (llamada de cola)
        self.movable = frozenset()      # variables cedibles en la expresión de instrucción actual
        self.own_tmps = set()           # temporales C que son dueños (+1) de su valor y se pueden ceder
        self.spent = set()              # ... los ya cedidos (un temporal se consume una sola vez)
        self.n_own = 0                  # cuántos temporales dueños se han creado (ver stmt_close)
        self.lam = None                 # contexto de lambda actual (capturas)
        self.lambda_defs, self.env_defs, self.adapters, self.extra = [], [], {}, {}
        self.instances, self.queue = {}, []
        self.instance_nodes = 0
        self.dry = False
        self.dry_fn = None              # genérica en comprobación paramétrica (m1)
        self.written = {}               # genérica -> tipos de su cuerpo en la pasada paramétrica (m1)
        self.sub = {}
        self.tvars = []
        self.io = any(it["k"] == "use" for it in items)
        self.io_used = set()            # funciones io usadas (qué trozos de C se emiten)
        self.text_used = set()          # funciones de la biblioteca de texto (H5b) usadas
        self.sites = []                 # (r3) valores Result de llamada pendientes de lectura (K055)
        self.open_memo = {}             # id(nodo) -> ¿su tipo depende del esperado? (open_type)
        self.node_t = {}                # (r3) id(nodo) -> tipo
        self.borrow = {}                # (r3) id(lambda) -> índices de parámetros que son elementos prestados de una lista
        self.res_lets = []              # (m2) variables Result de la función en curso (entrada, nombre, token)
        self.trail, self.outer_log = [], []     # (m3) cambios del estado de K055 en el cuerpo en curso
        self.expo_memo = {}
        self.no_touch = False
        if self.io:
            utok = next(it["tok"] for it in items if it["k"] == "use")
            # Ctx: el valor de capacidad que recibe main. Un struct interno de un campo (la máscara de capacidades
            # concedidas al arrancar); no se puede construir ni inspeccionar desde Tenaxo (K086).
            self.structs["Ctx"] = {"k": "struct", "name": "Ctx", "fields": [("h", "Int", utok)], "tok": utok}
        for it in items:
            tok = it["tok"]
            if it["k"] == "use":
                continue
            if it["k"] in ("struct", "enum"):
                tok = it["ntok"]
                self.name_clash(it, tok, self.fns)
                if (it["name"] in self.structs or it["name"] in self.enums or it["name"] in PRIMS | GENERICS | GENERICS2
                        or it["name"] in RESERVED or it["name"] in ("Fn",)):
                    raise TenaxoError("K011", f"el tipo '{it['name']}' ya existe o está reservado", tok.line, tok.col)
                (self.structs if it["k"] == "struct" else self.enums)[it["name"]] = it
            else:
                self.name_clash(it, tok, self.structs, self.enums)
                if (it["name"] in self.fns or it["name"] in BUILTINS or it["name"] == "None"
                        or (self.io and it["name"] in IO_FNS)):
                    raise TenaxoError("K011", f"la función '{it['name']}' ya existe o es interna", tok.line, tok.col)
                self.fns[it["name"]] = it
        for e in self.enums.values():
            seen = set()
            for i, (vn, vts, vtok) in enumerate(e["variants"]):
                if (vn in seen or vn in self.variants or vn in self.fns or vn in self.structs or vn in self.enums
                        or vn in RESERVED or vn in PRIMS | GENERICS | GENERICS2):
                    raise TenaxoError("K011", f"la variante '{vn}' ya existe como nombre", vtok.line, vtok.col,
                                    "cada variante tiene un nombre único en todo el programa")
                seen.add(vn)
                self.variants[vn] = (e["name"], i)
            if not e["variants"]:
                raise TenaxoError("K019", f"el enum {e['name']} no tiene variantes", e["tok"].line, e["tok"].col)
        for e in self.enums.values():
            e["variants"] = [(vn, [self.resolve(t) for t in vts], vtok) for vn, vts, vtok in e["variants"]]
        for s in self.structs.values():
            seen, fields = set(), []
            for fn_, ft, ftok in s["fields"]:
                if fn_ in seen:
                    raise TenaxoError("K019", f"campo '{fn_}' repetido en {s['name']}", ftok.line, ftok.col)
                seen.add(fn_)
                fields.append((fn_, self.resolve(ft), ftok))
            if not fields:
                raise TenaxoError("K019", f"el struct {s['name']} no tiene campos", s["tok"].line, s["tok"].col)
            s["fields"] = fields
        for f in self.fns.values():
            names = set()
            for n, _, tk in f["params"]:
                if n in names:
                    raise TenaxoError("K021", f"parámetro '{n}' repetido", tk.line, tk.col)
                names.add(n)
            tvs = []
            for tp in f.get("tparams", []):
                if tp.val in tvs or tp.val in self.structs or tp.val in self.enums or tp.val in PRIMS | GENERICS | GENERICS2:
                    raise TenaxoError("K071", f"parámetro de tipo '{tp.val}' repetido o ya es un tipo", tp.line, tp.col)
                tvs.append(tp.val)
            f["tvars"] = tvs
            f["params"] = [(n, self.resolve(t, tvs), tk) for n, t, tk in f["params"]]
            f["ret"] = self.resolve(f["ret"], tvs) if f["ret"] is not None else None
            if tvs:
                used = set()
                for _, pt, _ in f["params"]:
                    self.collect_vars(pt, used)
                for tp in f["tparams"]:
                    if tp.val not in used:
                        raise TenaxoError("K071", f"el parámetro de tipo '{tp.val}' no aparece en los parámetros de '{f['name']}'",
                                        tp.line, tp.col, "Tenaxo deduce los tipos a partir de los argumentos")
        self.check_cycles()
        self.managed_memo, self.size_memo = {}, {}
        self.check_struct_sizes()
        global OWNED_STRUCTS
        OWNED_STRUCTS = frozenset(n for n in self.structs if self.managed(("Struct", n)))
        self.test_fns = []
        seen_t = set()
        for t in self.tests:
            if t["name"] in seen_t:
                raise TenaxoError("K011", f"el test '{t['name']}' ya existe", t["tok"].line, t["tok"].col)
            seen_t.add(t["name"])
            tps = [(n, self.resolve(tp), tk) for n, tp, tk in t["params"]]
            if tps and not (self.io and tps[0][1] == ("Struct", "Ctx")):
                raise TenaxoError("K013", "un test no recibe parámetros; con `use io` puede recibir solo `ctx: Ctx`", t["tok"].line, t["tok"].col,
                                "forma: test fn nombre(ctx: Ctx) { ... }  (las capacidades las concede `tenaxo test --allow ...`)")
            self.test_fns.append({"k": "fn", "name": "test " + t["name"], "params": tps, "ret": None, "pure": False, "tparams": [],
                                  "tvars": [], "body": t["body"], "tok": t["tok"], "plain": t["name"]})
        if "main" not in self.fns and self.tests:       # un archivo de tests puede no tener main (tenaxo test / tenaxo check)
            m = None
        elif "main" not in self.fns:
            raise TenaxoError("K012", "falta la función de entrada main()", 1, 1, "añade: fn main() { ... }")
        else:
            m = self.fns["main"]
        if m is None:
            pass
        elif self.io:
            if (len(m["params"]) != 1 or m["params"][0][1] != ("Struct", "Ctx") or m["ret"] not in (None, "Int")
                    or m["pure"] or m["tvars"]):
                raise TenaxoError("K013", "con `use io`, main recibe un único parámetro Ctx, devuelve nada o Int (código de salida) y no es pure",
                                m["tok"].line, m["tok"].col, "forma: fn main(ctx: Ctx) { ... } o fn main(ctx: Ctx) -> Int { ... }")
        elif m["params"] or m["ret"] not in (None, "Int") or m["pure"] or m["tvars"]:
            raise TenaxoError("K013", "main() no recibe parámetros, devuelve nada o Int (código de salida) y no es pure",
                            m["tok"].line, m["tok"].col)

    @staticmethod
    def name_clash(it, tok, *others):
        """Un nombre, una declaración: igual que entre módulos (check_decls)."""
        if any(it["name"] in o for o in others):
            raise TenaxoError("K011", f"{'la función' if it['k'] == 'fn' else 'el tipo'} '{it['name']}' ya existe en este módulo", tok.line, tok.col, CLASH_HINT)

    # ----- sugerencias («¿quisiste decir …?»): SOLO nombres que el código de ese mismo módulo puede escribir. Los nombres de
    # otros módulos (privados o no) nunca son candidatos; lo exportado se alcanza como alias.nombre y se sugiere en el parser (K077).
    def near_fns(self, tok):
        idx = tok.line >> 24
        names = [PLAIN.get(n, n) for n in self.fns if n != "main" and MODIDX.get(n, 0) == idx]
        names += [n for n in BUILTINS if n not in ("get", "set")] + list(TEXT_FNS) + ["map", "filter", "fold", "sort", "sort_by", "get", "set"]
        if self.io:
            names += list(IO_FNS)
        if self.lam is None and (getattr(self, "fn", None) or {}).get("name", "").startswith("test "):
            names += ["assert", "assert_eq"]        # (H8 r1 m5) solo dentro de un `test fn`
        return names

    def near_vars(self, tok):
        names = set()
        scopes, lam = self.scopes, self.lam
        while True:
            for sc in scopes:
                names.update(sc)
            if not lam:
                break
            names.update(lam["caps"])
            scopes, lam = lam["outer_scopes"], lam["outer_lam"]
        idx = tok.line >> 24
        names.update(PLAIN.get(n, n) for n in list(self.fns) + list(self.variants) if n != "main" and MODIDX.get(n, 0) == idx)
        return list(names)

    def near_types(self, tok):
        idx = tok.line >> 24
        names = [PLAIN.get(n, n) for n in list(self.structs) + list(self.enums) if MODIDX.get(n, 0) == idx]
        return names + list(PRIMS | GENERICS | GENERICS2) + ["Fn"]

    def wrap_hint(self, got, want):
        """Ayuda cuando se usa un Result/Maybe donde va su valor (falta `?` o un match)."""
        if isinstance(got, tuple) and got[0] in ("Result", "Maybe") and want is not None and assignable(got[1], want):
            if got[0] == "Result":
                return ("el valor es un Result: añade `?` detrás para propagar su Err (en una fn que devuelva Result) "
                        "o léelo con match { Ok(v) => ... Err(e) => ... }")
            return "el valor es un Maybe: léelo con match { Some(v) => ... None => ... } (o `?` en una fn que devuelva Maybe)"
        return ""

    def collect_vars(self, t, acc):
        if t is None or isinstance(t, str):
            return
        if t[0] == "Var":
            acc.add(t[1])
        elif t[0] in ("List", "Maybe", "Result"):
            self.collect_vars(t[1], acc)
        elif t[0] == "Map":
            self.collect_vars(t[1], acc)
            self.collect_vars(t[2], acc)
        elif t[0] == "Fn":
            for x in t[1]:
                self.collect_vars(x, acc)
            self.collect_vars(t[2], acc)

    def resolve(self, t, tvars=()):
        if t is None:
            return None
        if isinstance(t, str):
            return t
        k = t[0]
        if k == "Struct":
            if t[1] in tvars:
                return ("Var", t[1])
            if t[1] in self.enums:
                return ("Enum", t[1])
            if t[1] not in self.structs:
                tok = t[2]
                raise TenaxoError("K004", f"tipo desconocido '{t[1]}'", tok.line, tok.col,
                                dym_hint(t[1], self.near_types(tok), "tipos: Int, Dec, Bool, Text, List[T], Maybe[T], Result[T], Map[K, V], fn(...) -> T, un struct o un enum"))
            return ("Struct", t[1])
        if k == "Map":
            kt = self.resolve(t[1], tvars)
            if kt not in ("Int", "Text") and not (isinstance(kt, tuple) and kt[0] == "Var"):
                tok = t[3]
                raise TenaxoError("K080", f"la clave de un Map debe ser Int o Text, no {tstr(kt)}", tok.line, tok.col)
            return ("Map", kt, self.resolve(t[2], tvars))
        if k == "Fn":
            return ("Fn", tuple(self.resolve(x, tvars) for x in t[1]), self.resolve(t[2], tvars), t[3])
        return (k, self.resolve(t[1], tvars))

    def check_cycles(self):
        def direct(t, acc):
            if isinstance(t, str) or t[0] in ("List", "Map", "Enum", "Fn"):
                return
            if t[0] == "Struct":
                acc.add(t[1])
            else:
                direct(t[1], acc)
        state = {}

        def visit(n, path):
            if state.get(n) == 1:
                tok = self.structs[n]["tok"]
                raise TenaxoError("K022", f"struct recursivo por valor: {' -> '.join(path + [n])}",
                                tok.line, tok.col, "usa List[...] o un enum para guardar el mismo tipo dentro")
            if state.get(n) == 2:
                return
            state[n] = 1
            deps = set()
            for _, ft, _ in self.structs[n]["fields"]:
                direct(ft, deps)
            for d in sorted(deps):
                visit(d, path + [n])
            state[n] = 2
        for n in self.structs:
            visit(n, [])

    # ----- tipos C
    def mangle(self, t):
        """Nombre C de un tipo; inyectivo (los nombres de usuario llevan su longitud delante). Memoizado: un tipo ancho se nombra en
        cada temporal."""
        if isinstance(t, str):
            return t
        r = self.mangle_memo.get(t)
        if r is None:
            r = self.mangle_memo[t] = self._mangle(t)
        return r

    def _mangle(self, t):
        k = t[0]
        if k == "Struct":
            return f"S{len(t[1])}_{t[1]}"
        if k == "Enum":
            return f"N{len(t[1])}_{t[1]}"
        if k == "Var":
            return f"V{len(t[1])}_{t[1]}"
        if k == "Map":
            return f"D_{self.mangle(t[1])}_{self.mangle(t[2])}_E"
        if k == "Fn":
            r = self.mangle(t[2]) if t[2] is not None else "void"
            return f"F{len(t[1])}_" + "".join(self.mangle(x) + "_" for x in t[1]) + r + "_E"
        return {"List": "L_", "Maybe": "M_", "Result": "R_"}[k] + self.mangle(t[1]) + "_E"

    def ctype(self, t):
        if isinstance(t, str):
            return {"Int": "int64_t", "Dec": "kdec", "Bool": "bool", "Text": "ktext"}[t]
        self.need(t)
        return self.mangle(t)

    def need(self, t):
        if t is None or isinstance(t, str):
            return
        if self.dry and self.dry_fn is not None:
            # m1: tipos del cuerpo de una genérica vistos en la pasada paramétrica (T opaco = 1 parte). Los que no
            # dependen de T se tratan como fuera de una genérica; los que dependen son plantillas que se miden al
            # instanciar: la sustitución puede añadirles como mucho 24 niveles y 256 partes.
            w = self.written.setdefault(self.dry_fn, {"dep": set(), "nondep": set(), "d": 0, "n": 0})
            if t not in w["dep"] and t not in w["nondep"]:
                w["dep" if has_var(t) else "nondep"].add(t)
                d, n = type_measure(t, WRITTEN_CAP)
                w["d"], w["n"] = max(w["d"], d), max(w["n"], n)
        m = self.mangle(t)
        if m in self.types:
            return
        k = t[0]
        if k == "Map" and t[1] not in ("Int", "Text") and not (isinstance(t[1], tuple) and t[1][0] == "Var"):
            # Map[T, …] escrito en el cuerpo de una genérica e instanciado con T que no es Int/Text:
            # error de tipo en la instanciación (K080), nunca C inválido (K901).
            ctx = getattr(self, "inst_ctx", None)
            if ctx is None:
                raise AssertionError(f"Map con clave {tstr(t[1])} sin contexto de instancia")
            name, sub, itok = ctx
            subs = ", ".join(f"{k_} = {tstr(v)}" for k_, v in sorted(sub.items()))
            self.err("K080", f"la clave de un Map debe ser Int o Text, no {tstr(t[1])} (al usar la función genérica "
                     f"'{name}' con {subs})", itok)
        ctx = getattr(self, "inst_ctx", None)
        if ctx is not None:
            w = self.written.get(ctx[0])
            if w is None or t not in w["nondep"]:
                # N3 (red de seguridad; la comprobación exacta por plantilla está en check_templates): ningún tipo
                # construido en una instancia pasa de lo escrito en el cuerpo + 24 niveles / 256 partes.
                wd, wn = (w["d"], w["n"]) if w else (0, 0)
                d, n = type_measure(t, wn + MAX_TYPE_SIZE)
                if d > wd + MAX_TYPE_DEPTH or n > wn + MAX_TYPE_SIZE:
                    self.err("K072", f"tipo demasiado grande dentro de la función genérica '{ctx[0]}': los tipos "
                             f"deducidos le añaden más de {MAX_TYPE_DEPTH} niveles o {MAX_TYPE_SIZE} partes", ctx[2])
        self.types[m] = t
        if k == "Struct":
            for _, ft, _ in self.structs[t[1]]["fields"]:
                self.need(ft)
        elif k == "Enum":
            for _, vts, _ in self.enums[t[1]]["variants"]:
                for vt in vts:
                    self.need(vt)
        elif k == "Map":
            for x in (t[1], t[2], ("List", t[1]), ("List", t[2]), ("Maybe", t[2])):
                self.need(x)
        elif k == "Fn":
            for x in t[1]:
                self.need(x)
            self.need(t[2])
        elif k == "Var":
            pass
        else:
            self.need(t[1])
            if k == "List":
                self.need(("Maybe", t[1]))

    def err(self, code, msg, tok, hint=""):
        raise TenaxoError(code, msg, tok.line, tok.col, hint)

    # ----- emisión
    def emit(self, s):
        self.out.append("    " * min(self.ind, 16) + s)

    def temp(self, t, code, own=False):
        """Guarda 'code' (de tipo t) en un temporal en su propia línea y devuelve su nombre.
        own=True: 'code' devuelve una referencia nueva (+1); el temporal es su dueño: quien lo consume se la queda y lo
        anula (consume) y, si nadie lo consume, la suelta al acabar la instrucción (atributo cleanup del bloque C de la
        instrucción, stmt_close; también en return y `?`). own=False: copia prestada; su dueño (variable, parámetro o
        temporal anterior de la misma instrucción) vive más que el temporal."""
        self.tmp += 1
        n = f"t{self.tmp}"
        if own and self.managed(t):
            # no const: si se cede (move) se pone a {0} tras la llamada que se queda la referencia
            self.emit(f"{self.ctype(t)} {n} KCLEAN(k_relp_{self.mangle(t)}) = {code};")
            self.own_tmps.add(n)
            self.n_own += 1
        else:
            self.emit(f"const {self.ctype(t)} {n} = {code};")
        return n

    def zero(self, t):
        """Valor vacío de un tipo con referencias: soltarlo no hace nada."""
        return f"(({self.ctype(t)}){{0}})"

    def stmt_open(self):
        return len(self.out), self.n_own

    def stmt_close(self, mark, decls=()):
        """Fin de una instrucción (o de la parte de ella que se evalúa antes de su cuerpo: condición, límites, lista, sujeto).
        `decls`: lo que sobrevive a la instrucción, [(tipo, nombre C, valor +1, línea que anula el origen o None)]. Si la
        instrucción creó temporales dueños, todo lo que emitió queda en un bloque C propio y lo no consumido se suelta en su
        llave de cierre: ningún temporal dueño vive más que su instrucción."""
        i0, n0 = mark
        if self.n_own == n0 + 1 and len(decls) == 1:
            t, name, vc, _ = decls[0]       # único temporal dueño y última línea: la variable ocupa su lugar
            head = f"{self.ctype(t)} {vc} KCLEAN(k_relp_{self.mangle(t)}) = " if vc in self.own_tmps else None
            if head and self.out[-1].lstrip().startswith(head):
                code = self.out.pop().lstrip()[len(head):-1]
                self.emit(self.owned_decl(t, name, code) + f" (void){name};")
                return
        if self.n_own == n0:
            for t, name, vc, z in decls:
                self.emit(self.owned_decl(t, name, vc, True) + f" (void){name};" + (f" {z}" if z else ""))
            return
        pre = "".join(self.owned_decl(t, name, self.zero(t), True) + " " if self.managed(t) else f"{self.ctype(t)} {name}; "
                      for t, name, _, _ in decls)
        self.out.insert(i0, "    " * min(self.ind, 16) + pre + "{")
        for t, name, vc, z in decls:
            self.emit(f"{name} = {vc};" + (f" {z}" if z else ""))
        self.emit("}")

    def new_name(self, letter="t"):
        self.tmp += 1
        return f"{letter}{self.tmp}"

    # ----- conteo de referencias
    def type_parts(self, t):
        """Tipos que un valor de tipo t guarda dentro (por valor o por referencia); una fn se trata aparte."""
        if isinstance(t, str) or t[0] in ("Fn", "Var"):
            return []
        if t[0] == "Struct":
            return [ft for _, ft, _ in self.structs[t[1]]["fields"]]
        if t[0] == "Enum":
            return [vt for _, vts, _ in self.enums[t[1]]["variants"] for vt in vts]
        return list(t[1:])

    def list_may_cycle(self, lt):
        """¿Puede un elemento de la lista `lt` contener (directa o indirectamente) una lista de ese mismo tipo? Conservador: una fn puede
        capturar cualquier cosa. Equivale a «lt está en un ciclo del grafo de tipos o alcanza una fn»: una sola pasada
        (Tarjan, iterativo) por el grafo para todas las listas del programa, no un recorrido por lista."""
        info = self.reach_memo        # tipo -> [orden, mínimo alcanzable, ¿en la pila?, ¿alcanza una fn?, ¿en un ciclo?]
        if lt not in info:
            order, stack = self.reach_order, []
            work = [(lt, None, iter(()))]
            while work:
                t, parent, it = work.pop()
                if t not in info:
                    order[0] += 1
                    info[t] = [order[0], order[0], True, isinstance(t, tuple) and t[0] == "Fn", False]
                    stack.append(t)
                    it = iter(self.type_parts(t))
                me, down = info[t], False
                for x in it:
                    if x == t:
                        me[4] = True
                    if x not in info:
                        work += [(t, parent, it), (x, t, None)]
                        down = True
                        break
                    if info[x][2]:
                        me[1] = min(me[1], info[x][0])
                    me[3] = me[3] or info[x][3]
                if down:
                    continue
                if me[1] == me[0]:          # raíz de una componente: comparten «alcanza una fn»
                    comp = []
                    while True:
                        x = stack.pop()
                        comp.append(info[x])
                        if x == t:
                            break
                    fn_ = any(i[3] for i in comp)
                    for i in comp:
                        i[2], i[3], i[4] = False, fn_, i[4] or len(comp) > 1
                if parent is not None:
                    up = info[parent]
                    if me[2]:
                        up[1] = min(up[1], me[1])
                    up[3] = up[3] or me[3]
        return info[lt][3] or info[lt][4]

    def managed(self, t):
        """¿El tipo contiene referencias al montón (necesita retain/release)?"""
        if isinstance(t, str):
            return t == "Text"
        k = t[0]
        if k in ("List", "Result", "Map", "Enum", "Fn"):
            return True
        if k == "Maybe":
            return self.managed(t[1])
        if k == "Struct":       # memoizado: un DAG de structs (S1 { a: S0, b: S0 }...) tiene 2^n caminos y n tipos
            r = self.managed_memo.get(t[1])
            if r is None:
                r = self.managed_memo[t[1]] = any(self.managed(ft) for _, ft, _ in self.structs[t[1]]["fields"])
            return r
        return False

    def by_value(self, t):
        """(bytes, alineación) de un valor de tipo t en el C generado, contando lo que un struct lleva por valor. Memoizado."""
        if isinstance(t, str):
            return {"Int": (8, 8), "Dec": (16, 16), "Bool": (1, 1), "Text": (24, 8)}[t]
        k = t[0]
        if k in ("List", "Enum", "Fn"):
            return 16, 8
        if k == "Map":
            return 8, 8
        if k == "Struct":
            r = self.size_memo.get(t[1])
            if r is None:
                r = self.size_memo[t[1]] = self.pack([ft for _, ft, _ in self.structs[t[1]]["fields"]])
            return r
        return self.pack(["Bool", t[1]] + (["Text"] if k == "Result" else []))      # Maybe, Result

    def pack(self, ts):
        off, al = 0, 1
        for x in ts:
            n, a = self.by_value(x)
            off, al = (off + a - 1) // a * a + n, max(al, a)
        return (off + al - 1) // al * al, al

    def check_struct_sizes(self):
        """K036: un struct guarda sus campos por valor, así que una cadena S1 { a: S0, b: S0 }, S2 { a: S1, b: S1 }... se duplica en cada
        nivel (40 niveles: 8 TiB). Se mide sin construirlo y se señala el primer struct (en el orden del código) que pasa del tope."""
        for n, s in self.structs.items():
            size = self.by_value(("Struct", n))[0]
            if size > MAX_STRUCT_BYTES:
                self.err("K036", f"el struct '{n}' es demasiado grande: {size} bytes por valor (máximo {MAX_STRUCT_BYTES})", s["tok"],
                         "sus campos struct se guardan dentro: usa List[...] o un enum para guardar una referencia")

    def retain(self, t, c):
        return f"k_ret_{self.mangle(t)}({c})" if self.managed(t) else c

    def release(self, t, c):
        return f"k_rel_{self.mangle(t)}({c});" if self.managed(t) else ""

    def owned_decl(self, t, name, code, mut=False):
        """Declaración C de una variable dueña de su valor (code debe ser +1)."""
        cl = f" KCLEAN(k_relp_{self.mangle(t)})" if self.managed(t) else ""
        return f"{'' if (mut or self.managed(t)) else 'const '}{self.ctype(t)} {name}{cl} = {code};"

    # ----- cesión (move) por último uso
    def set_stmt_expr(self, e):
        """Antes de generar una expresión de nivel de instrucción: qué variables se pueden ceder en ella."""
        self.movable = self.live.mv.get(id(e), frozenset())

    def ceded(self, key):
        """¿El camino 'v', 'v.c'... es de una variable propia y se cede en la instrucción actual?"""
        return self.CEDE and key in self.movable and self.own_var_c(key.split(".")[0]) is not None

    def path(self, e, first=False):
        """Camino v.c.d...: (expresión C sin temporales, tipo, ¿se cede en esta instrucción algún camino que lo contiene?), con las
        mismas comprobaciones que evaluar cada campo. None si `e` no es un camino."""
        key = Liveness.akey(e)
        if key is None:
            return None
        chain = []
        while e["k"] == "field":
            chain.append(e)
            e = e["e"]
        c, t = self.ex(e)
        for x in reversed(chain):
            t = self.field_type(x, t)
            c = f"({c}).x_{x['field']}"
            self.node_t[id(x)] = t
        return c, t, any(self.ceded(q) for q in Liveness.prefixes(key))

    def read_ex(self, e):
        """La colección de una lectura prestada (len, v[i], get, has): un camino se lee donde está, sin copia ni referencia."""
        p = self.path(e) if e["k"] == "field" else None
        return p[:2] if p else self.ex(e)

    def read_temp(self, base, t, code):
        """Resultado de una lectura prestada (v[i], get(v, k)) en un temporal propio de su línea. Si la variable base (o el
        campo, o algo que lo contiene) se cede en esta instrucción y el valor leído tiene referencias, se RETIENE (+1, temporal
        dueño): la cesión posterior (set/put/remove en el sitio, o la función que recibe la colección y la suelta) no puede
        dejarlo colgando. Si no, copia prestada."""
        key = Liveness.akey(base)
        if key is not None and self.managed(t) and any(self.ceded(q) for q in (key, *Liveness.prefixes(key))):
            return self.temp(t, self.retain(t, code), own=True)
        return self.temp(t, code)

    def own_var_c(self, name):
        for sc in reversed(self.scopes):     # solo variables propias de esta función (no capturas ni enlaces)
            if name in sc:
                v = sc[name]
                return v["c"] if v.get("own") and v["c"] == f"v_{name}" else None
        return None

    CEDE = True         # (pruebas) False: nada se cede, todo consumidor retiene su propia referencia («copia siempre»)

    def consumable(self, node, c, t):
        """¿Se puede ceder la referencia de c (átomo de la expresión 'node', tipo t)? Sí si es un temporal dueño (cada átomo tiene un
        solo consumidor: el nodo padre), una variable propia en su último uso o un campo de ella. Devuelve la línea C que anula
        el origen justo después de cederlo, o None."""
        if not self.CEDE or not self.managed(t):
            return None
        if c in self.own_tmps:
            if c in self.spent:
                raise AssertionError(f"temporal {c} consumido dos veces")
            self.spent.add(c)
            return f"{c} = {self.zero(t)};"
        key = Liveness.akey(node)
        if key is None or not self.ceded(key):
            return None
        if node["k"] == "var":
            return f"{c} = {self.zero(t)};" if self.own_var_c(node["name"]) == c else None
        # c es la copia prestada del campo: la referencia pasa al receptor y el campo queda vacío en la variable
        root, *fs = key.split(".")
        p = self.own_var_c(root)
        for f in fs:
            p = f"({p}).x_{f}"
        return f"{p} = {self.zero(t)};"

    def consume(self, node, c, t):
        """Valor +1 para entregar a quien se queda la referencia: cedido si se puede; si no, retenido.
        Devuelve (expresión C, línea a emitir justo después de usarla o None)."""
        z = self.consumable(node, c, t)
        # constantes (texto literal, y `((Tipo){…})`: None, [], {}, variante sin datos, función con nombre): no llevan referencias
        if z is not None or c.startswith(("k_static(", "K_EMPTY")) or (c.startswith("((") and c[2].isupper()):
            return c, z
        return self.retain(t, c), None

    def take(self, vals):
        """consume() de varios (nodo, átomo, tipo) que recibe un mismo constructor o llamada: ([expresiones], [líneas])."""
        out, post = [], []
        for node, c, t in vals:
            c, z = self.consume(node, c, t)
            out.append(c)
            if z:
                post.append(z)
        return out, post

    def make(self, t, code, post=()):
        """Temporal dueño con el resultado de un constructor que ha consumido sus piezas; después se anulan los orígenes."""
        r = self.temp(t, code, own=True)
        for z in post:
            self.emit(z)
        return r

    def param_prologue(self, params):
        """Parámetros List/Map: la función recibe la referencia (+1) y es su dueña (la suelta al salir)."""
        for n, t, _ in params:
            if owned_type(t):
                self.emit(f"{self.ctype(t)} v_{n} KCLEAN(k_relp_{self.mangle(t)}) = p_{n};")
                self.scopes[-1][n]["own"] = True

    def pname(self, n, t):
        return f"p_{n}" if owned_type(t) else f"v_{n}"

    def err_ctx_text(self, tok, t):
        """K086 por convertir a texto un valor que contiene un Ctx; en una instancia genérica se señala el uso."""
        ctx = getattr(self, "inst_ctx", None)
        if ctx is not None:
            name, sub, itok = ctx
            subs = ", ".join(f"{k_} = {tstr(v)}" for k_, v in sorted(sub.items()))
            self.err("K086", f"un Ctx es opaco: no se puede convertir a texto, tampoco dentro de otro valor "
                     f"(al usar la función genérica '{name}' con {subs})", itok, "el tipo " + tstr(t) + " contiene un Ctx")
        self.err("K086", "un Ctx es opaco: no se puede convertir a texto, tampoco dentro de otro valor", tok,
                 "el tipo " + tstr(t) + " contiene un Ctx")

    def has_ctx(self, t, seen=None):
        """¿El tipo contiene un Ctx (directo o dentro de List/Maybe/Result/Map/struct/enum)? text() e interpolación
        lo rechazan (K086): el valor interno (la máscara de capacidades) no se puede mostrar. Una `fn` solo muestra
        su tipo, no su entorno, así que no cuenta."""
        if not self.io or t is None or isinstance(t, str):
            return False
        k = t[0]
        if k == "Struct":
            if t[1] == "Ctx":
                return True
            seen = set() if seen is None else seen
            if t[1] in seen or t[1] not in self.structs:
                return False
            seen.add(t[1])
            return any(self.has_ctx(ft, seen) for _, ft, _ in self.structs[t[1]]["fields"])
        if k == "Enum":
            seen = set() if seen is None else seen
            if t[1] in seen or t[1] not in self.enums:
                return False
            seen.add(t[1])
            return any(self.has_ctx(vt, seen) for _, vts, _ in self.enums[t[1]]["variants"] for vt in vts)
        if k == "Map":
            return self.has_ctx(t[1], seen) or self.has_ctx(t[2], seen)
        if k in ("List", "Maybe", "Result"):
            return self.has_ctx(t[1], seen)
        return False

    # ----- variables
    def find(self, name, scopes=None, lam=0):
        """Busca una variable; dentro de una lambda, las variables de fuera se capturan (solo inmutables)."""
        if scopes is None:
            scopes, lam = self.scopes, self.lam
        for sc in reversed(scopes):
            if name in sc:
                if not self.no_touch:
                    sc[name]["used"] = True
                    if "pend" in sc[name]: self.pend_read(sc[name])  # (m2) lectura: una variable Result de `use io` que nunca se lee es K055
                return sc[name]
        if not lam:
            return None
        if name in lam["caps"]:
            return lam["caps"][name]
        v = self.find(name, lam["outer_scopes"], lam["outer_lam"])
        if v is None:
            return None
        if v["mut"]:
            self.err("K070", f"una lambda no puede capturar '{name}', que es var (mutable)", lam["tok"],
                     f"copia el valor en un let antes de la lambda: let {name}2 = {name}")
        cap = {"type": v["type"], "mut": False, "c": f"(k_env->c_{name})", "src": v["c"]}
        lam["caps"][name] = cap
        return cap

    def lookup(self, name, tok):
        v = self.find(name)
        if v is None:
            al = MOD_ALIASES.get(tok.line >> 24, [])
            hint = dym_hint(name, self.near_vars(tok) + al, "declárala antes con let o var")
            if name in al:
                hint = f"'{name}' es un módulo: se usa como {name}.nombre"
            if discards(name):
                hint = "_ solo es una variable si se declara con let, var o como parámetro; en un patrón o en un for descarta el valor: ponle otro nombre para leerlo"
            self.err("K020", f"la variable '{name}' no existe", tok, hint)
        return v

    def exists(self, name):
        scopes, lam = self.scopes, self.lam
        while True:
            if any(name in sc for sc in scopes):
                return True
            if not lam:
                return False
            if name in lam["caps"]:
                return True
            scopes, lam = lam["outer_scopes"], lam["outer_lam"]

    def declare(self, name, typ, mut, tok):
        if name in self.fns or name in self.variants or name in self.enums:
            self.err("K023", f"'{name}' es el nombre de una función o variante y no puede usarse como variable", tok,
                     "elige otro nombre")
        if self.exists(name):
            self.err("K021", f"'{name}' ya está declarada; Tenaxo no permite ocultar variables", tok,
                     "usa otro nombre")
        self.scopes[-1][name] = {"type": typ, "mut": mut, "c": f"v_{name}"}

    def expect_type(self, got, want, tok, what):
        if not assignable(got, want):
            self.err("K046", f"{what}: se esperaba {tstr(want)} y es {tstr(got)}", tok, self.wrap_hint(got, want))

    # ----- expresiones: devuelven (átomo C, tipo); el trabajo previo ya está emitido
    def ex(self, e, want=None, void_ok=False):
        c, t = self._ex(e, want)
        self.node_t[id(e)] = t          # (r3) tipo de cada nodo tipado: K055 distingue un Result de relleno de uno procedente de una llamada
        if t is None and not void_ok:
            self.err("K051", "esta expresión no devuelve ningún valor", e["tok"],
                     "solo se pueden usar como valor las funciones con -> Tipo")
        return c, t

    def _ex(self, e, want):
        k, tok = e["k"], e["tok"]
        L = tok.line
        if k == "int":
            if e["v"] == INT_MIN:
                return "(INT64_MIN)", "Int"
            return f"INT64_C({e['v']})", "Int"
        if k == "dec":
            v = e["v"]
            return f"((kdec)(((unsigned __int128)UINT64_C({v >> 64}) << 64) | UINT64_C({v & (2 ** 64 - 1)})))", "Dec"
        if k == "bool":
            return ("true" if e["v"] else "false"), "Bool"
        if k == "str":
            if not e["v"]:
                return "K_EMPTY", "Text"
            return f'k_static((const unsigned char *){c_lit(e["v"])}, {len(e["v"])})', "Text"
        if k == "var":
            if e["name"] == "None":
                if not (isinstance(want, tuple) and want[0] == "Maybe"):
                    self.err("K047", "no se sabe de qué tipo es este None", tok,
                             "indica el tipo: let x: Maybe[Int] = None")
                return f"(({self.ctype(want)}){{.has = false}})", want
            v = self.find(e["name"])
            if v is not None:
                return v["c"], v["type"]
            if e["name"] in self.variants:
                return self.construct(e["name"], None, tok, L)
            if e["name"] in self.fns:
                return self.fn_value(e["name"], tok, want)
            v = self.lookup(e["name"], tok)
            return v["c"], v["type"]
        if k == "map":
            return self.map_lit(e, want)
        if k == "lambda":
            return self.lambda_(e)
        if k == "callv":
            c, t = self.ex(e["e"])
            return self.call_value(c, t, e["args"], tok, L)
        if k == "try":
            c, t = self.ex(e["e"])
            r = self.fn["ret"]
            if not (isinstance(t, tuple) and t[0] in ("Maybe", "Result")):
                self.err("K076", f"'?' solo se usa con Maybe o Result, no con {tstr(t)}", tok)
            if not (isinstance(r, tuple) and r[0] == t[0]):
                self.err("K075", f"'?' sobre {tstr(t)} necesita que la función devuelva {t[0]}[...]"
                         f" (devuelve {tstr(r)})", tok,
                         "usa match para tratar el caso aquí" if t[0] == "Maybe" else
                         "usa match, o haz que la función devuelva Result[...]")
            if t[0] == "Maybe":
                self.emit(f"if (!({c}).has) return (({self.ctype(r)}){{.has = false}});")
            else:
                self.emit(f"if (!({c}).ok) return (({self.ctype(r)}){{.ok = false, .err = k_ret_Text(({c}).err)}});")
            z = self.consumable(e["e"], c, t) if self.managed(t[1]) else None
            if z:       # el Maybe/Result se cede: su valor se saca y el envoltorio queda vacío
                return self.make(t[1], f"({c}).v", [z]), t[1]
            return self.temp(t[1], f"({c}).v"), t[1]
        if k == "list":
            items = e["items"]
            if not items:
                if not (isinstance(want, tuple) and want[0] == "List"):
                    self.err("K047", "no se sabe de qué tipo es esta lista vacía", tok,
                             "indica el tipo: let xs: List[Int] = []")
                return f"(({self.ctype(want)}){{0}})", want
            el_want = want[1] if isinstance(want, tuple) and want[0] == "List" else None
            vals = self.siblings(items, el_want)
            et = el_want
            for it, (_, t) in zip(items, vals):
                m = t if et is None else et if el_want is not None and assignable(t, et) else merge_types(et, t) if el_want is None else None
                if m is None:
                    self.err("K048", f"todos los elementos de una lista son del mismo tipo ({tstr(et)} y {tstr(t)})",
                             it["tok"])
                et = m
            lt = ("List", et)
            m = self.ctype(lt)
            atoms, post = self.take([(it, c, t) for it, (c, t) in zip(items, vals)])
            arr = f"(const {self.ctype(et)}[]){{{', '.join(atoms)}}}"
            return self.make(lt, f"{m}_from({arr}, {len(atoms)})", post), lt
        if k == "structlit":
            if self.io and e["name"] == "Ctx":
                self.err("K086", "un Ctx no se construye: lo recibe main", tok,
                         "pasa el Ctx de main a las funciones que lo necesiten")
            s = self.structs[e["name"]]
            decl = {f[0]: f[1] for f in s["fields"]}
            given = {}
            for fname, fe, ftok in e["fields"]:       # orden del código fuente
                if fname in given:
                    self.err("K019", f"campo '{fname}' repetido", ftok)
                if fname not in decl:
                    self.err("K049", f"{e['name']} no tiene el campo '{fname}'", ftok, dym_hint(fname, list(decl), "campos: " + ", ".join(decl), foreign=False))
                c, t = self.ex(fe, decl[fname])
                self.expect_type(t, decl[fname], ftok, f"campo '{fname}'")
                given[fname] = (fe, c, t)
            for fname, _, _ in s["fields"]:
                if fname not in given:
                    self.err("K049", f"falta el campo '{fname}' de {e['name']}", tok, "todos los campos son obligatorios")
            st = ("Struct", e["name"])
            vals, post = self.take([given[f[0]] for f in s["fields"]])
            init = ", ".join(f".x_{f[0]} = {v}" for f, v in zip(s["fields"], vals))
            return self.make(st, f"(({self.ctype(st)}){{{init}}})", post), st
        if k == "field":
            p = self.path(e)
            if p is not None:
                c, t, gone = p
                # si lo que contiene al campo se cede después en esta instrucción, el campo leído se retiene aparte
                return (self.temp(t, self.retain(t, c), own=True) if gone and self.managed(t) else self.temp(t, c)), t
            c, t = self.ex(e["e"])
            ft = self.field_type(e, t)
            c = (tmp := c) and f"({c}).x_{e['field']}"
            if self.CEDE and tmp in self.own_tmps and self.managed(ft):
                return self.make(ft, c, [f"{c} = {self.zero(ft)};"]), ft      # el struct es un temporal dueño: su campo se saca
            return self.temp(ft, c), ft
        if k == "index":
            c, t = self.read_ex(e["e"])
            ic, it = self.ex(e["idx"])
            if not (isinstance(t, tuple) and t[0] == "List"):
                self.err("K063", f"solo se indexan listas, no {tstr(t)}", tok)
            if it != "Int":
                self.err("K063", f"el índice debe ser Int, no {tstr(it)}", tok)
            return self.read_temp(e["e"], t[1], f"{self.ctype(t)}_at({c}, {ic}, {L})"), t[1]
        if k == "interp":
            return self.interp(e)
        if k == "slice":
            c, t = self.ex(e["e"])
            lc, lt = self.ex(e["lo"])
            hc, ht = self.ex(e["hi"])
            if t != "Text":
                self.err("K063", f"solo se recortan Text con s[a..b], no {tstr(t)}", tok)
            if lt != "Int" or ht != "Int":
                self.err("K063", f"los límites de s[a..b] deben ser Int, no {tstr(lt if lt != 'Int' else ht)}", tok)
            b_, lo_, hi_ = e["e"], e["lo"], e["hi"]
            def lit_int(n):     # literal Int, con o sin '-' delante (el '-' se pliega en cualquier contexto, §2)
                if n["k"] == "int":
                    return n["v"]
                if n["k"] == "un" and n["op"] == "-" and n["e"]["k"] == "int" and n["e"]["v"] != INT_MIN:
                    return -n["e"]["v"]     # (-INT64_MIN no es un Int: lo detiene k_neg al ejecutar)
                return None
            if b_["k"] == "str" and lit_int(lo_) is not None and lit_int(hi_) is not None:
                v, a, b = b_["v"], lit_int(lo_), lit_int(hi_)
                if not (0 <= a <= b <= len(v)):
                    self.err("K083", f"rango [{a}..{b}] fuera del texto (tamaño {len(v)} bytes)", tok)
                for ix in (a, b):
                    if ix < len(v) and (v[ix] & 0xC0) == 0x80:
                        self.err("K082", f"el índice {ix} corta un carácter UTF-8 por la mitad", tok,
                                 "los índices de un Text son posiciones en bytes y deben caer entre dos caracteres")
            return self.temp("Text", f"kt_slice({c}, {lc}, {hc}, {L})", own=True), "Text"
        if k == "un":
            if e["op"] == "-" and e["e"]["k"] == "int" and e["e"]["v"] != INT_MIN:
                # plegado de -<literal>. INT64_MIN (que el parser ya entrega como literal con su signo) no tiene opuesto:
                # `-(-9223372036854775808)` sigue por k_neg y es el error 70 de cualquier desbordamiento (B1 de la auditoría global)
                return self.ex({**e["e"], "v": -e["e"]["v"]})
            c, t = self.ex(e["e"])
            if e["op"] == "not":
                if t != "Bool":
                    self.err("K030", f"'not' necesita Bool, no {tstr(t)}", tok)
                return self.temp("Bool", f"!{c}"), "Bool"
            if t == "Int":
                return self.temp("Int", f"k_neg({c}, {L})"), "Int"
            if t == "Dec":
                return self.temp("Dec", f"kd_neg({c}, {L})"), "Dec"
            self.err("K030", f"'-' necesita Int o Dec, no {tstr(t)}", tok)
        if k == "bin":
            return self.binary(e, L)
        if k == "call":
            return self.call(e, want, L)
        self.err("K099", "expresión interna desconocida", tok)

    def field_type(self, e, t):
        """Tipo del campo e['field'] de un valor de tipo t."""
        tok = e["tok"]
        if self.io and t == ("Struct", "Ctx"):
            self.err("K086", "un Ctx es opaco: no tiene campos", tok)
        if not (isinstance(t, tuple) and t[0] == "Struct"):
            self.err("K062", f"'{tstr(t)}' no tiene campos", tok,
                     "los datos de un enum se leen con match" if isinstance(t, tuple) and t[0] == "Enum" else "")
        for fname, ft, _ in self.structs[t[1]]["fields"]:
            if fname == e["field"]:
                return ft
        fl = [f_[0] for f_ in self.structs[t[1]]["fields"]]
        self.err("K062", f"{t[1]} no tiene el campo '{e['field']}'", tok, dym_hint(e["field"], fl, "campos: " + ", ".join(fl), foreign=False))

    def open_type(self, e):
        """¿El tipo de `e` depende de lo que se espere de ella? ([], {}, None, Err(..), una función genérica por su nombre, o un
        literal hecho solo de eso)."""
        r = self.open_memo.get(id(e))
        if r is None:
            k = e["k"]
            if k == "var":
                r = not self.exists(e["name"]) and (e["name"] == "None" or bool(self.fns.get(e["name"], {}).get("tvars")))
            elif k == "list":
                r = all(self.open_type(x) for x in e["items"])
            elif k == "map":
                r = all(self.open_type(v) for _, v in e["pairs"])
            else:
                r = k == "call" and (e["name"] == "Err" or (e["name"] in ("Some", "Ok") and len(e["args"]) == 1 and self.open_type(e["args"][0])))
            self.open_memo[id(e)] = r
        return r

    def siblings(self, items, want, before=None):
        """Valores que comparten tipo (elementos de una lista, valores de un Map): [(átomo, tipo)]. Sin tipo dado, cada uno se
        evalúa por sí mismo y los que no lo tienen propio (open_type) esperan el tipo común de los demás, estén donde estén: el
        resultado no depende del orden en que se escriben. El C de cada uno queda en su sitio (el orden de evaluación es el del
        código). before(i): trabajo previo al elemento i (la clave, en un Map)."""
        res, late = [None] * len(items), []
        wait = want is None and not all(self.open_type(x) for x in items)
        for i, it in enumerate(items):
            if before:
                before(i)
            if wait and self.open_type(it):
                late.append((i, len(self.out)))
            else:
                res[i] = self.ex(it, want)
        if late:
            for r in res:
                if r is not None:
                    want = r[1] if want is None else merge_types(want, r[1]) or want
            self.splice(late, lambda i: res.__setitem__(i, self.ex(items[i], want)))
        return res

    def splice(self, late, gen):
        """Genera ahora lo aplazado, en el orden de `late` = [(i, posición en self.out)], y coloca el C de cada uno en el sitio que le
        tocaba: el del orden de los i."""
        out, chunks = self.out, []
        for i, pos in late:
            self.out = []
            try:
                gen(i)
            finally:
                chunk, self.out = self.out, out
            chunks.append((i, pos, chunk))
        for _, pos, chunk in sorted(chunks, key=lambda x: x[0], reverse=True):
            out[pos:pos] = chunk

    def fill(self, e, w):
        """`w` (tipo de un parámetro de una genérica con lo deducido hasta ahora) completado con lo que ya se sabe de `e` (open_type): una
        función genérica por su nombre dice lo que devuelve en cuanto se conocen sus parámetros."""
        if not has_var(w, True) or w[0] == "Var":
            return w
        k = e["k"]
        if k == "var":
            f = self.fns.get(e["name"])
            if f and w[0] == "Fn" and len(w[1]) == len(f["params"]) and not any(has_var(x, True) for x in w[1]):
                sub = {}
                if all(self.unify(pt, x, sub) for (_, pt, _), x in zip(f["params"], w[1])):
                    return ("Fn", w[1], subst(f["ret"], sub), w[3])
        elif (k, w[0]) in (("list", "List"), ("map", "Map")) or (k == "call" and (e["name"], w[0]) in (("Some", "Maybe"), ("Ok", "Result"))):
            v = w[-1]
            for x in e["items"] if k == "list" else e["args"] if k == "call" else [y for _, y in e["pairs"]]:
                v = self.fill(x, v)
            return (*w[:-1], v)
        return w

    def interp(self, e):
        """"…\\(expr)…": evalúa las piezas de izquierda a derecha y escribe cada una (lo que daría text(pieza)) en
        un único búfer; una sola copia al final. Con una sola pieza Text y nada más, devuelve esa misma pieza."""
        tok = e["tok"]
        parts = []
        for it in e["items"]:
            if it["k"] == "str":
                parts.append((it["v"], None, None))
                continue
            c, t = self.ex(it)
            if self.has_ctx(t):
                self.err_ctx_text(it["tok"], t)
            parts.append((None, c, t))
        if len(parts) == 1 and parts[0][2] == "Text":
            return parts[0][1], "Text"
        body = []
        for lit, c, t in parts:
            if lit is not None:
                esc = "".join(f"\\{b:03o}" for b in lit)
                body.append(f'kb_put(&_b, (const unsigned char *)"{esc}", {len(lit)});')
            elif t == "Text":
                body.append(f"kb_text(&_b, {c});")
            elif t in PRIMS:
                body.append(f"k_fmt_{t}(&_b, {c});")
            else:
                self.ctype(t)          # registra el tipo (y sus hijos) antes de generar los helpers
                body.append(f"k_fmtv_{self.ctype(t)}(&_b, {c});")
        code = ("({ kbuf _b = { NULL, 0, 0, 1 }; " + " ".join(body)
                + " ktext _r = k_copy(_b.p, _b.n); kb_free(&_b); _r; })")
        return self.temp("Text", code, own=True), "Text"

    # ----- H2: variantes de enum y Map
    def construct(self, vn, args, tok, L):
        en, i = self.variants[vn]
        et = ("Enum", en)
        vts = self.enums[en]["variants"][i][1]
        if args is None:          # sin paréntesis
            if vts:
                self.err("K068", f"la variante {vn} lleva {len(vts)} valor(es): {vn}({', '.join(tstr(x) for x in vts)})", tok)
            return f"(({self.ctype(et)}){{ {i}, NULL }})", et
        if not vts:
            self.err("K068", f"la variante {vn} no lleva valores: escribe {vn} sin paréntesis", tok)
        if len(args) != len(vts):
            self.err("K068", f"la variante {vn} lleva {len(vts)} valor(es) y recibió {len(args)}", tok)
        atoms = []
        for a, vt in zip(args, vts):
            c, t = self.ex(a, vt)
            self.expect_type(t, vt, a["tok"], f"valor de {vn}")
            atoms.append((a, c, t))
        atoms, post = self.take(atoms)
        return self.make(et, f"{self.mangle(et)}_mk{i}({', '.join(atoms)})", post), et

    def map_lit(self, e, want):
        tok = e["tok"]
        pairs = e["pairs"]
        if not pairs:
            if not (isinstance(want, tuple) and want[0] == "Map"):
                self.err("K047", "no se sabe de qué tipo es este Map vacío", tok,
                         "indica el tipo: let m: Map[Text, Int] = {}")
            return f"(({self.ctype(want)}){{0}})", want
        fixed = isinstance(want, tuple) and want[0] == "Map"      # el tipo viene dado; si no, sale de los elementos
        kw, vw = (want[1], want[2]) if fixed else (None, None)
        keys = []

        def key(i):
            keys.append(self.ex(pairs[i][0], kw))
            if keys[i][1] not in ("Int", "Text"):
                self.err("K080", f"la clave de un Map debe ser Int o Text, no {tstr(keys[i][1])}", pairs[i][0]["tok"])
        vals = self.siblings([v for _, v in pairs], vw, key)
        for (ke, ve), (_, kt), (_, vt) in zip(pairs, keys, vals):
            kw = kw or kt
            if kt != kw:
                self.err("K048", f"todas las claves del Map son del mismo tipo ({tstr(kw)} y {tstr(kt)})", ke["tok"])
            m = vt if vw is None else vw if fixed and assignable(vt, vw) else None if fixed else merge_types(vw, vt)
            if m is None:
                self.err("K048", f"todos los valores del Map son del mismo tipo ({tstr(vw)} y {tstr(vt)})", ve["tok"])
            vw = m
        # las parejas se guardan cuando ya están todas evaluadas: ninguna clave o valor posterior puede leer algo ya cedido
        mt = ("Map", kw, vw)
        mn = self.temp(mt, self.zero(mt), own=True)
        for (ke, ve), (kc, kt), (vc, vt) in zip(pairs, keys, vals):
            (kc, vc), post = self.take([(ke, kc, kt), (ve, vc, vt)])
            self.emit(f"{mn} = {self.mangle(mt)}_put_own({mn}, {kc}, {vc});" + "".join(" " + z for z in post))
        return mn, mt

    # ----- H3: funciones como valores, lambdas, genéricos
    def ty(self, t):
        """Tipo escrito en el cuerpo de una función (anotación de let, parámetro de lambda) ya resuelto."""
        return subst(self.resolve(t, self.tvars), self.sub)

    def unify(self, pat, t, sub, up=True):
        """Deduce en `sub` los parámetros de tipo de `pat` para que un valor de tipo `t` sirva como `pat` (up) o al revés (not up: dentro
        de los parámetros de una función). Solo DEDUCE: con dos apariciones de T que difieren en `pure` elige el tipo que
        puede valer para las dos. Quien llama comprueba al final cada argumento con assignable() contra el tipo ya sustituido
        (M1: aquí no se puede, porque una aparición posterior puede cambiar T)."""
        if pat is None or t is None:
            return pat is None and t is None
        if isinstance(pat, tuple) and pat[0] == "Var":
            if pat[1] in sub:
                cur = sub[pat[1]]
                if assignable(t, cur) if up else assignable(cur, t):
                    return True
                m = merge_types(cur, t, up)
                if m is None:
                    return False
                sub[pat[1]] = m
                return True
            sub[pat[1]] = t
            return True
        if isinstance(pat, str) or isinstance(t, str) or pat[0] != t[0]:
            return pat == t
        k = pat[0]
        if k in ("List", "Maybe", "Result"):
            return self.unify(pat[1], t[1], sub, up)
        if k == "Map":
            return self.unify(pat[1], t[1], sub, up) and self.unify(pat[2], t[2], sub, up)
        if k == "Fn":
            return (len(pat[1]) == len(t[1]) and all(self.unify(a, b, sub, not up) for a, b in zip(pat[1], t[1]))
                    and self.unify(pat[2], t[2], sub, up) and ((t[3] or not pat[3]) if up else (pat[3] or not t[3])))
        return pat == t

    def check_map_keys(self, t, tok, where=""):
        """where: sufijo con el contexto de instancia («(al usar la función genérica 'f' con T = …)»)."""
        if t is None or isinstance(t, str):
            return
        if t[0] == "Map":
            if t[1] not in ("Int", "Text") and not (isinstance(t[1], tuple) and t[1][0] == "Var"):
                self.err("K080", f"la clave de un Map debe ser Int o Text, no {tstr(t[1])}{where}", tok)
            self.check_map_keys(t[2], tok, where)
        elif t[0] in ("List", "Maybe", "Result"):
            self.check_map_keys(t[1], tok, where)
        elif t[0] == "Fn":
            for x in t[1]:
                self.check_map_keys(x, tok, where)
            self.check_map_keys(t[2], tok, where)

    def instance(self, f, sub, tok):
        """Instancia (monomorfización) de una función genérica para los tipos deducidos."""
        # Cotas ANTES de construir, recorrer o nombrar (mangle) los tipos: un tipo que crece en anchura
        # (fn(T, T) -> T) duplica sus nodos en cada nivel y recorrerlo como árbol sería exponencial.
        memo = {}
        size = 0
        hint = "una función genérica que se llama a sí misma con un tipo cada vez mayor no termina"
        for v in sub.values():
            d, n = type_measure(v, MAX_TYPE_SIZE, memo)
            if d > MAX_TYPE_DEPTH:
                self.err("K072", f"tipo demasiado anidado al usar la función genérica '{f['name']}' (máximo {MAX_TYPE_DEPTH} niveles)",
                         tok, hint)
            if n > MAX_TYPE_SIZE:
                self.err("K072", f"tipo demasiado grande al usar la función genérica '{f['name']}' (máximo {MAX_TYPE_SIZE} partes)",
                         tok, hint)
            size += n
        params = tuple(subst(pt, sub) for _, pt, _ in f["params"])
        ret = subst(f["ret"], sub)
        ftype = ("Fn", params, ret, f["pure"])
        # N3: el mismo límite para los tipos DERIVADOS (parámetros y retorno ya sustituidos): fn(T × 250) -> T
        # con T grande multiplica las partes aunque cada tipo deducido quepa.
        for x in (*params, ret):
            d, n = type_measure(x, MAX_TYPE_SIZE, memo)
            if d > MAX_TYPE_DEPTH or n > MAX_TYPE_SIZE:
                self.err("K072", f"tipo demasiado grande al usar la función genérica '{f['name']}': su firma con "
                         f"los tipos deducidos pasa de {MAX_TYPE_SIZE} partes o {MAX_TYPE_DEPTH} niveles", tok, hint)
        subs = ", ".join(f"{k_} = {tstr(v)}" for k_, v in sorted(sub.items()))
        for x in (*params, ret):
            self.check_map_keys(x, tok, f" (al usar la función genérica '{f['name']}' con {subs})")
        if self.dry or any(has_var(x) for x in (*params, ret)):
            return f"f_{f['name']}", ftype
        key = (f["name"], tuple(sorted((k, self.mangle(v)) for k, v in sub.items())))
        if key not in self.instances:
            if len(self.instances) >= MAX_INSTANCES:
                self.err("K072", f"demasiadas instancias de funciones genéricas (máximo {MAX_INSTANCES})", tok, hint)
            self.instance_nodes += size
            if self.instance_nodes > MAX_INSTANCE_NODES:
                self.err("K072", f"los tipos de las instancias de funciones genéricas son demasiado grandes en total "
                         f"(máximo {MAX_INSTANCE_NODES} partes)", tok, hint)
            cname = f"fi{len(self.instances) + 1}_{f['name']}"   # prefijo 'fi' no colisiona con 'f_' de usuario
            self.instances[key] = cname
            self.queue.append((f, dict(sub), cname, tok))
        return self.instances[key], ftype

    def fn_value(self, n, tok, want):
        f = self.fns[n]
        if f["tvars"]:
            if not (isinstance(want, tuple) and want[0] == "Fn" and len(want[1]) == len(f["params"])):
                self.err("K071", f"'{n}' es genérica: aquí no se sabe con qué tipos usarla", tok,
                         f"envuélvela en una lambda con tipos: fn(x: Int) -> Int {{ return {n}(x) }}")
            sub = {}
            for (pn, pt, _), wt in zip(f["params"], want[1]):
                if not self.unify(pt, wt, sub):
                    self.err("K046", f"'{n}' no encaja con {tstr(want)}", tok)
            if any(tv not in sub for tv in f["tvars"]):
                self.err("K071", f"no se pueden deducir los tipos de '{n}'", tok)
            cname, ftype = self.instance(f, sub, tok)
        else:
            cname = f"f_{n}"
            ftype = ("Fn", tuple(pt for _, pt, _ in f["params"]), f["ret"], f["pure"])
        if not self.dry:
            self.adapters[cname] = ftype
        return f"(({self.ctype(ftype)}){{ fa_{cname}, NULL }})", ftype

    def call_value(self, c, ft, args, tok, L):
        if not (isinstance(ft, tuple) and ft[0] == "Fn"):
            self.err("K073", f"no se puede llamar a un valor de tipo {tstr(ft)}", tok)
        if self.fn["pure"] and not ft[3]:
            self.err("K044", "una pure fn solo puede llamar a funciones de tipo 'pure fn(...)'", tok,
                     "declara el parámetro como pure fn(...) o quita 'pure'")
        if len(args) != len(ft[1]):
            self.err("K045", f"la función espera {len(ft[1])} argumentos y recibió {len(args)}", tok)
        atoms = []
        for i, (a, pt) in enumerate(zip(args, ft[1])):
            ac, at = self.ex(a, pt)
            self.expect_type(at, pt, a["tok"], f"argumento {i + 1}")
            atoms.append(ac)
        atoms, post = self.pass_args(args, atoms, ft[1])
        callc = f"({c}).fn(({c}).env{''.join(', ' + x for x in atoms)})"
        if ft[2] is None:
            self.emit(f"{callc};")
            r = ("", None)
        else:
            r = (self.temp(ft[2], callc, own=True), ft[2])
        for z in post:
            self.emit(z)
        return r

    def pass_args(self, args, atoms, ptypes):
        """Argumentos de una llamada: los parámetros List/Map reciben +1 (cedido en su último uso o retenido)."""
        out, post = [], []
        for a, c, pt in zip(args, atoms, ptypes):
            if owned_type(pt):
                c, z = self.consume(a, c, pt)
                if z:
                    post.append(z)
            out.append(c)
        return out, post

    def lambda_(self, e):
        tok = e["tok"]
        params = [(pn, self.ty(pt), ptok) for pn, pt, ptok in e["params"]]
        ret = self.ty(e["ret"]) if e["ret"] is not None else None
        ftype = ("Fn", tuple(pt for _, pt, _ in params), ret, e["pure"])
        self.lam_count = getattr(self, "lam_count", 0) + 1
        N = self.lam_count
        cname = f"fl_{N}"
        saved = (self.fn, self.out, self.scopes, self.ind, self.lam)
        lam = {"caps": {}, "outer_scopes": self.scopes, "outer_lam": self.lam, "tok": tok}
        rc = "void" if ret is None else self.ctype(ret)
        sig = f"static {rc} {cname}(kobj *k_env_o" + "".join(f", {self.ctype(pt)} {self.pname(pn, pt)}" for pn, pt, _ in params) + ")"
        self.fn = {"name": "lambda", "pure": e["pure"], "ret": ret}
        saved_mv = self.movable
        self.out, self.scopes, self.ind, self.lam = [sig + " {"], [{}], 1, lam
        for pn, pt, ptok in params:
            self.declare(pn, pt, False, ptok)
        self.param_prologue(params)
        self.live.block(e["body"], set())
        self.movable = frozenset()
        saved_rl, saved_sites = self.res_lets, self.sites
        saved_trail = self.trail, self.outer_log
        self.sites, self.trail, self.outer_log = [], [], []
        bw = self.borrow.pop(id(e), ())      # (r3) elementos prestados de una lista: el Result sigue en la lista
        self.res_lets = [(self.scopes[0][pn], pn, ptok, True) for i, (pn, pt, ptok) in enumerate(params)
                         if self.io and isinstance(pt, tuple) and pt[0] == "Result" and i not in bw]
        self.block(e["body"])
        self.check_res_lets()
        self.res_lets, self.sites = saved_rl, saved_sites
        read_out = self.outer_log
        self.trail, self.outer_log = saved_trail
        for ent, old in read_out:       # lo que la lambda leyó de fuera
            (self.trail if ent["sites"] is self.sites else self.outer_log).append((ent, old))
        self.movable = saved_mv
        if ret is not None:
            if not self.terminates(e["body"]):
                self.err("K061", f"la lambda no devuelve {tstr(ret)} en todos los caminos", tok,
                         "asegúrate de que cada rama termina con return")
            self.emit("__builtin_unreachable();")
        self.out.append("}")
        caps = lam["caps"]
        if caps:
            self.out.insert(1, f"    struct kenv_{N} *k_env = (struct kenv_{N} *)k_env_o;")
        body = "\n".join(self.out)
        self.fn, self.out, self.scopes, self.ind, self.lam = saved
        if not self.dry:
            self.lambda_defs.append((sig + ";", body))
        if not caps:
            return f"(({self.ctype(ftype)}){{ {cname}, NULL }})", ftype
        fields = " ".join(f"{self.ctype(cp['type'])} c_{n};" for n, cp in caps.items())
        rels = " ".join(self.release(cp["type"], f"e->c_{n}") for n, cp in caps.items() if self.managed(cp["type"]))
        drop = "NULL"
        if rels:
            drop = f"k_drop_env_{N}"
        if not self.dry:
            self.env_defs.append(f"struct kenv_{N} {{ kobj h; {fields} }};" + (
                f"\nstatic void k_drop_env_{N}(kobj *o) {{ struct kenv_{N} *e = (struct kenv_{N} *)o; {rels} }}" if rels else ""))
        self.tmp += 1
        en = f"e{self.tmp}"
        self.emit(f"struct kenv_{N} *{en} = k_alloc_obj(sizeof(struct kenv_{N}), 0, 0, {drop});")
        for n, cp in caps.items():
            self.emit(f"{en}->c_{n} = {self.retain(cp['type'], cp['src'])};")
        return self.temp(ftype, f"(({self.ctype(ftype)}){{ {cname}, &{en}->h }})", own=True), ftype

    def binary(self, e, L):
        op, tok = e["op"], e["tok"]
        if op in ("and", "or"):
            lc, lt = self.ex(e["l"])
            if lt != "Bool":
                self.err("K031", f"'{op}' necesita Bool a ambos lados (izquierda: {tstr(lt)})", tok)
            self.tmp += 1
            res = f"t{self.tmp}"
            self.emit(f"bool {res} = {lc};")
            self.emit(f"if ({'' if op == 'and' else '!'}{res}) {{")
            self.ind += 1
            before = len(self.trail)        # (r4) el lado derecho solo se evalúa en un camino: sus lecturas no valen en el otro
            rc, rt = self.ex(e["r"])
            for ent, v in self.first_values(before):
                self.pend_put(ent, ent["pend"] | v)
            if rt != "Bool":
                self.err("K031", f"'{op}' necesita Bool a ambos lados (derecha: {tstr(rt)})", tok)
            self.emit(f"{res} = {rc};")
            self.ind -= 1
            self.emit("}")
            return res, "Bool"
        lc, lt = self.ex(e["l"])
        rc, rt = self.ex(e["r"])
        if lt != rt:
            self.err("K032", f"no se puede mezclar {tstr(lt)} y {tstr(rt)} con '{op}'", tok,
                     self.wrap_hint(lt, rt) or self.wrap_hint(rt, lt) or "convierte explícitamente: dec(x), int(x) o text(x)")
        if op in ("==", "!="):
            if lt not in PRIMS:
                self.err("K033", f"'{op}' no compara {tstr(lt)}", tok, "compara sus campos o elementos")
            neg = "!" if op == "!=" else ""
            if lt == "Text":
                return self.temp("Bool", f"{neg}kt_eq({lc}, {rc})"), "Bool"
            # siempre a través de una función: `x == x` en C sería un aviso de tautología (-Werror)
            return self.temp("Bool", f"k_{CMP_NAME[op]}_{lt[0].lower()}({lc}, {rc})"), "Bool"
        if op in ("<", "<=", ">", ">="):
            if lt == "Text":
                return self.temp("Bool", f"(kt_cmp({lc}, {rc}) {op} 0)"), "Bool"
            if not is_num(lt):
                self.err("K033", f"'{op}' solo compara números y Text, no {tstr(lt)}", tok)
            return self.temp("Bool", f"k_{CMP_NAME[op]}_{lt[0].lower()}({lc}, {rc})"), "Bool"
        if lt == "Text" and op == "+":
            return self.temp("Text", f"kt_cat({lc}, {rc}, {L})", own=True), "Text"
        if not is_num(lt):
            self.err("K034", f"'{op}' no opera {tstr(lt)}", tok)
        if lt == "Dec" and op == "%":
            self.err("K035", "'%' no está definido para Dec", tok)
        fn = {"+": "add", "-": "sub", "*": "mul", "/": "div", "%": "mod"}[op]
        pre = "k" if lt == "Int" else "kd"
        return self.temp(lt, f"{pre}_{fn}({lc}, {rc}, {L})"), lt

    def call(self, e, want, L):
        n, args, tok = e["name"], e["args"], e["tok"]
        nargs = len(args)

        def arity(k):
            if nargs != k:
                self.err("K041", f"{n}() recibe {k} valor(es) y recibió {nargs}", tok)

        if e.get("assert_"):
            return self.assert_(e, L)
        tail = self.tail_node == id(e)
        self.tail_node = None
        v = self.find(n)
        if v is not None:
            return self.call_value(v["c"], v["type"], args, tok, L)
        if n in self.variants:
            return self.construct(n, args, tok, L)

        if self.io:
            if n == "print" or (n == "read_line" and nargs == 0):
                self.err("K087", f"un programa con `use io` no tiene {n}() sin Ctx", tok,
                         "escribe con write_line(ctx, texto) y lee con read_line(ctx); el Ctx llega por main(ctx: Ctx)")
            if n in IO_FNS or n == "read_line":
                if self.fn["pure"]:
                    self.err("K040", f"una pure fn no puede usar {n}()", tok, "quita 'pure' o pasa el valor como parámetro")
                return self.io_call(n, args, tok, L)
        elif n in IO_FNS and n not in self.fns:
            self.err("K043", f"la función '{n}' no existe", tok, "las funciones de E/S necesitan declarar `use io` al principio")
        if n in IMPURE_BUILTINS and self.fn["pure"]:
            self.err("K040", f"una pure fn no puede usar {n}()", tok, "quita 'pure' o pasa el valor como parámetro")
        if n == "print":
            vals = [self.ex(a) for a in args]
            self.emit("{ k_out.n = 0;")
            for i, (c, t) in enumerate(vals):
                if i:
                    self.emit('    kb_lit(&k_out, " ");')
                self.emit(f"    {self.fmt(t, '&k_out', c, top=True)};")
            self.emit('    kb_lit(&k_out, "\\n"); k_write_out(k_out.p, k_out.n); }')
            return "", None
        if n == "read_line":
            arity(0)
            self.need(("Maybe", "Text"))
            self.uses_io = True
            return self.temp(("Maybe", "Text"), f"k_read_line({L})", own=True), ("Maybe", "Text")
        if n == "text":
            arity(1)
            c, t = self.ex(args[0])
            if self.has_ctx(t):
                self.err_ctx_text(tok, t)
            if t in PRIMS:
                if t == "Text":
                    return c, "Text"
                return self.temp("Text", f"k_text_{t}({c})", own=True), "Text"
            # List/Maybe/Result/struct: versión entrecomillada del formato de print (k_fmtv_*)
            self.ctype(t)  # registra el tipo (y sus hijos) antes de generar los helpers
            return self.temp("Text", f"K_TENAXO_TEXTVAL(k_fmtv_{self.ctype(t)}, {c})", own=True), "Text"
        if n in ("dec", "int"):
            arity(1)
            c, t = self.ex(args[0])
            if n == "dec":
                if t != "Int":
                    self.err("K042", f"dec() convierte Int a Dec, no {tstr(t)}", tok)
                return self.temp("Dec", f"(kdec)({c}) * KD_SCALE"), "Dec"
            if t != "Dec":
                self.err("K042", f"int() convierte Dec a Int (trunca hacia cero), no {tstr(t)}", tok)
            return self.temp("Int", f"kd_to_int({c}, {L})"), "Int"
        if n == "round":
            arity(2)
            c, t = self.ex(args[0])
            pc, pt = self.ex(args[1])
            if t != "Dec" or pt != "Int":
                self.err("K042", "round(valor: Dec, decimales: Int)", tok)
            return self.temp("Dec", f"kd_round({c}, {pc}, {L})"), "Dec"
        if n in ("parse_int", "parse_dec"):
            arity(1)
            c, t = self.ex(args[0])
            if t != "Text":
                self.err("K042", f"{n}() lee un Text, no {tstr(t)}", tok)
            rt = ("Maybe", "Int" if n == "parse_int" else "Dec")
            self.need(("Maybe", "Int"))
            self.need(("Maybe", "Dec"))
            self.uses_parse = True
            return self.temp(rt, f"k_{n}({c})"), rt
        if n in ("byte_at", "char_len"):
            arity(2)
            c, t = self.ex(args[0])
            ic, it = self.ex(args[1])
            if t != "Text" or it != "Int":
                self.err("K042", f"{n}(texto: Text, i: Int), no {n}({tstr(t)}, {tstr(it)})", tok)
            self.need(("Maybe", "Int"))
            self.need(("Maybe", "Dec"))     # PRELUDE_PARSE define también k_parse_dec
            self.uses_parse = True
            return self.temp(("Maybe", "Int"), f"k_{'byte_at' if n == 'byte_at' else 'char_len'}({c}, {ic})"), ("Maybe", "Int")
        if n == "from_code":
            arity(1)
            c, t = self.ex(args[0])
            if t != "Int":
                self.err("K042", f"from_code(cp: Int), no from_code({tstr(t)})", tok)
            self.need(("Maybe", "Text"))
            self.uses_from_code = True
            return self.temp(("Maybe", "Text"), f"k_from_code({c})", own=True), ("Maybe", "Text")
        if n in TEXT_FNS and n not in self.fns:
            return self.text_call(n, args, tok, L)
        if n == "len":
            arity(1)
            c, t = self.read_ex(args[0])
            if t == "Text":
                return self.temp("Int", f"({c}).n"), "Int"
            if isinstance(t, tuple) and t[0] == "List":
                return self.temp("Int", f"({c}).len"), "Int"
            if isinstance(t, tuple) and t[0] == "Map":
                return self.temp("Int", f"(({c}).b ? ({c}).b->n : 0)"), "Int"
            self.err("K042", f"len() mide Text, List o Map, no {tstr(t)}", tok)
        if n == "Some":
            arity(1)
            inner = want[1] if isinstance(want, tuple) and want[0] == "Maybe" else None
            c, t = self.ex(args[0], inner)
            if inner is not None and t is not None and t != inner and assignable(t, inner):
                t = inner
            mt = ("Maybe", t)
            (c,), post = self.take([(args[0], c, t)])
            return self.make(mt, f"(({self.ctype(mt)}){{.has = true, .v = {c}}})", post), mt
        if n in ("Ok", "Err"):
            arity(1)
            if n == "Ok":
                inner = want[1] if isinstance(want, tuple) and want[0] == "Result" else None
                c, t = self.ex(args[0], inner)
                if inner is not None and t is not None and t != inner and assignable(t, inner):
                    t = inner
                rt = ("Result", t)
                (c,), post = self.take([(args[0], c, t)])
                return self.make(rt, f"(({self.ctype(rt)}){{.ok = true, .v = {c}}})", post), rt
            if not (isinstance(want, tuple) and want[0] == "Result"):
                self.err("K047", "no se sabe de qué tipo es este Err", tok,
                         "indica el tipo: let r: Result[Int] = Err(\"...\")")
            c, t = self.ex(args[0])
            self.expect_type(t, "Text", args[0]["tok"], "mensaje de Err")
            (c,), post = self.take([(args[0], c, t)])
            return self.make(want, f"(({self.ctype(want)}){{.ok = false, .err = {c}}})", post), want
        if n in ("put", "remove", "has", "keys", "values") or (n == "get" and nargs == 2):
            c, t = (self.read_ex if n in ("get", "has") else self.ex)(args[0]) if args else ("", None)
            if n == "get" and not (isinstance(t, tuple) and t[0] == "Map"):
                return self.list_builtin(n, c, t, args, tok, L, arity)
            arity({"put": 3, "remove": 2, "has": 2, "keys": 1, "values": 1, "get": 2}[n])
            if not (isinstance(t, tuple) and t[0] == "Map"):
                self.err("K042", f"{n}() trabaja con Map, no {tstr(t)}", tok)
            m = self.ctype(t)
            if n == "keys":
                return self.temp(("List", t[1]), f"{m}_keys({c})", own=True), ("List", t[1])
            if n == "values":
                return self.temp(("List", t[2]), f"{m}_values({c})", own=True), ("List", t[2])
            kc, kt = self.ex(args[1], t[1])
            self.expect_type(kt, t[1], args[1]["tok"], "clave")
            if n == "get":
                return self.read_temp(args[0], ("Maybe", t[2]), f"{m}_get({c}, {kc})"), ("Maybe", t[2])
            if n == "has":
                return self.temp("Bool", f"{m}_has({c}, {kc})"), "Bool"
            if n == "remove":
                return self.own_or_copy(args[0], c, t, f"{m}_remove%s({c}, {kc})")
            vc, vt = self.ex(args[2], t[2])
            self.expect_type(vt, t[2], args[2]["tok"], "valor")
            (kc, vc), post = self.take([(args[1], kc, kt), (args[2], vc, vt)])
            return self.own_or_copy(args[0], c, t, f"{m}_put%s({c}, {kc}, {vc})", post)
        if n in ("map", "filter", "fold", "sort", "sort_by"):
            return self.hof(n, args, tok, L, arity)
        if n in ("get", "push", "set"):
            arity({"get": 2, "push": 2, "set": 3}[n])
            c, t = (self.read_ex if n == "get" else self.ex)(args[0])
            return self.list_builtin(n, c, t, args, tok, L, arity)
        f = self.fns.get(n)
        if not f:
            self.err("K043", f"la función '{n}' no existe", tok, dym_hint(n, self.near_fns(tok) + self.near_vars(tok)))
        return self.call_fn(f, n, args, tok, L, tail)

    def assert_(self, e, L):
        """assert(cond) / assert_eq(a, b) dentro de un `test fn` (H8): si falla, el proceso del test termina con el código 72 tras
        escribir una línea TENAXO-TEST en stderr (archivo:línea lo pone `tenaxo test`). Solo Int, Dec, Bool y Text se comparan."""
        n, args, tok = e["name"], e["args"], e["tok"]
        want = 1 if n == "assert" else 2
        if len(args) != want:
            self.err("K041", f"{n}() recibe {want} valor(es) y recibió {len(args)}", tok)
        txt = e.get("src")
        if txt is None:         # (m1) sin texto original: desde el AST, sin nombres internos de módulo (`doble__m1`)
            txt = show(", ".join(fmt_expr_text(a) for a in args))
        txt = vis(txt)          # (m1) un tabulador del fuente partiría el registro del canal; y ningún control llega a la terminal
        desc = f"{n}({txt[:100]}{'…' if len(txt) > 100 else ''})"
        if n == "assert":
            c, t = self.ex(args[0])
            if t != "Bool":
                self.err("K042", f"assert() necesita un Bool y recibió {tstr(t)}", tok, "usa una comparación: assert(x == 3)")
            self.emit(f"if (!({c})) k_test_fail({L}, {c_lit(desc)}, NULL, 0);")
            return "", None
        lc, lt = self.ex(args[0])
        rc, rt = self.ex(args[1])
        if lt != rt:
            self.err("K032", f"assert_eq compara {tstr(lt)} con {tstr(rt)}", tok, "los dos valores deben ser del mismo tipo: dec(x), int(x) o text(x)")
        if lt not in PRIMS:
            self.err("K033", f"assert_eq no compara {tstr(lt)}", tok, "compara Int, Dec, Bool o Text (por ejemplo len(xs) o un campo)")
        eq = f"kt_eq({lc}, {rc})" if lt == "Text" else f"k_eq_{lt[0].lower()}({lc}, {rc})"
        self.emit(f'if (!({eq})) {{ k_out.n = 0; kb_lit(&k_out, "izquierda: ");')
        self.emit(f"    {self.fmt(lt, '&k_out', lc)};")
        self.emit('    kb_lit(&k_out, "  derecha: ");')
        self.emit(f"    {self.fmt(rt, '&k_out', rc)};")
        self.emit(f"    k_test_fail({L}, {c_lit(desc)}, k_out.p, k_out.n); }}")
        return "", None

    def text_call(self, n, args, tok, L):
        """Biblioteca de texto (H5b, SPEC §4): funciones puras sobre Text; se generan como llamadas a k_t_*."""
        want, ret = TEXT_FNS[n]
        if len(args) != len(want):
            self.err("K041", f"{n}() recibe {len(want)} valor(es) y recibió {len(args)}", tok)
        cs = []
        for a, w in zip(args, want):
            c, t = self.ex(a, w)
            if t != w:
                self.err("K042", f"{n}(" + ", ".join(tstr(x) for x in want) + f"): se recibió {tstr(t)} donde se esperaba {tstr(w)}",
                         a["tok"])
            cs.append(c)
        for t in [ret] + want:
            self.need(t)
        self.text_used.add(n)
        code = f"k_t_{n}({', '.join(cs)})"
        if ret in ("Bool",):
            return self.temp("Bool", code), "Bool"
        # find devuelve un Maybe[Int] sin referencias; el resto devuelve una referencia nueva (+1)
        return self.temp(ret, code, own=True), ret

    def io_call(self, n, args, tok, L):
        """E/S con capacidades (H6): read_line(ctx), write(ctx, t), write_line(ctx, t), read_file(ctx, ruta),
        write_file(ctx, ruta, t). Todas devuelven Result: la falta de capacidad y los fallos de E/S son valores."""
        if len(args) != IO_ARITY[n]:
            self.err("K041", f"{n}() recibe {IO_ARITY[n]} valor(es) y recibió {len(args)}", tok,
                     "el primero es siempre el Ctx" if n != "read_line" else "forma: read_line(ctx)")
        cc, ct = self.ex(args[0])
        if ct != ("Struct", "Ctx"):
            self.err("K042", f"{n}() necesita el Ctx como primer valor, no {tstr(ct)}", args[0]["tok"],
                     "el Ctx llega por main(ctx: Ctx); pásalo a las funciones que hagan E/S")
        vals = []
        for i, a in enumerate(args[1:], 1):
            c, t = self.ex(a)
            if t != "Text":
                self.err("K042", f"{n}(): el valor {i + 1} debe ser Text, no {tstr(t)}", a["tok"])
            vals.append(c)
        if n in ("read_file", "write_file") and args[1]["k"] == "str":
            why = path_problem(args[1]["v"])
            if why:
                self.err("K091", f"ruta no permitida: {why}", args[1]["tok"],
                         "las rutas son relativas al directorio capa (--allow read:DIR / write:DIR), sin '..' ni '/' inicial")
        self.io_used.add(n)
        caps = f"({cc}).x_h"
        if n == "read_line":
            self.uses_io = True
            rt = ("Result", ("Maybe", "Text"))
            self.need(rt)
            return self.temp(rt, f"k_io_read_line({caps}, {L})", own=True), rt
        if n in ("write", "write_line"):
            rt = ("Result", "Int")
            self.need(rt)
            return self.temp(rt, f"k_io_write({caps}, {vals[0]}, {'true' if n == 'write_line' else 'false'})", own=True), rt
        if n == "write_err":
            rt = ("Result", "Int")
            self.need(rt)
            return self.temp(rt, f"k_io_write_err({caps}, {vals[0]})", own=True), rt
        if n == "now_ms":
            rt = ("Result", "Int")
            self.need(rt)
            return self.temp(rt, f"k_io_now_ms({caps})", own=True), rt
        if n == "args":
            rt = ("Result", _LT)
            self.need(rt)
            return self.temp(rt, f"k_io_args({caps})", own=True), rt
        if n in ("http_get", "http_post"):
            rt = ("Result", "Text")
            self.need(rt)
            if n == "http_get":
                return self.temp(rt, f"k_io_http({caps}, {vals[0]}, false, K_EMPTY, K_EMPTY)", own=True), rt
            return self.temp(rt, f"k_io_http({caps}, {vals[0]}, true, {vals[1]}, {vals[2]})", own=True), rt
        if n == "read_file":
            rt = ("Result", "Text")
            self.need(rt)
            return self.temp(rt, f"k_io_read_file({caps}, {vals[0]})", own=True), rt
        rt = ("Result", "Int")
        self.need(rt)
        return self.temp(rt, f"k_io_write_file({caps}, {vals[0]}, {vals[1]})", own=True), rt

    def list_builtin(self, n, c, t, args, tok, L, arity):
        if True:
            arity({"get": 2, "push": 2, "set": 3}[n])
            if not (isinstance(t, tuple) and t[0] == "List"):
                self.err("K042", f"{n}() trabaja con listas" + (" o Map" if n == "get" else "") + f", no {tstr(t)}", tok)
            m = self.ctype(t)
            if n == "get":
                ic, it = self.ex(args[1])
                self.expect_type(it, "Int", args[1]["tok"], "índice")
                return self.read_temp(args[0], ("Maybe", t[1]), f"{m}_get({c}, {ic})"), ("Maybe", t[1])
            if n == "push":
                vc, vt = self.ex(args[1], t[1])
                self.expect_type(vt, t[1], args[1]["tok"], "elemento")
                (vc,), post = self.take([(args[1], vc, vt)])
                return self.own_or_copy(args[0], c, t, f"{m}_push%s({c}, {vc})", post)
            ic, it = self.ex(args[1])
            self.expect_type(it, "Int", args[1]["tok"], "índice")
            vc, vt = self.ex(args[2], t[1])
            self.expect_type(vt, t[1], args[2]["tok"], "elemento")
            (vc,), post = self.take([(args[2], vc, vt)])
            return self.own_or_copy(args[0], c, t, f"{m}_set%s({c}, {ic}, {vc}, {L})", post)
        raise AssertionError("list_builtin")

    def own_or_copy(self, node, c, t, call, post=()):
        """push/set/put/remove (`call` con %s donde va el sufijo; los valores que guarda ya van con +1): si la colección se
        puede ceder (último uso de una variable propia o temporal dueño), la operación *_own recibe la referencia y modifica
        en el sitio si rc == 1 (SPEC §5.4); si no, la versión que no cede (copia o prefijo compartido)."""
        if self.upd is not None and self.upd[0] == id(node):        # x = push(x, v): la variable cede y recibe
            self.upd[2] = True
            self.emit(f"{self.upd[1]} = {call.replace('%s', '_own', 1)};" + "".join(" " + z for z in post))
            return self.upd[1], t
        z = self.consumable(node, c, t)
        return self.make(t, call.replace("%s", "" if z is None else "_own", 1), [*post, *([z] if z else [])]), t

    def call_fn(self, f, n, args, tok, L, tail=False):
        nargs = len(args)
        if self.fn["pure"] and not f["pure"]:
            self.err("K044", f"una pure fn no puede llamar a '{n}', que no es pure", tok,
                     f"marca '{n}' como pure fn si no tiene efectos")
        if nargs != len(f["params"]):
            self.err("K045", f"'{n}' espera {len(f['params'])} argumentos y recibió {nargs}", tok,
                     f"firma: {PLAIN.get(n, n)}(" + ", ".join(f"{pn}: {tstr(pt)}" for pn, pt, _ in f["params"]) + ")"
                     + (f" -> {tstr(f['ret'])}" if f["ret"] is not None else ""))
        atoms, ats = [None] * nargs, [None] * nargs
        sub, late = {}, []

        def arg(i, w):
            a, (pn, pt, _) = args[i], f["params"][i]
            c, t = self.ex(a, None if has_var(w, True) else w)
            if f["tvars"]:
                if t is None or not self.unify(pt, t, sub):
                    self.err("K046", f"parámetro '{pn}' de '{n}': se esperaba {tstr(subst(pt, sub))} y es {tstr(t)}",
                             a["tok"])
            else:
                self.expect_type(t, pt, a["tok"], f"parámetro '{pn}' de '{n}'")
            atoms[i], ats[i] = c, t
        for i, a in enumerate(args):
            pt = f["params"][i][1]
            if f["tvars"] and has_var(pt) and self.open_type(a):
                late.append((i, len(self.out)))     # [], None, Err(..): su tipo sale de los demás argumentos, estén antes o después
            else:
                arg(i, pt)

        def want(i):
            return self.fill(args[i], subst(f["params"][i][1], sub))

        def known():        # los aplazados, según se va conociendo su tipo: uno puede decidir el de otro escrito antes
            rest, n = late, 0
            while len(rest) != n:
                n, wait = len(rest), []
                for x in rest:
                    if has_var(want(x[0]), True):
                        wait.append(x)
                    else:
                        yield x
                rest = wait
            yield from rest     # nada decide su tipo: el error es el del primero
        self.splice(known(), lambda i: arg(i, want(i)))
        if f["tvars"]:
            for a, t, (pn, pt, _) in zip(args, ats, f["params"]):      # (M1) con T ya decidido, cada argumento se comprueba de verdad
                self.expect_type(t, subst(pt, sub), a["tok"], f"parámetro '{pn}' de '{n}'")
            cname, ftype = self.instance(f, sub, tok)
            ret, ptypes = ftype[2], ftype[1]
        else:
            cname, ret, ptypes = f"f_{n}", f["ret"], [pt for _, pt, _ in f["params"]]
        atoms, post = self.pass_args(args, atoms, ptypes)
        if tail and ret is not None and cname == self.fn.get("cname") and not self.dry:
            # return f(...) a la MISMA función: bucle (sin llamada). 1) copiar cada argumento en una variable
            # simple (+1: List/Map ya vienen cedidos o retenidos; los demás con referencias se retienen), antes
            # de tocar nada, porque un argumento puede leer otro parámetro; 2) anular lo cedido; 3) asignar
            # los parámetros (los prestados quedan en k_hold_*, soltando el anterior); 4) goto k_top: el cleanup
            # del cuerpo suelta los locales y temporales (no crece la pila, con o sin -O2 / --sanitize).
            self.fn["selftail"] = True
            self.emit("{")
            ks = []
            for a, c, pt in zip(args, atoms, ptypes):
                self.tmp += 1
                v, z = (c, None) if owned_type(pt) else self.consume(a, c, pt)
                if z:
                    post.append(z)
                self.emit(f"    {self.ctype(pt)} ka{self.tmp} = {v};")
                ks.append(f"ka{self.tmp}")
            for z in post:
                self.emit("    " + z)
            for (pn, pt, _), k_ in zip(self.fn["params"], ks):
                if owned_type(pt):
                    self.emit(f"    p_{pn} = {k_}; (void)p_{pn};")
                elif self.managed(pt):
                    self.emit(f"    {{ {self.ctype(pt)} k_old = k_hold_{pn}; k_hold_{pn} = {k_}; v_{pn} = {k_}; "
                              f"{self.release(pt, 'k_old')} }} (void)v_{pn};")
                else:
                    self.emit(f"    v_{pn} = {k_}; (void)v_{pn};")
            self.emit("    goto k_top;")
            self.emit("}")
            return TAIL, ret
        if tail and ret is not None:
            # return f(...) con argumentos cedidos: se anulan los orígenes ANTES de la llamada (copias simples sin
            # cleanup) para que no quede trabajo después y gcc -O2 pueda hacer llamada de cola (recursión con
            # acumulador sin crecer la pila). Semántica idéntica: solo cambia el momento de anular lo ya cedido.
            self.emit("{")
            fin = []
            for c, pt in zip(atoms, ptypes):
                if owned_type(pt):
                    self.tmp += 1
                    self.emit(f"    {self.ctype(pt)} ka{self.tmp} = {c};")
                    fin.append(f"ka{self.tmp}")
                else:
                    fin.append(c)
            for z in post:
                self.emit("    " + z)
            self.emit(f"    return {cname}({', '.join(fin)});")
            self.emit("}")
            return TAIL, ret
        callc = f"{cname}({', '.join(atoms)})"
        if ret is None:
            self.emit(f"{callc};")
            r = ("", None)
        else:
            r = (self.temp(ret, callc, own=True), ret)
        for z in post:
            self.emit(z)
        return r

    def hof(self, n, args, tok, L, arity):
        """map / filter / fold / sort / sort_by: funciones de orden superior sobre listas."""
        arity({"map": 2, "filter": 2, "fold": 3, "sort": 1, "sort_by": 2}[n])
        c, t = self.ex(args[0])
        if not (isinstance(t, tuple) and t[0] == "List"):
            self.err("K042", f"{n}() trabaja con listas, no {tstr(t)}", tok)
        A = t[1]
        lm = self.ctype(t)
        if n == "sort":
            if A not in ("Int", "Dec", "Text"):
                self.err("K042", f"sort() ordena listas de Int, Dec o Text, no {tstr(t)}", tok,
                         "para otros tipos usa sort_by(lista, fn(a: T, b: T) -> Bool { ... })")
            name = f"k_sort_{lm}"
            self.add_extra(name, lambda: self.sort_code(name, t, None))
            return self.temp(t, f"{name}({c})", own=True), t
        init = None
        if n == "fold":
            ic, it = self.ex(args[1])
            init = (ic, it)
            want = ("Fn", (it, A), it, False)
            shape = f"fn({tstr(it)}, {tstr(A)}) -> {tstr(it)}"
        elif n == "sort_by":
            want = ("Fn", (A, A), "Bool", False)
            shape = f"fn({tstr(A)}, {tstr(A)}) -> Bool"
        else:
            want = ("Fn", (A,), "Bool" if n == "filter" else None, False)
            shape = f"fn({tstr(A)}) -> " + ("Bool" if n == "filter" else "T")
        fa = args[-1]
        if fa["k"] == "lambda":
            self.borrow[id(fa)] = {1} if n == "fold" else set(range(len(want[1])))   # (r3) fold: el acumulador sigue siendo del llamante
        fc, ft = self.ex(fa, want)
        ok = isinstance(ft, tuple) and ft[0] == "Fn" and ft[2] is not None
        if ok and n == "fold":      # el acumulador es del menor tipo que admite el inicial y lo que devuelve la función
            acc = merge_types(init[1], ft[2])
            ok = acc is not None and assignable(ft, ("Fn", (acc, A), acc, False))
        elif ok:
            ok = assignable(ft, want[:2] + (ft[2] if n == "map" else want[2], False))
        if not ok:
            self.err("K046", f"{n}(): la función debe ser {shape}, no {tstr(ft)}", fa["tok"])
        if self.fn["pure"] and not ft[3]:
            self.err("K044", f"una pure fn solo puede pasar a {n}() funciones de tipo pure fn(...)", fa["tok"])
        fm = self.ctype(ft)
        if n == "map":
            rt = ("List", ft[2])
        elif n == "fold":
            rt = acc
        else:
            rt = t
        name = f"k_{n}_{lm}_{fm}"
        if n == "sort_by":
            self.add_extra(name, lambda: self.sort_code(name, t, ft))
        else:
            self.add_extra(name, lambda: self.hof_code(n, name, t, ft, rt))
        if n == "fold":
            (ic,), post = self.take([(args[1], init[0], rt)])       # el acumulador entra con su referencia y fold es su dueño
            return self.make(rt, f"{name}({c}, {ic}, {fc})", post), rt
        return self.temp(rt, f"{name}({c}, {fc})", own=True), rt

    def add_extra(self, name, mk):
        if not self.dry and name not in self.extra:
            self.extra[name] = mk()

    def hof_code(self, n, name, lt, ft, rt):
        lm, fm, rm = self.ctype(lt), self.ctype(ft), self.ctype(rt)
        A = lt[1]
        # parámetros List/Map de la función llamada: reciben +1 (el elemento se retiene; el acumulador se cede)
        x = self.retain(A, "xs.b->data[k_sz(i)]") if owned_type(A) else "xs.b->data[k_sz(i)]"
        if n == "map":
            return f"""static {rm} {name}({lm} xs, {fm} f) {{
    {rm} r = {rm}_grow(({rm}){{0}}, xs.len);
    for (int64_t i = 0; i < xs.len; i++) {{ r.b->data[k_sz(i)] = f.fn(f.env, {x}); r.b->used = i + 1; r.len = i + 1; }}
    return r;
}}"""
        if n == "filter":
            return f"""static {lm} {name}({lm} xs, {fm} f) {{
    {lm} r = {{0}};
    for (int64_t i = 0; i < xs.len; i++) if (f.fn(f.env, {x})) r = {lm}_push_own(r, {self.retain(A, "xs.b->data[k_sz(i)]")});
    return r;
}}"""
        # fold
        if owned_type(rt):
            # init llega con su referencia (+1); acc se cede a f en cada paso (f lo suelta o lo devuelve)
            return f"""static {rm} {name}({lm} xs, {rm} init, {fm} f) {{
    {rm} acc = init;
    for (int64_t i = 0; i < xs.len; i++) acc = f.fn(f.env, acc, {x});
    return acc;
}}"""
        return f"""static {rm} {name}({lm} xs, {rm} init, {fm} f) {{
    {rm} acc = init;
    for (int64_t i = 0; i < xs.len; i++) {{ {rm} n = f.fn(f.env, acc, {x}); {self.release(rt, "acc")} acc = n; }}
    return acc;
}}"""

    def sort_code(self, name, lt, ft):
        """Ordenación por mezcla, estable, sobre una copia: O(n log n) siempre; un comparador incoherente
        da un orden cualquiera pero nunca un acceso fuera de límites."""
        lm, e = self.ctype(lt), self.ctype(lt[1])
        A = lt[1]
        if ft is None:
            less = {"Int": "(y < x)", "Dec": "(y < x)", "Text": "k_text_less(y, x)"}[A]
            sig = f"static {lm} {name}({lm} xs)"
        else:
            less = (f"f.fn(f.env, {self.retain(A, 'y')}, {self.retain(A, 'x')})" if owned_type(A)
                    else "f.fn(f.env, y, x)")
            sig = f"static {lm} {name}({lm} xs, {self.ctype(ft)} f)"
        return f"""{sig} {{
    {lm} r = {lm}_grow(xs, 0);
    int64_t n = r.len;
    if (n < 2) return r;
    kobj *tmpo = k_alloc_obj(sizeof(kobj), sizeof({e}), n, NULL);
    {e} *tmp = ({e} *)(void *)((char *)tmpo + sizeof(kobj)), *a = r.b->data;
    for (int64_t w = 1; w < n; w *= 2) {{
        for (int64_t lo = 0; lo < n - w; lo += 2 * w) {{
            int64_t mid = lo + w, hi = (n - mid > w) ? mid + w : n, i = lo, j = mid, k = lo;
            while (i < mid && j < hi) {{ {e} x = a[k_sz(i)], y = a[k_sz(j)]; if ({less}) {{ tmp[k_sz(k++)] = y; j++; }} else {{ tmp[k_sz(k++)] = x; i++; }} }}
            while (i < mid) tmp[k_sz(k++)] = a[k_sz(i++)];
            while (j < hi) tmp[k_sz(k++)] = a[k_sz(j++)];
            memcpy(a + k_sz(lo), tmp + k_sz(lo), k_sz(hi - lo) * sizeof({e}));
        }}
        if (w > n / 2) break;
    }}
    k_dec(tmpo);
    return r;
}}"""

    def fmt(self, t, buf, c, top=False):
        """Código C que escribe el valor c (tipo t) en el kbuf 'buf'. Text dentro de otros valores va entre comillas."""
        if t == "Text":
            return f"kb_text({buf}, {c})" if top else f"kb_quote({buf}, {c})"
        if t in PRIMS:
            return f"k_fmt_{t}({buf}, {c})"
        return f"k_fmt_{self.ctype(t)}({buf}, {c})"

    def fmtv(self, t, c):
        """Valor de text() para List/Maybe/Result/struct: formato de print entre comillas simples."""
        self.ctype(t)  # registra el tipo y garantiza que exista k_fmtv_*
        return f"k_fmtv_{self.ctype(t)}"
        # se usa como: k_tostring_(k_fmtv_T)(kbuf, valor)

    # ----- instrucciones
    def terminates(self, stmts):
        if not stmts:
            return False
        last = stmts[-1]
        if last["k"] == "return":
            return True
        if last["k"] == "if" and last["else"] is not None:
            return all(self.terminates(b) for _, b, _ in last["branches"]) and self.terminates(last["else"])
        if last["k"] == "match":
            return all(self.terminates(a["body"]) for a in last["arms"])
        return False

    HOF_ARITY = {"map": 2, "filter": 2, "fold": 3, "sort_by": 2}

    def let_lambda_uses(self, stmts):
        """(r4, m2) `let f = fn(...) {...}` que luego solo se usa como último argumento de map/filter/fold/sort_by (nunca
        se llama ni se pasa a otra parte): sus parámetros son elementos prestados de una lista, igual que en una lambda
        escrita en el argumento. Devuelve {nombre: [funciones que la reciben]} de las `let` del bloque que lo cumplen.
        Una sola pasada por el bloque para todas (m3 de la auditoría global: antes, una por lambda)."""
        lets = {}
        for i, st in enumerate(stmts):
            if st["k"] == "let" and st["expr"]["k"] == "lambda":
                lets.setdefault(st["name"], i)
        if not lets:
            return {}
        found, bad = {}, set()
        for j, st in enumerate(stmts):
            stack = [st]
            while stack:
                x = stack.pop()
                if isinstance(x, dict):
                    k = x.get("k")
                    if k in ("var", "call") and j > lets.get(x["name"], j):
                        bad.add(x["name"])      # otro uso: también la llamada directa `f(r)`
                    last = x["args"][-1] if k == "call" and x["args"] and x["name"] in self.HOF_ARITY and x["name"] not in self.fns else None
                    if last is not None and last.get("k") == "var" and j > lets.get(last["name"], j):
                        found.setdefault(last["name"], []).append(x["name"])
                        stack.extend(x["args"][:-1])
                        continue
                    stack.extend(y for key, y in x.items() if key != "tok" and isinstance(y, (dict, list, tuple)))
                elif not isinstance(x, Tok):
                    stack.extend(y for y in x if isinstance(y, (dict, list, tuple)))
        return {n: u for n, u in found.items() if n not in bad}

    def block(self, stmts):
        self.scopes.append({})
        borrowed = self.let_lambda_uses(stmts) if self.io else {}
        for i, s in enumerate(stmts):
            if borrowed and s["k"] == "let" and s["expr"]["k"] == "lambda":
                uses = borrowed.get(s["name"])
                if uses:
                    n = len(s["expr"]["params"])
                    idx = {1} if "fold" in uses else set(range(n))      # fold: el acumulador sigue siendo del llamante
                    self.borrow[id(s["expr"])] = idx
            if i > 0 and self.terminates([stmts[i - 1]]):
                self.err("K050", "código inalcanzable: la instrucción anterior siempre sale con return",
                         s["tok"], "bórralo")
            self.stmt(s)
        self.scope_end()

    def scope_end(self):
        for ent in self.scopes.pop().values():
            if "pend" in ent:
                ent["dead"] = True      # fuera de su ámbito: no cuenta al unir ramas

    def sub_block(self, stmts, binds=()):
        """Bloque C anidado { ... } con variables iniciales opcionales (nombre, tipo, expresión C, token)."""
        self.ind += 1
        self.scopes.append({})
        for name, vt, src, btok in binds:
            if discards(name):
                continue
            self.declare(name, vt, False, btok)
            self.emit(f"const {self.ctype(vt)} v_{name} = {src}; (void)v_{name};")
        self.block(stmts)
        self.scope_end()
        self.ind -= 1

    def stmt(self, s):
        k, tok = s["k"], s["tok"]
        if k == "let":
            want = self.ty(s["type"]) if s["type"] is not None else None
            mark = self.stmt_open()
            self.set_stmt_expr(s["expr"])
            c, t = self.ex(s["expr"], want)
            if want is not None:
                if not assignable(t, want):
                    self.err("K052", f"'{s['name']}' se declaró {tstr(want)} pero el valor es {tstr(t)}", tok, self.wrap_hint(t, want))
                t = want
            self.declare(s["name"], t, s["mut"], tok)
            self.scopes[-1][s["name"]]["own"] = True
            if self.io and isinstance(t, tuple) and t[0] == "Result":
                # valor aún sin leer (r2: se vigila la sobrescritura). (r3) Solo es «pendiente» un Result que procede de una
                # llamada o de otra variable/campo/elemento Result; Ok(..)/Err(..) de valores sin Result dentro no puede llevar
                # un Err de E/S (relleno de `var r = Ok(None)`).
                ent = self.scopes[-1][s["name"]]
                ent["pend"] = frozenset()
                ent["sites"] = self.sites       # (r4) cada variable guarda la lista de sitios de SU cuerpo (función o lambda)
                ent["nm"] = s["name"]
                if self.res_source(s["expr"]):
                    self.pend_new(ent, s["name"], tok)
            self.stmt_close(mark, [(t, f"v_{s['name']}", *self.consume(s["expr"], c, t))])
        elif k == "assign":
            self.no_touch = True        # asignar no es leer
            try:
                ent = self.find(s["name"])
            finally:
                self.no_touch = False
            mark = self.stmt_open()
            self.stmt_assign(s, tok)
            self.stmt_close(mark)
            # (r2) `var r = write_line(..); r = write_line(..)`: el valor anterior se pierde si nadie lo leyó. Se vigila en el
            # orden del texto del programa (la RHS puede leerlo: r = f(r)); el valor nuevo queda pendiente de lectura.
            if ent is not None and ent.get("pend") is not None:
                if ent["pend"]:     # (r3) en algún camino el valor anterior aún no se ha leído: se pierde aquí
                    self.err("K055", f"el Result de '{s['name']}' se sobrescribe sin haberse leído: su Err se perdería en silencio", tok,
                             f"mira '{s['name']}' con match o `?` antes de asignarla otra vez")
                self.pend_put(ent, frozenset())
                if self.res_source(s["expr"]):
                    self.pend_new(ent, s["name"], tok)
        elif k == "exprstmt":
            mark = self.stmt_open()
            self.set_stmt_expr(s["expr"])
            _, t = self.ex(s["expr"], void_ok=True)
            self.stmt_close(mark)
            if t is not None:
                self.err("K055", "el resultado de esta expresión se pierde", tok,
                         ("¿querías asignar? '==' compara y su resultado se pierde: para asignar usa un solo '=' (nombre = valor). "
                          if s["expr"]["k"] == "bin" and s["expr"]["op"] == "==" else "")
                         + "guárdalo con let o úsalo; Tenaxo no permite ignorar valores")
        elif k == "if":
            # cadena if / else if / else en C plano: una bandera 'hecho' evita anidar una rama dentro de otra
            self.tmp += 1
            done = f"d{self.tmp}"
            self.emit(f"{{ bool {done} = false;")
            arms = self.arms_begin()
            for i, (cond, body, btok) in enumerate(s["branches"]):
                self.emit("{" if i == 0 else f"if (!{done}) {{")
                self.ind += 1
                pre = len(self.trail)
                c, t = self.cond(cond)
                if t != "Bool":
                    self.err("K056", f"la condición de if debe ser Bool, no {tstr(t)}", btok)
                # (r4) estado tras la condición según su resultado: la rama parte de T; lo que sigue (else if / else / nada), de F
                self.pend_undo(pre)
                st_t, st_f = self.cond_states(cond)
                self.pend_set(st_t)
                self.emit(f"if ({c}) {{ {done} = true;")
                self.arm_body(arms, body)
                self.pend_undo(pre)
                self.pend_set(st_f)
                self.emit("}")
                self.ind -= 1
                self.emit("}")
            if s["else"] is not None:
                self.emit(f"if (!{done}) {{")
                self.arm_body(arms, s["else"])
                self.emit("}")
            self.arms_end(arms, s["else"] is not None)
            self.emit("}")
        elif k == "while":
            self.emit("while (1) {")
            self.ind += 1
            la = self.arms_begin()
            c, t = self.cond(s["cond"])
            if t != "Bool":
                self.err("K056", f"la condición de while debe ser Bool, no {tstr(t)}", tok)
            self.emit(f"if (!{c}) break;")
            self.emit("{")
            self.pend_undo(la["mark"])
            st_t, _ = self.cond_states(s["cond"])
            self.pend_set(st_t)             # el cuerpo parte del estado de la condición verdadera
            self.arm_body(la, s["body"])
            self.pend_undo(la["mark"])
            self.arms_end(la, False, s["body"], s["cond"])
            # (r4) la condición se evalúa también al salir, sobre la unión de la entrada y del final del cuerpo (cero o más
            # vueltas), y se sale por su rama false
            _, st_f = self.cond_states(s["cond"])
            self.pend_set(st_f)
            self.emit("}")
            self.ind -= 1
            self.emit("}")
        elif k == "for":
            self.emit("{")
            self.ind += 1
            mark = self.stmt_open()
            self.set_stmt_expr(s["from"])
            a, ta = self.ex(s["from"])
            self.set_stmt_expr(s["to"])
            b, tb = self.ex(s["to"])
            if ta != "Int" or tb != "Int":
                self.err("K057", "los límites de for deben ser Int", tok)
            na, nb = self.new_name(), self.new_name()       # límites evaluados una sola vez
            self.stmt_close(mark, [("Int", na, a, None), ("Int", nb, b, None)])
            a, b = na, nb
            self.tmp += 1
            it = f"i{self.tmp}"
            self.emit(f"for (int64_t {it} = {a}; {it} < {b}; {it}++) {{")
            la = self.arms_begin()
            self.arm_body(la, s["body"], [(s["name"], "Int", it, s["tok"])])
            self.arms_end(la, False, s["body"])
            self.emit("}")
            self.ind -= 1
            self.emit("}")
        elif k == "foreach":
            self.emit("{")
            self.ind += 1
            mark = self.stmt_open()
            self.set_stmt_expr(s["list"])
            c, t = self.ex(s["list"])
            if not (isinstance(t, tuple) and t[0] == "List"):
                self.err("K057", f"for x in ... recorre una List, no {tstr(t)}", tok,
                         "para un Map usa: for k in keys(m)" if isinstance(t, tuple) and t[0] == "Map"
                         else "para números usa: for i in 0..10")
            c = self.hold(mark, s["list"], c, t)       # se recorre una foto de la lista (con su referencia)
            self.tmp += 1
            it = f"i{self.tmp}"
            self.emit(f"for (int64_t {it} = 0; {it} < ({c}).len; {it}++) {{")
            la = self.arms_begin()
            self.arm_body(la, s["body"], [(s["name"], t[1], f"({c}).b->data[k_sz({it})]", s["tok"])])
            self.arms_end(la, False, s["body"])
            self.emit("}")
            self.ind -= 1
            self.emit("}")
        elif k == "match":
            self.match(s)
        elif k == "return":
            want = self.fn["ret"]
            if s["expr"] is None:
                if want is not None:
                    self.err("K058", f"'{self.fn['name']}' debe devolver {tstr(want)}", tok)
                self.emit("return;")
            else:
                self.set_stmt_expr(s["expr"])
                self.tail_node = id(s["expr"]) if (want is not None and s["expr"]["k"] == "call") else None
                c, t = self.ex(s["expr"], want)
                self.tail_node = None
                if want is None:
                    self.err("K059", f"'{self.fn['name']}' no declara tipo de retorno", tok,
                             f"añade -> {tstr(t)} a la firma")
                if not assignable(t, want):
                    self.err("K060", f"'{self.fn['name']}' devuelve {tstr(want)}, no {tstr(t)}", tok)
                rv, z = self.consume(s["expr"], c, want) if c != TAIL else (None, None)
                if c == TAIL:
                    if self.ctype(t) != self.ctype(want):
                        raise TenaxoError("K901", "llamada de cola con tipos C distintos", tok.line, tok.col)
                elif z:   # cesión: se devuelve la referencia de la variable/temporal y se anula antes del cleanup
                    self.emit(f"{{ {self.ctype(want)} k_r = {c}; {z} return k_r; }}")
                else:
                    self.emit(f"return {rv};")

    def cond(self, e):
        """Condición de if/while: sus temporales se sueltan antes de entrar en el cuerpo."""
        mark = self.stmt_open()
        self.set_stmt_expr(e)
        c, t = self.ex(e)
        if self.n_own != mark[1] and t == "Bool":
            name = self.new_name()
            self.stmt_close(mark, [(t, name, c, None)])
            c = name
        return c, t

    def hold(self, mark, node, c, t):
        """Lista de un for o sujeto de un match: una variable C con su propia referencia durante todo el cuerpo."""
        name = self.new_name()
        self.stmt_close(mark, [(t, name, *self.consume(node, c, t))])
        return name

    OWN_UPDATE = {"set": 3, "put": 3, "remove": 2, "push": 2}

    def own_update(self, s, v):
        """x = set(x, i, v) (y en H2 put/remove): la variable cede su referencia a la operación, que modifica
        el valor en el sitio si nadie más lo comparte (rc == 1). Resultado observable idéntico a la copia.
        La marca `self.upd` es de ESTA instrucción: el argumento v puede llevar una lambda con otras actualizaciones, que ponen y quitan
        la suya, así que cada una repone la que había. Si la operación no ve la marca (own_or_copy no la anota como hecha), devuelve su
        resultado en un temporal y stmt_assign lo asigna: la actualización cuesta una copia, pero nunca se pierde.
        Devuelve None si no es una actualización, () si ya está hecha, o (valor, tipo) por asignar."""
        e = s["expr"]
        if not (e["k"] == "call" and e["name"] in self.OWN_UPDATE and len(e["args"]) == self.OWN_UPDATE[e["name"]]
                and e["args"][0]["k"] == "var" and e["args"][0]["name"] == s["name"]
                and isinstance(v["type"], tuple) and self.own_kind(e["name"], v["type"])):
            return None
        self.movable = self.movable - {s["name"]}   # la variable se cede aquí mismo (own_or_copy), no dentro
        mark = [id(e["args"][0]), v["c"], False]
        outer, self.upd = self.upd, mark
        try:
            c, t = self.ex(e, v["type"])
        finally:
            self.upd = outer
        if t != v["type"]:
            self.err("K054", f"'{s['name']}' es {tstr(v['type'])}, no se le puede asignar {tstr(t)}", s["tok"])
        return () if mark[2] else (c, t)

    def own_kind(self, name, t):
        return (name in ("set", "push") and t[0] == "List") or (name in ("put", "remove") and t[0] == "Map")

    def match(self, s):
        tok = s["tok"]
        self.emit("{")
        self.ind += 1
        mark = self.stmt_open()
        self.set_stmt_expr(s["subj"])
        c, t = self.ex(s["subj"])
        if not (isinstance(t, tuple) and t[0] in ("Maybe", "Result", "Enum")):
            self.err("K064", f"match trabaja con Maybe, Result o un enum, no {tstr(t)}", tok)
        c = self.hold(mark, s["subj"], c, t)       # el sujeto vive (con su referencia) todo el match
        if t[0] == "Enum":
            self.match_enum(s, c, t)
            self.ind -= 1
            self.emit("}")
            return
        pats = ("Some", "None") if t[0] == "Maybe" else ("Ok", "Err")
        arms = {}
        for a in s["arms"]:
            if a["pat"] not in pats:
                self.err("K065", f"patrón '{a['pat']}' no válido para {tstr(t)}", a["tok"],
                         f"usa {pats[0]}(x) y {pats[1]}" + ("(e)" if t[0] == "Result" else ""))
            if a["pat"] in arms:
                self.err("K065", f"el caso '{a['pat']}' está repetido", a["tok"])
            needs_bind = a["pat"] != "None"
            if needs_bind and not a["bind"]:
                self.err("K066", f"{a['pat']} necesita un nombre: {a['pat']}(x)", a["tok"])
            if not needs_bind and a["bind"]:
                self.err("K066", "None no lleva valor", a["tok"])
            if a["binds"] and len(a["binds"]) > 1:
                self.err("K066", f"{a['pat']} lleva un solo valor", a["tok"])
            arms[a["pat"]] = a
        for p in pats:
            if p not in arms:
                self.err("K067", f"falta el caso '{p}' en match (todos los casos son obligatorios)", tok)
        first = arms[pats[0]]
        self.emit(f"if (({c}).{'has' if t[0] == 'Maybe' else 'ok'}) {{")
        pa = self.arms_begin()
        self.arm_body(pa, first["body"], [(first["bind"], t[1], f"({c}).v", first["btok"])])
        self.emit("} else {")
        if t[0] == "Maybe":
            self.arm_body(pa, arms["None"]["body"])
        else:
            a = arms["Err"]
            self.arm_body(pa, a["body"], [(a["bind"], "Text", f"({c}).err", a["btok"])])
        self.arms_end(pa, True)
        self.emit("}")
        self.ind -= 1
        self.emit("}")

    def match_enum(self, s, c, t):
        en = t[1]
        variants = self.enums[en]["variants"]
        names = [v[0] for v in variants]
        arms = {}
        for a in s["arms"]:
            if a["pat"] not in names:
                self.err("K065", f"'{a['pat']}' no es una variante de {en}", a["tok"],
                         dym_hint(a["pat"], names, f"variantes: {', '.join(names)}", foreign=False))
            if a["pat"] in arms:
                self.err("K065", f"el caso '{a['pat']}' está repetido", a["tok"])
            vts = variants[names.index(a["pat"])][1]
            nb = len(a["binds"]) if a["binds"] else 0
            if nb != len(vts):
                self.err("K066", f"{a['pat']} lleva {len(vts)} valor(es) y el patrón nombra {nb}", a["tok"],
                         f"forma: {a['pat']}" + (f"({', '.join('x' + str(i + 1) for i in range(len(vts)))})" if vts else "")
                         + "  (usa _ para ignorar un valor)")
            arms[a["pat"]] = a
        missing = [n for n in names if n not in arms]
        if missing:
            self.err("K067", f"falta el caso '{missing[0]}' en match de {en} (todos los casos son obligatorios)", s["tok"])
        m = self.mangle(t)
        pa = self.arms_begin()
        for i, a in enumerate(arms[n] for n in names):
            vi = names.index(a["pat"])
            vts = variants[vi][1]
            binds = [(b.val, vt, f"((struct {m}_v{vi} *)({c}).o)->a{j}", b) for j, (b, vt) in enumerate(zip(a["binds"] or [], vts))]
            self.emit(("if" if i == 0 else "} else if") + f" (({c}).tag == {vi}) {{")
            self.arm_body(pa, a["body"], binds)
        self.arms_end(pa, True)
        self.emit("}")

    def stmt_assign(self, s, tok):
        self.no_touch = True
        try:
            v = self.lookup(s["name"], tok)
        finally:
            self.no_touch = False
        if not v["mut"]:
            self.err("K053", f"'{s['name']}' es inmutable (let)", tok, "decláralo con 'var' si debe cambiar")
        self.set_stmt_expr(s["expr"])
        r = self.own_update(s, v)
        if r == ():
            return
        c, t = r or self.ex(s["expr"], v["type"])
        if not assignable(t, v["type"]):
            self.err("K054", f"'{s['name']}' es {tstr(v['type'])}, no se le puede asignar {tstr(t)}", tok)
        t = v["type"]
        if self.managed(t):
            vc, z = self.consume(s["expr"], c, t)
            if z and vc == v["c"]:    # x = x con x en su último uso: no hace nada
                return
            self.emit(f"{{ const {self.ctype(t)} k_old = {v['c']}; {v['c']} = {vc}; {z or ''} {self.release(t, 'k_old')} }}")
        else:
            self.emit(f"{v['c']} = {c};")

    # (r3) K055 con flujo. Cada valor Result que nace de una llamada/variable/campo/elemento (no de un Ok(..)/Err(..) de
    # relleno) es un «sitio». La variable guarda el conjunto de sitios que pueden estar en ella sin leer; una lectura los
    # marca «observados» y la vacía. K055 si se asigna una variable que, en algún camino, aún tiene un sitio sin leer; y al
    # final de la función, por cada sitio que NINGÚN camino llegó a leer. if/else/match unen los conjuntos de las ramas
    # (cada rama parte del estado previo); los bucles unen entrada y salida del cuerpo (cero o más vueltas).
    # (m3 de la auditoría global) El estado no se copia en cada rama (con miles de variables y de `if` era cuadrático): cada cambio se
    # apunta en `self.trail` (variable, valor anterior). Volver al estado de antes de una rama es deshacer desde su marca, y unir
    # ramas solo mira lo que alguna cambió. El rastro es de UN cuerpo (función o lambda): lo que una lambda lee de fuera se
    # apunta en `self.outer_log` y pasa al rastro del cuerpo dueño al terminar la lambda (leer = escribir la lambda, §3).
    def pend_put(self, ent, v):
        if ent["pend"] == v:
            return
        (self.trail if ent["sites"] is self.sites else self.outer_log).append((ent, ent["pend"]))
        ent["pend"] = v

    def pend_new(self, ent, name, tok):
        self.sites.append({"name": name, "tok": tok, "observed": False})
        self.pend_put(ent, frozenset([len(self.sites) - 1]))

    def pend_read(self, ent):
        # (r4) los índices de `pend` son de la lista de sitios de la función/lambda que DECLARÓ la variable (ent["sites"]);
        # una lambda que captura la variable la lee desde otro cuerpo con otra lista de sitios.
        for i in ent["pend"]:
            ent["sites"][i]["observed"] = True
        self.pend_put(ent, frozenset())

    def pend_undo(self, mark):
        tr = self.trail
        while len(tr) > mark:
            ent, old = tr.pop()
            ent["pend"] = old

    def pend_set(self, vals):
        for ent, v in vals:
            self.pend_put(ent, v)

    def first_values(self, mark):
        """[(variable cambiada desde `mark`, valor que tenía en `mark`)]"""
        first = {}
        for ent, old in self.trail[mark:]:
            if id(ent) not in first:
                first[id(ent)] = (ent, old)
        return list(first.values())

    def delta(self, mark):
        """Lo que cambió desde `mark` y sigue en su ámbito: {id: (variable, valor actual)}"""
        return {id(ent): (ent, ent["pend"]) for ent, _ in self.trail[mark:] if "dead" not in ent}

    def arms_begin(self):
        return {"mark": len(self.trail), "ends": []}

    def arm_body(self, arms, stmts, binds=()):
        m = len(self.trail)
        self.sub_block(stmts, binds)
        if not self.terminates(stmts):
            arms["ends"].append(self.delta(arms["mark"]))
        self.pend_undo(m)

    @staticmethod
    def var_names(x):
        """Nombres de todos los nodos `var` de x (también dentro de lambdas)."""
        out, stack = set(), [x]
        while stack:
            x = stack.pop()
            if isinstance(x, dict):
                if x.get("k") == "var":
                    out.add(x["name"])
                    continue
                stack.extend(y for key, y in x.items() if key != "tok" and isinstance(y, (dict, list, tuple)))
            elif not isinstance(x, Tok):
                stack.extend(y for y in x if isinstance(y, (dict, list, tuple)))
        return out

    # (r4) Condiciones con cortocircuito. El estado (variable -> sitios pendientes) tras evaluar una condición depende de su
    # resultado: `a and b` lee `b` solo si `a` dio true. cs_split devuelve (estado si true, estado si false); el `if`/`else if`
    # parte de T en la rama y de F en lo que sigue, y el `while` sale por F (también tras la última vuelta, que evalúa la
    # condición otra vez).
    def cs_vis(self, names):
        """Las variables Result de este cuerpo que se llaman como alguno de `names`."""
        vis = {}
        for n in names:
            for sc in reversed(self.scopes):
                if n in sc:
                    if "pend" in sc[n]:
                        vis[n] = sc[n]
                    break
        return vis

    def cs_names(self, x, out):
        if isinstance(x, dict):
            if x.get("k") == "var":
                out.add(x["name"])
            elif x.get("k") == "lambda":      # una lambda que captura la variable la lee (captura = lectura en el exterior)
                inner = set()
                for key, y in x.items():
                    if key not in ("tok", "d", "kids", "params"):
                        self.cs_names(y, inner)
                out |= inner - {pn for pn, _, _ in x["params"]}
                return
            for key, y in x.items():
                if key not in ("tok", "d", "kids"):
                    self.cs_names(y, out)
        elif isinstance(x, (list, tuple)):
            for y in x:
                self.cs_names(y, out)

    def cs_read(self, names, st, vis):
        names = [n for n in names if n in vis and st.get(id(vis[n]))]
        if not names:
            return st
        st = dict(st)
        for n in names:
            ent = vis[n]
            for i in st[id(ent)]:
                ent["sites"][i]["observed"] = True
            st[id(ent)] = frozenset()
        return st

    @staticmethod
    def cs_union(a, b):
        return {k: v | b[k] for k, v in a.items()}

    def cs_split(self, e, st, vis):
        k = e.get("k")
        if k == "bin" and e["op"] in ("and", "or"):
            tl, fl = self.cs_split(e["l"], st, vis)
            if e["op"] == "and":
                tr, fr = self.cs_split(e["r"], tl, vis)
                return tr, self.cs_union(fl, fr)
            tr, fr = self.cs_split(e["r"], fl, vis)
            return self.cs_union(tl, tr), fr
        if k == "un" and e["op"] == "not":
            t, f = self.cs_split(e["e"], st, vis)
            return f, t
        r = self.cs_expr(e, st, vis)
        return r, r

    def cs_expr(self, e, st, vis):
        if isinstance(e, dict):
            k = e.get("k")
            if (k == "bin" and e["op"] in ("and", "or")) or (k == "un" and e["op"] == "not"):
                t, f = self.cs_split(e, st, vis)
                return self.cs_union(t, f)
            if k == "var":
                return self.cs_read({e["name"]}, st, vis)
            if k == "lambda":
                names = set()
                self.cs_names(e, names)
                return self.cs_read(names, st, vis)
            for key, y in e.items():
                if key not in ("tok", "d", "kids"):
                    st = self.cs_expr(y, st, vis)
            return st
        if isinstance(e, (list, tuple)):
            for y in e:
                st = self.cs_expr(y, st, vis)
        return st

    def cond_states(self, cond):
        """Estados tras evaluar `cond` a partir del actual, según dé true o false: dos listas [(variable, pend)] con SOLO las variables
        que la condición menciona (las demás no cambian)."""
        names = set()
        self.cs_names(cond, names)
        vis = self.cs_vis(names)
        st = {id(ent): ent["pend"] for ent in vis.values()}
        if not any(st.values()):
            return [], []
        t, f = self.cs_split(cond, st, vis)
        return [(ent, t[id(ent)]) for ent in vis.values()], [(ent, f[id(ent)]) for ent in vis.values()]

    ALL = None      # «todas» en lo que asigna un bloque que siempre sale

    def exposed(self, stmts):
        """(variables que alguna ruta de `stmts` lee antes de asignarlas, variables que asignan todas las rutas que siguen; ALL si ninguna
        sigue). Una pasada por bloque, para todas las variables a la vez, y memoizada."""
        r = self.expo_memo.get(id(stmts))
        if r is not None:
            return r
        exp, kill = set(), set()
        for s in stmts:
            k = s["k"]
            if k == "assign":
                exp |= self.var_names(s["expr"]) - kill
                kill.add(s["name"])
            elif k in ("if", "match"):
                if k == "if":
                    heads = [c for c, _, _ in s["branches"]]
                    bodies = [b for _, b, _ in s["branches"]] + ([s["else"]] if s["else"] is not None else [])
                    full = s["else"] is not None
                else:
                    heads, bodies, full = [s["subj"]], [a["body"] for a in s["arms"]], True
                exp |= self.var_names(heads) - kill
                common = self.ALL
                for b in bodies:
                    e, kl = self.exposed(b)
                    exp |= e - kill
                    if kl is not self.ALL:
                        common = kl if common is self.ALL else common & kl
                if full:
                    if common is self.ALL:
                        kill = self.ALL
                        break
                    kill |= common
            elif k in ("while", "for", "foreach"):
                exp |= self.var_names([s[x] for x in ("cond", "from", "to", "list") if s.get(x) is not None]) - kill
                exp |= self.exposed(s["body"])[0] - kill
            else:
                exp |= self.var_names(s) - kill
                if k == "return":
                    kill = self.ALL
                    break
        r = self.expo_memo[id(stmts)] = (exp, kill)
        return r

    def arms_end(self, arms, exhaustive, loop=None, cond=None):
        """Une los estados de los finales de rama (y el de no entrar en ninguna, si no es exhaustivo)."""
        ends = arms["ends"]
        if loop is not None and any(ends):
            # vuelta siguiente: lo que queda sin leer al final del cuerpo solo se puede leer allí si alguna ruta del cuerpo (o la
            # condición) lee la variable antes de asignarla. (Una variable que el cuerpo no cambió no necesita nada: si el cuerpo la
            # menciona, esa lectura ya marcó sus sitios.)
            exp = self.exposed(loop)[0]
            if cond is not None:
                exp = exp | self.var_names(cond)
            for e in ends:
                for ent, v in e.values():
                    if v and ent["nm"] in exp:
                        for st in v:
                            ent["sites"][st]["observed"] = True
        if not exhaustive:
            ends = ends + [self.delta(arms["mark"])]
        if not ends:
            return
        self.pend_undo(arms["mark"])
        changed = {}
        for e in ends:
            for i, (ent, _) in e.items():
                changed[i] = ent
        vals = [(ent, frozenset().union(*(e[i][1] if i in e else ent["pend"] for e in ends))) for i, ent in changed.items()]
        self.pend_set(vals)

    def check_sites(self):
        for st in self.sites:
            if not st["observed"]:
                self.err("K055", f"el Result de '{st['name']}' nunca se lee: un Err (capacidad denegada, fallo de E/S) se perdería en silencio", st["tok"],
                         f"mira el resultado con match o con `?` (let n = ...?); no lo guardes en una variable que no uses")
        self.sites = []

    def res_source(self, e):
        """(r3) ¿Puede el valor Result de `e` llevar un Err que alguien tiene que mirar (de una llamada, variable, campo,
        elemento...)? Ok(..)/Err(..) solo cuentan por lo que llevan dentro: Ok(None), Ok(0), Err("x"), Err(e) con e Text son
        relleno sin efectos."""
        if e["k"] == "call" and e["name"] in ("Ok", "Err") and e["name"] not in self.fns:
            return any(self.res_source(a) for a in e["args"])
        t = self.node_t.get(id(e), False)
        if t is False:      # nodo sin tipo registrado: conservador
            return e["k"] in ("call", "callv", "var", "field", "index")
        return self.has_result(t)

    def has_result(self, t, depth=0):
        if not isinstance(t, tuple) or depth > 12:
            return False
        if t[0] == "Result":
            return True
        if t[0] in ("List", "Maybe"):
            return self.has_result(t[1], depth + 1)
        if t[0] == "Map":
            return self.has_result(t[1], depth + 1) or self.has_result(t[2], depth + 1)
        return False

    def check_res_lets(self):
        """(m2) En un programa con `use io`, una variable (let/var) de tipo Result que nunca se lee descarta su Err
        en silencio (p. ej. `let w = write_line(ctx, "x")`): K055. Se mira con match o `?`."""
        for ent, name, tok, is_param in self.res_lets:
            if not ent.get("used") and is_param:
                if is_param:
                    self.err("K055", f"el parámetro '{name}' (Result) nunca se lee: el Err que recibe se perdería en silencio", tok,
                             f"mira '{name}' con match o `?`, o quita el parámetro: una función que ignora un Result no lo puede recibir")
                self.err("K055", f"el Result de '{name}' nunca se lee: un Err (capacidad denegada, fallo de E/S) se perdería en silencio", tok,
                         f"mira el resultado con match o con `?` (let n = ...?); no lo guardes en una variable que no uses")
        self.res_lets = []
        self.check_sites()

    # ----- generación final
    def gen_fn(self, f, sub, cname):
        self.sub, self.tvars = sub, f["tvars"]
        params = [(n, subst(t, sub), tk) for n, t, tk in f["params"]]
        ret = subst(f["ret"], sub)
        rc = "void" if ret is None else self.ctype(ret)
        sig = f"static {rc} {cname}(" + (", ".join(f"{self.ctype(t)} {self.pname(n, t)}" for n, t, _ in params) or "void") + ")"
        self.fn = {"name": f["name"], "pure": f["pure"], "ret": ret, "cname": cname, "params": params,
                   "selftail": False}
        self.out, self.scopes, self.ind, self.lam = [sig + " {"], [{}], 1, None
        for n, t, ptok in params:
            if n in RESERVED or (self.io and n in IO_FNS):
                self.err("K023", f"'{n}' está reservado y no puede usarse como nombre de variable", ptok)
            self.declare(n, t, False, ptok)
        self.param_prologue(params)
        self.live.block(f["body"], set())
        self.movable = frozenset()
        self.trail, self.outer_log = [], []
        self.res_lets = [(self.scopes[0][n], n, ptok, True) for n, t, ptok in params
                         if self.io and isinstance(t, tuple) and t[0] == "Result"]   # (r2) parámetro Result sin leer
        self.block(f["body"])
        self.check_res_lets()
        if ret is not None:
            if not self.terminates(f["body"]):
                self.err("K061", f"'{f['name']}' no devuelve {tstr(ret)} en todos los caminos", f["tok"],
                         "asegúrate de que cada rama termina con return")
            self.emit("__builtin_unreachable();")
        if self.fn["selftail"]:
            # m2 (arreglo 4): la recursión de cola a sí misma es un bucle. El cuerpo va en un bloque tras la
            # etiqueta k_top; 'goto k_top' sale del bloque y gcc ejecuta el cleanup de todas las variables y
            # temporales del cuerpo (también el v_xs del prólogo de los parámetros List/Map). Los parámetros
            # prestados con referencias (Text, struct, Maybe…) se guardan con +1 en k_hold_* (fuera del bloque).
            pre = [f"    {self.ctype(t)} k_hold_{n} KCLEAN(k_relp_{self.mangle(t)}) = (({self.ctype(t)}){{0}});"
                   for n, t, _ in params if self.managed(t) and not owned_type(t)]
            self.out[1:1] = pre + ["  k_top: ;", "    {"]
            self.out.append("    }")
        self.out.append("}")
        return sig + ";", "\n".join(self.out)

    def gen(self):
        protos, bodies = [], []
        for f in self.fns.values():
            if not f["tvars"]:
                p, b = self.gen_fn(f, {}, f"f_{f['name']}")
                protos.append(p)
                bodies.append(b)
        for f in self.fns.values():
            if f["tvars"]:
                # comprobación paramétrica: el cuerpo se comprueba una vez con T opaco (solo se puede guardar,
                # pasar, devolver e imprimir). Nada de esta pasada llega al C.
                snap = (dict(self.types), list(self.lambda_defs), list(self.env_defs), dict(self.adapters),
                        dict(self.extra), dict(self.instances), list(self.queue),
                        (self.uses_io, self.uses_parse, set(self.io_used), set(self.text_used)))
                self.dry, self.dry_fn = True, f["name"]
                self.gen_fn(f, {tv: opaque(tv) for tv in f["tvars"]}, f"f_{f['name']}")
                self.dry, self.dry_fn = False, None
                (self.types, self.lambda_defs, self.env_defs, self.adapters, self.extra, self.instances,
                 self.queue, (self.uses_io, self.uses_parse, self.io_used, self.text_used)) = snap
        # Nombres C de función: `f_<nombre>` es SOLO del usuario; los generados llevan otra letra o cifra tras la f: ft<N> (tests),
        # fi<N>_<nombre> (instancias), fl_<N> (lambdas), fa_<nombre C> (adaptadores). Ningún nombre escrito puede formar otro.
        for i, tf in enumerate(self.test_fns):
            p, b = self.gen_fn(tf, {}, f"ft{i}")
            protos.append(p)
            bodies.append(b)
        while self.queue:
            f, sub, cname, itok = self.queue.pop(0)
            self.check_templates(f, sub, itok)
            self.inst_ctx = (f["name"], sub, itok)
            p, b = self.gen_fn(f, sub, cname)
            self.inst_ctx = None
            protos.append(p)
            bodies.append(b)
        for p, b in self.lambda_defs:
            protos.append(p)
            bodies.append(b)
        for cname, ft in self.adapters.items():
            rc = "void" if ft[2] is None else self.ctype(ft[2])
            ps = "".join(f", {self.ctype(x)} a{i}" for i, x in enumerate(ft[1]))
            call = f"{cname}({', '.join('a' + str(i) for i in range(len(ft[1])))})"
            sig = f"static {rc} fa_{cname}(kobj *e{ps})"
            protos.append(sig + ";")
            bodies.append(f"{sig} {{ (void)e; {'' if ft[2] is None else 'return '}{call}; }}")
        for s in self.structs.values():
            self.need(("Struct", s["name"]))
        for e in self.enums.values():
            self.need(("Enum", e["name"]))
        extra = (PRELUDE_IO if self.uses_io else "") + (PRELUDE_PARSE if self.uses_parse else "") + (
            PRELUDE_FROM_CODE if self.uses_from_code else "") + self.text_prelude()
        tdefs = self.type_defs()
        if self.test_fns:
            extra += PRELUDE_TEST
        if self.io:
            extra += self.io_prelude()
        if self.test_mode == "run":
            ctxarg = f"({self.mangle(('Struct', 'Ctx'))}){{ .x_h = caps }}" if self.io else ""
            cases = "".join(f" case {i}: ft{i}({ctxarg if tf['params'] else ''}); break;" for i, tf in enumerate(self.test_fns))
            main_c = ("\n\nint main(int argc, char **argv) { k_init(); k_chan_init(); (void)argc; (void)argv; "
                      + ("int64_t caps = k_parse_args(argc, argv); (void)caps; " if self.io else "")
                      + 'const char *ti = getenv("TENAXO_TEST_INDEX"); int tn = ti ? atoi(ti) : -1; switch (tn) {'
                      + cases + " default: return 64; } return k_finish(); }\n")
        elif "main" not in self.fns:        # (H8 r1) solo `check` de un archivo de tests sin main: el C no se compila ni se ejecuta
            main_c = "\n\nint main(void) { return 0; }\n"
        elif self.io:
            call = f"f_main(({self.mangle(('Struct', 'Ctx'))}){{ .x_h = caps }})"
            main_c = ("\n\nint main(int argc, char **argv) { k_init(); int64_t caps = k_parse_args(argc, argv); "
                      + (f"return k_finish_code({call}); }}\n" if self.fns["main"]["ret"] else f"{call}; return k_finish(); }}\n"))
        else:
            main_c = ("\n\nint main(void) { k_init(); "
                      + ("return k_finish_code(f_main()); }\n" if self.fns["main"]["ret"] else "f_main(); return k_finish(); }\n"))
        # el nombre del archivo principal NUNCA pasa al C (la entrada 0 nunca se imprime: k_panic solo nombra módulos con índice > 0);
        # las rutas de los módulos son claves K026 y aun así van por el escapador único (c_name_lit -> c_lit si no son del alfabeto seguro)
        modfiles = ("#define K_MODFILES " + ", ".join(c_name_lit(f if i else "") for i, f in enumerate(self.files)) + "\n") if self.files else ""
        return (modfiles + (PRELUDE_TESTRUN if self.test_mode == "run" else PRELUDE) + tdefs + extra + "\n" + "\n".join(self.env_defs) + "\n" + "\n".join(protos)
                + "\n" + "\n\n".join(self.extra.values()) + "\n\n" + "\n\n".join(bodies) + main_c)

    def text_prelude(self):
        """C de la biblioteca de texto (H5b): solo las funciones usadas (y los tipos que necesitan)."""
        if not self.text_used:
            return ""
        helpers = {h for fn_ in self.text_used for h in TEXT_DEPS.get(fn_, ())}
        out = [TEXT_C["base"]] + [TEXT_C[h] for h in sorted(helpers)] + [TEXT_C[fn_] for fn_ in sorted(self.text_used)]
        text = "\n".join(out)
        for k_, v_ in {"LT": self.mangle(_LT), "LI": self.mangle(_LI), "MI": self.mangle(_MI)}.items():
            text = text.replace(f"@{k_}@", v_)
        return text

    def io_prelude(self):
        """C de la E/S con capacidades: análisis de las banderas del binario + las funciones usadas."""
        files = bool(self.io_used & {"read_file", "write_file"})
        out = [f"#define K_FILES {1 if files else 0}", PRELUDE_CAPS]
        if self.io_used & {"http_get", "http_post"}:
            out.append(PRELUDE_HTTP)
        names = {"RI": self.mangle(("Result", "Int")), "RT": self.mangle(("Result", "Text")), "RLT": self.mangle(("Result", _LT)),
                 "LT": self.mangle(_LT),
                 "RML": self.mangle(("Result", ("Maybe", "Text"))), "MT": self.mangle(("Maybe", "Text"))}
        if files:
            out.append(PRELUDE_FILES)
        for fn_, chunk in IO_C.items():
            if fn_ in self.io_used or (fn_ == "write" and "write_line" in self.io_used):
                out.append(chunk)
        text = "\n".join(out)
        for k_, v_ in names.items():
            text = text.replace(f"@{k_}@", v_)
        return text

    def check_templates(self, f, sub, tok):
        """m1/N3: cada tipo del cuerpo que depende de los parámetros de tipo (plantilla de la pasada paramétrica,
        con T = 1 parte) puede crecer al sustituir como mucho 24 niveles y 256 partes. Lo escrito en el código
        no tiene más límite que fuera de una genérica (p. ej. List con 25 niveles alrededor de un T compila
        con T = Int, igual que sin genérica); fn(T × 250) -> T con un T de 52 partes, no."""
        w = self.written.get(f["name"])
        if not w:
            return
        for tt in w["dep"]:
            dw, nw = type_measure(tt, WRITTEN_CAP)
            d, n = type_measure(subst(tt, sub), nw + MAX_TYPE_SIZE)
            if d > dw + MAX_TYPE_DEPTH or n > nw + MAX_TYPE_SIZE:
                self.err("K072", f"tipo demasiado grande dentro de la función genérica '{f['name']}': con los tipos "
                         f"deducidos, {tstr(tt)} crece más de {MAX_TYPE_DEPTH} niveles o {MAX_TYPE_SIZE} partes", tok)

    def type_defs(self):
        # los helpers pueden registrar tipos nuevos (p. ej. Map -> List): se repite hasta que no cambie
        while True:
            n0 = len(self.types)
            for m in list(self.types):
                self.helpers(m, self.types[m])
            if len(self.types) == n0:
                break
        order, state = [], {}

        def deps(t):   # dependencias por valor (los demás tipos solo guardan punteros)
            if t[0] == "Struct":
                return [ft for _, ft, _ in self.structs[t[1]]["fields"]]
            if t[0] in ("Maybe", "Result"):
                return [t[1]]
            return []

        def visit(m):
            if state.get(m):
                return
            state[m] = 1
            for d in deps(self.types[m]):
                if not isinstance(d, str):
                    visit(self.mangle(d))
            order.append(m)
        for m in sorted(self.types):
            visit(m)
        out = []
        for m in order:
            out.append(f"typedef struct {m} {m};")
            if self.types[m][0] == "List":
                out.append(f"struct {m}_buf;")
            if self.types[m][0] == "Map":
                out.append(f"struct {m}_buf;")
        for m in order:
            t = self.types[m]
            k = t[0]
            if k == "Struct":
                fields = " ".join(f"{self.ctype(ft)} x_{fn_};" for fn_, ft, _ in self.structs[t[1]]["fields"])
                out.append(f"struct {m} {{ {fields} }};")
            elif k == "List":
                out.append(f"struct {m} {{ struct {m}_buf *b; int64_t len; }};")
            elif k == "Maybe":
                out.append(f"struct {m} {{ bool has; {self.ctype(t[1])} v; }};")
            elif k == "Result":
                out.append(f"struct {m} {{ bool ok; {self.ctype(t[1])} v; ktext err; }};")
            elif k == "Enum":
                out.append(f"struct {m} {{ int64_t tag; kobj *o; }};")
            elif k == "Map":
                out.append(f"struct {m} {{ struct {m}_buf *b; }};")
            elif k == "Fn":
                rc = "void" if t[2] is None else self.ctype(t[2])
                ps = "".join(f", {self.ctype(x)}" for x in t[1])
                out.append(f"struct {m} {{ {rc} (*fn)(kobj *{ps}); kobj *env; }};")
        for m in order:
            t = self.types[m]
            if t[0] == "List":
                out.append(f"struct {m}_buf {{ kobj h; int64_t used, cap; {self.ctype(t[1])} data[]; }};")
            elif t[0] == "Map":
                out.append(f"typedef struct {{ {self.ctype(t[1])} k; {self.ctype(t[2])} v; uint64_t h; int64_t live; }} {m}_ent;")
                out.append(f"struct {m}_buf {{ kobj h; int64_t n, used, cap; {m}_ent *e; int64_t *idx; }};")
            elif t[0] == "Enum":
                for i, (vn, vts, _) in enumerate(self.enums[t[1]]["variants"]):
                    if vts:
                        fs = " ".join(f"{self.ctype(vt)} a{j};" for j, vt in enumerate(vts))
                        out.append(f"struct {m}_v{i} {{ kobj h; {fs} }};")
        for m in order:   # prototipos: los tipos pueden referirse entre sí (struct A { xs: List[A] })
            if self.managed(self.types[m]):
                out.append(f"static inline {m} k_ret_{m}({m} x); static inline void k_rel_{m}({m} x);"
                           f" static inline void k_relp_{m}(const {m} *x) {{ k_rel_{m}(*x); }}")
        for m in order:
            out.append(f"static void k_fmt_{m}(kbuf *b, {m} x);")
            out.append(f"static void k_fmtv_{m}(kbuf *b, {m} x) {{ kb_lit(b, \"'\"); k_fmt_{m}(b, x); kb_lit(b, \"'\"); }}")
        for m in order:
            if self.managed(self.types[m]):
                out.append(self.rc_helpers(m, self.types[m]))
        for m in order:   # los Map usan las funciones de List: van al final
            if self.types[m][0] != "Map":
                out.append(self.helpers(m, self.types[m]))
        for m in order:
            if self.types[m][0] == "Map":
                out.append(self.helpers(m, self.types[m]))
        return "\n".join(out) + "\n"

    def enum_helpers(self, m, t):
        out, cases = [], []
        for i, (vn, vts, _) in enumerate(self.enums[t[1]]["variants"]):
            if not vts:
                cases.append(f'case {i}: kb_lit(b, {c_name_lit(PLAIN.get(vn, vn))}); break;')
                continue
            st = f"struct {m}_v{i}"
            rels = " ".join(self.release(vt, f"v->a{j}") for j, vt in enumerate(vts) if self.managed(vt))
            drop = "NULL"
            if rels:
                drop = f"k_drop_{m}_v{i}"
                out.append(f"static void {drop}(kobj *o) {{ {st} *v = ({st} *)o; {rels} }}")
            ps = ", ".join(f"{self.ctype(vt)} a{j}" for j, vt in enumerate(vts))
            sets = " ".join(f"o->a{j} = a{j};" for j in range(len(vts)))        # cada valor llega con su referencia (+1)
            out.append(f"static {m} {m}_mk{i}({ps}) {{ {st} *o = k_alloc_obj(sizeof({st}), 0, 0, {drop}); {sets}"
                       f" return ({m}){{ {i}, &o->h }}; }}")
            fs = ' kb_lit(b, ", "); '.join(self.fmt(vt, "b", f"(({st} *)x.o)->a{j}") + ";" for j, vt in enumerate(vts))
            cases.append(f'case {i}: kb_lit(b, {c_name_lit(PLAIN.get(vn, vn) + "(")}); {fs} kb_lit(b, ")"); break;')
        out.append(f"static void k_fmt_{m}(kbuf *b, {m} x) {{ switch (x.tag) {{ {' '.join(cases)} default: break; }} }}")
        return "\n".join(out)

    def map_helpers(self, m, t):
        K, V = t[1], t[2]
        kc, vc = self.ctype(K), self.ctype(V)
        lk, lv, mv = self.ctype(("List", K)), self.ctype(("List", V)), self.ctype(("Maybe", V))
        h = "k_hash_Int" if K == "Int" else "k_hash_Text"
        eq = "(b->e[k_sz(j)].k == k)" if K == "Int" else "kt_eq(b->e[k_sz(j)].k, k)"
        rk, rv = (lambda c: self.retain(K, c)), (lambda c: self.retain(V, c))
        lk_, lv_ = (lambda c: self.release(K, c)), (lambda c: self.release(V, c))
        return f"""static void k_drop_{m}(kobj *o) {{
    struct {m}_buf *b = (struct {m}_buf *)o;
    for (int64_t i = 0; i < b->used; i++) if (b->e[k_sz(i)].live) {{ {lk_("b->e[k_sz(i)].k")} {lv_("b->e[k_sz(i)].v")} }}
}}
static struct {m}_buf *{m}_new(int64_t want) {{
    int64_t cap = 8;
    while (cap < want) {{ if (cap > INT64_MAX / 8) k_panic(0, "Map demasiado grande"); cap *= 2; }}
    size_t hs = (sizeof(struct {m}_buf) + 15) & ~(size_t)15;
    struct {m}_buf *b = k_alloc_obj(hs, sizeof({m}_ent) + 2 * sizeof(int64_t), cap, k_drop_{m});
    b->n = b->used = 0; b->cap = cap;
    b->e = ({m}_ent *)(void *)((char *)b + hs);
    b->idx = (int64_t *)(void *)(b->e + cap);
    memset(b->idx, 0xff, k_sz(2 * cap) * sizeof(int64_t));
    return b;
}}
static int64_t {m}_find(const struct {m}_buf *b, {kc} k, uint64_t h) {{
    if (!b) return -1;
    uint64_t mask = (uint64_t)(2 * b->cap) - 1;
    for (uint64_t i = h & mask;; i = (i + 1) & mask) {{
        int64_t j = b->idx[i];
        if (j < 0) return -1;
        if (b->e[k_sz(j)].live && b->e[k_sz(j)].h == h && {eq}) return j;
    }}
}}
static void {m}_link(struct {m}_buf *b, int64_t j) {{
    uint64_t mask = (uint64_t)(2 * b->cap) - 1, i = b->e[k_sz(j)].h & mask;
    while (b->idx[i] >= 0) i = (i + 1) & mask;
    b->idx[i] = j;
}}
/* copia compacta (+1) con sitio para 'extra' entradas más; move: las entradas se mueven sin referencias nuevas */
static struct {m}_buf *{m}_copy(struct {m}_buf *src, int64_t extra, bool move) {{
    int64_t n = src ? src->n : 0, need;
    if (__builtin_add_overflow(n, extra, &need)) k_panic(0, "Map demasiado grande");
    struct {m}_buf *nb = {m}_new(need);
    if (src) for (int64_t i = 0; i < src->used; i++) if (src->e[k_sz(i)].live) {{
        {m}_ent x = src->e[k_sz(i)];
        if (!move) {{ {rk("x.k")}; {rv("x.v")}; }}
        nb->e[k_sz(nb->used)] = x; {m}_link(nb, nb->used); nb->used++; nb->n++;
    }}
    return nb;
}}
/* inserta o reemplaza en b (dueño único, con sitio para una entrada nueva). k y v llegan con su referencia (+1) */
static void {m}_put_in(struct {m}_buf *b, {kc} k, {vc} v) {{
    uint64_t h = {h}(k);
    int64_t j = {m}_find(b, k, h);
    if (j >= 0) {{ {vc} old = b->e[k_sz(j)].v; b->e[k_sz(j)].v = v; {lv_("old")} (void)old; {lk_("k")} return; }}
    j = b->used++;
    b->e[k_sz(j)].k = k; b->e[k_sz(j)].v = v; b->e[k_sz(j)].h = h; b->e[k_sz(j)].live = 1; b->n++;
    {m}_link(b, j);
}}
static {m} {m}_put({m} m, {kc} k, {vc} v) {{
    struct {m}_buf *nb = {m}_copy(m.b, 1, false);
    {m}_put_in(nb, k, v);
    return ({m}){{ nb }};
}}
/* m = put(m, k, v) con m dueño único: en el sitio (crece x2 moviendo las entradas cuando se llena) */
static {m} {m}_put_own({m} m, {kc} k, {vc} v) {{
    if (!m.b) return {m}_put(m, k, v);
    /* v ya trae su referencia: si v (aunque sea un struct) alcanza m.b, rc es >= 2 y se copia */
    if (m.b->h.rc != 1) {{ {m} r = {m}_put(m, k, v); k_dec(&m.b->h); return r; }}
    if (m.b->used == m.b->cap && {m}_find(m.b, k, {h}(k)) < 0) {{
        struct {m}_buf *nb = {m}_copy(m.b, m.b->n + 1, true);
        m.b->used = 0; m.b->n = 0; k_dec(&m.b->h); m.b = nb;
    }}
    {m}_put_in(m.b, k, v);
    return m;
}}
static void {m}_del_in(struct {m}_buf *b, int64_t j) {{
    b->e[k_sz(j)].live = 0; b->n--; {lk_("b->e[k_sz(j)].k")} {lv_("b->e[k_sz(j)].v")}
}}
static {m} {m}_remove({m} m, {kc} k) {{
    if ({m}_find(m.b, k, {h}(k)) < 0) return k_ret_{m}(m);
    struct {m}_buf *nb = {m}_copy(m.b, 0, false);
    {m}_del_in(nb, {m}_find(nb, k, {h}(k)));
    return ({m}){{ nb }};
}}
static {m} {m}_remove_own({m} m, {kc} k) {{
    if (!m.b) return m;
    if (m.b->h.rc != 1) {{ {m} r = {m}_remove(m, k); k_dec(&m.b->h); return r; }}
    int64_t j = {m}_find(m.b, k, {h}(k));
    if (j >= 0) {m}_del_in(m.b, j);
    return m;
}}
static {mv} {m}_get({m} m, {kc} k) {{
    int64_t j = {m}_find(m.b, k, {h}(k));
    if (j < 0) return ({mv}){{ .has = false }};
    return ({mv}){{ .has = true, .v = m.b->e[k_sz(j)].v }};
}}
static bool {m}_has({m} m, {kc} k) {{ return {m}_find(m.b, k, {h}(k)) >= 0; }}
static {lk} {m}_keys({m} m) {{
    {lk} r = {lk}_grow(({lk}){{0}}, m.b ? m.b->n : 0);
    if (m.b) for (int64_t i = 0; i < m.b->used; i++) if (m.b->e[k_sz(i)].live) {{ r.b->data[k_sz(r.len++)] = {rk("m.b->e[k_sz(i)].k")}; r.b->used = r.len; }}
    return r;
}}
static {lv} {m}_values({m} m) {{
    {lv} r = {lv}_grow(({lv}){{0}}, m.b ? m.b->n : 0);
    if (m.b) for (int64_t i = 0; i < m.b->used; i++) if (m.b->e[k_sz(i)].live) {{ r.b->data[k_sz(r.len++)] = {rv("m.b->e[k_sz(i)].v")}; r.b->used = r.len; }}
    return r;
}}
static void k_fmt_{m}(kbuf *b, {m} x) {{
    kb_lit(b, "{{");
    bool first = true;
    if (x.b) for (int64_t i = 0; i < x.b->used; i++) if (x.b->e[k_sz(i)].live) {{
        if (!first) kb_lit(b, ", ");
        first = false;
        {self.fmt(K, "b", "x.b->e[k_sz(i)].k")}; kb_lit(b, ": "); {self.fmt(V, "b", "x.b->e[k_sz(i)].v")};
    }}
    kb_lit(b, "}}");
}}"""

    def rc_helpers(self, m, t):
        """k_ret_T (retain: +1 a cada referencia que contiene el valor) y k_rel_T (release)."""
        k = t[0]
        if k == "List":
            return (f"static inline {m} k_ret_{m}({m} x) {{ if (x.b) k_inc(&x.b->h); return x; }}\n"
                    f"static inline void k_rel_{m}({m} x) {{ if (x.b) k_dec(&x.b->h); }}")
        if k == "Maybe":
            return (f"static inline {m} k_ret_{m}({m} x) {{ if (x.has) {self.retain(t[1], 'x.v')}; return x; }}\n"
                    f"static inline void k_rel_{m}({m} x) {{ if (x.has) {{ {self.release(t[1], 'x.v')} }} }}")
        if k == "Result":
            return (f"static inline {m} k_ret_{m}({m} x) {{ if (x.ok) {{ {self.retain(t[1], 'x.v')}; }} else k_ret_Text(x.err); return x; }}\n"
                    f"static inline void k_rel_{m}({m} x) {{ if (x.ok) {{ {self.release(t[1], 'x.v')} }} else k_rel_Text(x.err); }}")
        if k == "Struct":
            fs = [(fn_, ft) for fn_, ft, _ in self.structs[t[1]]["fields"] if self.managed(ft)]
            r = " ".join(f"{self.retain(ft, 'x.x_' + fn_)};" for fn_, ft in fs)
            d = " ".join(self.release(ft, "x.x_" + fn_) for fn_, ft in fs)
            return (f"static inline {m} k_ret_{m}({m} x) {{ {r} return x; }}\n"
                    f"static inline void k_rel_{m}({m} x) {{ {d} }}")
        if k == "Enum":
            return (f"static inline {m} k_ret_{m}({m} x) {{ if (x.o) k_inc(x.o); return x; }}\n"
                    f"static inline void k_rel_{m}({m} x) {{ if (x.o) k_dec(x.o); }}")
        if k == "Map":
            return (f"static inline {m} k_ret_{m}({m} x) {{ if (x.b) k_inc(&x.b->h); return x; }}\n"
                    f"static inline void k_rel_{m}({m} x) {{ if (x.b) k_dec(&x.b->h); }}")
        if k == "Fn":
            return (f"static inline {m} k_ret_{m}({m} x) {{ if (x.env) k_inc(x.env); return x; }}\n"
                    f"static inline void k_rel_{m}({m} x) {{ if (x.env) k_dec(x.env); }}")
        raise AssertionError(k)

    def helpers(self, m, t):
        if t[0] == "Fn":
            # pure fn y fn comparten representación C: se imprime la forma sin 'pure', a cualquier profundidad (si no, el texto de
            # `fn(pure fn(Int) -> Int)` dependería de cuál de las dos formas apareció antes en el programa)
            return f"static void k_fmt_{m}(kbuf *b, {m} x) {{ (void)x; kb_lit(b, {c_name_lit(re.sub(r'[A-Za-z_][A-Za-z0-9_]*', lambda mo: PLAIN.get(mo.group(0), mo.group(0)), tstr(no_pure(t))))}); }}"
        if t[0] == "Var":
            return ""
        if t[0] == "Enum":
            return self.enum_helpers(m, t)
        if t[0] == "Map":
            return self.map_helpers(m, t)
        if t[0] == "List":
            e = self.ctype(t[1])
            mm = self.mangle(("Maybe", t[1]))
            et = t[1]
            drop = "NULL"
            pre = ""
            if self.managed(et):
                drop = f"k_drop_{m}"
                pre = (f"static void k_drop_{m}(kobj *o) {{ struct {m}_buf *b = (struct {m}_buf *)o;"
                       f" for (int64_t i = 0; i < b->used; i++) {self.release(et, 'b->data[k_sz(i)]')} }}\n")
            share = "0" if self.list_may_cycle(t) else "1"
            return pre + f"""/* {m}_grow: búfer nuevo (+1) con copia (y referencia) de los xs.len primeros elementos */
static {m} {m}_grow({m} xs, int64_t extra) {{
    int64_t need, cap = xs.len < 4 ? 4 : xs.len;
    if (__builtin_add_overflow(xs.len, extra, &need)) k_panic(0, "lista demasiado grande");
    while (cap < need) {{ if (__builtin_mul_overflow(cap, (int64_t)2, &cap)) k_panic(0, "lista demasiado grande"); }}
    struct {m}_buf *nb = k_alloc_obj(sizeof(struct {m}_buf), sizeof({e}), cap, {drop});
    nb->cap = cap; nb->used = xs.len;
    for (int64_t i = 0; i < xs.len; i++) nb->data[k_sz(i)] = {self.retain(et, "xs.b->data[k_sz(i)]")};
    return ({m}){{nb, xs.len}};
}}
static {m} {m}_from(const {e} *v, int64_t n) {{
    {m} r = {m}_grow(({m}){{0}}, n);
    for (int64_t i = 0; i < n; i++) r.b->data[k_sz(i)] = v[k_sz(i)];      /* cada elemento llega con su referencia (+1) */
    r.b->used = n; r.len = n; return r;
}}
/* En push, push_own, set y set_own, v llega con su referencia (+1).
   push(xs, v) sin ceder xs: comparte el prefijo del búfer solo si el tipo del elemento no puede alcanzar
   este tipo de lista (sin ciclo posible, SPEC §5.4); si puede, siempre copia. */
static {m} {m}_push({m} xs, {e} v) {{
    if ({share} && xs.b && xs.b->used == xs.len && xs.len < xs.b->cap) k_inc(&xs.b->h); else xs = {m}_grow(xs, 1);
    xs.b->data[k_sz(xs.len)] = v; xs.b->used = xs.len + 1; xs.len++; return xs;
}}
/* xs = push(xs, v) con xs cedido: en el sitio solo si xs es dueño único (rc == 1). Si v contuviera el búfer,
   rc sería >= 2 (la variable + la referencia contada desde v), así que no puede formarse un ciclo. */
static {m} {m}_push_own({m} xs, {e} v) {{
    /* v ya trae su referencia: si alcanza xs.b (también vía un struct/Maybe), rc >= 2 y se copia */
    if (xs.b && xs.b->h.rc == 1) {{
        for (int64_t i = xs.len; i < xs.b->used; i++) {{ {self.release(et, "xs.b->data[k_sz(i)]")} }}
        xs.b->used = xs.len;
        if (xs.len < xs.b->cap) {{ xs.b->data[k_sz(xs.len)] = v; xs.b->used = xs.len + 1; xs.len++; return xs; }}
    }}
    {m} r = {m}_grow(xs, 1); if (xs.b) k_dec(&xs.b->h);
    r.b->data[k_sz(r.len)] = v; r.b->used = r.len + 1; r.len++; return r;
}}
static {e} {m}_at({m} xs, int64_t i, int line) {{
    if (i < 0 || i >= xs.len) k_panic_index(line, i, xs.len, false);
    return xs.b->data[k_sz(i)];
}}
static {mm} {m}_get({m} xs, int64_t i) {{
    if (i < 0 || i >= xs.len) return ({mm}){{.has = false}};
    return ({mm}){{.has = true, .v = xs.b->data[k_sz(i)]}};
}}
static {m} {m}_set({m} xs, int64_t i, {e} v, int line) {{
    if (i < 0 || i >= xs.len) k_panic_index(line, i, xs.len, true);
    {m} r = {m}_grow(xs, 0); {e} old = r.b->data[k_sz(i)]; r.b->data[k_sz(i)] = v; {self.release(et, "old")} (void)old; return r;
}}
/* xs = set(xs, i, v) con xs dueño único: se modifica en el sitio (nadie más puede ver el cambio) */
static {m} {m}_set_own({m} xs, int64_t i, {e} v, int line) {{
    if (i < 0 || i >= xs.len) k_panic_index(line, i, xs.len, true);
    if (xs.b->h.rc != 1) {{
        {m} r = {m}_grow(xs, 0); {e} old = r.b->data[k_sz(i)]; r.b->data[k_sz(i)] = v; {self.release(et, "old")} (void)old;
        k_dec(&xs.b->h); return r;
    }}
    {e} old = xs.b->data[k_sz(i)]; xs.b->data[k_sz(i)] = v; {self.release(et, "old")} (void)old; return xs;
}}
static void k_fmt_{m}(kbuf *b, {m} x) {{
    kb_lit(b, "[");
    for (int64_t i = 0; i < x.len; i++) {{
        if (i) kb_lit(b, ", ");
        {self.fmt(t[1], "b", "x.b->data[k_sz(i)]")};
    }}
    kb_lit(b, "]");
}}"""
        if t[0] == "Maybe":
            return f"""static void k_fmt_{m}(kbuf *b, {m} x) {{
    if (!x.has) {{ kb_lit(b, "None"); return; }}
    kb_lit(b, "Some("); {self.fmt(t[1], "b", "x.v")}; kb_lit(b, ")");
}}"""
        if t[0] == "Result":
            return f"""static void k_fmt_{m}(kbuf *b, {m} x) {{
    if (!x.ok) {{ kb_lit(b, "Err("); kb_quote(b, x.err); kb_lit(b, ")"); return; }}
    kb_lit(b, "Ok("); {self.fmt(t[1], "b", "x.v")}; kb_lit(b, ")");
}}"""
        parts = []
        for i, (fn_, ft, _) in enumerate(self.structs[t[1]]["fields"]):
            parts.append(f'kb_lit(b, {c_name_lit(("," + chr(32) if i else "") + fn_ + ": ")}); {self.fmt(ft, "b", "x.x_" + fn_)};')
        return f"""static void k_fmt_{m}(kbuf *b, {m} x) {{
    kb_lit(b, {c_name_lit(PLAIN.get(t[1], t[1]) + "{")}); {' '.join(parts)} kb_lit(b, "}}");
}}"""


