#!/usr/bin/env -S python3 -I -S
"""Tenaxo v0.4.0 (H1-H8, v0.4) - compilador de Tenaxo a C (binario nativo endurecido).

Uso:
  tenaxo.py run   archivo.tnax [--allow CAP]... [-- ARG...]   compila y ejecuta (CAP: read, write, stderr, args, clock,
                                       net, net:HOST, read:DIR, write:DIR; ARG... son los argumentos del programa, solo visibles con --allow args)
  tenaxo.py build archivo.tnax [-o x]    compila a binario nativo
  tenaxo.py check archivo.tnax [--json]  solo comprueba (humanos o IAs)
  tenaxo.py c     archivo.tnax           muestra el C generado
  tenaxo.py fmt   archivo.tnax [--check] [--write]   formatea (stdout; --check: código 1 si cambiaría; --write: atómico)
  tenaxo.py test  archivo.tnax [--allow CAP]... [--filter=TEXTO] [--jobs=N]   ejecuta los `test fn` (un proceso por test; N a la vez)
  tenaxo.py check|test DIR/lib/m.tnax --root DIR   el archivo es un módulo del proyecto DIR: sus `import` se buscan desde DIR
Opciones: --sanitize (ASan+UBSan, para pruebas), --mem-limit=MB (16..1024, por defecto 1024; solo run, build y test),
          --debug (con run, build y test: muestra la salida de gcc si falla el C generado y los avisos de gcc que no son error), --json (todos los subcomandos),
          --fast (run, build y test: compila sin optimizar, para ir más rápido mientras se desarrolla),
          --wasm (build: WebAssembly WASI con clang, p. ej. node, wasmtime o el navegador; sin `use io` todavía)
Entorno: TENAXO_CC=gcc|clang (compilador de C; gcc por defecto), TENAXO_NO_CACHE=1 (no usar la caché de binarios de ~/.cache/tenaxo)
Códigos de salida: 0 bien; 1 error de compilación o test fallido; 2 uso incorrecto; 3 fallo interno de Tenaxo; 69 falta algo en el equipo (K903: gcc,
          carpeta temporal); 70 error de ejecución; 74 no se pudo escribir la salida; 75 programa muerto por una señal; 128+N señal N a tenaxo.py. SPEC §6.
"""
import _signal, posix, sys


def _early(sig, _frame):
    """(m6 de la auditoría global r2) Señal mientras aún se cargan los módulos: no hay hijos ni temporales, se sale sin más."""
    try:
        posix.write(2, f"tenaxo: interrumpido por la señal {sig}\n".encode())
    except OSError:
        pass
    posix._exit(128 + sig)


if __name__ == "__main__":      # lo primero que se ejecuta: ni una importación antes (cada una es una ocasión para un KeyboardInterrupt)
    for _s in (_signal.SIGINT, _signal.SIGTERM, _signal.SIGHUP, _signal.SIGQUIT):
        if _signal.getsignal(_s) != _signal.SIG_IGN:        # (nohup: una señal ignorada se sigue ignorando)
            _signal.signal(_s, _early)


def _std_only():
    """(r5) Solo se importa de la biblioteca estándar: ni de la carpeta de tenaxo.py, ni de PYTHONPATH (una entrada vacía o relativa es la
    carpeta actual: un `json.py` del proyecto se ejecutaría al compilarlo), ni un .pyc de PYTHONPYCACHEPREFIX. `./tenaxo.py` ya arranca con
    -I -S; con `python3 tenaxo.py`, lo que Python carga antes de esta línea no está en manos de Tenaxo (SPEC §5.5)."""
    ver = "python%d.%d" % sys.version_info[:2]
    dirs = [f"{p}/{lib}" for p in (sys.base_prefix, sys.base_exec_prefix) for lib in (sys.platlibdir, "lib")]
    std = {f"{d}/{x}" for d in dirs for x in (ver, ver + "/lib-dynload", "python%d%d.zip" % sys.version_info[:2])}
    own = getattr(sys, "_stdlib_dir", None)     # (una instalación con otra disposición)
    if own:
        std |= {own, own + "/lib-dynload"}
    sys.pycache_prefix = None
    keep = [p for p in sys.path if p in std]
    if not any(not p.endswith((".zip", "/lib-dynload")) for p in keep):
        posix.write(2, "tenaxo: no se encuentra la biblioteca estándar de Python (¿PYTHONHOME?); usa ./tenaxo.py o python3 -I tenaxo.py\n".encode())
        posix._exit(69)
    sys.path[:] = keep


if __name__ == "__main__":      # antes de la primera importación que no es interna del intérprete
    _std_only()

import json, os, re, subprocess, tempfile

VERSION = "0.4.0"
DEC_SCALE = 10 ** 12
DEC_DIGITS = 12
INT_MAX = 2 ** 63 - 1
INT_MIN = -2 ** 63
DEC_RAW_MAX = 2 ** 127 - 1
MAX_SOURCE_BYTES = 1_000_000
# Límite del parser: cuenta bloques Y niveles de expresión (la recursión real del parser).
# La SPEC garantiza bloques anidados hasta 120; cada programa legal añade niveles de expresión
# encima (condiciones, argumentos), así que el límite del parser es bloques(120) + margen de expresión.
MAX_DEPTH = 260
MAX_BLOCKS = 120
MAX_CHAIN = 500
MAX_AST_DEPTH = 1500
MAX_TOKENS = 120_000
RESERVED = {"None", "Some", "Ok", "Err", "print", "read_line", "text", "dec", "int", "len", "get",
            "push", "set", "parse_int", "parse_dec", "round", "main"}


class TenaxoError(Exception):
    def __init__(self, code, msg, line, col, hint=""):
        super().__init__(msg)
        self.code, self.msg, self.line, self.col, self.hint = code, msg, line, col, hint


# ---------------------------------------------------------------- lexer
KEYWORDS = {"fn", "pure", "struct", "enum", "let", "var", "if", "else", "while", "for", "in",
            "return", "match", "true", "false", "and", "or", "not"}
TOKEN_RE = re.compile(r"""
 (?P<ws>[ \t\r]+)
|(?P<comment>//[^\n]*)
|(?P<nl>\n)
|(?P<dec>[0-9][0-9_]*\.[0-9][0-9_]*)
|(?P<int>[0-9][0-9_]*)
|(?P<name>[A-Za-z_][A-Za-z0-9_]*)
|(?P<op>->|=>|\.\.|==|!=|<=|>=|[+\-*/%<>=(){}\[\],:.?])
""", re.X)
ESCAPES = {"n": 10, "t": 9, "\\": 92, '"': 34, "r": 13, "0": 0}


class Tok:
    __slots__ = ("kind", "val", "line", "col", "parts")

    def __init__(self, kind, val, line, col, parts=None):
        self.kind, self.val, self.line, self.col = kind, val, line, col
        self.parts = parts      # solo en textos con interpolación: [("lit", crudo) | ("expr", [Tok...])]


def decode_string(tok):
    return decode_raw(tok.val[1:-1], tok)


def decode_raw(raw, tok):
    out = bytearray()
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\":
            nxt = raw[i + 1]
            if nxt not in ESCAPES:
                raise TenaxoError("K014", f"escape de texto no válido '\\{nxt}'", tok.line, tok.col,
                                "escapes permitidos: \\n \\t \\r \\0 \\\\ \\\" y \\(expresión) para interpolar")
            out.append(ESCAPES[nxt])
            i += 2
        else:
            out += ch.encode("utf-8")
            i += 1
    return bytes(out)


MAX_INTERP_DEPTH = 32   # textos con interpolación anidados unos dentro de otros ("\\(f("\\(...)"))")


def lex(src, base=0, comments=None):
    """base (H7): índice de módulo << 24; se suma a los números de línea de todas las piezas (y de sus errores), de modo que
    una línea codifica (módulo, línea) en un solo entero; el módulo principal usa base 0 y no cambia nada."""
    cnt = [0, comments]      # cnt[1]: (H8, fmt) lista donde se recogen los comentarios (línea, columna, texto, ¿solo en su línea?)
    toks, _, _, _ = _lex_run(src, 0, 1 + base, 0, 0, cnt)
    if cnt[0] > MAX_TOKENS:
        raise TenaxoError("K024", f"programa demasiado grande ({cnt[0]} piezas; máximo {MAX_TOKENS})", 1 + base, 1,
                        "divídelo en programas más pequeños")
    return toks


CHAR_HINTS = {"!": "la negación es `not x` y «distinto» es `!=`", "&": "el «y» lógico es `and` (no `&&`)", "|": "el «o» lógico es `or` (no `||`)",
              ";": "Tenaxo no usa `;`: una instrucción por línea", "'": "los textos van entre comillas dobles: \"así\"",
              "#": "los comentarios empiezan con `//`", "~": "Tenaxo no tiene operadores de bits", "^": "Tenaxo no tiene operadores de bits",
              "\\": "la barra invertida solo vale dentro de un texto entre comillas", "`": "los textos van entre comillas dobles: \"así\"",
              "@": "Tenaxo no usa `@`", "$": "Tenaxo no usa `$`"}


def _lex_string(src, pos, line, lstart, depth, cnt):
    """Lee el texto que empieza en src[pos] == '"'. Devuelve (Tok, pos_final, line, lstart). Un texto con
    \\(expr) lleva sus piezas en tok.parts; las expresiones se tokenizan aquí, una sola vez (coste lineal)."""
    col = pos - lstart + 1
    if depth > MAX_INTERP_DEPTH:
        raise TenaxoError("K016", f"textos con interpolación anidados a más de {MAX_INTERP_DEPTH} niveles", line, col,
                        "calcula el valor antes con let")
    unclosed = TenaxoError("K015", "texto sin cerrar (falta la comilla final en esta línea)", line, col)
    i, seg, parts, n = pos + 1, pos + 1, [], len(src)
    while True:
        if i >= n or src[i] == "\n":
            raise unclosed
        ch = src[i]
        if ch == '"':
            break
        if ch == "\\":
            if i + 1 >= n or src[i + 1] == "\n":
                raise unclosed
            if src[i + 1] == "(":
                parts.append(("lit", src[seg:i]))
                sub, i, _, _ = _lex_run(src, i + 2, line, lstart, depth + 1, cnt)
                if cnt[0] > MAX_TOKENS:     # se señala el texto que cruza el límite, no la línea 1
                    raise TenaxoError("K024", f"programa demasiado grande ({cnt[0]} piezas; máximo {MAX_TOKENS})", line, col,
                                    "divídelo en programas más pequeños")
                if i >= n or src[i] != ")":
                    raise TenaxoError("K015", "interpolación sin cerrar (falta el ')' en esta línea)", line, col)
                parts.append(("expr", sub))
                i += 1
                seg = i
                continue
            i += 2
            continue
        i += 1
    if not parts:
        return Tok("str", src[pos:i + 1], line, col), i + 1, line, lstart
    parts.append(("lit", src[seg:i]))
    return Tok("str", src[pos:i + 1], line, col, parts), i + 1, line, lstart


def _lex_run(src, pos, line, lstart, depth, cnt):
    """Tokeniza desde pos. depth == 0: hasta el final. depth > 0 (dentro de \\( ... )): se detiene en el ')'
    que cierra la interpolación (o en el fin de línea, que el llamador convierte en K015); devuelve ese ')' sin
    consumir, y la lista termina con un token 'eof'."""
    toks, paren = [], 0
    while pos < len(src):
        if depth:
            if src[pos] == "\n":
                break
            if src[pos] == ")" and paren == 0:
                break
        col = pos - lstart + 1
        if src[pos] == '"':
            tok, pos, line, lstart = _lex_string(src, pos, line, lstart, depth, cnt)
            toks.append(tok)
            continue
        m = TOKEN_RE.match(src, pos)
        if not m:
            ch = src[pos]
            raise TenaxoError("K001", f"carácter no válido {ch!r}", line, col,
                            CHAR_HINTS.get(ch, "Tenaxo solo acepta letras ASCII, números, operadores y texto entre comillas"))
        kind, val = m.lastgroup, m.group()
        if kind == "nl":
            toks.append(Tok("nl", "\n", line, col))
            line += 1
            lstart = m.end()
        elif kind == "name":
            toks.append(Tok("kw" if val in KEYWORDS else "name", val, line, col))
        elif kind == "comment":
            if depth == 0 and cnt[1] is not None:
                cnt[1].append((line, col, val.rstrip(" \t\r"), not toks or toks[-1].kind == "nl" or toks[-1].line != line))
        elif kind != "ws":
            toks.append(Tok(kind, val, line, col))
            if depth and kind == "op":
                paren += (val == "(") - (val == ")")
        pos = m.end()
    toks.append(Tok("eof", "", line, pos - lstart + 1))
    cnt[0] += len(toks)
    return toks, pos, line, lstart


# ---------------------------------------------------------------- parser
# Tipos en el AST: "Int" "Dec" "Bool" "Text" | ("List",T) ("Maybe",T) ("Result",T) | ("Struct",nombre)
PRIMS = {"Int", "Dec", "Bool", "Text"}
GENERICS = {"List", "Maybe", "Result"}
GENERICS2 = {"Map"}


def tstr(t):
    if t is None:
        return "nada"
    if isinstance(t, str):
        return t
    k = t[0]
    if k in ("Struct", "Enum", "Var"):
        return t[1]
    if k == "Map":
        return f"Map[{tstr(t[1])}, {tstr(t[2])}]"
    if k == "Fn":
        r = f" -> {tstr(t[2])}" if t[2] is not None else ""
        return f"{'pure ' if t[3] else ''}fn({', '.join(tstr(x) for x in t[1])}){r}"
    return f"{k}[{tstr(t[1])}]"


def c_lit(data):
    """EL escapador único de literales C (H7-fix1): bytes -> literal C entre comillas, TODOS los bytes en octal (`\\ooo`), de modo que
    comillas, barras, trígrafos (`??=`), saltos de línea, NUL, `%` y bytes no UTF-8 no pueden alterar el C. Todo texto que
    no sea un identificador del lexer y llegue al C pasa por aquí (textos del programa, K_MODFILES, nombres impresos)."""
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    return '"' + "".join(f"\\{b:03o}" for b in data) + '"'


def c_name_lit(name):
    """Literal C de un nombre que se imprime en tiempo de ejecución (variantes, structs, campos, tipos fn): legible si es
    solo identificador/puntuación de tipo; en cualquier otro caso, por `c_lit`."""
    if re.fullmatch(r"[A-Za-z0-9_ ,\[\](){}>.:/\-]*", name) and "??" not in name:
        return '"' + name + '"'
    return c_lit(name)


SUGGEST_MAX_LEN = 64        # (H8 r1 M3) no se comparan nombres de más de 64 caracteres (ni se sugieren)
SUGGEST_MAX_CELLS = 1500000     # tope de celdas de la DP por sugerencia (≈1 s en el peor caso): el coste del camino de error está acotado


def osa_distance(a, b, cap=4):
    """Distancia de edición (inserción, borrado, sustitución y trasposición de dos letras seguidas); cap+1 si pasa de cap.
    (H8 r1) Con banda de ancho 2*cap+1 y salida temprana: O(len * cap), no O(len²)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > cap:
        return cap + 1
    big = cap + 1
    # filas indexadas por j (0..lb); fuera de la banda |i-j| > cap vale `big`
    prev2 = None
    prev = [j if j <= cap else big for j in range(lb + 1)]
    for i in range(1, la + 1):
        cur = [big] * (lb + 1)
        if i <= cap:
            cur[0] = i
        lo, hi = max(1, i - cap), min(lb, i + cap)
        rowmin = cur[0] if i <= cap else big
        for j in range(lo, hi + 1):
            c = 0 if a[i - 1] == b[j - 1] else 1
            v = prev[j - 1] + c
            t = prev[j] + 1
            if t < v:
                v = t
            t = cur[j - 1] + 1
            if t < v:
                v = t
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                t = prev2[j - 2] + 1
                if t < v:
                    v = t
            if v > big:
                v = big
            cur[j] = v
            if v < rowmin:
                rowmin = v
        if rowmin > cap:
            return big
        prev2, prev = prev, cur
    return min(prev[lb], big)


FOREIGN = {"elif": "else if", "elseif": "else if", "else_if": "else if", "null": "None (un Maybe sin valor)", "nil": "None (un Maybe sin valor)",
           "NULL": "None (un Maybe sin valor)", "True": "true", "False": "false", "function": "fn", "def": "fn", "func": "fn", "fun": "fn",
           "const": "let", "mut": "var", "String": "Text", "string": "Text", "str": "Text", "float": "Dec", "double": "Dec", "Float": "Dec",
           "Double": "Dec", "integer": "Int", "Integer": "Int", "long": "Int", "boolean": "Bool", "Boolean": "Bool", "Number": "Int o Dec",
           "assert": "assert solo vale directamente dentro de un `test fn` (no dentro de una lambda)",
           "assert_eq": "assert_eq solo vale directamente dentro de un `test fn` (no dentro de una lambda)"}


def did_you_mean(word, cands):
    """Hasta dos nombres de `cands` a distancia de edición pequeña de `word` (sin distinguir mayúsculas). Nunca devuelve nombres
    internos de módulo (`__m`) ni el propio nombre."""
    w = word.lower()
    if len(word) > SUGGEST_MAX_LEN:
        return []
    limit = 1 if len(word) <= 4 else (2 if len(word) <= 8 else 3)
    scored = []
    left = SUGGEST_MAX_CELLS
    cost = max(1, len(word)) * (2 * limit + 1)
    # (H8 fix2 o1) orden FIJO (alfabético) y presupuesto por celdas (operaciones), nunca por reloj ni por el orden de un set:
    # con el mismo programa el resultado es idéntico en todas las ejecuciones (PYTHONHASHSEED incluido) aunque se agote el tope
    pool = sorted({c for c in cands if c and c != word and "__m" not in c and not c.startswith("__")
                   and len(c) <= SUGGEST_MAX_LEN and abs(len(c) - len(word)) <= limit},
                  key=lambda c: (abs(len(c) - len(word)), c))      # primero el mismo largo (lo más probable en una errata), luego alfabético
    for c in pool:
        left -= cost
        if left < 0:
            break
        d = osa_distance(w, c.lower(), limit)
        if d <= limit and (d < len(word) or d == 0):
            scored.append((d, c))
    scored.sort()
    return [c for _, c in scored[:2]]


def dym_hint(word, cands, base="", foreign=True):
    """Texto de ayuda con «¿quisiste decir …?» (y, si es un hábito de otro lenguaje, la forma de Tenaxo)."""
    parts = [base] if base else []
    if foreign and word in FOREIGN:
        parts.append(f"en Tenaxo: {FOREIGN[word]}" if not FOREIGN[word].startswith("assert") else FOREIGN[word])
    sug = did_you_mean(word, cands)
    if sug:
        parts.append("¿quisiste decir " + " o ".join(f"'{x}'" for x in sug) + "?")
    return ". ".join(parts)


def node(**kw):
    kids = kw.pop("kids", ())
    d = 1 + max((k["d"] for k in kids), default=0)
    if d > MAX_AST_DEPTH:
        tok = kw["tok"]
        raise TenaxoError("K016", f"expresión demasiado profunda (máximo {MAX_AST_DEPTH} niveles)", tok.line, tok.col,
                        "divídela en varias variables")
    kw["d"] = d
    return kw


def discards(name):
    """(r4) `_` como nombre de un patrón de match o de un `for` descarta el valor: no declara ninguna variable (ni tapa una llamada `_`).
    En let, var y parámetros `_` es un nombre como otro cualquiera. Única regla: la usan el parser, el análisis de vida y el generador."""
    return name == "_"


class Block(list):
    """Lista de instrucciones de un bloque `{ ... }` con las líneas de sus llaves (H8: las usa `tenaxo fmt` para ubicar comentarios)."""
    ol = cl = 0


class Parser:
    def __init__(self, toks, ctx=None, table=None, skeleton=False, fmt_aliases=None):
        self.t, self.i, self.depth = toks, 0, 0
        # (H8) fmt_aliases: nombres de módulo importados por este archivo. Modo `tenaxo fmt`: `alias.nombre` no se resuelve ni se
        # renombra (el nodo lleva el nombre tal como se escribió: "alias.nombre"), no se consulta ningún otro archivo.
        self.fmt = fmt_aliases is not None
        self.blockctx = False       # (fmt) dentro de la condición/sujeto de un if/while/match/for: `alias.T {}` es un bloque
        self.in_test = False        # (H8) dentro del cuerpo directo de un `test fn`: assert / assert_eq
        self.last_close = 0
        self.entered_blocks = 0
        # H7: ctx = ModCtx del módulo que se analiza (None: programa de un solo archivo, comportamiento de v0.2/H6)
        self.ctx = ctx
        # skeleton=True: pase «esqueleto» (H7-fix1): la MISMA gramática del nivel superior (`program()`), pero el cuerpo de
        # cada `fn` se salta contando llaves. De él sale la tabla de símbolos del módulo (SymTable); no hay otro escáner.
        self.skel = skeleton
        self.own = ctx.own if (ctx is not None and not skeleton) else {}   # nombre escrito -> nombre interno
        self.aliases = ctx.aliases if (ctx is not None and not skeleton) else {}   # alias de import -> Module
        if self.fmt and not skeleton:
            self.aliases = dict.fromkeys(fmt_aliases)
        self.io, self.structs, self.enum_names, self.variant_names = False, set(), set(), set()
        if skeleton:
            return
        if table is None:
            table = skeleton_table(toks, ctx.idx if ctx is not None else 0)
        # `use io` en el nivel superior: lo que el parser aceptó como `use io` (en cualquier posición legal)
        self.io = table.use_io
        if ctx is not None and ctx.idx != 0:
            self.io = ctx.program_io        # `use io` vale para todo el programa y solo se declara en el principal
        self.structs = {d["name"] for d in table.decls if d["kind"] == "struct"} | table.more_structs
        if self.io:
            self.structs.add("Ctx")
        # nombres de enum y de sus variantes (reservados: no pueden ser variables)
        self.enum_names = {d["name"] for d in table.decls if d["kind"] == "enum"}
        self.variant_names = {vn for d in table.decls for vn, _ in d["variants"]}

    def peek(self, k=0):
        return self.t[min(self.i + k, len(self.t) - 1)]

    def at(self, val):
        tok = self.peek()
        return tok.val == val and tok.kind in ("op", "kw")

    def skip_nl(self):
        while self.peek().kind == "nl":
            self.i += 1

    def next(self):
        tok = self.peek()
        if tok.kind != "eof":
            self.i += 1
        return tok

    def expect(self, val, hint=""):
        tok = self.peek()
        if tok.val != val or tok.kind not in ("op", "kw"):
            raise TenaxoError("K002", f"se esperaba '{val}' y llegó '{tok.val.strip() or 'fin de línea/archivo'}'",
                            tok.line, tok.col, hint)
        return self.next()

    def name(self, what="un nombre"):
        tok = self.peek()
        if tok.kind != "name":
            raise TenaxoError("K003", f"se esperaba {what} y llegó '{tok.val.strip() or 'fin de línea/archivo'}'",
                            tok.line, tok.col)
        return self.next()

    def varname(self, what, pat=False):
        """Nombre de una variable nueva. pat: de un patrón o de un for, donde `_` no declara nada y no choca con nada."""
        tok = self.name(what)
        if pat and discards(tok.val):
            return tok
        if self.in_test and tok.val in ("assert", "assert_eq"):
            raise TenaxoError("K023", f"'{tok.val}' está reservado dentro de un `test fn` y no puede usarse como nombre de variable",
                            tok.line, tok.col, "elige otro nombre")
        if (tok.val in RESERVED or tok.val in self.structs or tok.val in self.enum_names or tok.val in self.variant_names
                or (self.io and tok.val in IO_FNS) or tok.val in self.own or tok.val in self.aliases):
            raise TenaxoError("K023", f"'{tok.val}' está reservado y no puede usarse como nombre de variable",
                            tok.line, tok.col, "elige otro nombre")
        return tok

    def enter(self, weight=1):
        self.depth += weight
        if self.depth > MAX_DEPTH:
            tok = self.peek()
            raise TenaxoError("K016", f"anidamiento demasiado profundo (máximo {MAX_DEPTH} niveles de bloques/expresiones)", tok.line, tok.col,
                            "divide el código en bloques y funciones más pequeñas")

    def leave(self, weight=1):
        self.depth -= weight

    def typ(self):
        self.enter()
        if self.at("fn") or self.at("pure"):
            t = self.fn_type()
            self.leave()
            return t
        tok = self.name("un tipo")
        if self.skel and self.at("."):      # `alias.Tipo`: el esqueleto no resuelve alias (lo hace el análisis completo)
            self.next()
            nt = self.name("el nombre del tipo")
            self.leave()
            return ("Struct", tok.val + "." + nt.val, tok)
        if tok.val in self.aliases:
            kind, internal, ntok = self.qualified(tok)
            if kind not in ("struct", "enum", "any"):
                raise TenaxoError("K004", f"'{tok.val}.{ntok.val}' no es un tipo", ntok.line, ntok.col)
            self.leave()
            return ("Struct", internal, tok)
        if tok.val in GENERICS2:
            self.expect("[", "forma: Map[Text, Int]")
            kt = self.typ()
            self.expect(",", "Map necesita dos tipos: Map[Clave, Valor]")
            vt = self.typ()
            self.expect("]")
            t = ("Map", kt, vt, tok)
        elif tok.val in GENERICS:
            self.expect("[", f"{tok.val} necesita su tipo interior: {tok.val}[Int]")
            inner = self.typ()
            self.expect("]")
            t = (tok.val, inner)
        elif tok.val in PRIMS:
            t = tok.val
        else:
            t = ("Struct", self.own.get(tok.val, tok.val), tok)
        self.leave()
        return t

    def qualified(self, atok):
        """`alias.nombre` (H7): resuelve un nombre exportado de un módulo importado. Devuelve (clase, nombre interno, pieza
        del nombre). K077 no existe, K078 es privado."""
        if self.fmt:
            if not self.at("."):
                raise TenaxoError("K077", f"'{atok.val}' es un módulo, no un valor", atok.line, atok.col,
                                f"usa {atok.val}.nombre para lo que exporta el módulo")
            self.next()
            nt = self.name(f"el nombre que exporta el módulo {atok.val}")
            return "any", atok.val + "." + nt.val, nt
        mod = self.aliases[atok.val]
        if not self.at("."):
            raise TenaxoError("K077", f"'{atok.val}' es un módulo, no un valor", atok.line, atok.col,
                            f"usa {atok.val}.nombre para lo que exporta {mod.key}")
        self.next()
        nt = self.name(f"el nombre que exporta el módulo {atok.val}")
        ent = mod.exports.get(nt.val)
        if ent is None:
            if nt.val in mod.privates:
                raise TenaxoError("K078", f"'{nt.val}' es privado en el módulo {mod.key} (no es `pub`)", nt.line, nt.col,
                                f"márcalo `pub` en {mod.key} para poder usar {atok.val}.{nt.val}")
            raise TenaxoError("K077", f"el módulo {mod.key} no declara '{nt.val}'", nt.line, nt.col,
                            dym_hint(nt.val, list(mod.exports), f"lo que declara {mod.key} y es `pub`: " + (", ".join(sorted(mod.exports)[:12]) or "(nada)"),
                                     foreign=False))
        return ent[0], ent[1], nt

    def fmt_struct_ahead(self, ntok):
        """(fmt) `alias.Nombre {`: ¿es un struct literal o el `{` abre un bloque? Un struct literal empieza (tras la llave) por
        `campo:` o es `{}`; un bloque nunca empieza por `nombre :`. El `{}` vacío es bloque en la condición de if/while/match/for."""
        if not (ntok.val[:1].isupper() and self.at("{")):
            return False
        j = self.i + 1
        while self.t[min(j, len(self.t) - 1)].kind == "nl":
            j += 1
        a, b = self.t[min(j, len(self.t) - 1)], self.t[min(j + 1, len(self.t) - 1)]
        if a.kind == "name" and b.kind == "op" and b.val == ":":
            return True
        return a.kind == "op" and a.val == "}" and not self.blockctx

    def fn_type(self):
        """Tipo función: fn(Int, Text) -> Bool  |  pure fn(Int) -> Int  |  fn(Text)  (sin valor)"""
        start = self.peek()
        pure = False
        if self.at("pure"):
            self.next()
            pure = True
        self.expect("fn")
        self.expect("(", "forma del tipo: fn(Int) -> Int")
        ps = []
        while not self.at(")"):
            ps.append(self.typ())
            if not self.at(")"):
                self.expect(",")
        self.expect(")")
        ret = None
        if self.at("->"):
            self.next()
            ret = self.typ()
        return ("Fn", tuple(ps), ret, pure, start)

    def program(self, items=None):
        items = [] if items is None else items      # (el esqueleto pasa su lista para conservar lo leído si hay un error)
        self.skip_nl()
        while self.peek().kind != "eof":
            pub = False
            sl = self.peek().line
            if self.peek().kind == "name" and self.peek().val == "pub":
                nt = self.peek(1)
                if nt.kind == "kw" and nt.val in ("fn", "pure", "struct", "enum"):
                    self.next()
                    pub = True
                else:
                    raise TenaxoError("K002", "`pub` va delante de fn, pure fn, struct o enum", self.peek().line, self.peek().col,
                                    "forma: pub fn nombre(...) { ... }")
            if self.at("struct"):
                it = self.struct_decl()
            elif self.at("enum"):
                it = self.enum_decl()
            elif self.peek().kind == "name" and self.peek().val == "use":
                if pub:
                    raise TenaxoError("K002", "`pub` no va delante de `use`", self.peek().line, self.peek().col)
                it = self.use_decl(items)
            elif self.peek().kind == "name" and self.peek().val == "import":
                if pub:
                    raise TenaxoError("K002", "`pub` no va delante de `import`", self.peek().line, self.peek().col)
                it = self.import_decl()
            elif self.peek().kind == "name" and self.peek().val == "test" and self.peek(1).kind == "kw" and self.peek(1).val == "fn":
                if pub:
                    raise TenaxoError("K002", "`pub` no va delante de `test fn`", self.peek().line, self.peek().col)
                it = self.test_decl()
            else:
                it = self.function()
            if pub:
                it["pub"] = True
            it["sl"], it["el"] = sl, self.t[self.i - 1].line
            items.append(it)
            self.skip_nl()
        return items

    def import_decl(self):
        start = self.next()
        st = self.peek()
        if st.kind != "str" or st.parts:
            raise TenaxoError("K026", "import necesita la ruta del módulo entre comillas, sin interpolación", st.line, st.col,
                            'forma: import "util.tnax"  o  import "lib/util.tnax" as u')
        self.next()
        alias = None
        if self.peek().kind == "name" and self.peek().val == "as":
            self.next()
            alias = self.name("el alias del módulo")
        if self.peek().kind not in ("nl", "eof"):
            t = self.peek()
            raise TenaxoError("K006", "una instrucción por línea", t.line, t.col)
        return {"k": "import", "path": decode_string(st), "alias": alias, "tok": st, "start": start}

    def use_decl(self, items):
        start = self.next()
        m = self.name("el módulo (solo existe 'io')")
        if self.ctx is not None and self.ctx.idx != 0:
            raise TenaxoError("K085", "`use io` solo se declara en el módulo principal: un módulo recibe `Ctx` como parámetro",
                            start.line, start.col,
                            "declara `use io` en el archivo principal y pasa `ctx: Ctx` a las funciones que hagan E/S")
        if m.val != "io":
            raise TenaxoError("K084", f"módulo desconocido '{m.val}' (solo existe 'io')", m.line, m.col,
                            "forma: use io")
        if any(it["k"] == "use" for it in items):
            raise TenaxoError("K084", "`use io` repetido", start.line, start.col)
        if self.peek().kind not in ("nl", "eof"):
            t = self.peek()
            raise TenaxoError("K006", "una instrucción por línea", t.line, t.col)
        return {"k": "use", "name": "io", "tok": start}

    def enum_decl(self):
        start = self.expect("enum")
        n = self.name("el nombre del enum")
        if not n.val[0].isupper():
            raise TenaxoError("K017", "el nombre de un enum empieza por mayúscula", n.line, n.col)
        self.expect("{")
        variants = []
        self.skip_nl()
        while not self.at("}"):
            v = self.name("una variante")
            if not v.val[0].isupper():
                raise TenaxoError("K017", "el nombre de una variante empieza por mayúscula", v.line, v.col)
            types = []
            if self.at("("):
                self.next()
                while not self.at(")"):
                    types.append(self.typ())
                    if not self.at(")"):
                        self.expect(",")
                self.expect(")")
                if not types:
                    raise TenaxoError("K019", f"la variante {v.val} tiene paréntesis vacíos", v.line, v.col,
                                    f"escribe solo {v.val} si no lleva datos")
            variants.append((self.own.get(v.val, v.val), types, v))
            if self.at(","):
                self.next()
            self.skip_nl()
        cb = self.expect("}")
        return {"k": "enum", "name": self.own.get(n.val, n.val), "variants": variants, "tok": start, "plain": n.val, "ntok": n, "cl": cb.line}

    def struct_decl(self):
        start = self.expect("struct")
        n = self.name("el nombre del struct")
        if not n.val[0].isupper():
            raise TenaxoError("K017", "el nombre de un struct empieza por mayúscula", n.line, n.col)
        self.expect("{")
        fields = []
        self.skip_nl()
        while not self.at("}"):
            f = self.name("un campo")
            self.expect(":", f"indica el tipo: {f.val}: Int")
            fields.append((f.val, self.typ(), f))
            if self.at(","):
                self.next()
            self.skip_nl()
        cb = self.expect("}")
        return {"k": "struct", "name": self.own.get(n.val, n.val), "fields": fields, "tok": start, "plain": n.val, "ntok": n, "cl": cb.line}

    def function(self):
        pure = False
        start = self.peek()
        if self.at("pure"):
            self.next()
            pure = True
        self.expect("fn", "en el nivel superior solo hay 'fn', 'struct' y 'enum'")
        name = self.name("el nombre de la función")
        tparams = []
        if self.at("["):
            self.next()
            while True:
                tp = self.name("un parámetro de tipo")
                if not (1 <= len(tp.val) <= 3 and all("A" <= c <= "Z" for c in tp.val)):
                    raise TenaxoError("K071", f"parámetro de tipo '{tp.val}' no válido (de 1 a 3 letras mayúsculas A-Z)",
                                    tp.line, tp.col, "usa una mayúscula corta: fn id[T](x: T) -> T")
                if tp.val in self.own or tp.val in self.aliases:
                    raise TenaxoError("K071", f"parámetro de tipo '{tp.val}' repetido o ya es un tipo", tp.line, tp.col)
                tparams.append(tp)
                if not self.at(","):
                    break
                self.next()
            self.expect("]")
        self.expect("(")
        params = []
        while not self.at(")"):
            p = self.varname("un parámetro")
            self.expect(":", f"indica el tipo: {p.val}: Int")
            params.append((p.val, self.typ(), p))
            if not self.at(")"):
                self.expect(",")
        self.expect(")")
        ret = None
        if self.at("->"):
            self.next()
            ret = self.typ()
        return {"k": "fn", "name": self.own.get(name.val, name.val), "params": params, "ret": ret, "pure": pure,
                "tparams": tparams, "body": self.skip_block() if self.skel else self.block(), "tok": name, "plain": name.val}

    def test_decl(self):
        """`test fn nombre() { ... }` (H8): `test` es contextual (solo vale delante de `fn` en el nivel superior). Un test no recibe
        parámetros salvo, con `use io`, un único `ctx: Ctx`; no devuelve nada. Dentro de su cuerpo (no de las lambdas) valen
        assert(cond) y assert_eq(a, b)."""
        start = self.next()
        self.expect("fn")
        name = self.name("el nombre del test")
        self.expect("(", "forma: test fn nombre() { ... }")
        params = []
        if not self.at(")"):
            p = self.varname("un parámetro")
            self.expect(":", f"indica el tipo: {p.val}: Ctx")
            params.append((p.val, self.typ(), p))
        self.expect(")", "un test no recibe parámetros (con `use io`, solo `ctx: Ctx`)")
        if self.at("->"):
            t = self.peek()
            raise TenaxoError("K002", "un test no devuelve valor", t.line, t.col, "quita el `->`: el test pasa si no falla ningún assert")
        if self.skel:
            body = self.skip_block()
        else:
            self.in_test = True
            try:
                body = self.block()
            finally:
                self.in_test = False
        return {"k": "test", "name": name.val, "params": params, "body": body, "tok": name, "start": start}

    def skip_block(self):
        """(esqueleto) salta un bloque `{ ... }` contando llaves; las llaves de una interpolación viven dentro del token de texto."""
        self.expect("{")
        d = 1
        while d:
            tok = self.next()
            if tok.kind == "eof":
                raise TenaxoError("K005", "falta '}' para cerrar el bloque", tok.line, tok.col)
            if tok.kind == "op":
                d += (tok.val == "{") - (tok.val == "}")
        return None

    def block(self):
        self.enter()
        if self.entered_blocks > MAX_BLOCKS:
            tok = self.peek()
            raise TenaxoError("K016", f"anidamiento de bloques demasiado profundo (máximo {MAX_BLOCKS})", tok.line, tok.col,
                            "divide el código en funciones más pequeñas")
        self.entered_blocks += 1
        ob = self.expect("{")
        stmts = Block()
        stmts.ol = ob.line
        sv_ctx, self.blockctx = self.blockctx, False
        self.skip_nl()
        while not self.at("}"):
            if self.peek().kind == "eof":
                tok = self.peek()
                raise TenaxoError("K005", "falta '}' para cerrar el bloque", tok.line, tok.col)
            stmts.append(self.statement())
            tok = self.peek()
            if tok.kind == "nl":
                self.skip_nl()
            elif not self.at("}"):
                prev = self.t[self.i - 1]
                raise TenaxoError("K006", "una instrucción por línea", tok.line, tok.col,
                                ("Tenaxo no tiene `elif`: escribe `} else if cond {` (el `else` va tras la `}`). " if prev.kind == "name" and prev.val in ("elif", "elseif", "else_if") else "")
                                + "pon un salto de línea antes de esta instrucción")
        cb = self.expect("}")
        stmts.cl = cb.line
        self.blockctx = sv_ctx
        self.entered_blocks -= 1
        self.leave()
        return stmts

    def statement(self):
        sl = self.peek().line
        st = self._statement()
        st["sl"], st["el"] = sl, self.t[self.i - 1].line      # (H8) líneas primera y última del código de la instrucción (`tenaxo fmt`)
        return st

    def cond_expr(self):
        """Expresión que va seguida de un bloque (condición, sujeto de match, iterable): `{` ya no abre un literal (fmt)."""
        sv, self.blockctx = self.blockctx, True
        try:
            e = self.expr()
        finally:
            self.blockctx = sv
        if self.at("="):
            t = self.peek()
            raise TenaxoError("K002", "se esperaba '{' y llegó '='", t.line, t.col,
                            "¿quisiste comparar con '=='? '=' solo asigna a una variable y no se usa dentro de una condición")
        return e

    def _statement(self):
        tok = self.peek()
        if self.at("let") or self.at("var"):
            mut = self.next().val == "var"
            n = self.varname("el nombre de la variable")
            t = None
            if self.at(":"):
                self.next()
                t = self.typ()
            self.expect("=", (f"para declarar usa un solo '=': {n.val} = ... ('==' compara)" if self.at("==")
                              else f"una variable siempre empieza con valor: {n.val} = ..."))
            return {"k": "let", "name": n.val, "mut": mut, "type": t, "expr": self.expr(), "tok": n}
        if self.at("if"):
            return self.if_stmt()
        if self.at("while"):
            self.next()
            cond = self.cond_expr()
            return {"k": "while", "cond": cond, "body": self.block(), "tok": tok}
        if self.at("for"):
            self.next()
            n = self.varname("la variable del bucle", True)
            self.expect("in", "forma: for i in 0..10 { ... }  o  for x in lista { ... }")
            a = self.cond_expr()
            if self.at(".."):
                self.next()
                b = self.cond_expr()
                return {"k": "for", "name": n.val, "from": a, "to": b, "body": self.block(), "tok": n}
            return {"k": "foreach", "name": n.val, "list": a, "body": self.block(), "tok": n}
        if self.at("return"):
            self.next()
            e = None if self.peek().kind in ("nl", "eof") or self.at("}") else self.expr()
            return {"k": "return", "expr": e, "tok": tok}
        if self.at("match"):
            return self.match_stmt()
        if tok.kind == "name" and self.peek(1).val == "=" and self.peek(1).kind == "op":
            self.next()
            self.next()
            return {"k": "assign", "name": tok.val, "expr": self.expr(), "tok": tok}
        e = self.expr()
        if self.at("="):
            t = self.peek()
            raise TenaxoError("K018", "solo se puede asignar a una variable entera", t.line, t.col,
                            "los campos y elementos no se modifican: crea un valor nuevo")
        return {"k": "exprstmt", "expr": e, "tok": tok}

    def match_stmt(self):
        tok = self.expect("match")
        subj = self.cond_expr()
        self.expect("{")
        arms = []
        self.skip_nl()
        while not self.at("}"):
            pat = self.name("un patrón (Some, None, Ok, Err o una variante)")
            if pat.val in self.aliases:
                kind, internal, ntok = self.qualified(pat)
                if kind not in ("variant", "any"):
                    what = {"fn": "una función", "struct": "un struct", "enum": "un enum"}.get(kind, "otra cosa")
                    raise TenaxoError("K065", f"'{pat.val}.{ntok.val}' (del módulo {self.aliases[pat.val].key}) es {what}, no una variante de enum",
                                    ntok.line, ntok.col, f"un patrón de otro módulo es modulo.Variante: usa una variante `pub` de un enum de {self.aliases[pat.val].key}")
                pat = Tok("name", internal, ntok.line, ntok.col)
            binds = None
            if self.at("("):
                self.next()
                binds = []
                while True:
                    binds.append(self.varname("el nombre del valor", True))
                    if not self.at(","):
                        break
                    self.next()
                self.expect(")")
            self.expect("=>", "forma: Some(x) => { ... }")
            bind = binds[0] if binds else None
            arms.append({"pat": self.own.get(pat.val, pat.val), "bind": bind.val if bind else None, "btok": bind, "binds": binds,
                         "body": self.block(), "tok": pat})
            self.skip_nl()
        cb = self.expect("}")
        return {"k": "match", "subj": subj, "arms": arms, "tok": tok, "cl": cb.line}

    def if_stmt(self):
        tok = self.expect("if")
        branches = [(self.cond_expr(), self.block(), tok)]
        els = None
        elses = []      # (H8) línea de cada `else` (`tenaxo fmt` ubica los comentarios entre `}` y `else`)
        while True:
            save = self.i
            self.skip_nl()
            if not self.at("else"):
                self.i = save
                break
            elses.append(self.next().line)
            if self.at("if"):
                t = self.next()
                branches.append((self.cond_expr(), self.block(), t))
            else:
                els = self.block()
                break
        return {"k": "if", "branches": branches, "else": els, "tok": tok, "elses": elses}

    def expr(self):
        self.enter()
        e = self.or_e()
        self.leave()
        return e

    def binop(self, sub, ops):
        left = sub()
        chain = 0
        while self.peek().val in ops and self.peek().kind in ("op", "kw"):
            chain += 1
            if chain > MAX_CHAIN:
                t = self.peek()
                raise TenaxoError("K016", f"expresión demasiado larga (máximo {MAX_CHAIN} operaciones seguidas)",
                                t.line, t.col, "divídela en varias variables")
            op = self.next()
            self.skip_nl()
            r = sub()
            left = node(k="bin", op=op.val, l=left, r=r, tok=op, kids=(left, r))
        return left

    def or_e(self):
        return self.binop(self.and_e, {"or"})

    def and_e(self):
        return self.binop(self.cmp_e, {"and"})

    def cmp_e(self):
        cmps = {"==", "!=", "<", "<=", ">", ">="}
        left = self.add_e()
        if self.peek().val in cmps and self.peek().kind == "op":
            op = self.next()
            r = self.add_e()
            left = node(k="bin", op=op.val, l=left, r=r, tok=op, kids=(left, r))
            if self.peek().val in cmps and self.peek().kind == "op":
                t = self.peek()
                raise TenaxoError("K007", "las comparaciones no se encadenan", t.line, t.col,
                                "usa 'and': a < b and b < c")
        return left

    def add_e(self):
        return self.binop(self.mul_e, {"+", "-"})

    def mul_e(self):
        return self.binop(self.unary, {"*", "/", "%"})

    def unary(self):
        tok = self.peek()
        # INT64_MIN es alcanzable solo como literal con '-' unario delante;
        # aquí '-' SIEMPRE es unario (los binarios los consume binop antes de llamar a unary).
        if tok.val == "-" and tok.kind == "op":
            nt = self.peek(1)
            if nt is not None and nt.kind == "int" and nt.val.replace("_", "").lstrip("0") == "9223372036854775808":
                self.next(); self.next()
                return node(k="int", v=-INT_MAX - 1, tok=nt)
        if (tok.val == "-" and tok.kind == "op") or (tok.val == "not" and tok.kind == "kw"):
            self.next()
            self.enter(2)   # cada operador unario pesa 2: 120 niveles legales caben con margen
            inner = self.unary()
            e = node(k="un", op=tok.val, e=inner, tok=tok, kids=(inner,))
            self.leave(2)
            return e
        return self.postfix()

    def postfix(self):
        e = self.primary()
        chain = 0
        while True:
            chain += 1
            if chain > MAX_CHAIN:
                t = self.peek()
                raise TenaxoError("K016", f"expresión demasiado larga (máximo {MAX_CHAIN} accesos seguidos)",
                                t.line, t.col, "divídela en varias variables")
            if self.at("["):
                tok = self.next()
                idx = self.expr()
                if self.at(".."):
                    self.next()
                    hi = self.expr()
                    self.expect("]")
                    e = node(k="slice", e=e, lo=idx, hi=hi, tok=tok, kids=(e, idx, hi))
                else:
                    self.expect("]")
                    e = node(k="index", e=e, idx=idx, tok=tok, kids=(e, idx))
            elif self.at("."):
                tok = self.next()
                f = self.name("el nombre del campo")
                e = node(k="field", e=e, field=f.val, tok=f, kids=(e,))
            elif self.at("("):
                tok = self.next()
                a = self.args(")")
                e = node(k="callv", e=e, args=a, tok=tok, kids=[e, *a], ol=tok.line, cl=self.last_close)
            elif self.at("?"):
                tok = self.next()
                e = node(k="try", e=e, tok=tok, kids=(e,))
            else:
                return e

    def struct_lit(self, name, tok):
        """`Nombre { campo: valor, ... }` (el `{` es la pieza actual); name = nombre interno del struct."""
        ob = self.next()
        sv, self.blockctx = self.blockctx, False
        fields = []
        self.skip_nl()
        while not self.at("}"):
            f = self.name("un campo")
            self.expect(":")
            fields.append((f.val, self.expr(), f))
            self.skip_nl()
            if not self.at("}"):
                self.expect(",")
                self.skip_nl()
        cb = self.expect("}")
        self.blockctx = sv
        return node(k="structlit", name=name, fields=fields, tok=tok, kids=[f[1] for f in fields], ol=ob.line, cl=cb.line)

    def interp(self, tok):
        """Texto con \\(expr): nodo 'interp' con sus piezas en orden (nodos 'str' para lo literal y la expresión
        tal cual para cada \\(…)). El generador evalúa las piezas de izquierda a derecha y las vuelca en un solo
        búfer: lo que se escribe es `text(expr)` de cada una (§2)."""
        items = []
        for kind, data in tok.parts:
            if kind == "lit":
                if data:
                    items.append(node(k="str", v=decode_raw(data, tok), tok=tok))
                continue
            saved = (self.t, self.i)
            self.t, self.i = data, 0
            try:
                e = self.expr()
                nt = self.peek()
                if nt.kind != "eof":
                    raise TenaxoError("K002", f"se esperaba ')' al final de la interpolación y llegó '{nt.val}'",
                                    nt.line, nt.col, "dentro de \\( ) va una sola expresión")
            finally:
                self.t, self.i = saved
            items.append(e)
        return node(k="interp", items=items, tok=tok, kids=items)

    def args(self, close):
        out = []
        sv, self.blockctx = self.blockctx, False
        self.skip_nl()
        while not self.at(close):
            out.append(self.expr())
            self.skip_nl()
            if not self.at(close):
                self.expect(",")
                self.skip_nl()
        self.last_close = self.expect(close).line
        self.blockctx = sv
        return out

    def primary(self):
        tok = self.next()
        if tok.kind == "int":
            digits = tok.val.replace("_", "").lstrip("0") or "0"
            if len(digits) > 19 or int(digits) > INT_MAX:
                # Literal desnudo demasiado grande: K008. El caso -9223372036854775808 lo pliega unary().
                raise TenaxoError("K008", "número demasiado grande para Int (64 bits)", tok.line, tok.col)
            return node(k="int", v=int(digits), tok=tok)
        if tok.kind == "dec":
            ip, fp = tok.val.replace("_", "").split(".")
            ip = ip.lstrip("0") or "0"
            if len(ip) > 27:
                raise TenaxoError("K009", "número demasiado grande para Dec", tok.line, tok.col)
            if len(fp) > DEC_DIGITS:
                raise TenaxoError("K009", f"Dec admite como máximo {DEC_DIGITS} decimales", tok.line, tok.col)
            v = int(ip) * DEC_SCALE + int(fp.ljust(DEC_DIGITS, "0"))
            if v > DEC_RAW_MAX:
                raise TenaxoError("K009", "número demasiado grande para Dec", tok.line, tok.col)
            return node(k="dec", v=v, tok=tok)
        if tok.kind == "str":
            if tok.parts is not None:
                return self.interp(tok)
            return node(k="str", v=decode_string(tok), tok=tok)
        if tok.kind == "kw" and tok.val in ("true", "false"):
            return node(k="bool", v=tok.val == "true", tok=tok)
        if tok.kind == "name":
            if tok.val in self.aliases:
                kind, internal, ntok = self.qualified(tok)
                if self.at("("):
                    opn = self.next()
                    a = self.args(")")
                    return node(k="call", name=internal, args=a, tok=ntok, kids=a, ol=opn.line, cl=self.last_close)
                if (kind == "struct" or (kind == "any" and self.fmt_struct_ahead(ntok))) and self.at("{"):
                    return self.struct_lit(internal, ntok)
                return node(k="var", name=internal, tok=ntok)
            if tok.val == "main" and self.ctx is not None and self.ctx.idx != 0:
                raise TenaxoError("K085", "`main` solo existe en el módulo principal: un módulo no puede referirse a él", tok.line, tok.col)
            if self.in_test and tok.val in ("assert", "assert_eq") and self.at("("):
                opn = self.next()
                i0 = self.i
                a = self.args(")")
                # (H8 r1 m1) el texto del assert, tal como lo escribió el autor (los nombres de otros módulos van renombrados en el AST)
                return node(k="call", name=tok.val, args=a, tok=tok, kids=a, ol=opn.line, cl=self.last_close, assert_=True,
                            **({} if self.fmt else {"src": src_text(self.t[i0:self.i - 1])}))
            if self.at("("):
                opn = self.next()
                a = self.args(")")
                return node(k="call", name=self.own.get(tok.val, tok.val), args=a, tok=tok, kids=a, ol=opn.line, cl=self.last_close)
            if tok.val in self.structs and self.at("{"):
                return self.struct_lit(self.own.get(tok.val, tok.val), tok)
            return node(k="var", name=self.own.get(tok.val, tok.val), tok=tok)
        if tok.val == "[" and tok.kind == "op":
            a = self.args("]")
            return node(k="list", items=a, tok=tok, kids=a, ol=tok.line, cl=self.last_close)
        if tok.val == "{" and tok.kind == "op":
            pairs = []
            sv, self.blockctx = self.blockctx, False
            self.skip_nl()
            while not self.at("}"):
                k = self.expr()
                self.expect(":", "forma: {clave: valor, ...}")
                v = self.expr()
                pairs.append((k, v))
                self.skip_nl()
                if not self.at("}"):
                    self.expect(",")
                    self.skip_nl()
            cb = self.expect("}")
            self.blockctx = sv
            return node(k="map", pairs=pairs, tok=tok, kids=[x for pr in pairs for x in pr], ol=tok.line, cl=cb.line)
        if tok.kind == "kw" and (tok.val == "fn" or (tok.val == "pure" and self.at("fn"))):
            pure = tok.val == "pure"
            if pure:
                self.next()
            self.expect("(", "forma: fn(x: Int) -> Int { return x * 2 }")
            params = []
            while not self.at(")"):
                pn = self.varname("un parámetro")
                self.expect(":", f"indica el tipo: {pn.val}: Int")
                params.append((pn.val, self.typ(), pn))
                if not self.at(")"):
                    self.expect(",")
            self.expect(")")
            ret = None
            if self.at("->"):
                self.next()
                ret = self.typ()
            sv_t, self.in_test = self.in_test, False      # un assert dentro de una lambda no vale (la lambda puede ser pure)
            try:
                body = self.block()
            finally:
                self.in_test = sv_t
            return node(k="lambda", params=params, ret=ret, pure=pure, body=body, tok=tok)
        if tok.val == "(" and tok.kind == "op":
            sv, self.blockctx = self.blockctx, False
            e = self.expr()
            self.expect(")")
            self.blockctx = sv
            return e
        nt = self.peek()
        prev = self.t[self.i - 2] if self.i >= 2 else None
        pair = prev and tok.val in ("*", "/") and prev.val in ("*", "/") and tok.val != prev.val
        if tok.val == "*" and (nt.val == "/" or (prev and prev.val == "/")) or (tok.val == "/" and nt.val == "*") or pair:
            raise TenaxoError("K002", "comentario '/* ... */' no existe en Tenaxo (o no está cerrado)",
                            tok.line, tok.col, "Tenaxo solo usa comentarios de línea '//' hasta el final de la línea")
        raise TenaxoError("K010", f"expresión no válida cerca de '{tok.val.strip() or 'fin de línea/archivo'}'",
                        tok.line, tok.col)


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


PRELUDE = r"""/* Generado por Tenaxo """ + VERSION + r""" */
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#ifndef __wasi__
#include <signal.h>
#include <sys/resource.h>
#endif
typedef __int128 kdec;
struct kobj;
typedef struct ktbuf ktbuf;
/* Text: bytes inmutables. b == NULL: texto estático del programa. b != NULL: p apunta dentro de b->data;
   el búfer tiene conteo de referencias y solo se le añaden bytes más allá de 'used' (nunca cambia lo ya escrito). */
typedef struct { const unsigned char *p; int64_t n; ktbuf *b; } ktext;
#define K_EMPTY ((ktext){ (const unsigned char *)"", 0, NULL })
#define KD_SCALE ((kdec)1000000000000LL)
#define KD_MAX ((kdec)(((unsigned __int128)1 << 127) - 1))
#ifndef TENAXO_MEM_LIMIT
#define TENAXO_MEM_LIMIT ((size_t)1 << 30)
#endif

/* ---------- memoria: objetos con conteo de referencias (los valores son inmutables: no hay ciclos) ----------
   Cada objeto del montón empieza por kobj. La liberación es iterativa (lista de muertos), sin recursión:
   una lista enlazada de 10 millones de nodos se libera sin agotar la pila. */
typedef struct kobj { int64_t rc; size_t bytes; void (*drop)(struct kobj *); struct kobj *next; } kobj;
static size_t k_mem_used = 0;     /* bytes vivos (estimación con K_OVERHEAD por objeto) */
static int64_t k_live = 0;        /* objetos vivos */
#define K_OVERHEAD ((size_t)32)
#define KCLEAN(f) __attribute__((cleanup(f)))
static void k_write_all(int fd, const char *s, size_t n) { while (n) { ssize_t w = write(fd, s, n); if (w <= 0) return; s += w; n -= (size_t)w; } }
/* ---------- salida estándar: búfer propio (v0.3 H5/H6, arreglo m1) ----------
   print escribe en k_obuf (estático, nunca se libera ni se mueve) y se vacía con write(). k_obuf_n solo crece
   DESPUÉS de copiar los bytes, y k_obuf_off avanza tras cada write(): en cualquier instante, k_obuf[k_obuf_off ..
   k_obuf_n) son bytes de print ya terminados y aún no escritos. Por eso el manejador de SIGSEGV (desbordamiento
   de pila) puede vaciarlos con write(), que es seguro dentro de una señal, sin tocar stdio. */
static unsigned char k_obuf[1 << 16];
static volatile size_t k_obuf_n = 0, k_obuf_off = 0;
static bool k_tty = false;      /* stdout es una terminal: se vacía tras cada print (salida interactiva) */
static int k_flush_raw(void) {
    while (k_obuf_off < k_obuf_n) {
        ssize_t w = write(1, k_obuf + k_obuf_off, k_obuf_n - k_obuf_off);
        if (w <= 0) return -1;
        k_obuf_off += (size_t)w;
    }
    k_obuf_n = 0; k_obuf_off = 0;
    return 0;
}
/* solo desde un manejador de señal: escribe lo pendiente sin modificar el estado */
static void k_flush_signal(void) {
    size_t off = k_obuf_off, n = k_obuf_n;
    while (off < n) { ssize_t w = write(1, k_obuf + off, n - off); if (w <= 0) return; off += (size_t)w; }
}
#ifdef K_MODFILES
static const char *const k_modfiles[] = { K_MODFILES };
#endif
__attribute__((noreturn)) static void k_panic(int line, const char *m) {
    if (k_flush_raw() != 0) { k_write_all(2, "tenaxo: error al escribir la salida\n", 36); }
    char b[512];
#ifdef K_MODFILES
    int n = (line >> 24) > 0 ? snprintf(b, sizeof b, "tenaxo: error en %s, línea %d: %s\n", k_modfiles[line >> 24], line & 0xFFFFFF, m)
          : line > 0 ? snprintf(b, sizeof b, "tenaxo: error en línea %d: %s\n", line, m) : snprintf(b, sizeof b, "tenaxo: error: %s\n", m);
#else
    int n = line > 0 ? snprintf(b, sizeof b, "tenaxo: error en línea %d: %s\n", line, m) : snprintf(b, sizeof b, "tenaxo: error: %s\n", m);
#endif
    k_write_all(2, b, n > 0 ? (size_t)n : 0);
    _exit(70);
}
__attribute__((noreturn)) static void k_panic_index(int line, int64_t i, int64_t n, bool is_set) {
    /* la pista de push() solo tiene sentido en set(xs, len(xs), v); al leer xs[n] no */
    if (is_set && i == n) { char b[160]; snprintf(b, sizeof b, "índice %lld fuera de la lista (tamaño %lld); set() no añade al final, usa push()", (long long)i, (long long)n); k_panic(line, b); }
    char b[160]; snprintf(b, sizeof b, "índice %lld fuera de la lista (tamaño %lld)", (long long)i, (long long)n); k_panic(line, b);
}
/* reserva head + elem*n bytes con cabecera kobj (rc = 1), contando su coste contra el límite */
static void *k_alloc_obj(size_t head, size_t elem, int64_t n, void (*drop)(kobj *)) {
    size_t body, total, real;
    if (n < 0 || __builtin_mul_overflow(elem, (size_t)n, &body) || __builtin_add_overflow(head, body, &total)
        || __builtin_add_overflow(total, K_OVERHEAD, &real) || real > TENAXO_MEM_LIMIT - k_mem_used)
        k_panic(0, "memoria agotada (límite de Tenaxo)");
    kobj *o = malloc(total);
    if (!o) k_panic(0, "memoria agotada");
    k_mem_used += real; k_live++;
    o->rc = 1; o->bytes = real; o->drop = drop; o->next = NULL;
    return o;
}
static uint64_t k_seed0 = 0x243f6a8885a308d3ULL, k_seed1 = 0x13198a2e03707344ULL;
static inline uint64_t k_rotl(uint64_t x, int b) { return (x << b) | (x >> (64 - b)); }
static uint64_t k_mix64(uint64_t z) {
    z += 0x9e3779b97f4a7c15ULL; z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL; z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL; return z ^ (z >> 31);
}
static kobj *k_dead = NULL;
static bool k_draining = false;
static inline void k_inc(kobj *o) { o->rc++; }
static void k_dec(kobj *o) {
    if (--o->rc > 0) return;
    o->next = k_dead; k_dead = o;
    if (k_draining) return;
    k_draining = true;
    while (k_dead) {
        kobj *x = k_dead; k_dead = x->next;
        if (x->drop) x->drop(x);          /* suelta sus hijos: los que llegan a 0 entran en k_dead */
        k_mem_used -= x->bytes; k_live--;
        free(x);
    }
    k_draining = false;
}

/* ---------- señales y arranque ---------- */
static void k_out_free(void);
static char *k_stack_top;
static size_t k_stack_size;
#ifndef __wasi__
static void k_segv(int sig, siginfo_t *si, void *ctx) {
    (void)sig; (void)ctx;
    char *a = (char *)si->si_addr;
    if (a <= k_stack_top + 65536 && a >= k_stack_top - k_stack_size - ((size_t)1 << 20)) {
        static const char m[] = "tenaxo: error: desbordamiento de pila (recursión demasiado profunda)\n";
        k_flush_signal();
        k_write_all(2, m, sizeof m - 1); _exit(70);
    }
    static const char m2[] = "tenaxo: error: fallo de memoria inesperado (bug de Tenaxo, por favor repórtalo)\n";
    k_write_all(2, m2, sizeof m2 - 1); _exit(71);
}
#endif
/* (v0.4) clang no define __SANITIZE_ADDRESS__ con -fsanitize=address: lo dice con __has_feature */
#if !defined(__SANITIZE_ADDRESS__) && defined(__has_feature)
#if __has_feature(address_sanitizer)
#define __SANITIZE_ADDRESS__ 1
#endif
#endif
#ifdef __SANITIZE_ADDRESS__
/* m3 (arreglo 4): con --sanitize la pila desbordada la detecta ASan (informe «stack-overflow»); se termina con
   el mismo mensaje y código 70 que el binario normal. Cualquier otro error de ASan sigue saliendo con código 1. */
#include <sanitizer/asan_interface.h>
static void k_asan_death(void) {
    const char *d = __asan_get_report_description();
    if (d && strcmp(d, "stack-overflow") == 0) {
        static const char m[] = "tenaxo: error: desbordamiento de pila (recursión demasiado profunda)\n";
        k_flush_signal();
        k_write_all(2, m, sizeof m - 1); _exit(70);
    }
}
#endif
static void k_init(void) {
    char here; k_stack_top = &here;
#ifdef __SANITIZE_ADDRESS__
    __asan_set_death_callback(k_asan_death);
#endif
    k_seed0 = k_mix64((uint64_t)(uintptr_t)&here ^ ((uint64_t)(uintptr_t)&k_init << 13));
    k_seed1 = k_mix64(k_seed0 ^ (uint64_t)(uintptr_t)&k_seed0);
#ifdef __wasi__
    /* v0.4 (--wasm): sin señales ni límites del sistema. La pila va al principio de la memoria (--stack-first): un
       desbordamiento sale de la memoria y la máquina WebAssembly lo detiene (trap), nunca pisa datos. */
    k_stack_size = 0;
    atexit(k_out_free);
    k_tty = isatty(1) != 0;
#else
    struct rlimit rl;
    const size_t cap = (size_t)256 << 20;     /* la pila nunca puede crecer sin límite */
    if (getrlimit(RLIMIT_STACK, &rl) != 0) { rl.rlim_cur = 8 << 20; rl.rlim_max = RLIM_INFINITY; }
    if (rl.rlim_cur == RLIM_INFINITY || rl.rlim_cur > cap) { rl.rlim_cur = cap; setrlimit(RLIMIT_STACK, &rl); }
    k_stack_size = (size_t)rl.rlim_cur;
    atexit(k_out_free);
    k_tty = isatty(1) != 0;
    signal(SIGPIPE, SIG_IGN);                  /* escribir en una tubería cerrada -> error 74, no muerte silenciosa */
    signal(SIGXFSZ, SIG_IGN);                  /* ulimit -f: write() devuelve EFBIG (Err K092 «archivo demasiado grande»), no muerte por señal */
#ifndef TENAXO_NO_SIGNALS
    static char alt[1 << 16]; stack_t ss = { .ss_sp = alt, .ss_size = sizeof alt, .ss_flags = 0 };
    sigaltstack(&ss, NULL);
    struct sigaction sa; memset(&sa, 0, sizeof sa); sa.sa_sigaction = k_segv; sa.sa_flags = SA_ONSTACK | SA_SIGINFO;
    sigaction(SIGSEGV, &sa, NULL); sigaction(SIGBUS, &sa, NULL);
    /* red de seguridad del sistema: el proceso no puede reservar mucho más que el límite de Tenaxo */
    struct rlimit dl = { TENAXO_MEM_LIMIT + ((size_t)256 << 20), TENAXO_MEM_LIMIT + ((size_t)256 << 20) };
    setrlimit(RLIMIT_DATA, &dl);
#endif
#endif
}

/* ---------- salida ---------- */
static void k_flush_out(void) {
    if (k_flush_raw() != 0) { k_write_all(2, "tenaxo: error al escribir la salida\n", 36); _exit(74); }
}
/* copia por trozos a k_obuf: nunca se escribe directamente desde un búfer que el manejador no conoce */
static void k_write_out(const unsigned char *p, int64_t n) {
    while (n > 0) {
        size_t room = sizeof k_obuf - k_obuf_n;
        if (room == 0) { k_flush_out(); continue; }
        size_t c = (size_t)n < room ? (size_t)n : room;
        memcpy(k_obuf + k_obuf_n, p, c);
        k_obuf_n += c;                 /* después de copiar: el manejador nunca ve bytes a medias */
        p += c; n -= (int64_t)c;
    }
    if (k_tty) k_flush_out();
}
static int k_finish(void) {
    k_flush_out();
#ifdef TENAXO_CHECK_LEAKS
    if (k_live != 0) { char b[96]; int n = snprintf(b, sizeof b, "tenaxo: fuga interna: %lld objetos vivos al terminar\n", (long long)k_live); k_write_all(2, b, n > 0 ? (size_t)n : 0); _exit(71); }
#endif
    return 0;
}

/* main(...) -> Int: código de salida. 0..63 (el resto lo usa el propio Tenaxo: 70 error de ejecución, 71 bug, 74 error de
   escritura, 75 señal de `tenaxo run`); fuera de rango es un error de ejecución (K088, código 70), no un código truncado. */
static int k_finish_code(int64_t rc) {
    if (rc < 0 || rc > 63) {
        char b[128]; snprintf(b, sizeof b, "K088: main devolvió %lld: el código de salida debe estar entre 0 y 63", (long long)rc);
        k_panic(0, b);
    }
    k_finish();
    return (int)rc;
}

/* ---------- texto ---------- */
/* longitud no negativa para memcpy/memcmp: gcc ve un rango [0, INT64_MAX] y no puede alegar tamaños «negativos»
   (-Werror=stringop-overread/overflow) al integrar los helpers en el código generado (B1 del árbitro v0.3 H5/H6) */
static inline size_t k_sz(int64_t n) { return n > 0 ? (size_t)n : 0; }
struct ktbuf { kobj h; int64_t used, cap; unsigned char data[]; };
static inline ktext k_ret_Text(ktext t) { if (t.b) k_inc(&t.b->h); return t; }
static inline void k_rel_Text(ktext t) { if (t.b) k_dec(&t.b->h); }
static inline void k_relp_Text(const ktext *t) { k_rel_Text(*t); }
static ktbuf *k_new_tbuf(int64_t cap) {
    ktbuf *nb = k_alloc_obj(sizeof(ktbuf), 1, cap, NULL);
    nb->cap = cap; nb->used = 0; return nb;
}
static ktext k_static(const unsigned char *p, int64_t n) { return (ktext){ p, n, NULL }; }
static ktext k_copy(const unsigned char *s, int64_t n) {
    if (n == 0) return K_EMPTY;
    ktbuf *nb = k_new_tbuf(n); memcpy(nb->data, s, k_sz(n)); nb->used = n; return (ktext){ nb->data, n, nb };
}
/* a + b: si a es dueño de un búfer cuyo final es justo a.n y cabe b, se añade en el sitio (a no cambia: sus n bytes
   siguen iguales). Si no, búfer nuevo con crecimiento geométrico: concatenar en un bucle cuesta O(n) total. */
static ktext kt_cat(ktext a, ktext b, int line) {
    int64_t n;
    if (__builtin_add_overflow(a.n, b.n, &n)) k_panic(line, "texto demasiado grande");
    if (b.n == 0) return k_ret_Text(a);
    if (a.n == 0) return k_ret_Text(b);
    if (a.b && a.p == a.b->data && a.b->used == a.n && n <= a.b->cap) {
        memcpy(a.b->data + k_sz(a.n), b.p, k_sz(b.n)); a.b->used = n; k_inc(&a.b->h); return (ktext){ a.b->data, n, a.b };
    }
    int64_t cap = n < 32 ? 32 : n;
    if (a.b && cap <= INT64_MAX / 2) cap *= 2;     /* solo crece geométricamente si ya se estaba concatenando */
    ktbuf *nb = k_new_tbuf(cap);
    nb->used = n;
    if (a.n > 0) memcpy(nb->data, a.p, k_sz(a.n));
    memcpy(nb->data + k_sz(a.n), b.p, k_sz(b.n));
    return (ktext){ nb->data, n, nb };
}
/* Comparaciones de Int/Dec/Bool como funciones: el C generado nunca contiene `a == a` literal
   (gcc lo rechazaría con -Werror=tautological-compare). Con -O2 se integran: mismo código máquina. */
#define K_CMP(T, s) \
    static inline bool k_eq_##s(T a, T b) { return a == b; } static inline bool k_ne_##s(T a, T b) { return a != b; } \
    static inline bool k_lt_##s(T a, T b) { return a < b; } static inline bool k_le_##s(T a, T b) { return a <= b; } \
    static inline bool k_gt_##s(T a, T b) { return a > b; } static inline bool k_ge_##s(T a, T b) { return a >= b; }
K_CMP(int64_t, i)
K_CMP(kdec, d)
K_CMP(bool, b)
static bool kt_eq(ktext a, ktext b) { return a.n == b.n && (a.n <= 0 || memcmp(a.p, b.p, k_sz(a.n)) == 0); }
/* orden de bytes (sort de Text y < <= > >=): para UTF-8 válido coincide con el orden de los puntos de código */
static int kt_cmp(ktext a, ktext b) {
    int64_t n = a.n < b.n ? a.n : b.n;
    int c = n > 0 ? memcmp(a.p, b.p, k_sz(n)) : 0;
    if (c) return c < 0 ? -1 : 1;
    return a.n < b.n ? -1 : (a.n > b.n ? 1 : 0);
}
static bool k_text_less(ktext a, ktext b) { return kt_cmp(a, b) < 0; }
/* s[a..b]: copia los bytes [a, b). Los índices son posiciones en bytes y deben caer en el límite de un carácter
   UTF-8: un byte de continuación (10xxxxxx) en a o en b corta un carácter (K082). Para un texto UTF-8 válido el
   resultado es siempre UTF-8 válido. Un Text que venga de la entrada con bytes no válidos se trata igual. */
/* (kt_slice usa ktbuf: se define en la sección de texto, antes de este punto) */
static ktext kt_slice(ktext t, int64_t a, int64_t b, int line) {
    if (a < 0 || b < a || b > t.n) {
        char m[200]; snprintf(m, sizeof m, "K083: rango [%lld..%lld] fuera del texto (tamaño %lld bytes)", (long long)a, (long long)b, (long long)t.n);
        k_panic(line, m);
    }
    for (int w = 0; w < 2; w++) {
        int64_t ix = w ? b : a;
        if ((uint64_t)ix < (uint64_t)t.n && (t.p[k_sz(ix)] & 0xC0) == 0x80) {
            char m[200]; snprintf(m, sizeof m, "K082: el índice %lld corta un carácter UTF-8 por la mitad", (long long)ix);
            k_panic(line, m);
        }
    }
    if (a == 0 && b == t.n) return k_ret_Text(t);
    if (b == a) return K_EMPTY;
    /* sin copiar si el recorte es texto estático o cubre al menos la mitad de lo usado del búfer (así `s = s[1..len(s)]`
       en un bucle es O(1) por vuelta y un recorte nunca retiene más del doble de sus bytes); si no, copia */
    if (!t.b) return (ktext){ t.p + k_sz(a), b - a, NULL };
    if ((b - a) * 2 >= t.b->used) { k_inc(&t.b->h); return (ktext){ t.p + k_sz(a), b - a, t.b }; }
    return k_copy(t.p + k_sz(a), b - a);
}
/* UTF-8 estricto (RFC 3629: sin formas largas, sin sustitutos D800–DFFF, máximo U+10FFFF). k_u8_len: longitud
   (1..4) del carácter válido que empieza en p con n bytes disponibles, o 0 si no empieza ahí un carácter válido. */
static int k_u8_len(const unsigned char *p, int64_t n) {
    if (n <= 0) return 0;
    unsigned c = p[0];
    if (c < 0x80) return 1;
    if (c >= 0xC2 && c <= 0xDF) return (n >= 2 && (p[1] & 0xC0) == 0x80) ? 2 : 0;
    if (c >= 0xE0 && c <= 0xEF) {
        if (n < 3 || (p[1] & 0xC0) != 0x80 || (p[2] & 0xC0) != 0x80) return 0;
        if (c == 0xE0 && p[1] < 0xA0) return 0;
        if (c == 0xED && p[1] > 0x9F) return 0;
        return 3;
    }
    if (c >= 0xF0 && c <= 0xF4) {
        if (n < 4 || (p[1] & 0xC0) != 0x80 || (p[2] & 0xC0) != 0x80 || (p[3] & 0xC0) != 0x80) return 0;
        if (c == 0xF0 && p[1] < 0x90) return 0;
        if (c == 0xF4 && p[1] > 0x8F) return 0;
        return 4;
    }
    return 0;
}
static bool k_utf8_valid(const unsigned char *p, int64_t n) {
    int64_t i = 0;
    while (i < n) {
        if (p[k_sz(i)] < 0x80) { i++; continue; }
        int l = k_u8_len(p + k_sz(i), n - i);
        if (!l) return false;
        i += l;
    }
    return true;
}
/* hash de claves de Map: SipHash-1-3 (Text) y splitmix64 (Int) con semilla secreta por proceso, tomada de
   direcciones de memoria aleatorizadas (ASLR): sin llamadas al sistema ni fuentes de aleatoriedad importadas. */
#define K_SIPROUND do { v0 += v1; v1 = k_rotl(v1, 13); v1 ^= v0; v0 = k_rotl(v0, 32); v2 += v3; v3 = k_rotl(v3, 16); v3 ^= v2; \
    v0 += v3; v3 = k_rotl(v3, 21); v3 ^= v0; v2 += v1; v1 = k_rotl(v1, 17); v1 ^= v2; v2 = k_rotl(v2, 32); } while (0)
static uint64_t k_hash_Text(ktext t) {
    uint64_t v0 = k_seed0 ^ 0x736f6d6570736575ULL, v1 = k_seed1 ^ 0x646f72616e646f6dULL;
    uint64_t v2 = k_seed0 ^ 0x6c7967656e657261ULL, v3 = k_seed1 ^ 0x7465646279746573ULL;
    uint64_t b = ((uint64_t)t.n) << 56; int64_t i = 0;
    for (; i + 8 <= t.n; i += 8) { uint64_t m; memcpy(&m, t.p + k_sz(i), 8); v3 ^= m; K_SIPROUND; v0 ^= m; }
    uint64_t last = 0;
    for (int j = 0; i + j < t.n; j++) last |= (uint64_t)t.p[k_sz(i + j)] << (8 * j);
    b |= last; v3 ^= b; K_SIPROUND; v0 ^= b; v2 ^= 0xff; K_SIPROUND; K_SIPROUND; K_SIPROUND;
    return v0 ^ v1 ^ v2 ^ v3;
}
static uint64_t k_hash_Int(int64_t x) { return k_mix64((uint64_t)x ^ k_seed0); }

/* kbuf: búfer de construcción con crecimiento geométrico (formatear cuesta O(n)) */
/* heap = 1: búfer de malloc contado contra el límite (salida de print, text()); heap = 2: fijo en la pila */
typedef struct { unsigned char *p; int64_t n, cap; int heap; } kbuf;
static void kb_put(kbuf *b, const unsigned char *s, int64_t n) {
    if (n <= 0) return;
    int64_t need;
    if (__builtin_add_overflow(b->n, n, &need)) k_panic(0, "texto demasiado grande");
    if (need > b->cap) {
        if (b->heap != 1) k_panic(0, "error interno de formato");
        int64_t cap = b->cap < 64 ? 64 : b->cap;
        while (cap < need) { if (cap > INT64_MAX / 2) { cap = need; break; } cap *= 2; }
        {
            size_t used = k_mem_used + K_OVERHEAD;
            if ((size_t)cap > TENAXO_MEM_LIMIT || used > TENAXO_MEM_LIMIT - (size_t)cap + (size_t)b->cap) k_panic(0, "memoria agotada (límite de Tenaxo)");
            unsigned char *q = realloc(b->p, (size_t)cap);
            if (!q) k_panic(0, "memoria agotada");
            k_mem_used = k_mem_used - (size_t)b->cap + (size_t)cap;
            b->p = q;
        }
        b->cap = cap;
    }
    memcpy(b->p + k_sz(b->n), s, k_sz(n)); b->n = need;
}
static kbuf k_out = { NULL, 0, 0, 1 };
static void k_out_free(void) { free(k_out.p); k_out.p = NULL; }
static void kb_lit(kbuf *b, const char *s) { kb_put(b, (const unsigned char *)s, (int64_t)strlen(s)); }
static void kb_text(kbuf *b, ktext t) { kb_put(b, t.p, t.n); }
static void kb_free(kbuf *b) { if (b->heap == 1 && b->p) { free(b->p); k_mem_used -= (size_t)b->cap; b->p = NULL; b->cap = b->n = 0; } }
static void kb_quote(kbuf *b, ktext t) {
    kb_lit(b, "\"");
    int64_t run = 0;
    for (int64_t i = 0; i < t.n; i++) {
        unsigned char c = t.p[k_sz(i)];
        if (c >= 32 && c != 127 && c != '"' && c != '\\') continue;
        kb_put(b, t.p + k_sz(run), i - run); run = i + 1;
        char e[8];
        if (c == '"' || c == '\\') { e[0] = '\\'; e[1] = (char)c; e[2] = 0; }
        else if (c == '\n') strcpy(e, "\\n"); else if (c == '\t') strcpy(e, "\\t");
        else snprintf(e, sizeof e, "\\x%02x", c);
        kb_lit(b, e);
    }
    kb_put(b, t.p + k_sz(run), t.n - run);
    kb_lit(b, "\"");
}

/* ---------- Int ---------- */
static int64_t k_add(int64_t a, int64_t b, int l) { int64_t r; if (__builtin_add_overflow(a, b, &r)) k_panic(l, "desbordamiento en + (Int)"); return r; }
static int64_t k_sub(int64_t a, int64_t b, int l) { int64_t r; if (__builtin_sub_overflow(a, b, &r)) k_panic(l, "desbordamiento en - (Int)"); return r; }
static int64_t k_mul(int64_t a, int64_t b, int l) { int64_t r; if (__builtin_mul_overflow(a, b, &r)) k_panic(l, "desbordamiento en * (Int)"); return r; }
static int64_t k_div(int64_t a, int64_t b, int l) { if (b == 0) k_panic(l, "división por cero"); if (a == INT64_MIN && b == -1) k_panic(l, "desbordamiento en / (Int)"); return a / b; }
static int64_t k_mod(int64_t a, int64_t b, int l) { if (b == 0) k_panic(l, "módulo por cero"); if (b == -1) return 0; return a % b; }
static int64_t k_neg(int64_t a, int l) { if (a == INT64_MIN) k_panic(l, "desbordamiento en - (Int)"); return -a; }

/* ---------- Dec: rango simétrico [-KD_MAX, KD_MAX]; el valor -2^127 nunca existe ---------- */
static kdec kd_chk(kdec r, int l, const char *m) { if (r < -KD_MAX) k_panic(l, m); return r; }
static kdec kd_add(kdec a, kdec b, int l) { kdec r; if (__builtin_add_overflow(a, b, &r)) k_panic(l, "desbordamiento en + (Dec)"); return kd_chk(r, l, "desbordamiento en + (Dec)"); }
static kdec kd_sub(kdec a, kdec b, int l) { kdec r; if (__builtin_sub_overflow(a, b, &r)) k_panic(l, "desbordamiento en - (Dec)"); return kd_chk(r, l, "desbordamiento en - (Dec)"); }
static kdec kd_neg(kdec a, int l) { (void)l; return -a; }
typedef unsigned __int128 kud;
static kud kd_abs(kdec a) { return a < 0 ? (kud)0 - (kud)a : (kud)a; }
static kdec kd_signed(kud m, bool neg, int l, const char *msg) { if (m > (kud)KD_MAX) k_panic(l, msg); return neg ? -(kdec)m : (kdec)m; }
/* |a|*|b|/ESCALA truncado, sin desbordar intermedios: |a| = ai*E + af */
static kdec kd_mul(kdec a, kdec b, int l) {
    const char *msg = "desbordamiento en * (Dec)";
    kud ua = kd_abs(a), ub = kd_abs(b), E = (kud)KD_SCALE, ai = ua / E, af = ua % E, bi = ub / E, bf = ub % E, x, y, r;
    if (__builtin_mul_overflow(ai, ub, &x)) k_panic(l, msg);
    y = af * bi;                     /* af < 10^12 y bi < 2^128/10^12: cabe */
    if (bi && y / bi != af) k_panic(l, msg);
    kud z = (af * bf) / E;           /* < 10^24 */
    if (__builtin_add_overflow(x, y, &r) || __builtin_add_overflow(r, z, &r)) k_panic(l, msg);
    return kd_signed(r, (a < 0) != (b < 0), l, msg);
}
/* |a|/|b| con 12 decimales truncados; los dígitos se obtienen con sumas (nunca multiplica el resto) */
static kdec kd_div(kdec a, kdec b, int l) {
    const char *msg = "desbordamiento en / (Dec)";
    if (b == 0) k_panic(l, "división por cero");
    kud ua = kd_abs(a), ub = kd_abs(b), q = ua / ub, rem = ua % ub, x, f = 0;
    if (__builtin_mul_overflow(q, (kud)KD_SCALE, &x)) k_panic(l, msg);
    for (int i = 0; i < 12; i++) {
        kud acc = 0; int d = 0;
        for (int k = 0; k < 10; k++) { acc += rem; if (acc >= ub) { acc -= ub; d++; } }  /* acc,rem < ub <= 2^127: no desborda */
        rem = acc; f = f * 10 + (kud)d;
    }
    kud r; if (__builtin_add_overflow(x, f, &r)) k_panic(l, msg);
    return kd_signed(r, (a < 0) != (b < 0), l, msg);
}
static int64_t kd_to_int(kdec a, int l) { kdec q = a / KD_SCALE; if (q > INT64_MAX || q < INT64_MIN) k_panic(l, "Dec demasiado grande para Int"); return (int64_t)q; }
/* redondeo bancario (mitad al par) a 'p' decimales */
static kdec kd_round(kdec a, int64_t p, int l) {
    if (p < 0 || p > 12) k_panic(l, "round(): los decimales deben estar entre 0 y 12");
    if (p == 12) return a;
    kud unit = 1; for (int64_t i = 0; i < 12 - p; i++) unit *= 10;
    kud m = kd_abs(a), q = m / unit, r = m % unit, half = unit / 2;
    if (r > half || (r == half && (q & 1))) q += 1;
    kud out; if (__builtin_mul_overflow(q, unit, &out)) k_panic(l, "desbordamiento en round()");
    return kd_signed(out, a < 0, l, "desbordamiento en round()");
}

/* ---------- formato ---------- */
static void k_fmt_Int(kbuf *b, int64_t v) { char s[32]; int n = snprintf(s, sizeof s, "%lld", (long long)v); kb_put(b, (unsigned char *)s, n); }
static void k_fmt_Bool(kbuf *b, bool v) { kb_lit(b, v ? "true" : "false"); }
static void k_fmt_Text(kbuf *b, ktext v) { kb_text(b, v); }
static void k_fmt_Dec(kbuf *b, kdec v) {
    char s[64]; int n = 0; kud u = kd_abs(v), ip = u / 1000000000000ULL, fp = u % 1000000000000ULL; char f[13];
    for (int i = 11; i >= 0; i--) { f[i] = (char)('0' + (int)(fp % 10)); fp /= 10; }
    f[12] = 0;
    int e = 11;
    while (e > 0 && f[e] == '0') { e--; }      /* recorta ceros finales */
    f[e + 1] = 0;
    if (e == 0) { f[1] = 0; f[0] = *f ? f[0] : '0'; } /* nunca vacío tras el punto */
    char ib[48]; int in = 0;
    do { ib[in++] = (char)('0' + (int)(ip % 10)); ip /= 10; } while (ip);
    if (v < 0) { s[n++] = '-'; }
    while (in) { s[n++] = ib[--in]; }
    s[n++] = '.';
    for (int i = 0; f[i]; i++) { s[n++] = f[i]; }
    kb_put(b, (unsigned char *)s, n);
}
static ktext k_text_Int(int64_t v) { char s[32]; int n = snprintf(s, sizeof s, "%lld", (long long)v); return k_copy((unsigned char *)s, n); }
static ktext k_text_Dec(kdec v) { unsigned char s[64]; kbuf b = { s, 0, sizeof s, 2 }; k_fmt_Dec(&b, v); return k_copy(s, b.n); }
static ktext k_text_Bool(bool v) { return v ? k_static((const unsigned char *)"true", 4) : k_static((const unsigned char *)"false", 5); }
/* text(xs) para List/Maybe/Result/struct: formatea con k_fmtv_T y copia a Text */
#define K_TENAXO_TEXTVAL(FMT, VAL) ({ kbuf _b = { NULL, 0, 0, 1 }; FMT(&_b, VAL); ktext _r = k_copy(_b.p, _b.n); kb_free(&_b); _r; })
"""


PRELUDE_TEST = r"""
/* (H8) fallo de un assert dentro de un `test fn`: una línea TENAXO-TEST en stderr (la lee `tenaxo test`) y el código 72 */
__attribute__((noreturn)) static void k_test_fail(int line, const char *what, const unsigned char *p, int64_t n) {
    if (k_flush_raw() != 0) { _exit(74); }
    char b[1024];
    int m = snprintf(b, sizeof b, "\001TENAXO-TEST\t%d\t%.600s\t", line, what);     /* what: ≤ 101 caracteres (≤ 404 bytes) + «assert_eq(…)» */
    if (m < 0) m = 0;
    if ((size_t)m > sizeof b - 330) m = (int)(sizeof b - 330);
    int64_t top = n < 300 ? n : 300;
    if (p && top < n) while (top > 0 && (p[top] & 0xC0) == 0x80) top--;     /* sin partir un carácter UTF-8 */
    for (int64_t i = 0; p && i < top; i++) { unsigned char c = p[i]; b[m++] = (c < 32 || c == 127) ? ' ' : (char)c; }
    b[m++] = '\n';
    k_write_all(2, b, (size_t)m);
    _exit(72);
}
"""

# (H8 fix2 n1) Canal de diagnóstico de `tenaxo test`: SOLO los binarios de `tenaxo test` (test_mode == "run") llevan este PRELUDE
# modificado. `tenaxo test` abre una tubería, la hereda el test en el descriptor TENAXO_TEST_CHAN (>= 3) y todo lo que el runtime de Tenaxo
# escribe en stderr como diagnóstico (mensaje de error de ejecución, registro del assert, desbordamiento de pila, memoria agotada...)
# se escribe TAMBIÉN en ella. El texto que un test escribe con write_err va por write(2) directo, nunca por este canal; un programa
# Tenaxo no puede abrir ni escribir ese descriptor. `tenaxo test` diagnostica un test SOLO con lo que llega por el canal. El C de
# run/build no cambia (el PRELUDE normal es byte a byte el de antes) ni importa nada nuevo (getenv/atoi ya estaban).
_KWA_OLD = "static void k_write_all(int fd, const char *s, size_t n) { while (n) { ssize_t w = write(fd, s, n); if (w <= 0) return; s += w; n -= (size_t)w; } }\n"
_KWA_NEW = (
    "static int k_chan = -1;     /* (tenaxo test) descriptor del canal de diagnóstico, -1 si no hay */\n"
    "static void k_write_raw(int fd, const char *s, size_t n) { while (n) { ssize_t w = write(fd, s, n); if (w <= 0) return; s += w; n -= (size_t)w; } }\n"
    "static void k_write_all(int fd, const char *s, size_t n) { k_write_raw(fd, s, n); if (fd == 2 && k_chan > 2) k_write_raw(k_chan, s, n); }\n"
    "static void k_chan_init(void) { const char *c = getenv(\"TENAXO_TEST_CHAN\"); if (c && *c) { int v = atoi(c); if (v > 2) k_chan = v; } }\n")
assert PRELUDE.count(_KWA_OLD) == 1
PRELUDE_TESTRUN = PRELUDE.replace(_KWA_OLD, _KWA_NEW)

PRELUDE_CAPS = r"""
/* ---------- E/S con capacidades (H6): `use io` ----------
   El binario recibe las capacidades como banderas al arrancar: --allow read | write | stderr | args | clock | read:DIR |
   write:DIR (también --allow=X). read/write = entrada/salida estándar; stderr = salida de error; args = argumentos del
   programa; clock = reloj; read:DIR/write:DIR = archivos DENTRO de DIR. Lo que va después de `--` son los argumentos del
   programa (solo los ve con --allow args). Cualquier otra cosa es un error de uso (código 2). Sin banderas, las
   funciones io devuelven Err (valor). */
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <sys/random.h>
#ifndef O_PATH
#define O_PATH 010000000          /* Linux: descriptor «solo ruta» (no exige permiso de lectura de la carpeta) */
#endif
#define K_CAP_READ 1
#define K_CAP_WRITE 2
#define K_CAP_RDIR 4
#define K_CAP_WDIR 8
#define K_CAP_ARGS 16
#define K_CAP_STDERR 32
#define K_CAP_CLOCK 64
#define K_CAP_NET 128
#define K_MAX_NET_HOSTS 16
static int k_fd_r = -1, k_fd_w = -1;
/* v0.4: --allow net:HOST (hasta 16, comparación exacta sin mayúsculas/minúsculas) o --allow net (cualquier host) */
static const char *k_net_hosts[K_MAX_NET_HOSTS];
static int k_net_nhosts = 0;
static bool k_net_any = false;
static char **k_prog_argv = NULL;      /* argumentos del programa (los que van después de `--`) */
static int k_prog_argc = 0;
/* Texto ajeno (un argumento, una ruta) dentro de un mensaje: sin caracteres de control, igual que vis() en tenaxo.py (C0, DEL, C1,
   controles bidireccionales, U+2028/2029, BOM y bytes que no son UTF-8 se escriben \\x1b, \\u202e...), como mucho 200 bytes. */
static void k_write_vis(const char *a) {
    const unsigned char *p = (const unsigned char *)a;
    int64_t n = (int64_t)strlen(a), i = 0;
    while (i < n && i < 200) {
        int l = k_u8_len(p + k_sz(i), n - i);
        unsigned c = p[k_sz(i)];
        if (l == 2) c = (c & 0x1Fu) << 6 | (p[k_sz(i + 1)] & 0x3Fu);
        else if (l == 3) c = (c & 0x0Fu) << 12 | (p[k_sz(i + 1)] & 0x3Fu) << 6 | (p[k_sz(i + 2)] & 0x3Fu);
        else if (l == 4) c = 0x10000u;       /* ninguno de los filtrados pasa de U+FFFF */
        char b[16];
        int m = 0;
        if (c == '\t' || c == '\n') m = snprintf(b, sizeof b, "\\%c", c == '\t' ? 't' : 'n');
        else if (l == 0 || c < 0x20 || (c >= 0x7F && c <= 0x9F)) m = snprintf(b, sizeof b, "\\x%02x", c);
        else if (c == 0x61C || c == 0x200E || c == 0x200F || (c >= 0x2028 && c <= 0x202E) || (c >= 0x2066 && c <= 0x2069) || c == 0xFEFF)
            m = snprintf(b, sizeof b, "\\u%04x", c);
        if (m > 0) k_write_all(2, b, (size_t)m); else k_write_all(2, a + k_sz(i), (size_t)l);
        i += l ? l : 1;
    }
}
__attribute__((noreturn)) static void k_usage(const char *m, const char *a) {
    k_write_all(2, "tenaxo: ", 8); k_write_all(2, m, strlen(m));
    if (a) { k_write_all(2, " '", 2); k_write_vis(a); k_write_all(2, "'", 1); }
    static const char h[] = "\nuso: programa [--allow read|write|stderr|args|clock|net|net:HOST|read:DIR|write:DIR]... [-- argumentos...]\n";
    k_write_all(2, h, sizeof h - 1);
    _exit(2);
}
static int64_t k_parse_args(int argc, char **argv) {
    int64_t caps = 0;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i], *v;
        if (strcmp(a, "--") == 0) { k_prog_argv = argv + i + 1; k_prog_argc = argc - i - 1; break; }
        if (strcmp(a, "--allow") == 0) { if (i + 1 >= argc) k_usage("falta el valor de", a); v = argv[++i]; }
        else if (strncmp(a, "--allow=", 8) == 0) v = a + 8;
        else k_usage("argumento no reconocido", a);
        if (strcmp(v, "read") == 0) caps |= K_CAP_READ;
        else if (strcmp(v, "write") == 0) caps |= K_CAP_WRITE;
        else if (strcmp(v, "stderr") == 0) caps |= K_CAP_STDERR;
        else if (strcmp(v, "args") == 0) caps |= K_CAP_ARGS;
        else if (strcmp(v, "clock") == 0) caps |= K_CAP_CLOCK;
        else if (strcmp(v, "net") == 0) { k_net_any = true; caps |= K_CAP_NET; }
        else if (strncmp(v, "net:", 4) == 0) {
            const char *h = v + 4;
            size_t hl = strlen(h);
            if (hl == 0 || hl > 253) k_usage("host no válido en", v);
            for (size_t j = 0; j < hl; j++) {
                unsigned char c = (unsigned char)h[j];
                if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-'))
                    k_usage("host no válido (solo letras, cifras, '.' y '-') en", v);
            }
            if (k_net_nhosts == K_MAX_NET_HOSTS) k_usage("demasiados --allow net:HOST (máx. 16):", v);
            k_net_hosts[k_net_nhosts++] = h;
            caps |= K_CAP_NET;
        }
        else if (strncmp(v, "read:", 5) == 0 || strncmp(v, "write:", 6) == 0) {
            bool r = v[0] == 'r';
            const char *d = v + (r ? 5 : 6);
            if (!*d) k_usage("falta el directorio en", v);
            if ((r ? k_fd_r : k_fd_w) >= 0) k_usage("solo se admite un directorio capa por tipo de acceso:", v);
#if K_FILES
            int fd = open(d, O_PATH | O_DIRECTORY | O_CLOEXEC);
            /* o2-r6: si el invocador cerró stdin/stdout/stderr (`2>&-`), open() devolvería 0, 1 o 2 y el directorio capa
               ocuparía ese número (los errores de salida K088/K095 irían a un descriptor que no es el suyo). Se reabre hasta
               obtener uno >= 3 y se sueltan los bajos: un descriptor 0–2 cerrado sigue cerrado (error 74 / K095, como antes);
               no se redirige a /dev/null ni se importa nada nuevo. */
            int hold[3], nh = 0;
            while (fd >= 0 && fd < 3) { hold[nh++] = fd; fd = open(d, O_PATH | O_DIRECTORY | O_CLOEXEC); }
            for (int j = 0; j < nh; j++) close(hold[j]);
            if (fd < 0) k_usage("no se puede abrir el directorio capa", d);
            if (r) { k_fd_r = fd; caps |= K_CAP_RDIR; } else { k_fd_w = fd; caps |= K_CAP_WDIR; }
#else
            /* el programa no usa archivos: la capacidad no se abre (el binario no importa open) */
            if (r) { k_fd_r = 0; } else { k_fd_w = 0; }
#endif
        }
        else k_usage("capacidad no válida", v);
    }
    return caps;
}
#define K_ERR_TEXT(s) k_static((const unsigned char *)(s), (int64_t)(sizeof(s) - 1))
"""

PRELUDE_FILES = r"""
#define K_MAX_FILE ((int64_t)64 << 20)
/* mensaje para un errno de archivo (Err como valor) */
static ktext k_errmsg(int e) {
    switch (e) {
    case ENOENT: return K_ERR_TEXT("K092: el archivo o una carpeta de la ruta no existe");
    case EACCES: case EPERM: return K_ERR_TEXT("K092: permiso denegado");
    case ELOOP: return K_ERR_TEXT("K092: enlace simbólico no permitido en la ruta");
    case ENOTDIR: return K_ERR_TEXT("K092: un componente de la ruta no es una carpeta (o es un enlace simbólico)");
    case EISDIR: return K_ERR_TEXT("K092: es una carpeta, no un archivo");
    case ENXIO: case ENODEV: return K_ERR_TEXT("K092: no es un archivo regular");
    case ENOSYS: return K_ERR_TEXT("K092: no se puede abrir el archivo con seguridad: falta /proc (o no es procfs)");
    case EMLINK: return K_ERR_TEXT("K092: el archivo tiene varios enlaces duros: no se escribe");
    case EEXIST: return K_ERR_TEXT("K092: no se pudo crear el archivo temporal de escritura (32 nombres ocupados)");
    case ENOSPC: return K_ERR_TEXT("K092: disco lleno");
    case EROFS: return K_ERR_TEXT("K092: sistema de archivos de solo lectura");
    case EFBIG: return K_ERR_TEXT("K092: archivo demasiado grande");
    case ENAMETOOLONG: return K_ERR_TEXT("K092: nombre demasiado largo");
    case EMFILE: case ENFILE: return K_ERR_TEXT("K092: demasiados archivos abiertos");
    default: { char b[64]; int n = snprintf(b, sizeof b, "K092: error de E/S (código %d)", e); return k_copy((unsigned char *)b, n > 0 ? n : 0); }
    }
}
/* Abre el MISMO inodo que `pf` (un fd O_PATH ya comprobado como archivo regular) con `fl`, vía /proc/self/fd/<pf>: no se
   vuelve a resolver el nombre, así que no hay ventana entre comprobar y abrir (un inodo regular no puede pasar a ser una
   FIFO). Sin /proc montado no hay forma segura de hacerlo: ENOSYS («K092: falta /proc»). Cierra `pf`. */
#ifndef PROC_SUPER_MAGIC
#define PROC_SUPER_MAGIC 0x9fa0
#endif
static int k_reopen(int pf, const struct stat *a, int fl) {
    /* m3-r5: /proc se abre UNA vez como descriptor (O_PATH|O_DIRECTORY|O_NOFOLLOW), se comprueba con fstatfs que ESE
       descriptor es procfs, y «self/fd/N» se resuelve con openat() desde él: no hay un segundo recorrido de «/proc» por
       nombre. Un /proc que sea un tmpfs (con self/ como enlace a otro procfs, o con enlaces a un archivo de fuera) da
       f_type != PROC_SUPER_MAGIC y se rechaza ANTES de abrir nada con él. */
    int procfd = open("/proc", O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    struct statfs sf;
    if (procfd < 0 || fstatfs(procfd, &sf) != 0 || (unsigned long)sf.f_type != (unsigned long)PROC_SUPER_MAGIC) {
        if (procfd >= 0) close(procfd);
        close(pf); errno = ENOSYS; return -1;
    }
    char pp[48];
    snprintf(pp, sizeof pp, "self/fd/%d", pf);
    int fd = openat(procfd, pp, (fl & ~O_NOFOLLOW) | O_CLOEXEC, 0);     /* modo 0: no entra el envoltorio __open_2 */
    int er = errno;
    close(procfd);
    close(pf);
    if (fd < 0) { errno = er == ENOENT ? ENOSYS : er; return -1; }
    struct stat b;
    if (fstat(fd, &b) != 0 || b.st_dev != a->st_dev || b.st_ino != a->st_ino) { close(fd); errno = ENXIO; return -1; }
    return fd;
}
/* Lectura del archivo final: primero se mira qué es el destino con O_PATH|O_NOFOLLOW (sin abrirlo: abrir una FIFO para
   leer ya desbloquea a su escritor y este recibe EPIPE; O_NONBLOCK no lo evita) y solo si es regular se abre. Un enlace
   simbólico es ELOOP y cualquier otra cosa que no sea un archivo regular (carpeta, FIFO, dispositivo, socket) es ENXIO
   («no es un archivo regular»), sin abrirla; no existe → ENOENT. La apertura NO vuelve a resolver el nombre: se abre el fd
   O_PATH ya comprobado vía /proc/self/fd/N (k_reopen), así que no hay ventana entre comprobar y abrir; sin /proc: K092.
   (La ESCRITURA no abre nunca un archivo existente: ver k_write_in.) */
static int k_open_leaf(int dfd, const char *name, int oflags, mode_t mode) {
    (void)mode;
    const int base = O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK | O_NOCTTY;
    int pf = openat(dfd, name, O_PATH | O_NOFOLLOW | O_CLOEXEC);
    if (pf < 0) return -1;
    struct stat a;
    if (fstat(pf, &a) != 0) { int er = errno; close(pf); errno = er; return -1; }
    if (S_ISLNK(a.st_mode)) { close(pf); errno = ELOOP; return -1; }
    if (!S_ISREG(a.st_mode)) { close(pf); errno = ENXIO; return -1; }
    return k_reopen(pf, &a, oflags | base);
}
/* Resuelve `p` DENTRO del directorio capa `base` (relativo, sin '..', sin '/' inicial ni final, sin NUL). Cada carpeta
   intermedia se abre con openat(O_PATH|O_NOFOLLOW|O_DIRECTORY) (basta el permiso de paso `x`) desde la anterior: un enlace
   simbólico en cualquier punto de la ruta la rechaza, y no hay carrera entre comprobar y abrir. Devuelve 0 con el fd de la
   carpeta que contiene el archivo (*dfd; hay que cerrarlo si *own) y el nombre final (*leaf, dentro de `buf`); o -1 con
   *why (ruta rechazada) o errno. */
static int k_walk(int base, ktext p, char *buf, char **leaf, int *dfd_out, bool *own_out, const char **why) {
    *why = NULL;
    if (p.n <= 0) { *why = "K091: ruta no permitida: vacía"; return -1; }
    if (p.n > 4096) { *why = "K091: ruta no permitida: demasiado larga (máx. 4096 bytes)"; return -1; }
    if (memchr(p.p, 0, k_sz(p.n))) { *why = "K091: ruta no permitida: contiene un byte nulo"; return -1; }
    if (p.p[0] == '/') { *why = "K091: ruta no permitida: es absoluta"; return -1; }
    if (p.p[k_sz(p.n) - 1] == '/') { *why = "K091: ruta no permitida: no nombra un archivo (termina en '/')"; return -1; }
    memcpy(buf, p.p, k_sz(p.n)); buf[k_sz(p.n)] = 0;
    char *comps[2049]; int nc = 0;
    for (char *q = buf; *q; ) {
        char *e = strchr(q, '/');
        size_t l = e ? (size_t)(e - q) : strlen(q);
        char *next = e ? e + 1 : q + l;
        if (e) *e = 0;
        if (l == 2 && q[0] == '.' && q[1] == '.') { *why = "K091: ruta no permitida: contiene '..'"; return -1; }
        if (l > 0 && !(l == 1 && q[0] == '.')) comps[nc++] = q;
        q = next;
    }
    if (nc == 0) { *why = "K091: ruta no permitida: no nombra un archivo"; return -1; }
    int dfd = base; bool own = false;
    for (int i = 0; i < nc - 1; i++) {
        int nfd = openat(dfd, comps[i], O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        int er = errno;
        if (own) close(dfd);
        if (nfd < 0) { errno = er; return -1; }
        dfd = nfd; own = true;
    }
    *leaf = comps[nc - 1]; *dfd_out = dfd; *own_out = own;
    return 0;
}
/* Abre para LEER `p` dentro de la capa `base`. Devuelve el fd, o -1 con *why o errno. El llamador exige que sea regular. */
static int k_open_in(int base, ktext p, int oflags, mode_t mode, const char **why) {
    char buf[4097]; char *leaf; int dfd; bool own;
    if (k_walk(base, p, buf, &leaf, &dfd, &own, why) != 0) return -1;
    int fd = k_open_leaf(dfd, leaf, oflags, mode);
    int er = errno;
    if (own) close(dfd);
    errno = er;
    return fd;
}
/* ESCRITURA: nunca se abre un archivo que ya existe. Se mira el destino con O_PATH|O_NOFOLLOW (enlace simbólico, carpeta,
   FIFO o dispositivo se rechazan sin tocarlos; un archivo con varios enlaces duros o sin permiso de escritura, también), se
   escribe todo en un archivo NUEVO de la misma carpeta (O_CREAT|O_EXCL|O_NOFOLLOW, un inodo creado por nosotros) y se
   coloca con renameat() encima del nombre. Lo que haya en ese nombre en ese instante (aunque sea un enlace duro a un archivo
   de fuera de la capa, que un atacante crea y borra en bucle) se reemplaza como entrada de carpeta: su inodo no se abre ni
   se escribe. Devuelve los bytes escritos, o -1 con *why o errno. */
static int64_t k_write_in(int base, ktext p, ktext data, const char **why) {
    char buf[4097]; char *leaf; int dfd; bool own;
    if (k_walk(base, p, buf, &leaf, &dfd, &own, why) != 0) return -1;
    int64_t res = -1; int er = 0;
    mode_t mode = 0600; bool exists = false; gid_t gid_old = 0;
    int pf = openat(dfd, leaf, O_PATH | O_NOFOLLOW | O_CLOEXEC);
    if (pf >= 0) {
        struct stat a;
        int fe = fstat(pf, &a) != 0 ? errno : 0;
        close(pf);
        if (fe) { er = fe; goto out; }
        if (S_ISLNK(a.st_mode)) { er = ELOOP; goto out; }
        if (S_ISDIR(a.st_mode)) { er = EISDIR; goto out; }
        if (!S_ISREG(a.st_mode)) { er = ENXIO; goto out; }
        if (a.st_nlink > 1) { er = EMLINK; goto out; }
        if (faccessat(dfd, leaf, W_OK, 0) != 0) { er = errno; goto out; }      /* como antes: un 0444 no se pisa por tener la carpeta abierta */
        mode = a.st_mode & 0777; gid_old = a.st_gid; exists = true;
    } else if (errno != ENOENT) { er = errno; goto out; }
    {
        /* m4-r5: nombre temporal ".tenaxo-w.<64 bits del kernel>" (getrandom): ninguna dirección de memoria (no filtra el ASLR)
           ni un contador predecible; O_EXCL decide, y se reintenta con un nombre nuevo si ya existe (hasta 32 veces). Si
           getrandom no está disponible (seccomp, kernel viejo) se usa un contador de proceso mezclado: el nombre sigue siendo
           único por O_EXCL, solo que predecible (un atacante con escritura en la capa ya puede ocupar nombres: EEXIST). */
        static uint64_t ctr = 0;
        char tmp[48]; int fd = -1;
        for (int i = 0; i < 32 && fd < 0; i++) {
            uint64_t rnd = 0;
            ssize_t g = getrandom(&rnd, sizeof rnd, GRND_NONBLOCK);
            if (g != (ssize_t)sizeof rnd) rnd = k_mix64(++ctr ^ k_seed0);
            snprintf(tmp, sizeof tmp, ".tenaxo-w.%016llx", (unsigned long long)rnd);
            fd = openat(dfd, tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC | O_NOCTTY, 0600);
            if (fd < 0 && errno != EEXIST) { er = errno; goto out; }
        }
        if (fd < 0) { er = EEXIST; goto out; }
        if (exists) {
            /* m1-r5: el archivo nuevo tiene el grupo del proceso (o el de la carpeta si es setgid). Se intenta devolverle el
               grupo del archivo sustituido (fchown, solo posible si el proceso es miembro del grupo o es root); si no se
               puede, se QUITAN los bits de grupo (mode & ~070): así los permisos de grupo nunca pasan a otro grupo. */
            struct stat nb;
            if (fstat(fd, &nb) != 0) { er = errno; close(fd); unlinkat(dfd, tmp, 0); goto out; }
            if (nb.st_gid != gid_old && fchown(fd, (uid_t)-1, gid_old) != 0) mode &= ~(mode_t)070;
            if (fchmod(fd, mode) != 0) { er = errno; close(fd); unlinkat(dfd, tmp, 0); goto out; }
        }
        int64_t n = 0;
        while (n < data.n) {
            ssize_t w = write(fd, data.p + k_sz(n), k_sz(data.n - n));
            if (w < 0 && errno == EINTR) continue;
            if (w <= 0) { er = w < 0 ? errno : EIO; close(fd); unlinkat(dfd, tmp, 0); goto out; }
            n += w;
        }
        if (close(fd) != 0) { er = errno; unlinkat(dfd, tmp, 0); goto out; }
        if (renameat(dfd, tmp, dfd, leaf) != 0) { er = errno; unlinkat(dfd, tmp, 0); goto out; }
        res = n;
    }
out:
    if (own) close(dfd);
    errno = er;
    return res;
}
"""

IO_C = {
"read_line": r"""
static @RML@ k_io_read_line(int64_t caps, int line) {
    if (!(caps & K_CAP_READ)) return (@RML@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow read") };
    int64_t n = 0;
    int st = k_read_line_raw(&n, line);
    if (st == 1) return (@RML@){ .ok = true, .v = (@MT@){ .has = false } };
    if (st == 2) return (@RML@){ .ok = false, .err = K_ERR_TEXT("K094: línea de entrada demasiado larga (máx. 16 MiB); se descartó") };
    if (st == 3) return (@RML@){ .ok = false, .err = K_ERR_TEXT("K094: error al leer la entrada") };
    if (!k_utf8_valid(k_line_buf, n)) return (@RML@){ .ok = false, .err = K_ERR_TEXT("K093: la línea no es UTF-8 válido; se descartó") };
    return (@RML@){ .ok = true, .v = (@MT@){ .has = true, .v = k_copy(k_line_buf, n) } };
}
""",
"write": r"""
static @RI@ k_io_write(int64_t caps, ktext t, bool nl) {
    if (!(caps & K_CAP_WRITE)) return (@RI@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow write") };
    k_write_out(t.p, t.n);
    if (nl) k_write_out((const unsigned char *)"\n", 1);
    return (@RI@){ .ok = true, .v = t.n + (nl ? 1 : 0) };
}
""",
"write_err": r"""
/* stderr es una capacidad (--allow stderr) como stdout: con `use io` el programa no tiene ninguna salida por defecto. Escribe los
   bytes tal cual (sin salto de línea), directamente en el descriptor 2 (sin búfer propio) tras vaciar lo pendiente de
   stdout, para que el orden entre las dos salidas sea el del programa. Un fallo (descriptor cerrado, tubería rota, disco
   lleno) es un Err, no un aborto: quien no puede avisar por stderr no debe morir por ello. */
static @RI@ k_io_write_err(int64_t caps, ktext t) {
    if (!(caps & K_CAP_STDERR)) return (@RI@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow stderr") };
    (void)k_flush_raw();        /* si stdout está roto, el aborto 74 llega en su propio vaciado */
    int64_t n = 0;
    while (n < t.n) {
        ssize_t w = write(2, t.p + k_sz(n), k_sz(t.n - n));
        if (w < 0 && errno == EINTR) continue;
        if (w <= 0) return (@RI@){ .ok = false, .err = K_ERR_TEXT("K095: no se pudo escribir en la salida de error") };
        n += w;
    }
    return (@RI@){ .ok = true, .v = n };
}
""",
"http_get": "", "http_post": "",
"args": r"""
/* args(ctx): los argumentos que el invocador puso después de `--`, como Text UTF-8 válido; un argumento que no lo sea
   hace Err K093 (todo el resultado), igual que la entrada de read_line. No incluye el nombre del programa. */
static @RLT@ k_io_args(int64_t caps) {
    if (!(caps & K_CAP_ARGS)) return (@RLT@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow args") };
    for (int i = 0; i < k_prog_argc; i++)
        if (!k_utf8_valid((const unsigned char *)k_prog_argv[i], (int64_t)strlen(k_prog_argv[i])))
            return (@RLT@){ .ok = false, .err = K_ERR_TEXT("K093: un argumento no es UTF-8 válido") };
    @LT@ xs = (@LT@){0};
    if (k_prog_argc > 0) {
        xs = @LT@_grow(xs, k_prog_argc);
        for (int i = 0; i < k_prog_argc; i++) xs.b->data[i] = k_copy((const unsigned char *)k_prog_argv[i], (int64_t)strlen(k_prog_argv[i]));
        xs.b->used = k_prog_argc; xs.len = k_prog_argc;
    }
    return (@RLT@){ .ok = true, .v = xs };
}
""",
"now_ms": r"""
/* now_ms(ctx): milisegundos desde el 1-1-1970 UTC (CLOCK_REALTIME, el reloj de pared: puede saltar si alguien lo cambia). */
#include <time.h>
static @RI@ k_io_now_ms(int64_t caps) {
    if (!(caps & K_CAP_CLOCK)) return (@RI@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow clock") };
    struct timespec ts;
    if (clock_gettime(CLOCK_REALTIME, &ts) != 0) return (@RI@){ .ok = false, .err = K_ERR_TEXT("K096: no se pudo leer el reloj") };
    return (@RI@){ .ok = true, .v = (int64_t)ts.tv_sec * 1000 + (int64_t)(ts.tv_nsec / 1000000) };
}
""",
"read_file": r"""
static @RT@ k_io_read_file(int64_t caps, ktext path) {
    if (!(caps & K_CAP_RDIR)) return (@RT@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow read:DIR") };
    const char *why; int fd = k_open_in(k_fd_r, path, O_RDONLY, 0, &why);
    if (fd < 0) return (@RT@){ .ok = false, .err = why ? k_copy((const unsigned char *)why, (int64_t)strlen(why)) : k_errmsg(errno) };
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) { close(fd); return (@RT@){ .ok = false, .err = K_ERR_TEXT("K092: no es un archivo regular") }; }
    if (st.st_size > K_MAX_FILE) { close(fd); return (@RT@){ .ok = false, .err = K_ERR_TEXT("K092: archivo demasiado grande (máx. 64 MiB)") }; }
    int64_t size = (int64_t)st.st_size;
    if (size == 0) { close(fd); return (@RT@){ .ok = true, .v = K_EMPTY }; }
    if ((size_t)size + sizeof(ktbuf) + K_OVERHEAD > TENAXO_MEM_LIMIT - k_mem_used) { close(fd); return (@RT@){ .ok = false, .err = K_ERR_TEXT("K092: no cabe en la memoria del programa") }; }
    ktbuf *b = k_new_tbuf(size);
    int64_t n = 0;
    while (n < size) {
        ssize_t r = read(fd, b->data + k_sz(n), k_sz(size - n));
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) { int e = errno; close(fd); k_dec(&b->h); return (@RT@){ .ok = false, .err = k_errmsg(e) }; }
        if (r == 0) break;
        n += r;
    }
    close(fd);
    if (n == 0) { k_dec(&b->h); return (@RT@){ .ok = true, .v = K_EMPTY }; }
    if (!k_utf8_valid(b->data, n)) { k_dec(&b->h); return (@RT@){ .ok = false, .err = K_ERR_TEXT("K093: el archivo no es UTF-8 válido") }; }
    b->used = n;
    return (@RT@){ .ok = true, .v = (ktext){ b->data, n, b } };
}
""",
"write_file": r"""
static @RI@ k_io_write_file(int64_t caps, ktext path, ktext data) {
    if (!(caps & K_CAP_WDIR)) return (@RI@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow write:DIR") };
    const char *why; int64_t n = k_write_in(k_fd_w, path, data, &why);
    if (n < 0) return (@RI@){ .ok = false, .err = why ? k_copy((const unsigned char *)why, (int64_t)strlen(why)) : k_errmsg(errno) };
    return (@RI@){ .ok = true, .v = n };
}
""",
}

PRELUDE_HTTP = r"""
/* ---------- v0.4: http_get(ctx, url) y http_post(ctx, url, cuerpo, tipo) con libcurl ----------
   Solo http:// y https:// (sin redirecciones: un 3xx es Err con su código). El host de la URL debe estar en --allow net:HOST
   (o --allow net): la URL se analiza UNA vez con curl_url y curl usa ese mismo análisis (CURLOPT_CURLU), así que el host que se
   comprueba es el host al que se conecta. Límites: 16 MiB de respuesta, 10 s para conectar, 30 s en total. Ok(cuerpo) solo con
   2xx; el cuerpo debe ser UTF-8 válido (K093). Errores de red y códigos que no son 2xx: Err K097 con el motivo. */
#define K_USES_HTTP 1
#include <curl/curl.h>
#include <strings.h>
#define K_HTTP_MAX ((size_t)16 << 20)
typedef struct { unsigned char *p; size_t n, cap; bool big; } k_http_buf;
static size_t k_http_wr(char *d, size_t sz, size_t nm, void *u) {
    k_http_buf *b = (k_http_buf *)u;
    size_t n = sz * nm;
    if (b->n + n > K_HTTP_MAX) { b->big = true; return 0; }
    if (b->n + n > b->cap) {
        size_t c = b->cap ? b->cap : 4096;
        while (c < b->n + n) c *= 2;
        unsigned char *q = realloc(b->p, c);
        if (!q) { b->big = true; return 0; }
        b->p = q; b->cap = c;
    }
    memcpy(b->p + b->n, d, n);
    b->n += n;
    return n;
}
static bool k_http_inited = false;
static void k_http_fini(void) { curl_global_cleanup(); }
static bool k_net_host_ok(const char *h) {
    if (k_net_any) return true;
    for (int i = 0; i < k_net_nhosts; i++) if (strcasecmp(k_net_hosts[i], h) == 0) return true;
    return false;
}
static ktext k_http_err(const char *pre, const char *why) {
    char m[512];
    int n = snprintf(m, sizeof m, "K097: %s%s", pre, why ? why : "");
    if (n < 0) n = 0;
    if ((size_t)n >= sizeof m) n = (int)sizeof m - 1;
    return k_copy((const unsigned char *)m, n);
}
static @RT@ k_io_http(int64_t caps, ktext url, bool post, ktext body, ktext ctype) {
    if (!(caps & K_CAP_NET)) return (@RT@){ .ok = false, .err = K_ERR_TEXT("K090: capacidad denegada: el programa no recibió --allow net:HOST") };
    if (url.n <= 0 || url.n > 8192 || memchr(url.p, 0, k_sz(url.n))
        || (post && ctype.n > 0 && (ctype.n > 200 || memchr(ctype.p, 0, k_sz(ctype.n)) || memchr(ctype.p, '\n', k_sz(ctype.n))
                                   || memchr(ctype.p, '\r', k_sz(ctype.n)))))
        return (@RT@){ .ok = false, .err = K_ERR_TEXT("K097: URL o tipo de contenido no válidos") };
    if (!k_http_inited) {
        if (curl_global_init(CURL_GLOBAL_DEFAULT) != 0) return (@RT@){ .ok = false, .err = K_ERR_TEXT("K097: no se pudo iniciar libcurl") };
        k_http_inited = true; atexit(k_http_fini);
    }
    char *u = malloc(k_sz(url.n) + 1);
    if (!u) k_panic(0, "memoria agotada");
    memcpy(u, url.p, k_sz(url.n)); u[url.n] = 0;
    CURLU *h = curl_url();
    char *scheme = NULL, *host = NULL;
    @RT@ res;
    if (!h || curl_url_set(h, CURLUPART_URL, u, 0) != CURLUE_OK || curl_url_get(h, CURLUPART_SCHEME, &scheme, 0) != CURLUE_OK
        || curl_url_get(h, CURLUPART_HOST, &host, 0) != CURLUE_OK) {
        res = (@RT@){ .ok = false, .err = K_ERR_TEXT("K097: URL no válida") };
        goto out;
    }
    if (strcmp(scheme, "http") != 0 && strcmp(scheme, "https") != 0) {
        res = (@RT@){ .ok = false, .err = K_ERR_TEXT("K097: solo se admiten URLs http:// y https://") };
        goto out;
    }
    if (!k_net_host_ok(host)) {
        res = (@RT@){ .ok = false, .err = k_http_err("capacidad denegada para el host ", host) };
        goto out;
    }
    CURL *c = curl_easy_init();
    if (!c) { res = (@RT@){ .ok = false, .err = K_ERR_TEXT("K097: no se pudo iniciar libcurl") }; goto out; }
    k_http_buf b = {0};
    struct curl_slist *hd = NULL;
    char eb[CURL_ERROR_SIZE]; eb[0] = 0;
    curl_easy_setopt(c, CURLOPT_CURLU, h);
#if LIBCURL_VERSION_NUM >= 0x075500
    curl_easy_setopt(c, CURLOPT_PROTOCOLS_STR, "http,https");
#else
    curl_easy_setopt(c, CURLOPT_PROTOCOLS, (long)(CURLPROTO_HTTP | CURLPROTO_HTTPS));
#endif
    curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 0L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT, 10L);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 30L);
    curl_easy_setopt(c, CURLOPT_NOPROXY, "*");
    curl_easy_setopt(c, CURLOPT_USERAGENT, "tenaxo");
    curl_easy_setopt(c, CURLOPT_ERRORBUFFER, eb);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, k_http_wr);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &b);
    if (post) {
        char th[256];
        snprintf(th, sizeof th, "Content-Type: %.*s", (int)ctype.n, (const char *)ctype.p);
        hd = curl_slist_append(hd, th);
        curl_easy_setopt(c, CURLOPT_HTTPHEADER, hd);
        curl_easy_setopt(c, CURLOPT_POSTFIELDS, (const char *)body.p);
        curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE_LARGE, (curl_off_t)body.n);
    }
    k_flush_out();
    CURLcode rc = curl_easy_perform(c);
    long code = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &code);
    if (b.big) res = (@RT@){ .ok = false, .err = K_ERR_TEXT("K097: respuesta demasiado grande (máx. 16 MiB)") };
    else if (rc != CURLE_OK) res = (@RT@){ .ok = false, .err = k_http_err("", eb[0] ? eb : curl_easy_strerror(rc)) };
    else if (code < 200 || code > 299) { char m[64]; snprintf(m, sizeof m, "HTTP %ld", code); res = (@RT@){ .ok = false, .err = k_http_err(m, NULL) }; }
    else if (!k_utf8_valid(b.p, (int64_t)b.n)) res = (@RT@){ .ok = false, .err = K_ERR_TEXT("K093: la respuesta no es UTF-8 válido") };
    else res = (@RT@){ .ok = true, .v = b.n ? k_copy(b.p, (int64_t)b.n) : K_EMPTY };
    free(b.p);
    curl_slist_free_all(hd);
    curl_easy_cleanup(c);
out:
    curl_free(scheme); curl_free(host);
    if (h) curl_url_cleanup(h);
    free(u);
    return res;
}
"""

PRELUDE_IO = r"""
#define K_MAX_LINE ((int64_t)16 << 20)
static unsigned char *k_line_buf = NULL;
static int64_t k_line_cap = 0;
static void k_line_free(void) { free(k_line_buf); k_line_buf = NULL; }
/* lee una línea en un búfer reutilizable (fuera de la arena). Devuelve 0 = línea en k_line_buf[0..*np), 1 = fin de la
   entrada, 2 = línea de más de 16 MiB (el resto de la línea se descarta), 3 = error de lectura. */
static int k_read_line_raw(int64_t *np, int line) {
    k_flush_out();      /* el prompt escrito antes de leer llega a su destino */
    if (!k_line_buf) { k_line_cap = 4096; k_line_buf = malloc((size_t)k_line_cap); if (!k_line_buf) k_panic(line, "memoria agotada"); atexit(k_line_free); }
    int64_t n = 0; int c; bool big = false;
    while ((c = fgetc(stdin)) != EOF && c != '\n') {
        if (big) continue;
        if (n > K_MAX_LINE) { big = true; continue; }       /* se admite 1 byte extra: un \r final */
        if (n == k_line_cap) {
            unsigned char *q = realloc(k_line_buf, (size_t)k_line_cap * 2);
            if (!q) k_panic(line, "memoria agotada");
            k_line_buf = q; k_line_cap *= 2;
        }
        k_line_buf[n++] = (unsigned char)c;
    }
    if (c == EOF && ferror(stdin)) return 3;       /* el error de stdin es permanente: cada lectura posterior vuelve a dar 3 */
    if (c == EOF && n == 0 && !big) return 1;
    if (big) return 2;
    if (n > 0 && k_line_buf[n - 1] == '\r') n--;
    if (n > K_MAX_LINE) return 2;
    *np = n;
    return 0;
}
/* read_line() de v0.2 (programas sin `use io`): sin comprobar UTF-8; una línea de más de 16 MiB o un error de
   lectura abortan (código 70). */
static M_Text_E k_read_line(int line) {
    int64_t n = 0;
    int st = k_read_line_raw(&n, line);
    if (st == 1) return (M_Text_E){ .has = false };
    if (st == 2) k_panic(line, "línea de entrada demasiado larga (máx. 16 MiB)");
    if (st == 3) k_panic(line, "error al leer la entrada");
    return (M_Text_E){ .has = true, .v = k_copy(k_line_buf, n) };
}
"""

PRELUDE_FROM_CODE = r"""
/* v0.4: from_code(cp) -> Maybe[Text]: el carácter UTF-8 del punto de código cp; None si cp no es un valor escalar Unicode
   (negativo, sustituto U+D800..U+DFFF o mayor que U+10FFFF). Pura y total. */
static M_Text_E k_from_code(int64_t cp) {
    unsigned char b[4]; int64_t n;
    if (cp < 0 || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return (M_Text_E){ .has = false };
    if (cp < 0x80) { b[0] = (unsigned char)cp; n = 1; }
    else if (cp < 0x800) { b[0] = (unsigned char)(0xC0 | (cp >> 6)); b[1] = (unsigned char)(0x80 | (cp & 0x3F)); n = 2; }
    else if (cp < 0x10000) { b[0] = (unsigned char)(0xE0 | (cp >> 12)); b[1] = (unsigned char)(0x80 | ((cp >> 6) & 0x3F));
                             b[2] = (unsigned char)(0x80 | (cp & 0x3F)); n = 3; }
    else { b[0] = (unsigned char)(0xF0 | (cp >> 18)); b[1] = (unsigned char)(0x80 | ((cp >> 12) & 0x3F));
           b[2] = (unsigned char)(0x80 | ((cp >> 6) & 0x3F)); b[3] = (unsigned char)(0x80 | (cp & 0x3F)); n = 4; }
    return (M_Text_E){ .has = true, .v = k_copy(b, n) };
}
"""

PRELUDE_PARSE = r"""
static M_Int_E k_byte_at(ktext t, int64_t i) {
    if (i < 0 || i >= t.n) return (M_Int_E){ .has = false };
    return (M_Int_E){ .has = true, .v = (int64_t)t.p[k_sz(i)] };
}
static M_Int_E k_char_len(ktext t, int64_t i) {
    if (i < 0 || i >= t.n) return (M_Int_E){ .has = false };
    int l = k_u8_len(t.p + k_sz(i), t.n - i);
    return l ? (M_Int_E){ .has = true, .v = l } : (M_Int_E){ .has = false };
}
static M_Int_E k_parse_int(ktext t) {
    int64_t i = 0, v = 0; bool neg = false;
    if (t.n <= 0) return (M_Int_E){ .has = false };
    if (t.p[0] == '-') { neg = true; i = 1; if (t.n == 1) return (M_Int_E){ .has = false }; }
    for (; i < t.n; i++) {
        unsigned char c = t.p[k_sz(i)]; if (c < '0' || c > '9') return (M_Int_E){ .has = false };
        if (__builtin_mul_overflow(v, (int64_t)10, &v) || __builtin_sub_overflow(v, (int64_t)(c - '0'), &v)) return (M_Int_E){ .has = false };
    }
    if (!neg) {
        // "9223372036854775808" acumulado = INT64_MIN; sin '-' delante no es representable
        if (v == INT64_MIN) { return (M_Int_E){ .has = false }; }
        v = -v;
    }
    return (M_Int_E){ .has = true, .v = v };
}
static M_Dec_E k_parse_dec(ktext t) {
    int64_t i = 0, fd = 0; bool neg = false, dot = false, any = false; kud v = 0;
    if (t.n <= 0) return (M_Dec_E){ .has = false };
    if (t.p[0] == '-') { neg = true; i = 1; }
    for (; i < t.n; i++) {
        unsigned char c = t.p[k_sz(i)];
        if (c == '.') { if (dot || !any) return (M_Dec_E){ .has = false }; dot = true; any = false; continue; }
        if (c < '0' || c > '9') return (M_Dec_E){ .has = false };
        if (dot && ++fd > 12) return (M_Dec_E){ .has = false };
        if (__builtin_mul_overflow(v, (kud)10, &v) || __builtin_add_overflow(v, (kud)(c - '0'), &v)) return (M_Dec_E){ .has = false };
        any = true;
    }
    if (!any) return (M_Dec_E){ .has = false };
    for (; fd < 12; fd++) if (__builtin_mul_overflow(v, (kud)10, &v)) return (M_Dec_E){ .has = false };
    if (v > (kud)KD_MAX) return (M_Dec_E){ .has = false };
    return (M_Dec_E){ .has = true, .v = neg ? -(kdec)v : (kdec)v };
}
"""


# ---------------------------------------------------------------- biblioteca de texto (H5b)
# C de cada función (solo se emite la usada). Todas puras y totales: sin abortos salvo «memoria agotada» / «texto demasiado
# grande» (resultado de más de 2^63-1 bytes o del límite de memoria). Trabajan sobre bytes; la noción de «carácter» es la de
# k_u8_len (UTF-8 estricto RFC 3629); un byte que no empieza un carácter válido cuenta como un carácter de 1 byte.
TEXT_DEPS = {"split": ("list",), "chars": ("list",), "upper": ("case",), "lower": ("case",), "trim": ("ws",), "trim_start": ("ws",), "trim_end": ("ws",),
             "pad_left": ("pad",), "pad_right": ("pad",)}
TEXT_C = {
"base": r"""
/* ---------- biblioteca de texto (H5b) ---------- */
extern void *memmem(const void *, size_t, const void *, size_t);
/* M1-r6: cada función de texto que ve el programa (find split join trim… fmt_dec) es una barrera de optimización: `noipa` = ni se
   integra en main ni gcc propaga a su interior los argumentos constantes (IPA-CP, SRA). Con un literal en la llamada, gcc
   integraba el helper, «veía» el literal dentro de k_t_ws_at/k_u8_len/memset y avisaba de lecturas fuera del literal en
   ramas muertas (K901: trim_end(" "), pad_left("a", 3, ""), repeat("ab", 2^62)). El coste es UNA llamada por uso de la función
   (no una por byte: los bucles internos siguen integrados); medido en SPEC §5.6. Excepción: starts_with/ends_with, que solo
   hacen un memcmp con longitud k_sz (la misma forma que kt_eq/kt_cmp, ya sin avisos) y que gcc puede sacar de un bucle. */
#define K_LIB static __attribute__((noipa))
static const unsigned char k_ascii_tab[128] = { """ + ", ".join(str(i) for i in range(128)) + r""" };
/* +1: copia (o referencia) de los bytes [a, b) de t, sin comprobar límites de carácter (misma política de compartir que s[a..b]) */
static ktext k_t_sub(ktext t, int64_t a, int64_t b) {
    if (b <= a) return K_EMPTY;
    if (a == 0 && b == t.n) return k_ret_Text(t);
    if (!t.b) return (ktext){ t.p + k_sz(a), b - a, NULL };
    if ((b - a) * 2 >= t.b->used) { k_inc(&t.b->h); return (ktext){ t.p + k_sz(a), b - a, t.b }; }
    return k_copy(t.p + k_sz(a), b - a);
}
/* +1: siempre copia (los trozos de split/chars no retienen el texto grande); un carácter ASCII no reserva memoria */
static ktext k_t_piece(ktext t, int64_t a, int64_t b) {
    if (b <= a) return K_EMPTY;
    if (b - a == 1 && t.p[k_sz(a)] < 128) return (ktext){ &k_ascii_tab[t.p[k_sz(a)]], 1, NULL };
    return k_copy(t.p + k_sz(a), b - a);
}
static ktext k_t_alloc(int64_t n, ktbuf **out) {      /* texto nuevo de n > 0 bytes sin rellenar */
    ktbuf *nb = k_new_tbuf(n); nb->used = n; *out = nb; return (ktext){ nb->data, n, nb };
}
/* índice del primer `sub` (no vacío) en s a partir de pos, o -1.
   Solo con --sanitize (TENAXO_CHECK_LEAKS / ASan; en modo normal, búsqueda directa, m-b r2).
   Ventanas que se duplican (m1-r6): memmem sobre TODO el resto del texto es lineal en glibc, pero el interceptor de ASan
   (--sanitize) comprueba el rango entero en cada llamada: con una coincidencia por byte, split/replace eran cuadráticos
   (800 k → 3,3 s, 10 MiB > 40 s). Con ventanas de sub.n+256 bytes que se duplican en cada fallo, cada llamada cuesta
   O(distancia hasta la coincidencia + sub.n): el total sigue siendo lineal también bajo ASan. Una coincidencia que cruza el
   borde de una ventana no se pierde: la siguiente ventana empieza en from+len-sub.n+1. */
#if defined(__SANITIZE_ADDRESS__) || defined(TENAXO_CHECK_LEAKS)
static int64_t k_t_next(ktext s, int64_t pos, ktext sub) {
    if (sub.n > s.n - pos) return -1;
    int64_t from = pos, w = sub.n > INT64_MAX - 256 ? INT64_MAX : sub.n + 256;
    for (;;) {
        int64_t rest = s.n - from, len = rest < w ? rest : w;
        const unsigned char *q = memmem(s.p + k_sz(from), k_sz(len), sub.p, k_sz(sub.n));
        if (q) return (int64_t)(q - s.p);
        if (len >= rest) return -1;
        from += len - sub.n + 1;
        w = w > INT64_MAX / 2 ? INT64_MAX : w * 2;
    }
}
#else
/* modo normal (m-b, r2): una sola llamada a memmem sobre el resto del texto, como antes de las ventanas (en glibc es lineal;
   las ventanas solo hacían falta bajo el interceptor de ASan y costaban hasta 1,8× en entradas con coincidencias densas) */
static int64_t k_t_next(ktext s, int64_t pos, ktext sub) {
    if (sub.n > s.n - pos) return -1;
    const unsigned char *q = memmem(s.p + k_sz(pos), k_sz(s.n - pos), sub.p, k_sz(sub.n));
    return q ? (int64_t)(q - s.p) : -1;
}
#endif
/* bytes de un carácter (1..4) que empieza en i; un byte que no empieza un carácter válido es un «carácter» de 1 byte */
static inline int64_t k_t_clen(ktext s, int64_t i) { int l = k_u8_len(s.p + k_sz(i), s.n - i); return l ? l : 1; }
static int64_t k_t_cps(ktext s) { int64_t c = 0; for (int64_t i = 0; i < s.n; i += k_t_clen(s, i)) c++; return c; }
""",
"list": r"""
static @LT@ k_t_list_new(int64_t n) {
    if (n <= 0) return (@LT@){0};
    @LT@ r = @LT@_grow((@LT@){0}, n);
    r.b->used = n; r.len = n;
    return r;
}
""",
"find": r"""
K_LIB @MI@ k_t_find(ktext s, ktext sub) {
    if (sub.n == 0) return (@MI@){ .has = true, .v = 0 };
    int64_t i = k_t_next(s, 0, sub);
    return i < 0 ? (@MI@){ .has = false } : (@MI@){ .has = true, .v = i };
}
""",
"chars": r"""
K_LIB @LT@ k_t_chars(ktext s) {
    int64_t cnt = k_t_cps(s);
    @LT@ r = k_t_list_new(cnt);
    int64_t k = 0;
    for (int64_t i = 0; i < s.n; ) { int64_t l = k_t_clen(s, i); r.b->data[k_sz(k++)] = k_t_piece(s, i, i + l); i += l; }
    return r;
}
""",
"split": r"""
K_LIB @LT@ k_t_split(ktext s, ktext sep) {
    if (sep.n == 0) {          /* separador vacío: un elemento por carácter (como chars; split("", "") == []) */
        int64_t cnt = k_t_cps(s);
        @LT@ r = k_t_list_new(cnt);
        int64_t k = 0;
        for (int64_t i = 0; i < s.n; ) { int64_t l = k_t_clen(s, i); r.b->data[k_sz(k++)] = k_t_piece(s, i, i + l); i += l; }
        return r;
    }
    int64_t cnt = 1, pos = 0, q;
    while ((q = k_t_next(s, pos, sep)) >= 0) { cnt++; pos = q + sep.n; }
    @LT@ r = k_t_list_new(cnt);
    int64_t k = 0; pos = 0;
    while ((q = k_t_next(s, pos, sep)) >= 0) { r.b->data[k_sz(k++)] = k_t_piece(s, pos, q); pos = q + sep.n; }
    r.b->data[k_sz(k)] = k_t_piece(s, pos, s.n);
    return r;
}
""",
"bytes": r"""
K_LIB @LI@ k_t_bytes(ktext s) {
    if (s.n <= 0) return (@LI@){0};
    @LI@ r = @LI@_grow((@LI@){0}, s.n);
    for (int64_t i = 0; i < s.n; i++) r.b->data[k_sz(i)] = s.p[k_sz(i)];
    r.b->used = s.n; r.len = s.n;
    return r;
}
""",
"join": r"""
K_LIB ktext k_t_join(@LT@ xs, ktext sep) {
    if (xs.len == 0) return K_EMPTY;
    if (xs.len == 1) return k_ret_Text(xs.b->data[0]);
    int64_t tot = 0;
    if (__builtin_mul_overflow(sep.n, xs.len - 1, &tot)) k_panic(0, "texto demasiado grande");
    for (int64_t i = 0; i < xs.len; i++) if (__builtin_add_overflow(tot, xs.b->data[k_sz(i)].n, &tot)) k_panic(0, "texto demasiado grande");
    if (tot == 0) return K_EMPTY;
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    unsigned char *w = nb->data;
    for (int64_t i = 0; i < xs.len; i++) {
        if (i && sep.n > 0) { memcpy(w, sep.p, k_sz(sep.n)); w += sep.n; }
        ktext e = xs.b->data[k_sz(i)];
        if (e.n > 0) { memcpy(w, e.p, k_sz(e.n)); w += e.n; }
    }
    return r;
}
""",
"replace": r"""
K_LIB ktext k_t_replace(ktext s, ktext a, ktext b) {
    if (a.n == 0) return k_ret_Text(s);       /* patrón vacío: no se cambia nada (Python insertaría entre cada carácter) */
    int64_t cnt = 0, pos = 0, q;
    while ((q = k_t_next(s, pos, a)) >= 0) { cnt++; pos = q + a.n; }
    if (cnt == 0) return k_ret_Text(s);
    int64_t tot, d;
    if (__builtin_sub_overflow(b.n, a.n, &d) || __builtin_mul_overflow(d, cnt, &d) || __builtin_add_overflow(s.n, d, &tot))
        k_panic(0, "texto demasiado grande");
    if (tot == 0) return K_EMPTY;
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    unsigned char *w = nb->data; pos = 0;
    while ((q = k_t_next(s, pos, a)) >= 0) {
        if (q > pos) { memcpy(w, s.p + k_sz(pos), k_sz(q - pos)); w += q - pos; }
        if (b.n > 0) { memcpy(w, b.p, k_sz(b.n)); w += b.n; }
        pos = q + a.n;
    }
    if (s.n > pos) memcpy(w, s.p + k_sz(pos), k_sz(s.n - pos));
    return r;
}
""",
"starts_with": r"""
static bool k_t_starts_with(ktext s, ktext p) { return p.n <= s.n && (p.n == 0 || memcmp(s.p, p.p, k_sz(p.n)) == 0); }
""",
"ends_with": r"""
static bool k_t_ends_with(ktext s, ktext p) { return p.n <= s.n && (p.n == 0 || memcmp(s.p + k_sz(s.n - p.n), p.p, k_sz(p.n)) == 0); }
""",
"case": r"""
static ktext k_t_case(ktext s, bool up) {      /* solo ASCII: los bytes >= 0x80 no cambian */
    unsigned char lo = up ? 'a' : 'A', hi = up ? 'z' : 'Z';
    int64_t i = 0;
    while (i < s.n && !(s.p[k_sz(i)] >= lo && s.p[k_sz(i)] <= hi)) i++;
    if (i == s.n) return k_ret_Text(s);
    ktbuf *nb; ktext r = k_t_alloc(s.n, &nb);
    memcpy(nb->data, s.p, k_sz(s.n));
    for (; i < s.n; i++) if (nb->data[k_sz(i)] >= lo && nb->data[k_sz(i)] <= hi) nb->data[k_sz(i)] = (unsigned char)(nb->data[k_sz(i)] ^ 0x20);
    return r;
}
""",
"upper": r"""
K_LIB ktext k_t_upper(ktext s) { return k_t_case(s, true); }
""",
"lower": r"""
K_LIB ktext k_t_lower(ktext s) { return k_t_case(s, false); }
""",
"ws": r"""
/* Unicode White_Space completo: U+0009–000D, 0020, 0085, 00A0, 1680, 2000–200A, 2028, 2029, 202F, 205F, 3000 */
static int k_t_ws_at(const unsigned char *p, int64_t n) {       /* bytes del espacio que empieza en p (0 si no hay) */
    if (n <= 0) return 0;
    unsigned c = p[0];
    if (c == 32 || (c >= 9 && c <= 13)) return 1;
    if (c == 0xC2) return (n >= 2 && (p[1] == 0x85 || p[1] == 0xA0)) ? 2 : 0;
    if (n < 3) return 0;
    if (c == 0xE1) return (p[1] == 0x9A && p[2] == 0x80) ? 3 : 0;
    if (c == 0xE2) {
        if (p[1] == 0x80) return ((p[2] >= 0x80 && p[2] <= 0x8A) || p[2] == 0xA8 || p[2] == 0xA9 || p[2] == 0xAF) ? 3 : 0;
        return (p[1] == 0x81 && p[2] == 0x9F) ? 3 : 0;
    }
    if (c == 0xE3) return (p[1] == 0x80 && p[2] == 0x80) ? 3 : 0;
    return 0;
}
static int k_t_ws_end(const unsigned char *p, int64_t n) {      /* bytes del espacio que termina en p+n (0 si no hay) */
    if (n >= 1 && k_t_ws_at(p + k_sz(n - 1), 1) == 1) return 1;
    if (n >= 2 && k_t_ws_at(p + k_sz(n - 2), 2) == 2) return 2;
    if (n >= 3 && k_t_ws_at(p + k_sz(n - 3), 3) == 3) return 3;
    return 0;
}
""",
"trim": r"""
static ktext k_t_trim_x(ktext s, bool st, bool en) {
    int64_t a = 0, b = s.n, l;
    if (st) while (a < b && (l = k_t_ws_at(s.p + k_sz(a), b - a)) > 0) a += l;
    if (en) while (b > a && (l = k_t_ws_end(s.p + k_sz(a), b - a)) > 0) b -= l;
    return k_t_sub(s, a, b);
}
K_LIB ktext k_t_trim(ktext s) { return k_t_trim_x(s, true, true); }
""",
"trim_start": r"""
K_LIB ktext k_t_trim_start(ktext s) {
    int64_t a = 0, l;
    while (a < s.n && (l = k_t_ws_at(s.p + k_sz(a), s.n - a)) > 0) a += l;
    return k_t_sub(s, a, s.n);
}
""",
"trim_end": r"""
K_LIB ktext k_t_trim_end(ktext s) {
    int64_t b = s.n, l;
    while (b > 0 && (l = k_t_ws_end(s.p, b)) > 0) b -= l;
    return k_t_sub(s, 0, b);
}
""",
"repeat": r"""
K_LIB ktext k_t_repeat(ktext s, int64_t n) {
    if (n <= 0 || s.n == 0) return K_EMPTY;
    if (n == 1) return k_ret_Text(s);
    int64_t tot;
    if (__builtin_mul_overflow(s.n, n, &tot)) k_panic(0, "texto demasiado grande");
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    if (s.n == 1) memset(nb->data, s.p[0], k_sz(tot));
    else {
        memcpy(nb->data, s.p, k_sz(s.n));
        int64_t have = s.n;
        while (have < tot) { int64_t c = have < tot - have ? have : tot - have; memcpy(nb->data + k_sz(have), nb->data, k_sz(c)); have += c; }
    }
    return r;
}
""",
"pad": r"""
/* relleno: p caracteres tomados cíclicamente de `fill` (desde su primer carácter); fill vacío o ancho <= largo: no se cambia */
static ktext k_t_pad(ktext s, int64_t w, ktext fill, bool left) {
    int64_t cps = k_t_cps(s);
    if (w <= cps || fill.n == 0) return k_ret_Text(s);
    int64_t p = w - cps, fcp = k_t_cps(fill), full = p / fcp, rem = p % fcp, rb = 0;
    for (int64_t j = 0; j < rem; j++) rb += k_t_clen(fill, rb);
    int64_t padb, tot;
    if (__builtin_mul_overflow(full, fill.n, &padb) || __builtin_add_overflow(padb, rb, &padb) || __builtin_add_overflow(padb, s.n, &tot))
        k_panic(0, "texto demasiado grande");
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    unsigned char *w0 = nb->data + (left ? 0 : k_sz(s.n));
    if (!left && s.n > 0) memcpy(nb->data, s.p, k_sz(s.n));
    if (fill.n == 1) memset(w0, fill.p[0], k_sz(padb));
    else {
        unsigned char *q = w0;
        for (int64_t j = 0; j < full; j++) { memcpy(q, fill.p, k_sz(fill.n)); q += fill.n; }
        if (rb > 0) memcpy(q, fill.p, k_sz(rb));
    }
    if (left && s.n > 0) memcpy(nb->data + k_sz(padb), s.p, k_sz(s.n));
    return r;
}
""",
"pad_left": r"""
K_LIB ktext k_t_pad_left(ktext s, int64_t w, ktext fill) { return k_t_pad(s, w, fill, true); }
""",
"pad_right": r"""
K_LIB ktext k_t_pad_right(ktext s, int64_t w, ktext fill) { return k_t_pad(s, w, fill, false); }
""",
"fmt_dec": r"""
/* fmt_dec(d, n): d con exactamente n decimales, redondeo bancario (mitad al par, como round); n < 0 se toma como 0; n > 12
   añade ceros a la derecha (un Dec solo tiene 12). Un resultado 0 no lleva signo («-0.00» no existe). */
/* (fuera de línea a propósito: con n constante gcc cree que el destino es más corto de lo que es y -Werror=stringop-overflow aborta) */
static __attribute__((noinline)) void k_t_zeros(unsigned char *p, int64_t n) { memset(p, '0', k_sz(n)); }
K_LIB ktext k_t_fmt_dec(kdec v, int64_t n) {
    int k = n < 0 ? 0 : (n > 12 ? 12 : (int)n);
    int64_t z = n > 12 ? n - 12 : 0;
    kud u = kd_abs(v), dv = 1, sc = 1;
    for (int i = k; i < 12; i++) dv *= 10;
    for (int i = 0; i < k; i++) sc *= 10;
    kud q = u / dv, r = u % dv;
    if (dv > 1) { kud half = dv / 2; if (r > half || (r == half && (q & 1))) q++; }
    kud ip = q / sc, fp = q % sc;
    char tmp[96]; int m = 0;
    if (v < 0 && q != 0) tmp[m++] = '-';
    char ib[48]; int in = 0;
    do { ib[in++] = (char)('0' + (int)(ip % 10)); ip /= 10; } while (ip);
    while (in) tmp[m++] = ib[--in];
    if (k > 0) {
        tmp[m++] = '.';
        for (int i = k - 1; i >= 0; i--) { tmp[m + i] = (char)('0' + (int)(fp % 10)); fp /= 10; }
        m += k;
    }
    int64_t tot;
    if (__builtin_add_overflow((int64_t)m, z, &tot)) k_panic(0, "texto demasiado grande");
    if (z == 0) return k_copy((const unsigned char *)tmp, m);
    ktbuf *nb; ktext rt = k_t_alloc(tot, &nb);
    memcpy(nb->data, tmp, (size_t)m);
    k_t_zeros(nb->data + m, z);
    return rt;
}
""",
}


# ---------------------------------------------------------------- módulos (H7)
MAX_MODULES = 64             # módulos del programa, el principal incluido (K029)
MAX_IMPORT_DEPTH = 32        # longitud máxima de una cadena de importaciones, el principal incluido (K029)
MAX_TOTAL_BYTES = 3_000_000  # suma de los bytes de todos los módulos (K029)
MAX_IMPORT_PATH = 200        # bytes de la ruta de un import (K026)
PATH_COMP_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*\Z")
MODPATHS = [""]              # índice de módulo -> ruta para los mensajes (0 = el archivo principal tal como se dio)
PLAIN = {}                   # nombre interno de un módulo no principal -> nombre tal como se escribió (`parse`): lo que imprimen text()/print
DISPLAY = {}                 # nombre interno de un módulo no principal -> nombre legible (`csv.parse`) para los mensajes
LAST_MODULES = []            # módulos del último programa compilado (rutas), para `check --json`
MODIDX = {}                  # (H8) nombre interno de un módulo -> índice del módulo que lo declara (privacidad de las sugerencias)
MOD_ALIASES = {}             # (H8) índice de módulo -> alias de sus imports (sugerencias de módulo desconocido)


class Module:
    def __init__(self, idx, key, path, toks):
        self.idx, self.key, self.path, self.toks = idx, key, path, toks
        self.imports = []        # [(alias, Module, pieza del import)]
        self.decls = []          # declaraciones del nivel superior: dicts de scan_top
        self.own = {}            # nombre escrito -> nombre interno
        self.exports = {}        # nombre escrito -> (clase, nombre interno)   (solo lo `pub`)
        self.privates = set()    # nombres escritos que no se exportan
        self.items = []
        self.table = None        # SymTable (esqueleto del parser)


class ModCtx:
    def __init__(self, idx, own, aliases, program_io):
        self.idx, self.own, self.aliases, self.program_io = idx, own, aliases, program_io


class SymTable:
    """Tabla de símbolos del nivel superior de UN módulo, sacada de los nodos que devuelve el parser (pase esqueleto):
    decls: [{kind: fn|struct|enum, name, tok, pub, variants: [(nombre, pieza)]}], imports: [(pieza de la ruta, pieza del
    alias | None, pieza `import`)], use_io: ¿hay `use io`?, use_tok. err: el TenaxoError del esqueleto (la tabla es parcial:
    lo leído hasta el error); el análisis completo del módulo lo vuelve a lanzar o lanza el que encuentre antes. `rest`: las piezas
    que quedaron sin leer; de ellas solo salen los nombres de struct (para que `S { … }` se siga reconociendo antes del error)."""
    def __init__(self, items, err=None, rest=()):
        self.decls, self.imports, self.use_io, self.use_tok, self.err = [], [], False, None, err
        self.more_structs = {b.val for a, b in zip(rest, rest[1:]) if a.kind == "kw" and a.val == "struct" and b.kind == "name"}
        for it in items:
            k = it["k"]
            if k == "import":
                self.imports.append((it["tok"], it["alias"], it["start"]))
            elif k == "use":
                self.use_io, self.use_tok = True, it["tok"]
            elif k in ("fn", "struct", "enum"):
                d = {"kind": k, "name": it["plain"], "tok": it.get("ntok", it["tok"]), "pub": bool(it.get("pub")), "variants": []}
                if k == "enum":
                    d["variants"] = [(v[2].val, v[2]) for v in it["variants"]]
                self.decls.append(d)


def skeleton_table(toks, idx=0):
    """Una sola gramática para todo: el esqueleto ES `Parser.program()` con los cuerpos de `fn` saltados. Cualquier forma que
    el parser acepte (varias declaraciones en una línea, enum sin comas, `} import ...`) llega a la tabla por el mismo camino."""
    items = []
    p = Parser(toks, ModCtx(idx, {}, {}, False) if idx else None, skeleton=True)
    try:
        p.program(items)
    except TenaxoError as e:
        rest = toks[p.i:]
        if any(a.kind == "name" and a.val == "import" and b.kind == "str" for a, b in zip(rest, rest[1:])):
            raise       # hay módulos sin leer: el análisis completo daría errores falsos donde se usan
        return SymTable(items, e, rest)
    return SymTable(items)


def _names_in(toks, acc):
    for tk in toks:
        if tk.kind == "name":
            acc.add(tk.val)
        if tk.parts:
            for kind, data in tk.parts:
                if kind == "expr":
                    _names_in(data, acc)


def import_parts(path, tok):
    """Valida la ruta de un import y la devuelve como lista de componentes. K026 si no es una ruta del proyecto."""
    def bad(msg, hint='rutas de proyecto como "util.tnax" o "lib/util.tnax"'):
        raise TenaxoError("K026", f"ruta de import no válida: {msg}", tok.line, tok.col, hint)
    if "\0" in path:
        bad("contiene un byte NUL")
    if path == "":
        bad("está vacía")
    if len(path.encode("utf-8")) > MAX_IMPORT_PATH:
        bad(f"tiene más de {MAX_IMPORT_PATH} bytes")
    if path.startswith("/"):
        bad("es absoluta", "las rutas son relativas a la carpeta del archivo principal")
    parts = path.split("/")
    for c in parts:
        if c in ("", ".", ".."):
            bad("no puede tener componentes vacíos, '.' ni '..'", "las rutas no salen de la carpeta del archivo principal")
        if not PATH_COMP_RE.match(c):
            bad(f"el componente {c[:40]!r} usa caracteres no permitidos (solo letras ASCII, cifras, _ . -; sin empezar por . o -)")
    last = parts[-1]
    if not last.endswith(".tnax") or len(last) == len(".tnax"):
        bad("el archivo debe llevar la extensión .tnax")
    return parts


def _check_module_node(st, parts, tok):
    """Reglas del archivo de un módulo: regular (no enlace, dispositivo, FIFO, carpeta) y con UN solo nombre (st_nlink == 1)."""
    import stat
    name = "/".join(parts)
    if stat.S_ISLNK(st.st_mode):
        raise TenaxoError("K027", f"no se puede leer el módulo '{name}': es un enlace simbólico; los enlaces simbólicos no se siguen",
                        tok.line, tok.col, "el archivo debe existir dentro de la carpeta raíz del proyecto")
    if not stat.S_ISREG(st.st_mode):
        raise TenaxoError("K027", f"'{name}' no es un archivo regular", tok.line, tok.col)
    if st.st_nlink != 1:
        raise TenaxoError("K027", f"el módulo '{name}' tiene {st.st_nlink} nombres (enlace duro): un módulo debe tener un solo nombre",
                        tok.line, tok.col, "copia el archivo dentro del proyecto en vez de enlazarlo")


def _proc_is_procfs():
    """(H8 m1) ¿/proc es un procfs real? statfs(2) con f_type == PROC_SUPER_MAGIC (0x9fa0), como el runtime de H6."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)

        class StatFs(ctypes.Structure):
            _fields_ = [("f_type", ctypes.c_long), ("pad", ctypes.c_ubyte * 256)]
        sf = StatFs()
        fd = os.open("/proc/self", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            if libc.fstatfs(fd, ctypes.byref(sf)) != 0:
                return False
        finally:
            os.close(fd)
        return (sf.f_type & 0xFFFFFFFF) == 0x9FA0
    except (OSError, ImportError, AttributeError):
        return False


def read_confined(rootfd, parts, tok):
    """Lee un archivo del proyecto sin salir de la carpeta raíz: cada componente se abre con openat + O_NOFOLLOW
    (cualquier enlace simbólico se rechaza, también los internos) y el archivo final debe ser regular."""
    fd, denied = -1, "sin permiso de paso (x) en una carpeta de su ruta"
    try:
        cur = os.dup(rootfd)
        try:
            for c in parts[:-1]:
                nfd = os.open(c, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur)
                os.close(cur)
                cur = nfd
            # (H8 m1) el nodo se abre con O_PATH|O_NOFOLLOW: no abre el archivo (una FIFO o un dispositivo NUNCA se abren, ni en una
            # carrera) y no sigue enlaces. Se comprueba con fstat sobre ESE descriptor y solo entonces se reabre el mismo inodo
            # para leer vía /proc/self/fd/N (como read_file, H6), tras verificar que /proc es de verdad procfs.
            pfd = os.open(parts[-1], os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur)
        finally:
            os.close(cur)
        try:
            st0 = os.fstat(pfd)
            _check_module_node(st0, parts, tok)
            if not _proc_is_procfs():
                raise TenaxoError("K027", f"no se puede leer el módulo '{'/'.join(parts)}': /proc no está disponible (se necesita para abrir sin riesgo el archivo ya comprobado)",
                                tok.line, tok.col, "monta /proc o ejecuta Tenaxo en un sistema Linux con procfs")
            denied = "sin permiso de lectura"
            fd = os.open(f"/proc/self/fd/{pfd}", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        finally:
            os.close(pfd)
        st1 = os.fstat(fd)      # lo abierto es lo mirado (sin carrera): mismo nodo, y vuelve a cumplir las reglas
        if (st1.st_dev, st1.st_ino) != (st0.st_dev, st0.st_ino):
            raise TenaxoError("K027", f"'{'/'.join(parts)}' cambió mientras se leía", tok.line, tok.col)
        _check_module_node(st1, parts, tok)
        chunks, total = [], 0
        while total <= MAX_SOURCE_BYTES:
            b = os.read(fd, min(1 << 16, MAX_SOURCE_BYTES + 1 - total))
            if not b:
                break
            chunks.append(b)
            total += len(b)
        return b"".join(chunks)
    except OSError as e:
        import errno
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            why = "es (o pasa por) un enlace simbólico o no es una carpeta; los enlaces simbólicos no se siguen"
        elif e.errno == errno.ENOENT:
            why = "no existe"
        elif e.errno == errno.EACCES:
            why = denied
        else:
            why = e.strerror or "no se puede leer"
        raise TenaxoError("K027", f"no se puede leer el módulo '{'/'.join(parts)}': {why}", tok.line, tok.col,
                        "el archivo debe existir dentro de la carpeta raíz: la del archivo principal o, con `check` y `test`, la de --root DIR") from None
    finally:
        if fd >= 0:
            os.close(fd)


def _type_names(t, acc):
    if t is None or isinstance(t, str):
        return
    k = t[0]
    if k in ("Struct", "Enum"):
        acc.add(t[1])
    elif k == "Map":
        _type_names(t[1], acc)
        _type_names(t[2], acc)
    elif k == "Fn":
        for x in t[1]:
            _type_names(x, acc)
        _type_names(t[2], acc)
    elif k in ("List", "Maybe", "Result"):
        _type_names(t[1], acc)


def link_program(src, path, root=None, key=None):
    """Carga el módulo principal y sus imports (H7), los analiza en orden de dependencias y devuelve (items, módulos).
    Los nombres del nivel superior de un módulo no principal se renombran a `nombre__mN` (elegido para no coincidir con
    ningún identificador de ningún módulo, de modo que no se puede escribir a mano ni chocar con nada); el principal
    conserva sus nombres. `root` y `key` (--root): carpeta raíz distinta de la del principal y clave de este dentro de ella. Un programa sin imports sigue exactamente el camino de v0.2/H6."""
    global MODPATHS, DISPLAY, PLAIN, MODIDX, MOD_ALIASES
    MODPATHS, DISPLAY, PLAIN, MODIDX, MOD_ALIASES = [path or ""], {}, {}, {}, {}
    main = Module(0, key or os.path.basename(path) if path else "<main>", path or "", lex(src, 0))
    main.table = skeleton_table(main.toks, 0)       # los imports, las declaraciones y `use io` salen del PARSER (esqueleto)
    imports0, io0 = main.table.imports, main.table.use_io
    if not imports0:
        items = [it for it in Parser(main.toks, None, main.table).program() if it["k"] != "import"]
        return items, [main]
    if not path:
        t = imports0[0][2]
        raise TenaxoError("K027", "import necesita un archivo principal en disco (la carpeta raíz del proyecto)", t.line, t.col)
    root = root or os.path.dirname(path) or "."
    try:
        rootfd = os.open(root, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)      # O_PATH: basta el permiso de paso, como sin imports
    except OSError as e:
        t = imports0[0][2]
        raise TenaxoError("K027", f"no se puede abrir la carpeta del proyecto: {e.strerror}", t.line, t.col)
    try:
        modules, by_key, order, total = [main], {main.key: main}, [], [len(src.encode("utf-8"))]
        reserved_alias = RESERVED | PRIMS | GENERICS | GENERICS2 | KEYWORDS | set(BUILTINS) | {"Fn", "Ctx", "import", "pub", "use", "as"}

        def discover(m, stack):
            imps, decls = m.table.imports, m.table.decls
            m.decls = decls
            seen_alias, seen_key = {}, {}
            for st, atok, itok in imps:
                raw = decode_string(st)
                try:
                    p = raw.decode("utf-8")
                except UnicodeDecodeError:
                    raise TenaxoError("K026", "ruta de import no válida: no es UTF-8", st.line, st.col)
                parts = import_parts(p, st)
                ckey = "/".join(parts)
                if ckey in stack:
                    chain = stack[stack.index(ckey):] + [ckey]
                    raise TenaxoError("K028", "ciclo de importaciones: " + " -> ".join(chain), st.line, st.col,
                                    "los módulos no pueden importarse en círculo; mueve lo común a un tercer módulo")
                stem = parts[-1][:-5]
                alias = atok.val if atok else stem
                at = atok or st
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
                    raise TenaxoError("K079", f"el nombre del módulo '{alias}' no es un identificador", at.line, at.col,
                                    f'usa un alias: import "{ckey}" as nombre')
                if alias in reserved_alias or (io0 and alias in IO_FNS):
                    raise TenaxoError("K079", f"el alias '{alias}' está reservado", at.line, at.col, "elige otro con `as`")
                if alias in seen_alias:
                    raise TenaxoError("K079", f"el nombre de módulo '{alias}' ya lo usa otro import de este archivo", at.line, at.col,
                                    f'usa `as` para distinguirlos: import "{ckey}" as otro_nombre')
                if ckey in seen_key:
                    raise TenaxoError("K079", f"'{ckey}' ya está importado en este archivo", st.line, st.col)
                if any(d["name"] == alias or any(v[0] == alias for v in d["variants"]) for d in decls):
                    raise TenaxoError("K079", f"el nombre de módulo '{alias}' choca con una declaración de este archivo", at.line, at.col,
                                    "cambia el alias con `as`")
                seen_alias[alias], seen_key[ckey] = True, True
                child = by_key.get(ckey)
                if child is None:
                    if len(modules) >= MAX_MODULES:
                        raise TenaxoError("K029", f"demasiados módulos (máximo {MAX_MODULES})", st.line, st.col)
                    if len(stack) >= MAX_IMPORT_DEPTH:
                        raise TenaxoError("K029", f"cadena de importaciones demasiado larga (máximo {MAX_IMPORT_DEPTH} niveles): "
                                        + " -> ".join(stack + [ckey]), st.line, st.col)
                    data = read_confined(rootfd, parts, st)
                    if len(data) > MAX_SOURCE_BYTES:
                        raise TenaxoError("K000", f"el módulo '{ckey}' es demasiado grande (máximo {MAX_SOURCE_BYTES} bytes)", st.line, st.col)
                    total[0] += len(data)
                    if total[0] > MAX_TOTAL_BYTES:
                        raise TenaxoError("K029", f"el programa completo pasa de {MAX_TOTAL_BYTES} bytes entre todos los módulos", st.line, st.col)
                    try:
                        text = data.decode("utf-8")
                    except UnicodeDecodeError as e:
                        raise TenaxoError("K000", f"el módulo '{ckey}' no es UTF-8 válido (byte {e.start})", st.line, st.col)
                    idx = len(modules)
                    child = Module(idx, ckey, os.path.join(root, ckey) if root != "." or os.path.dirname(path) else ckey, None)
                    modules.append(child)
                    by_key[ckey] = child
                    MODPATHS.append(child.path)
                    child.toks = lex(text, idx << 24)
                    child.table = skeleton_table(child.toks, idx)
                    discover(child, stack + [ckey])
                m.imports.append((alias, child, st))
            order.append(m)

        discover(main, [main.key])
        # (m1) la cota de la cadena es el CAMINO MÁS LARGO del DAG, no la profundidad del recorrido de descubrimiento: con un
        # diamante, un módulo ya cargado no se vuelve a recorrer y su cadena quedaba sin contar
        depth, best = {}, {}
        for m in order:         # `order`: dependencias primero
            dm, bm = 1, None
            for _, child, st_ in m.imports:
                if depth[child.idx] + 1 > dm:
                    dm, bm = depth[child.idx] + 1, (child, st_)
            depth[m.idx], best[m.idx] = dm, bm
        if depth[0] > MAX_IMPORT_DEPTH:
            chain, cur, edge = [main.key], main, None
            while best[cur.idx] is not None:
                nxt, st_ = best[cur.idx]
                chain.append(nxt.key)
                if len(chain) == MAX_IMPORT_DEPTH + 1:
                    edge = st_
                cur = nxt
            raise TenaxoError("K029", f"cadena de importaciones demasiado larga (máximo {MAX_IMPORT_DEPTH} niveles): "
                            + " -> ".join(chain), edge.line, edge.col)
        # ---- nombres internos: no coinciden con ningún identificador escrito en ningún módulo
        avoid = set()
        for m in modules:
            _names_in(m.toks, avoid)
        taken = set()
        stems = {}
        for m in modules[1:]:
            stems[m.key.rsplit("/", 1)[-1][:-5]] = stems.get(m.key.rsplit("/", 1)[-1][:-5], 0) + 1

        def fresh(plain, m):
            cand = f"{plain}__m{m.idx}"
            while cand in avoid or cand in taken:
                cand += "_"
            taken.add(cand)
            st_ = m.key.rsplit("/", 1)[-1][:-5]
            PLAIN[cand] = plain
            MODIDX[cand] = m.idx
            DISPLAY[cand] = plain if m.idx == 0 else f"{st_ if stems.get(st_, 0) == 1 else m.key[:-5]}.{plain}"
            return cand

        def check_decls(m):
            seen = {}

            def dup(name, tok, what):
                if name in seen:
                    raise TenaxoError("K011", f"{what} '{name}' ya existe en este módulo", tok.line, tok.col, CLASH_HINT)
                seen[name] = tok
            for d in m.decls:
                nm, tok = d["name"], d["tok"]
                if d["kind"] == "fn":
                    if nm == "main":
                        if m.idx == 0:
                            seen[nm] = tok
                            continue
                        raise TenaxoError("K085", "`main` solo existe en el módulo principal", tok.line, tok.col,
                                        f"'{m.key}' es un módulo: quita su main o llámalo de otra forma")
                    if nm in BUILTINS or nm == "None" or (io0 and (nm in IO_FNS or nm == "Ctx")):
                        raise TenaxoError("K011", f"la función '{nm}' ya existe o es interna", tok.line, tok.col)
                    dup(nm, tok, "la función")
                else:
                    if (nm in PRIMS | GENERICS | GENERICS2 or nm in RESERVED or nm == "Fn" or (io0 and nm == "Ctx")):
                        raise TenaxoError("K011", f"el tipo '{nm}' ya existe o está reservado", tok.line, tok.col)
                    dup(nm, tok, "el tipo")
                    for vn, vt in d["variants"]:
                        if vn in PRIMS | GENERICS | GENERICS2 or vn in RESERVED or (io0 and vn == "Ctx"):
                            raise TenaxoError("K011", f"la variante '{vn}' ya existe como nombre", vt.line, vt.col,
                                            "cada variante tiene un nombre único en todo el programa")
                        dup(vn, vt, "la variante")
        for m in order:
            check_decls(m)
        items_all = []
        for m in order:
            # en un programa con módulos TODOS los nombres del nivel superior se renombran, también los del principal
            # (salvo `main`): así el código de un módulo no puede referirse por su nombre escrito a lo que declara el principal
            for d in m.decls:
                if not (m.idx == 0 and d["kind"] == "fn" and d["name"] == "main"):
                    m.own[d["name"]] = fresh(d["name"], m)
                for vn, vt in d["variants"]:
                    m.own[vn] = fresh(vn, m)
            MOD_ALIASES[m.idx] = [a for a, _, _ in m.imports]
            ctx = ModCtx(m.idx, m.own, {a: c for a, c, _ in m.imports}, io0)
            its = [it for it in Parser(m.toks, ctx, m.table).program() if it["k"] != "import" and (it["k"] != "test" or m.idx == 0)]
            if m.table.err is not None:     # (no debería llegar aquí: el análisis completo habría fallado antes)
                raise m.table.err
            if m.idx:       # (el principal no exporta nada)
                priv_types = set()
                for it in its:
                    kind = it["k"]
                    if kind in ("struct", "enum"):
                        if it.get("pub"):
                            m.exports[it["plain"]] = (kind, it["name"])
                            if kind == "enum":
                                for vn, _vts, vtok in it["variants"]:
                                    m.exports[vtok.val] = ("variant", vn)
                        else:
                            m.privates.add(it["plain"])
                            priv_types.add(it["name"])
                            if kind == "enum":
                                m.privates.update(vtok.val for _, _, vtok in it["variants"])
                    elif kind == "fn":
                        if it.get("pub"):
                            m.exports[it["plain"]] = ("fn", it["name"])
                        else:
                            m.privates.add(it["plain"])
                for it in its:
                    if not it.get("pub"):
                        continue
                    used = set()
                    if it["k"] == "fn":
                        for _, pt, _ in it["params"]:
                            _type_names(pt, used)
                        _type_names(it["ret"], used)
                    elif it["k"] == "struct":
                        for _, ft, _ in it["fields"]:
                            _type_names(ft, used)
                    elif it["k"] == "enum":
                        for _, vts, _ in it["variants"]:
                            for vt in vts:
                                _type_names(vt, used)
                    leak = sorted(used & priv_types)
                    if leak:
                        raise TenaxoError("K078", f"'{it['plain']}' es `pub` pero su firma usa el tipo privado '{leak[0]}'",
                                        it["tok"].line, it["tok"].col, "marca ese tipo `pub` o no lo uses en la interfaz pública")
            items_all.extend(its)
        return items_all, [m for m in modules]
    finally:
        os.close(rootfd)


# ---------------------------------------------------------------- tenaxo fmt (H8)
FMT_WIDTH = 100          # un literal de lista/mapa/struct o una lista de argumentos que pasa de este ancho (con su sangría) se parte en una línea por elemento
FMT_PREC = {"or": 1, "and": 2, "==": 3, "!=": 3, "<": 3, "<=": 3, ">": 3, ">=": 3, "+": 4, "-": 4, "*": 5, "/": 5, "%": 5}
FMT_SKIP = {"d", "sl", "el", "cl", "ol", "elses"}


class FmtLines(list):
    """Líneas de salida; `cm`: índices que ya llevan un comentario (final o propio) y no admiten otro al final."""
    def __init__(self, *a):
        super().__init__(*a)
        self.cm = set()


def fmt_first_line(e):
    """Línea de la primera pieza de una expresión (los nodos binarios guardan la del operador)."""
    while True:
        k = e["k"]
        if k == "bin":
            e = e["l"]
        elif k in ("callv", "field", "index", "slice", "try"):
            e = e["e"]
        else:
            return e["tok"].line


def fmt_norm(x):
    """AST sin posiciones ni anotaciones de formato: lo que se compara antes y después de formatear."""
    if isinstance(x, Tok):
        return ("T", x.kind, None if x.parts is not None else x.val)
    if isinstance(x, dict):
        # (`tok` de un exprstmt es la primera pieza de la instrucción, una posición: `(a).b` y `a.b` la cambian sin cambiar el programa)
        skip = FMT_SKIP | {"tok"} if x.get("k") == "exprstmt" else FMT_SKIP
        return {k: fmt_norm(v) for k, v in x.items() if k not in skip}
    if isinstance(x, (list, tuple)):
        return tuple(fmt_norm(v) for v in x)
    return x


def fmt_type(t):
    return tstr(t)


class Formatter:
    """Escribe el programa desde el AST del parser (nunca desde el texto). Los comentarios se colocan por su línea de origen:
    los que están solos en su línea van delante de la siguiente instrucción/declaración/campo/variante/brazo (o antes de la
    `}` de su bloque); los de final de línea, al final de la línea de salida que contiene el código que los precede."""

    def __init__(self, items, comments):
        self.items = items
        self.cq = sorted(comments)                  # (línea, columna, texto, ¿propio?)
        self.cl_lines = [c[0] for c in self.cq]
        self.ci = 0
        self.out = FmtLines()
        self.last_src = None
        self.force_blank = False
        self.nogap = 0
        self.inl = 0
        self.deferred = []      # comentarios que estaban ANTES de la apertura de un contenedor/lambda dentro de una instrucción: van al final de ella
        self.sdepth = 0
        self.chain = {}         # id(nodo) -> operaciones (o accesos) seguidos que lleva su texto, como los cuenta el parser (MAX_CHAIN)

    # ------------------------------------------------------------ salida y comentarios
    def blank(self):
        if self.out and self.out[-1] != "":
            self.out.append("")

    def gap(self, sl):
        if self.nogap:
            return
        if self.force_blank:
            self.force_blank = False
            self.blank()
        elif self.last_src is not None and sl - self.last_src > 1:
            self.blank()

    def put(self, text):
        for ln in text.split("\n"):
            self.out.append(ln)

    def attach(self, text):
        n = len(self.out) - 1
        if n < 0 or n in self.out.cm or self.out[n] == "":
            return False
        self.out[n] += "  " + text
        self.out.cm.add(n)
        return True

    def drain(self, depth, ind):
        """Escribe al final de la instrucción terminada los comentarios diferidos (de ese nivel de bloque o más hondo)."""
        keep = []
        for d, text in self.deferred:
            if d < depth:
                keep.append((d, text))
            elif not self.attach(text):
                self.out.append(" " * ind + text)
                self.out.cm.add(len(self.out) - 1)
        self.deferred = keep

    def flush(self, upto, ind, lo=None, outer=None):
        """Coloca los comentarios con línea < upto. `lo`: línea de apertura del contenedor/lambda en curso; un comentario anterior a ella
        (estaba en la instrucción, antes de esta apertura) NO puede quedar dentro del contenedor —cambiaría cómo se vuelve a formatear—:
        se difiere al final de la instrucción. `outer`: nivel de esa instrucción si no es el actual (el cuerpo de una lambda es un bloque más
        hondo que la instrucción donde se abre)."""
        while self.ci < len(self.cq) and self.cq[self.ci][0] < upto:
            line, _col, text, own = self.cq[self.ci]
            self.ci += 1
            if lo is not None and line < lo:
                self.deferred.append((self.sdepth if outer is None else outer, text))
                continue
            if own or not self.attach(text):
                self.gap(line)
                self.out.append(" " * ind + text)
                self.out.cm.add(len(self.out) - 1)
            if not self.nogap:
                self.last_src = max(self.last_src or 0, line)

    def has_comment_between(self, a, b):
        import bisect
        return bisect.bisect_left(self.cl_lines, b) > bisect.bisect_left(self.cl_lines, a)

    # ------------------------------------------------------------ expresiones
    @staticmethod
    def prec(e):
        k = e["k"]
        if k == "bin":
            return FMT_PREC[e["op"]]
        if k == "un" or (k == "int" and e["v"] < 0):
            return 6
        return 7

    def px(self, e, ind, minp):
        t = self.ex(e, ind)
        return "(" + t + ")" if self.prec(e) < minp else t

    def left(self, e, base, ind, minp, top):
        """Operando izquierdo (o base de un acceso) de `e`. Los paréntesis que sobran se quitan, salvo los que parten una cadena que sin
        ellos pasaría de `top` y no se volvería a leer (K016)."""
        t = self.px(base, ind, minp)
        n = self.chain.get(id(base), 0) if self.prec(base) == self.prec(e) else 0
        if n >= top:
            t, n = "(" + t + ")", 0
        self.chain[id(e)] = n + 1
        return t

    def ex(self, e, ind):
        k = e["k"]
        if k == "int":
            if e["v"] < 0:
                return "-" + e["tok"].val
            return e["tok"].val
        if k == "dec":
            return e["tok"].val
        if k == "bool":
            return "true" if e["v"] else "false"
        if k == "str":
            return e["tok"].val
        if k == "var":
            return e["name"]
        if k == "interp":
            out, it = ['"'], iter(e["items"])
            for kind, data in e["tok"].parts:
                if kind == "lit":
                    if data:
                        next(it)
                    out.append(data)
                else:
                    self.inl += 1
                    try:
                        out.append("\\(" + self.ex(next(it), ind) + ")")
                    finally:
                        self.inl -= 1
            out.append('"')
            return "".join(out)
        if k == "un":
            inner = self.px(e["e"], ind, 6)
            if e["op"] == "not":
                return "not " + inner
            return "- " + inner if inner.startswith("-") else "-" + inner
        if k == "bin":
            p = FMT_PREC[e["op"]]
            cmp_ = p == 3
            left = self.px(e["l"], ind, p + 1) if cmp_ else self.left(e, e["l"], ind, p, MAX_CHAIN)
            right = self.px(e["r"], ind, p + 1)
            return f"{left} {e['op']} {right}"
        if k == "field":
            return self.left(e, e["e"], ind, 7, MAX_CHAIN - 1) + "." + e["field"]
        if k == "index":
            return self.left(e, e["e"], ind, 7, MAX_CHAIN - 1) + "[" + self.ex(e["idx"], ind) + "]"
        if k == "slice":
            return self.left(e, e["e"], ind, 7, MAX_CHAIN - 1) + "[" + self.ex(e["lo"], ind) + ".." + self.ex(e["hi"], ind) + "]"
        if k == "try":
            return self.left(e, e["e"], ind, 7, MAX_CHAIN - 1) + "?"
        if k == "call":
            return self.container(e["name"] + "(", ")", e, ind)
        if k == "callv":
            base = self.left(e, e["e"], ind, 7, MAX_CHAIN - 1)
            if e["e"]["k"] == "var":        # `(f)(x)`: sin paréntesis sería una llamada por nombre (otro nodo)
                base = "(" + base + ")"
            return self.container(base + "(", ")", e, ind)
        if k == "list":
            return self.container("[", "]", e, ind)
        if k == "map":
            return self.container("{", "}", e, ind)
        if k == "structlit":
            return self.container(e["name"] + " {", "}", e, ind, brace=True)
        if k == "lambda":
            return self.lambda_(e, ind)
        raise TenaxoError("K910", f"fmt: nodo desconocido {k}", 1, 1)

    def el_text(self, el, ind):
        if isinstance(el, tuple):
            a, b = el
            if isinstance(a, str):
                return a + ": " + self.ex(b, ind)
            return self.ex(a, ind) + ": " + self.ex(b, ind)
        return self.ex(el, ind)

    @staticmethod
    def elems(e):
        """Elementos de un contenedor: [(primera línea, elemento)]; un elemento es una expresión o (nombre|clave, valor)."""
        k = e["k"]
        if k in ("call", "callv"):
            return [(fmt_first_line(a), a) for a in e["args"]]
        if k == "list":
            return [(fmt_first_line(a), a) for a in e["items"]]
        if k == "map":
            return [(fmt_first_line(kk), (kk, vv)) for kk, vv in e["pairs"]]
        return [(f[2].line, (f[0], f[1])) for f in e["fields"]]

    def src_forced(self, e):
        """¿El fuente partía este contenedor en líneas (salto tras la apertura) o hay comentarios dentro?"""
        els = self.elems(e)
        if els and els[0][0] > e["ol"]:
            return True
        return self.has_comment_between(e["ol"], e["cl"])

    def lambda_inline_ok(self, e):
        body = e["body"]
        if not body:
            return not self.has_comment_between(body.ol, body.cl)
        return len(body) == 1 and body[0]["k"] in ("let", "assign", "return", "exprstmt") and body.ol == body.cl

    def forced(self, e):
        """¿Algo dentro de esta expresión se escribe en varias líneas (contenedor partido por el fuente o por comentarios, lambda con bloque)?
        Si no, su forma de una línea («plana») existe y solo el ancho decide si se parte."""
        k = e["k"]
        if k in ("int", "dec", "bool", "str", "var", "interp"):
            return False
        if k == "bin":
            return self.forced(e["l"]) or self.forced(e["r"])
        if k in ("un", "field", "try"):
            return self.forced(e["e"])
        if k == "index":
            return self.forced(e["e"]) or self.forced(e["idx"])
        if k == "slice":
            return self.forced(e["e"]) or self.forced(e["lo"]) or self.forced(e["hi"])
        if k == "lambda":
            if not self.lambda_inline_ok(e):
                return True
            return any(self.forced(x) for st in e["body"] for x in self.stmt_exprs(st))
        if self.src_forced(e):
            return True
        if k == "callv" and self.forced(e["e"]):
            return True
        return any(self.forced(x) for x in self.child_exprs(e))

    @staticmethod
    def child_exprs(e):
        k = e["k"]
        if k in ("call", "callv"):
            return list(e["args"])
        if k == "list":
            return list(e["items"])
        if k == "map":
            return [x for pr in e["pairs"] for x in pr]
        return [f[1] for f in e["fields"]]

    @staticmethod
    def stmt_exprs(st):
        return [st["expr"]] if st.get("expr") is not None else []

    def container(self, head, close, e, ind, brace=False):
        elems = self.elems(e)
        if not elems and (self.inl or not self.has_comment_between(e["ol"], e["cl"])):
            return head + close
        if elems and (self.inl or not self.src_forced(e)):
            if self.inl or self.forced(e):
                # (una sola línea) o algún elemento ya ocupa varias líneas: el contenedor las abraza tal cual
                texts = [self.el_text(el, ind) for _, el in elems]
                return head + (" " if brace else "") + ", ".join(texts) + (" " if brace else "") + close
            self.inl += 1
            try:
                texts = [self.el_text(el, 0) for _, el in elems]
            finally:
                self.inl -= 1
            inline = head + (" " if brace else "") + ", ".join(texts) + (" " if brace else "") + close
            if ind + len(inline) <= FMT_WIDTH or ind >= 40:      # (a partir de 40 columnas de sangría ya no se parte por ancho)
                return inline
        saved, saved_gap = self.out, self.nogap
        self.out, self.nogap = FmtLines(), self.nogap + 1
        try:
            self.put(head)
            pad = " " * (ind + 4)
            for fl, el in elems:
                self.flush(fl, ind + 4, e["ol"])
                self.put(pad + self.el_text(el, ind + 4) + ",")
            self.flush(e["cl"], ind + 4, e["ol"])
            self.put(" " * ind + close)
            return "\n".join(self.out)
        finally:
            self.out, self.nogap = saved, saved_gap

    def params(self, ps):
        return ", ".join(f"{n}: {fmt_type(t)}" for n, t, _ in ps)

    def lambda_head(self, e):
        return (("pure " if e["pure"] else "") + "fn(" + self.params(e["params"]) + ")"
                + (" -> " + fmt_type(e["ret"]) if e["ret"] is not None else ""))

    def lambda_(self, e, ind):
        head = self.lambda_head(e)
        body = e["body"]
        simple = ("let", "assign", "return", "exprstmt")
        if not body:
            if not self.inl and self.has_comment_between(body.ol, body.cl):
                pass
            else:
                return head + " {}"
        elif self.inl:
            return head + " { " + self.istmt(body[0]) + " }"
        elif len(body) == 1 and body[0]["k"] in simple and body.ol == body.cl:
            t = self.istmt(body[0])
            return head + " { " + t + " }"
        saved, saved_last, saved_gap = self.out, self.last_src, self.nogap
        self.out, self.nogap = FmtLines(), 0
        try:
            self.put(head + " {")
            self.block_body(body, ind, body.ol)
            self.put(" " * ind + "}")
            return "\n".join(self.out)
        finally:
            self.out, self.nogap = saved, saved_gap
            self.last_src = saved_last

    # ------------------------------------------------------------ instrucciones en una sola línea (interpolaciones y lambdas de una línea)
    def istmt(self, st):
        self.inl += 1
        try:
            return self._istmt(st)
        finally:
            self.inl -= 1

    def iblock(self, b):
        if not b:
            return "{}"
        return "{ " + " ".join(self._istmt(s) for s in b) + " }"

    def _istmt(self, st):
        k = st["k"]
        if k == "let":
            return (("var " if st["mut"] else "let ") + st["name"] + (": " + fmt_type(st["type"]) if st["type"] is not None else "")
                    + " = " + self.ex(st["expr"], 0))
        if k == "assign":
            return st["name"] + " = " + self.ex(st["expr"], 0)
        if k == "return":
            return "return" if st["expr"] is None else "return " + self.ex(st["expr"], 0)
        if k == "exprstmt":
            return self.ex(st["expr"], 0)
        if k == "if":
            out = []
            for i, (c, b, _) in enumerate(st["branches"]):
                out.append(("if " if i == 0 else " else if ") + self.ex(c, 0) + " " + self.iblock(b))
            if st["else"] is not None:
                out.append(" else " + self.iblock(st["else"]))
            return "".join(out)
        if k == "while":
            return "while " + self.ex(st["cond"], 0) + " " + self.iblock(st["body"])
        if k == "for":
            return f"for {st['name']} in " + self.ex(st["from"], 0) + ".." + self.ex(st["to"], 0) + " " + self.iblock(st["body"])
        if k == "foreach":
            return f"for {st['name']} in " + self.ex(st["list"], 0) + " " + self.iblock(st["body"])
        if k == "match":
            arms = " ".join(self.arm_head(a) + " " + self.iblock(a["body"]) for a in st["arms"])
            return "match " + self.ex(st["subj"], 0) + " {" + (" " + arms + " " if arms else "") + "}"
        raise TenaxoError("K910", f"fmt: instrucción desconocida {k}", 1, 1)

    @staticmethod
    def arm_head(a):
        binds = a["binds"]
        return a["pat"] + ("(" + ", ".join(b.val for b in binds) + ")" if binds else "") + " =>"

    # ------------------------------------------------------------ bloques e instrucciones
    def block_body(self, body, ind, lo=None):
        """Instrucciones del bloque (sangría ind+4) y comentarios hasta su `}`; NO escribe la llave de cierre."""
        self.last_src = None
        outer = self.sdepth
        self.sdepth += 1
        for st in body:
            self.flush(st["sl"], ind + 4, lo, outer)
            self.gap(st["sl"])
            self.stmt(st, ind + 4)
            self.last_src = st["el"]
            self.drain(self.sdepth, ind + 4)
        self.flush(body.cl, ind + 4, lo, outer)
        self.sdepth -= 1

    def close_block(self, ind, hidx, cl, text="}"):
        """Cierra el bloque: si no quedó nada dentro (ni comentarios) y la cabecera sigue siendo la última línea, `{}`."""
        if text == "}" and len(self.out) - 1 == hidx and hidx not in self.out.cm and self.out[hidx].endswith("{"):
            self.out[hidx] += "}"
        else:
            self.put(" " * ind + text)
        self.last_src = cl

    def stmt(self, st, ind):
        pad = " " * ind
        k = st["k"]
        if k in ("let", "assign", "return", "exprstmt"):
            if k == "let":
                t = (("var " if st["mut"] else "let ") + st["name"] + (": " + fmt_type(st["type"]) if st["type"] is not None else "")
                     + " = " + self.ex(st["expr"], ind))
            elif k == "assign":
                t = st["name"] + " = " + self.ex(st["expr"], ind)
            elif k == "return":
                t = "return" if st["expr"] is None else "return " + self.ex(st["expr"], ind)
            else:
                t = self.ex(st["expr"], ind)
            self.put(pad + t)
        elif k == "if":
            self.s_if(st, ind)
        elif k in ("while", "for", "foreach"):
            if k == "while":
                h = "while " + self.ex(st["cond"], ind)
            elif k == "for":
                h = f"for {st['name']} in " + self.ex(st["from"], ind) + ".." + self.ex(st["to"], ind)
            else:
                h = f"for {st['name']} in " + self.ex(st["list"], ind)
            self.put(pad + h + " {")
            hidx = len(self.out) - 1
            self.block_body(st["body"], ind)
            self.close_block(ind, hidx, st["body"].cl)
        elif k == "match":
            self.put(pad + "match " + self.ex(st["subj"], ind) + " {")
            hidx = len(self.out) - 1
            self.last_src = None
            for a in st["arms"]:
                self.flush(a["tok"].line, ind + 4)
                self.gap(a["tok"].line)
                self.put(" " * (ind + 4) + self.arm_head(a) + " {")
                aidx = len(self.out) - 1
                self.block_body(a["body"], ind + 4)
                self.close_block(ind + 4, aidx, a["body"].cl)
            self.flush(st["cl"], ind + 4)
            self.close_block(ind, hidx, st["cl"])
        else:
            raise TenaxoError("K910", f"fmt: instrucción desconocida {k}", 1, 1)

    def s_if(self, st, ind):
        pad = " " * ind
        br, els = st["branches"], st["elses"]
        self.put(pad + "if " + self.ex(br[0][0], ind) + " {")
        hidx = len(self.out) - 1
        n = len(br)
        for i, (cond, body, _) in enumerate(br):
            self.block_body(body, ind)
            if i + 1 >= n and st["else"] is None:
                self.close_block(ind, hidx, body.cl)
                return
            eline = els[i]
            if body.cl != eline and self.has_comment_between(body.cl, eline):
                # comentarios entre la `}` y el `else`: la `}` va sola y el `else` en su propia línea
                self.close_block(ind, hidx, body.cl)
                self.flush(eline, ind)
                lead = ""
            else:
                lead = "} "
            if i + 1 < n:
                head = pad + lead + "else if " + self.ex(br[i + 1][0], ind) + " {"
            else:
                head = pad + lead + "else {"
            self.put(head)
            hidx = len(self.out) - 1
        self.block_body(st["else"], ind)
        self.close_block(ind, hidx, st["else"].cl)

    # ------------------------------------------------------------ nivel superior
    def render(self):
        items = self.items
        prev = None
        for it in items:
            k = it["k"]
            if prev is not None and not (prev in ("import", "use") and k in ("import", "use")):
                self.force_blank = True
            self.flush(it["sl"], 0)
            self.gap(it["sl"])
            self.item(it)
            self.last_src = it["el"]
            prev = k
        self.flush(1 << 40, 0)
        self.drain(0, 0)
        while self.out and self.out[-1] == "":
            self.out.pop()
        return "\n".join(self.out) + "\n" if self.out else ""

    def item(self, it):
        k = it["k"]
        if k == "import":
            self.put("import " + it["tok"].val + (" as " + it["alias"].val if it["alias"] is not None else ""))
        elif k == "use":
            self.put("use " + it["name"])
        elif k == "struct":
            self.put(("pub " if it.get("pub") else "") + "struct " + it["name"] + " {")
            hidx = len(self.out) - 1
            self.last_src = None
            for fname, ftype, ftok in it["fields"]:
                self.flush(ftok.line, 4)
                self.gap(ftok.line)
                self.put(f"    {fname}: {fmt_type(ftype)}")
                self.last_src = ftok.line
            self.flush(it["cl"], 4)
            self.close_block(0, hidx, it["cl"])
        elif k == "enum":
            self.put(("pub " if it.get("pub") else "") + "enum " + it["name"] + " {")
            hidx = len(self.out) - 1
            self.last_src = None
            for vname, vtypes, vtok in it["variants"]:
                self.flush(vtok.line, 4)
                self.gap(vtok.line)
                self.put("    " + vname + ("(" + ", ".join(fmt_type(t) for t in vtypes) + ")" if vtypes else ""))
                self.last_src = vtok.line
            self.flush(it["cl"], 4)
            self.close_block(0, hidx, it["cl"])
        elif k in ("fn", "test"):
            if k == "fn":
                tp = "[" + ", ".join(t.val for t in it["tparams"]) + "]" if it["tparams"] else ""
                h = (("pub " if it.get("pub") else "") + ("pure " if it["pure"] else "") + "fn " + it["name"] + tp + "("
                     + self.params(it["params"]) + ")" + (" -> " + fmt_type(it["ret"]) if it["ret"] is not None else "") + " {")
            else:
                h = "test fn " + it["name"] + "(" + self.params(it["params"]) + ") {"
            self.put(h)
            hidx = len(self.out) - 1
            self.block_body(it["body"], 0)
            self.close_block(0, hidx, it["body"].cl)
        else:
            raise TenaxoError("K910", f"fmt: declaración desconocida {k}", 1, 1)


def fmt_parse(src):
    """Texto -> (items, comentarios) en modo fmt: el parser real, sin resolver módulos ni renombrar nada."""
    comments = []
    toks = lex(src, 0, comments)
    table = skeleton_table(toks, 0)
    aliases = set()
    for st, atok, itok in table.imports:
        raw = decode_string(st)
        try:
            p = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise TenaxoError("K026", "ruta de import no válida: no es UTF-8", st.line, st.col)
        parts = import_parts(p, st)
        alias = atok.val if atok else parts[-1][:-5]
        at = atok or st
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
            raise TenaxoError("K079", f"el nombre del módulo '{alias}' no es un identificador", at.line, at.col,
                            f'usa un alias: import "{"/".join(parts)}" as nombre')
        aliases.add(alias)
    items = Parser(toks, None, table, fmt_aliases=aliases).program()
    return items, comments


def fmt_source(src_bytes):
    """tenaxo fmt: devuelve el texto formateado. Antes de devolverlo se COMPRUEBA que (1) su AST es idéntico al del original,
    (2) conserva todos los comentarios y (3) formatearlo otra vez no cambia nada; si algo falla, K910 y no se modifica nada."""
    if len(src_bytes) > MAX_SOURCE_BYTES:
        raise TenaxoError("K000", f"archivo demasiado grande (máximo {MAX_SOURCE_BYTES} bytes)", 1, 1)
    try:
        src = src_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise TenaxoError("K000", f"el archivo no es UTF-8 válido (byte {e.start})", 1, 1)
    items, comments = fmt_parse(src)
    text = Formatter(items, comments).render()

    def bad(why):
        return TenaxoError("K910", f"el formateador no pudo garantizar que el programa no cambia ({why}); no se modificó nada", 1, 1,
                         "reporta este archivo como un error de `tenaxo fmt`")
    try:
        items2, comments2 = fmt_parse(text)
    except TenaxoError as e2:
        if e2.code == "K025":       # (se agotó la CPU del compilador durante la comprobación)
            raise
        if e2.code == "K024":       # (o2) un límite conocido, no un defecto: las comas finales añaden piezas
            raise TenaxoError("K910", "el programa formateado pasaría del límite de piezas (K024: las comas finales de las listas partidas "
                            "añaden piezas); no se modificó nada", 1, 1, "divide el archivo en módulos más pequeños") from None
        raise bad("la salida no se vuelve a leer") from None
    if fmt_norm(items) != fmt_norm(items2):
        raise bad("el AST cambia")
    if sorted(c[2] for c in comments) != sorted(c[2] for c in comments2):
        raise bad("los comentarios cambian")
    if Formatter(items2, comments2).render() != text:
        raise bad("no es idempotente")
    return text


def src_text(toks):
    """Texto de las piezas `toks` (los argumentos de un assert, sin el paréntesis de cierre) como se escribieron: mismo espaciado
    dentro de una línea y un espacio donde había un salto de línea. Acotado a unos 300 caracteres."""
    out, prev = [], None
    for tk in toks:
        if tk.kind == "nl":
            continue
        v = tk.val if isinstance(tk.val, str) else str(tk.val)
        if prev is not None:
            if tk.line == prev.line and tk.col >= prev.col + len(prev.val if isinstance(prev.val, str) else str(prev.val)):
                gap = tk.col - prev.col - len(prev.val if isinstance(prev.val, str) else str(prev.val))
                out.append(" " * min(gap, 1))
            elif tk.line != prev.line:
                out.append("" if (prev.val in ("(", "[", "{") or tk.val in (")", "]", "}", ",")) else " ")
        out.append(v)
        prev = tk
        if sum(map(len, out)) > 400:
            break
    return "".join(out)


def fmt_expr_text(e):
    """Texto de una expresión en una línea (mensajes de assert)."""
    f = Formatter([], [])
    f.inl = 1
    try:
        return f.ex(e, 0)
    except Exception:
        return "…"


def show(text):
    """Nombres internos de módulo -> nombres legibles (`parse__m2` -> `csv.parse`) en un mensaje."""
    if not DISPLAY or not text:
        return text
    return re.sub(r"[A-Za-z_][A-Za-z0-9_]*", lambda mo: DISPLAY.get(mo.group(0), mo.group(0)), text)


LAST_TESTS = []     # (H8) [(nombre, línea)] de los `test fn` del último programa compilado con tests="run"/"check"


def compile_src(src_bytes, path=None, tests="ignore", root=None, key=None):
    """tests: "ignore" (run/build/c: los `test fn` se leen pero no se comprueban ni se generan), "check" (se comprueban) o
    "run" (se comprueban y el ejecutable es el de `tenaxo test`: sin main obligatorio, un test por proceso)."""
    if len(src_bytes) > MAX_SOURCE_BYTES:
        raise TenaxoError("K000", f"archivo demasiado grande (máximo {MAX_SOURCE_BYTES} bytes)", 1, 1)
    try:
        src = src_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise TenaxoError("K000", f"el archivo no es UTF-8 válido (byte {e.start})", 1, 1)
    global LAST_IO, LAST_MODULES
    items, mods = link_program(src, path, root, key)
    global LAST_TESTS
    LAST_MODULES = [m.path for m in mods] if len(mods) > 1 else []
    if tests == "ignore":
        items = [it for it in items if it["k"] != "test"]
    g = Gen(items, files=[m.key for m in mods] if len(mods) > 1 else None,   # (la clave del principal no llega al C: ver Gen.gen)
            test_mode=None if tests == "ignore" else tests)
    csrc = g.gen()
    LAST_IO = g.io
    LAST_TESTS = [(t["name"], t["tok"].line) for t in g.tests]
    return csrc


LAST_IO = False     # ¿el último programa compilado declara `use io`?


CFLAGS = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
          "-Wno-unused-variable", "-Wno-unused-but-set-variable", "-Wno-missing-field-initializers",
          "-Wno-unused-value", "-Wno-infinite-recursion",
          "-fstack-protector-strong", "-fstack-clash-protection", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=3", "-fPIE", "-pie",
          "-Wl,-z,relro,-z,now,-z,noexecstack"]
# Avisos de gcc que dependen del FLUJO (propagación de constantes tras integrar funciones, rangos de valores): con un literal
# en la llamada gcc integra el helper, «ve» una rama muerta con índice o tamaño constante y avisa de un acceso que el
# programa nunca ejecuta. Con -Werror eso era un K901 en un programa válido (kt_cmp, kt_slice, trim_end(" "), pad con relleno
# "", repeat con un Int enorme: tres rondas seguidas, SPEC §5.6). Siguen siendo AVISOS (no errores): el resto de -Wall -Wextra
# sigue con -Werror. La seguridad de memoria no descansa en estos avisos sino en `k_sz`/comprobaciones del preludio, en
# _FORTIFY_SOURCE=3 y en la batería con ASan+UBSan; ver también TENAXO_TEST_STRICT_C.
FLOW_WARNINGS = ["array-bounds", "stringop-overflow", "stringop-overread", "stringop-truncation", "restrict",
                 "free-nonheap-object", "alloc-size-larger-than=", "alloc-zero", "nonnull", "maybe-uninitialized",
                 "aggressive-loop-optimizations", "format-overflow", "format-truncation", "use-after-free", "dangling-pointer"]
STRICT_C = False       # solo pruebas (TENAXO_TEST_STRICT_C=1): los avisos de flujo vuelven a ser errores
GCC_MEM = 1 << 30      # límite de memoria virtual de cada proceso de gcc (cc1, as, ld)
GCC_CPU = 120          # segundos de CPU de cada proceso de gcc
GCC_SAN_FACTOR = 2     # con --sanitize el código instrumentado cuesta más de compilar: el doble de memoria, CPU y plazo
GCC_WALL_FACTOR = 2    # plazo de reloj de gcc = GCC_CPU * 2 (por si está parado o esperando, sin gastar CPU)
BIG_C_LINES = 20_000
COMPILER_MEM = 1 << 30  # límite de memoria del propio compilador
COMPILER_CPU = 120      # segundos de CPU del propio compilador (K025)
EXIT_ENV = 69          # código de salida: el equipo no permite compilar o ejecutar (K903): falta gcc, carpeta temporal llena o noexec...


class EnvProblem(Exception):
    """(auditoría global M4) El programa es correcto pero el equipo no permite compilarlo o ejecutarlo: K903, código 69."""


class StdoutError(Exception):
    """No se pudo escribir en la salida estándar de Tenaxo (cerrada, disco lleno...): código 74."""
    def __init__(self, err):
        super().__init__(str(err))
        self.errno = err


class Interrupted(BaseException):
    """Llegó SIGINT, SIGTERM, SIGHUP o SIGQUIT: se mata a los hijos, se borra lo temporal y se sale con 128 + señal."""
    def __init__(self, sig):
        super().__init__(sig)
        self.sig = sig


# ---- (auditoría global m4/m5) señales, hijos y carpetas temporales. Todo hijo y toda carpeta temporal quedan apuntados aquí en la
# misma sección en que se crean (con las señales retenidas): no hay un instante en que exista algo que la limpieza no conozca.
_SIGST = {"hold": 0, "pending": None, "seen": None}
_CHILDREN = {}        # pid -> (Popen, ¿es líder de su propio grupo?)
_TEMPS = []


def _check_signal():
    """Una excepción lanzada dentro de un finalizador o de una retrollamada de Python se pierde («Exception ignored in…»): quien repite
    trabajo largo (cada test) y la salida de Tenaxo miran aquí si llegó una señal que nadie vio."""
    if _SIGST["seen"] is not None and not _SIGST["hold"]:
        raise Interrupted(_SIGST["seen"])


def _on_signal(sig, _frame):
    if _SIGST["seen"] is not None:
        return
    if _SIGST["hold"]:
        _SIGST["pending"] = sig
        return
    _SIGST["seen"] = sig
    raise Interrupted(sig)


class _Hold:
    """Sección en que una señal se apunta y se atiende al salir."""
    def __enter__(self):
        _SIGST["hold"] += 1

    def __exit__(self, *exc):
        _SIGST["hold"] -= 1
        sig = _SIGST["pending"]
        if not _SIGST["hold"] and sig is not None and _SIGST["seen"] is None:
            _SIGST["seen"] = sig
            raise Interrupted(sig)


def spawn(cmd, group, **kw):
    """subprocess.Popen que queda apuntado para la limpieza. group=True: el hijo es líder de una sesión (y grupo) propia, de modo que
    al matarlo caen también sus descendientes (cc1, as, ld). El programa de `tenaxo run` va en el grupo de Tenaxo (group=False):
    necesita la terminal para leer, y un programa Tenaxo no puede crear procesos."""
    with _Hold():
        p = subprocess.Popen(cmd, start_new_session=group, **kw)
        _CHILDREN[p.pid] = (p, group)
    return p


def kill_child(p):
    """Mata a un hijo (y a su grupo, si es suyo) y lo recoge."""
    group = _CHILDREN.get(p.pid, (p, False))[1]
    if p.returncode is None:        # sin recoger: su pid (y su grupo) no pueden ser de otro
        import signal
        try:
            if group:
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except (ProcessLookupError, PermissionError):
            pass
        p.wait()
    _CHILDREN.pop(p.pid, None)


def make_temp(prefix):
    """Carpeta temporal privada (0700), apuntada para la limpieza."""
    with _Hold():
        try:
            d = tempfile.mkdtemp(prefix=prefix)
        except OSError as e:
            raise EnvProblem(f"no se puede crear una carpeta temporal: {e.strerror or e}; indica otra con la variable TMPDIR") from None
        _TEMPS.append(d)
    return d


def drop_temp(d):
    import shutil
    shutil.rmtree(d, ignore_errors=True)
    if d in _TEMPS:
        _TEMPS.remove(d)


def cleanup_all():
    for p, _ in list(_CHILDREN.values()):
        kill_child(p)
    for d in list(_TEMPS):
        drop_temp(d)


def _set_limit(res, val):
    """Baja un límite del proceso a `val` (nunca por encima del límite duro heredado: subirlo fallaría sin ser root)."""
    import resource
    _, hard = resource.getrlimit(res)
    v = val if hard == resource.RLIM_INFINITY else min(val, hard)
    resource.setrlimit(res, (v, v))


def gcc_limits(sanitize):
    """(memoria virtual, CPU, plazo de reloj) de gcc. Con --sanitize también hay límites: gcc no lleva ASan dentro (solo lo lleva el
    programa que genera), así que RLIMIT_AS no le estorba."""
    k = GCC_SAN_FACTOR if sanitize else 1
    return GCC_MEM * k, GCC_CPU * k, GCC_CPU * k * GCC_WALL_FACTOR


def _too_slow(_sig, _frame):
    raise TenaxoError("K025", f"el programa es demasiado complejo para compilarlo dentro de los límites ({COMPILER_CPU} s de CPU)", 1, 1,
                    "divide el programa en funciones más pequeñas")


def _limit_self():
    """Limita la memoria y la CPU del compilador mientras compila; devuelve lo anterior para restaurarlo."""
    try:
        import signal
        signal.signal(signal.SIGPROF, _too_slow)
        signal.setitimer(signal.ITIMER_PROF, COMPILER_CPU, 1)      # (se repite: una excepción dentro de un `except` interno no lo anula)
    except (ImportError, ValueError, AttributeError, OSError):      # (fuera del hilo principal, solo si se usa como biblioteca)
        pass
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        lim = COMPILER_MEM if hard == resource.RLIM_INFINITY else min(COMPILER_MEM, hard)
        if soft == resource.RLIM_INFINITY or soft > lim:
            resource.setrlimit(resource.RLIMIT_AS, (lim, hard))
        return (soft, hard)
    except (ImportError, ValueError, OSError):
        return None


def _restore_self(old):
    try:
        import signal
        signal.setitimer(signal.ITIMER_PROF, 0)
    except (ImportError, ValueError, AttributeError, OSError):
        pass
    if old:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, old)


def _safe_path_var():
    """PATH con solo sus carpetas absolutas: ni la carpeta actual (`.`, entradas vacías) ni rutas relativas pueden aportar un `gcc`,
    `as` o `ld` que esté junto al programa que se compila."""
    return os.pathsep.join(p for p in os.environ.get("PATH", os.defpath).split(os.pathsep) if os.path.isabs(p))


def _c_env():
    """(auditoría global B2) Entorno de gcc por LISTA BLANCA: solo PATH (absoluto). Así no llegan CPATH, C_INCLUDE_PATH, LIBRARY_PATH,
    COMPILER_PATH, GCC_EXEC_PREFIX, GCC_COMPARE_DEBUG, COLLECT_*, DEPENDENCIES_OUTPUT, SUNPRO_DEPENDENCIES, LD_*, TMPDIR... ni las que
    gcc añada mañana. LC_ALL=C: los mensajes que Tenaxo reconoce no dependen del idioma (m-a r2). TMPDIR=. : los intermedios de gcc
    van a la carpeta privada (su carpeta actual). PWD=/proc/self/cwd: con -g, gcc anota PWD como carpeta de compilación si es la
    actual; así el binario de --sanitize no lleva la ruta temporal ni, por tanto, el nombre del usuario (o5)."""
    return {"PATH": _safe_path_var(), "LC_ALL": "C", "LANG": "C", "TMPDIR": ".", "PWD": "/proc/self/cwd"}


C_COMPILERS = ("gcc", "clang")    # TENAXO_CC solo elige entre estos NOMBRES (se buscan en el PATH absoluto): nunca una ruta


def cc_name():
    """(v0.4) Compilador de C: TENAXO_CC=gcc (por defecto) o clang. Otro valor es un problema del equipo (K903), no se ignora."""
    name = os.environ.get("TENAXO_CC") or "gcc"
    if name not in C_COMPILERS:
        raise EnvProblem(f"TENAXO_CC={name[:40]!r} no es válido: usa gcc o clang (un nombre, no una ruta)")
    return name


def find_gcc():
    import shutil
    name = cc_name()
    gcc = shutil.which(name, path=_safe_path_var())
    if gcc is None:
        raise EnvProblem(f"no se encuentra {name}: Tenaxo lo necesita para compilar; instálalo (p. ej. apt install {name}) o añade su "
                         "carpeta (ruta absoluta) a PATH")
    return gcc


def find_clang_wasm():
    import shutil
    c = shutil.which("clang", path=_safe_path_var())
    if c is None:
        raise EnvProblem("--wasm necesita clang con el destino wasm32-wasi y wasi-libc (p. ej. apt install clang lld wasi-libc "
                         "libclang-rt-dev-wasm32)")
    return c


# (v0.4) Caché de binarios: la clave es el C generado + las opciones + el compilador de C (ruta, tamaño, fecha) + este tenaxo.py.
# Un acierto copia el binario ya compilado y no llama a gcc. Solo se guardan compilaciones correctas. La carpeta es privada
# ($XDG_CACHE_HOME/tenaxo o ~/.cache/tenaxo, 0700, del usuario); si no lo es o falla cualquier cosa, se compila como siempre.
# TENAXO_NO_CACHE=1 la desactiva.
CACHE_FORMAT = "1"
CACHE_MAX_ENTRIES = 256
_SELF_DIGEST = []


def _cache_dir():
    if os.environ.get("TENAXO_NO_CACHE"):
        return None
    base = os.environ.get("XDG_CACHE_HOME") or ""
    if not os.path.isabs(base):
        home = os.environ.get("HOME") or ""      # sin HOME ni XDG_CACHE_HOME (entorno mínimo, servicios): sin caché
        if not os.path.isabs(home):
            return None
        base = os.path.join(home, ".cache")
    import stat
    d = os.path.join(base, "tenaxo")
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        st = os.lstat(d)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        return None              # enlace, de otro usuario o abierta a otros: no se usa
    return d


def _cache_key(cc, flags, csrc):
    import hashlib
    if not _SELF_DIGEST:
        with open(__file__, "rb") as fh:
            _SELF_DIGEST.append(hashlib.sha256(fh.read()).hexdigest())
    st = os.stat(os.path.realpath(cc))
    h = hashlib.sha256()
    for part in (CACHE_FORMAT, _SELF_DIGEST[0], os.path.realpath(cc), str(st.st_size), str(st.st_mtime_ns), "\0".join(flags)):
        h.update(part.encode("utf-8", "surrogateescape") + b"\0\1")
    h.update(csrc.encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def _cache_get(cdir, key, dest):
    """Copia la entrada `key` a `dest` (0700). True si había una entrada válida: archivo regular, del usuario, no escribible por otros."""
    import stat
    try:
        fd = os.open(os.path.join(cdir, key), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022 or st.st_size == 0:
            return False
        out = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o700)
        n = 0
        try:
            while True:
                b = os.read(fd, 1 << 20)
                if not b:
                    break
                while b:            # write() puede escribir menos (p. ej. ulimit -f): se sigue o falla con EFBIG
                    w = os.write(out, b)
                    b = b[w:]
                    n += w
        finally:
            os.close(out)
        if n != st.st_size:         # copia incompleta: nunca se ejecuta un binario a medias
            raise OSError("copia incompleta")
        try:
            os.utime(fd)
        except OSError:
            pass
        return True
    except OSError:
        try:
            os.unlink(dest)
        except OSError:
            pass
        return False
    finally:
        os.close(fd)


def _cache_put(cdir, key, src):
    import tempfile
    try:
        fd, tmp = tempfile.mkstemp(prefix=".w.", dir=cdir)
        try:
            with open(src, "rb") as fh, os.fdopen(fd, "wb") as out:
                fd = None
                while True:
                    b = fh.read(1 << 20)
                    if not b:
                        break
                    out.write(b)
            os.chmod(tmp, 0o600)
            os.replace(tmp, os.path.join(cdir, key))
        finally:
            if fd is not None:
                os.close(fd)
            if os.path.exists(tmp):
                os.unlink(tmp)
        names = [n for n in os.listdir(cdir) if len(n) == 64]
        if len(names) > CACHE_MAX_ENTRIES:
            def age(n):
                try:
                    return os.lstat(os.path.join(cdir, n)).st_mtime_ns
                except OSError:
                    return 0
            for n in sorted(names, key=age)[:len(names) - CACHE_MAX_ENTRIES]:
                try:
                    os.unlink(os.path.join(cdir, n))
                except OSError:
                    pass
    except OSError:
        pass


# Fallos de gcc que son del equipo, no del C generado: (texto en su salida, explicación)
GCC_ENV_ERRORS = [
    ("curl/curl.h: No such file or directory", "faltan las cabeceras de libcurl, que usan http_get/http_post (p. ej. apt install libcurl4-openssl-dev)"),
    ("cannot find -lcurl", "falta libcurl, que usan http_get/http_post (p. ej. apt install libcurl4-openssl-dev)"),
    ("No space left on device", "no queda espacio en la carpeta temporal; libera espacio o indica otra con TMPDIR"),
    ("Disk quota exceeded", "cuota de disco agotada en la carpeta temporal; libera espacio o indica otra con TMPDIR"),
    ("Read-only file system", "la carpeta temporal es de solo lectura; indica otra con TMPDIR"),
    ("File size limit exceeded", "el límite de tamaño de archivo del proceso (ulimit -f) es demasiado bajo para compilar"),
    ("Resource temporarily unavailable", "el sistema no deja crear más procesos (ulimit -u)"),
    ("installation problem", "la instalación de gcc está incompleta"),
    ("cannot execute", "la instalación de gcc está incompleta (¿falta binutils?)"),
    ("cannot find 'ld'", "la instalación de gcc está incompleta (¿falta binutils?)"),
    ("cannot find -l", "falta una biblioteca de gcc (con --sanitize: libasan y libubsan)"),
    ("wasm32-wasi/stdio.h", "falta wasi-libc para --wasm (p. ej. apt install wasi-libc)"),
    ("'stdio.h' file not found", "faltan las cabeceras de C del destino (con --wasm: apt install wasi-libc)"),
    ("unable to find library -lc", "falta wasi-libc para --wasm (p. ej. apt install wasi-libc)"),
    ("libclang_rt.builtins-wasm32", "faltan los builtins de clang para wasm32 (p. ej. apt install libclang-rt-dev-wasm32)"),
    ("Executable \"wasm-ld\"", "falta el enlazador wasm-ld para --wasm (p. ej. apt install lld)"),
    ("cannot find crt", "faltan los archivos de desarrollo de la libc (p. ej. apt install libc6-dev)"),
    ("cannot find Scrt", "faltan los archivos de desarrollo de la libc (p. ej. apt install libc6-dev)"),
    (".h: No such file or directory", "faltan las cabeceras de la libc (p. ej. apt install libc6-dev)"),
]


# (v0.4) --wasm: WebAssembly WASI (wasm32-wasi) con clang y wasi-libc. Sin endurecimiento de ELF (no aplica); la pila va
# primero en la memoria: un desbordamiento es un trap de la máquina, nunca escribe sobre los datos.
WASM_FLAGS = ["--target=wasm32-wasi", "-Wno-unknown-warning-option", "-Wno-unknown-attributes", "-Wl,--stack-first",
              "-Wl,-z,stack-size=8388608"]


def build_c(csrc, d, sanitize=False, mem_mb=None, fast=False, wasm=False):
    """Compila `csrc` en la carpeta temporal privada `d`: prog.c -> prog. Ninguna ruta del usuario llega a gcc: su carpeta actual es `d`
    y sus argumentos son fijos (opciones de CFLAGS, `prog.c`, `prog`). Lanza EnvProblem si el fallo es del equipo."""
    gcc = find_gcc() if not wasm else find_clang_wasm()
    flags = list(CFLAGS)
    if not STRICT_C:
        flags += ["-Wno-error=" + w for w in FLOW_WARNINGS]
    if wasm:
        flags = [f for f in flags if not f.startswith(("-fstack-", "-U_FORTIFY", "-D_FORTIFY", "-fPIE", "-pie", "-Wl,-z,relro"))] + WASM_FLAGS
    elif cc_name() == "clang":
        # el C generado trae pragmas con avisos y atributos (noipa) que solo gcc conoce: para clang no significan nada
        flags += ["-Wno-unknown-warning-option", "-Wno-unknown-attributes"]
    if fast:
        # (v0.4) --fast: sin optimizar (compila antes). _FORTIFY_SOURCE necesita optimización: se quita; el resto del
        # endurecimiento (protector de pila, PIE, relro) y todas las comprobaciones de Tenaxo siguen igual.
        flags = [f for f in flags if f not in ("-O2", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=3")] + ["-O0"]
    if csrc.count("\n") > BIG_C_LINES:
        flags = [f if f != "-O2" else "-O1" for f in flags]   # funciones enormes: optimización más ligera
    if mem_mb:
        flags.append(f"-DTENAXO_MEM_LIMIT=((size_t){mem_mb}<<20)")
    if sanitize:
        flags = [f for f in flags if not f.startswith("-D_FORTIFY")] + [
            "-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-DTENAXO_NO_SIGNALS",
            "-DTENAXO_CHECK_LEAKS"]
    mem, cpu, wall = gcc_limits(sanitize)
    cdir = _cache_dir()
    key = None
    if cdir:
        try:
            key = _cache_key(gcc, flags, csrc)
        except OSError:
            cdir = None
    if cdir and _cache_get(cdir, key, os.path.join(d, "prog")):
        return subprocess.CompletedProcess([], 0, "", "")

    def limits():
        import resource
        _set_limit(resource.RLIMIT_AS, mem)
        _set_limit(resource.RLIMIT_CPU, cpu)
    try:
        with open(os.path.join(d, "prog.c"), "wb") as fh:
            fh.write(csrc.encode("utf-8", "surrogateescape"))
    except OSError as e:
        raise EnvProblem(f"no se puede escribir en la carpeta temporal {safe_path(d)}: {e.strerror or e}; libera espacio o indica otra con "
                         "TMPDIR") from None
    while True:
        try:
            p = spawn([gcc, *flags, "-o", "prog", "prog.c", *(["-lcurl"] if "\n#define K_USES_HTTP 1\n" in csrc else [])], True, cwd=d, env=_c_env(), stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, preexec_fn=limits)
        except (OSError, subprocess.SubprocessError) as e:
            raise EnvProblem(f"no se puede ejecutar gcc ({safe_path(gcc)}): {getattr(e, 'strerror', None) or e}") from None
        try:
            _, err = p.communicate(timeout=wall)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess([], 124, "", "timeout")
        finally:
            kill_child(p)           # también en el plazo o con una señal: todo el grupo (gcc, cc1, as, ld)
        err = err.decode("utf-8", "replace")
        if not p.returncode:
            if cdir and not err.strip():        # con avisos (--debug los muestra) no se guarda: se ven en cada compilación
                _cache_put(cdir, key, os.path.join(d, "prog"))
            return subprocess.CompletedProcess([], 0, "", err)
        # un gcc antiguo puede no conocer un aviso de FLOW_WARNINGS (-Wno-error=X da «no option -WX»): se quita y se repite
        plain = err.replace("\u2018", "'").replace("\u2019", "'")
        unk = [f for f in flags if f.startswith("-Wno-error=") and ("'-Wno-error=" + f[11:] + "'") in plain]
        if not unk:
            for text, why in GCC_ENV_ERRORS:
                if text in err:
                    raise EnvProblem(f"gcc no pudo compilar: {why}")
            return subprocess.CompletedProcess([], p.returncode, "", err)
        flags = [f for f in flags if f not in unk]


def reopen_regular(pfd):
    """Descriptor de lectura del MISMO inodo que `pfd` (O_PATH, ya mirado con fstat), o None si no es un archivo regular: una FIFO, un
    dispositivo o un socket no se abren nunca."""
    import stat
    if not stat.S_ISREG(os.fstat(pfd).st_mode) or not _proc_is_procfs():
        return None
    return os.open(f"/proc/self/fd/{pfd}", os.O_RDONLY | os.O_CLOEXEC)


def looks_built(path):
    """¿Es un ejecutable ELF (lo que deja `tenaxo build`)? Solo se abre si es un archivo regular (m3)."""
    try:
        pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            fd = reopen_regular(pfd)
        finally:
            os.close(pfd)
        if fd is None:
            return False
        try:
            return os.read(fd, 4) in (b"\x7fELF", b"\0asm")      # ELF o WebAssembly (--wasm)
        finally:
            os.close(fd)
    except OSError:
        return False


def is_devnull(st):
    import stat
    return stat.S_ISCHR(st.st_mode) and st.st_rdev == os.stat(os.devnull).st_rdev


def install_binary(built, out):
    """Coloca el binario ya compilado en `out`, siempre igual: se escribe entero en un archivo NUEVO de la misma carpeta (O_EXCL,
    nombre aleatorio), se fuerza a disco y se pone encima del nombre con rename. El archivo anterior no se abre ni se modifica: o queda
    intacto (cualquier error: disco lleno, carpeta sin permiso de escritura, archivo de otro en una carpeta con «sticky»...) o lo
    sustituye el binario completo. Un enlace simbólico se sustituye él, no su destino; con un enlace duro, el otro nombre conserva su
    contenido. Modo 0777 menos el umask. Lanza OSError si no se puede."""
    import secrets, shutil, stat
    d, base = os.path.dirname(out) or ".", os.path.basename(out)
    um = os.umask(0o077)
    os.umask(um)
    stem = os.fsdecode(os.fsencode(base)[:100])
    dfd = os.open(d, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    tmp = None
    try:
        try:
            cur = os.stat(base, dir_fd=dfd, follow_symlinks=False)
            if is_devnull(cur):
                return
            if not (stat.S_ISREG(cur.st_mode) or stat.S_ISLNK(cur.st_mode)):
                raise OSError("existe y no es un archivo regular")
        except FileNotFoundError:
            pass
        with open(built, "rb") as src:
            with _Hold():
                cand = f".{stem}.tenaxo-{secrets.token_hex(8)}.tmp"
                fd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
                tmp = cand
            with os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
                dst.flush()
                os.fchmod(dst.fileno(), 0o777 & ~um)
                os.fsync(dst.fileno())
        with _Hold():
            os.rename(tmp, base, src_dir_fd=dfd, dst_dir_fd=dfd)
            tmp = None
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
        os.close(dfd)


def out_path_problem(out, src, default=False):
    """Motivo por el que no se puede escribir el binario en `out` (None si parece posible). default: `out` es el nombre por defecto
    (el del fuente sin extensión), no uno que el usuario haya escrito con -o. Solo mira (stat): no abre nada que no sea regular."""
    import stat
    if out == "" or out.endswith(os.sep):
        return "no es un nombre de archivo"
    d = os.path.dirname(out) or "."
    if not os.path.isdir(d):
        return "la carpeta no existe"
    if os.path.isdir(out):
        return "es una carpeta"
    try:
        st = os.lstat(out)
    except OSError:
        st = None
    try:
        if st is not None and os.path.samefile(src, out):
            return "es el propio archivo fuente"
    except OSError:
        pass
    if st is not None:
        if is_devnull(st):
            return None
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            return "existe y no es un archivo regular"
        # (o1 de r2) de un enlace simbólico solo se sustituye el enlace: los permisos de su destino no importan
        if stat.S_ISREG(st.st_mode) and not os.access(out, os.W_OK, effective_ids=True):
            return "sin permiso de escritura"
    if not os.access(d, os.W_OK | os.X_OK, effective_ids=True):
        return "sin permiso de escritura en la carpeta (el binario se escribe en un archivo nuevo y se coloca con rename)"
    if default and st is not None and not looks_built(out):
        # (o1) `tenaxo build datos.csv.tnax` no puede llevarse por delante `datos.csv`
        return "ya existe y no es un programa compilado; elige el nombre con -o RUTA (con -o se sustituye)"
    return None


IDENT_MAX = 1000      # (H8 fix2 o2) programa sin módulos: un identificador de más de 1000 caracteres se recorta en el mensaje
QUOTE_MAX = 40       # (M1 defensa en profundidad) un mensaje de error sobre un módulo no cita más de 40 caracteres seguidos entre comillas


def path_idx_nonmain(e):
    return bool(e.line >> 24) and (e.line >> 24) < len(MODPATHS)


def clip_quotes(text, n=QUOTE_MAX):
    """Recorta lo que va entre comillas simples en un mensaje (`'...'`) a n caracteres + «…»: un error de un módulo no copia trozos largos de su fuente."""
    if not text:
        return text
    return re.sub(r"'([^'\n]{%d,})'" % (n + 1), lambda mo: "'" + mo.group(1)[:n] + "…'", text)


# (auditoría global m2) Caracteres que no se copian nunca a un mensaje: C0, DEL, C1, controles bidireccionales, separadores U+2028/2029 y
# BOM. Lo citado de un fuente (o una ruta) ajeno no puede mandar secuencias a la terminal ni reordenar visualmente el mensaje.
_CTL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]")
_CTL_NAMES = {"\t": "\\t", "\n": "\\n"}


def vis(s, keep=""):
    """Texto con los caracteres de control escritos como `\\t`, `\\x1b`, `\\u202e`."""
    return _CTL_RE.sub(lambda m: m.group(0) if m.group(0) in keep else _CTL_NAMES.get(m.group(0))
                       or (f"\\x{ord(m.group(0)):02x}" if ord(m.group(0)) < 256 else f"\\u{ord(m.group(0)):04x}"), s)


def safe(s):
    """(H8 m2) texto de un mensaje, imprimible: sin controles (`vis`) y sin sustitutos sueltos (bytes no UTF-8: `\\xff`)."""
    if isinstance(s, str):
        return vis(s.encode("utf-8", "surrogateescape" if _low_surr(s) else "backslashreplace").decode("utf-8", "backslashreplace"))
    return s


def _low_surr(s):
    try:
        s.encode("utf-8", "surrogateescape")
        return True
    except UnicodeEncodeError:
        return False


def raw_path(p):
    """Una ruta o un argumento de la línea de órdenes como texto UTF-8, sea cual sea el locale (los bytes no UTF-8, como `\\xff`)."""
    return os.fsencode(p).decode("utf-8", "backslashreplace")


def safe_path(p):
    return vis(raw_path(p))


def print_json(obj):
    """Una línea JSON en stdout, en UTF-8. Los controles que JSON permite sin escapar (C1, bidi...) salen como \\uNNNN: mismo valor, sin
    llegar a la terminal."""
    text = json.dumps(obj, ensure_ascii=False)
    print(_CTL_RE.sub(lambda m: f"\\u{ord(m.group(0)):04x}", text))


def clip_idents(text, n=QUOTE_MAX):
    if not text:
        return text
    return re.sub(r"[A-Za-z0-9_]{%d,}" % (n + 1), lambda mo: mo.group(0)[:n] + "…", text)


def report(e, path, as_json):
    line = e.line
    if line >> 24 and (line >> 24) < len(MODPATHS):     # H7: la línea lleva el índice del módulo en que ocurrió el error
        path, line = MODPATHS[line >> 24], line & 0xFFFFFF
    msg, hint = show(e.msg), show(e.hint)
    if path_idx_nonmain(e) or len(MODPATHS) > 1:
        # (H8 m3) en un programa con módulos NINGÚN mensaje cita más de 40 caracteres seguidos de un identificador (tipos,
        # funciones, variantes, campos incluidos) ni de un texto entre comillas: lo que viene de un módulo no se copia entero
        msg, hint = clip_quotes(clip_idents(msg)), clip_quotes(clip_idents(hint))
    else:
        # (H8 fix2 o2) sin módulos el nombre es del propio usuario y puede ser largo (hasta 1000 se cita entero); un identificador
        # enorme (cientos de KB) no se repite entero en el mensaje. La ubicación archivo:línea:columna no se toca.
        msg, hint = clip_idents(msg, IDENT_MAX), clip_idents(hint, IDENT_MAX)
    msg, hint = clip_quotes(msg, IDENT_MAX), clip_quotes(hint, IDENT_MAX)
    if as_json:
        plain = lambda t: t.encode("utf-8", "backslashreplace").decode("utf-8") if t else t
        print_json({"ok": False, "file": raw_path(path), "line": line, "col": e.col,
                    "code": e.code, "message": plain(msg), "hint": plain(hint)})
    else:
        print(f"{safe_path(path)}:{line}:{e.col}: error {e.code}: {safe(msg)}", file=sys.stderr)
        if hint:
            print(f"  ayuda: {safe(hint)}", file=sys.stderr)


def report_fault(code, msg, path, as_json, **extra):
    """Fallo que no es del programa (K900 y K901: error de Tenaxo; K903: del equipo): con --json también sale una línea JSON (o6)."""
    if as_json:
        print_json({"ok": False, "file": raw_path(path), "code": code, "message": msg, **extra})
    print(f"tenaxo: {safe(msg)}", file=sys.stderr)


def unreadable(path, why, as_json):
    """El archivo de la orden no se puede leer (código 1): mensaje en stderr y, con --json, también su línea en stdout (K000, sin posición)."""
    if as_json:
        print_json({"ok": False, "file": raw_path(path), "code": "K000", "message": f"no se puede leer el archivo: {why}"})
    print(f"tenaxo: no se puede leer {safe_path(path)}: {why}", file=sys.stderr)


def open_dir(path):
    """Descriptor O_PATH de la carpeta que contiene a `path`. (H8 fix2 n2) O_PATH: basta el permiso de paso `x` (carpetas 0711)."""
    return os.open(os.path.dirname(path) or ".", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)


def same_file(a, b):
    """¿Dos stat son del mismo inodo, sin cambios de contenido entre medias?"""
    return (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns) == (b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns)


def atomic_write(dfd, base, data, st):
    """(H8) escritura atómica de `tenaxo fmt --write`: temporal nuevo en la MISMA carpeta (O_EXCL|O_NOFOLLOW, nombre aleatorio),
    fsync y rename sobre el nombre final (el rename reemplaza el nombre, nunca sigue un enlace simbólico final).
    (m2 de la auditoría global r2) `dfd` es el descriptor de carpeta con el que se leyó el original: la ruta no se resuelve otra vez, así
    que cambiar `d` por un enlace a otra carpeta no desvía la escritura. Justo antes del rename, el nombre debe seguir siendo el
    archivo leído (dispositivo, inodo, tamaño y fecha de `st`); si no, no se escribe.
    (H8 r1) `st` = os.stat_result del original: se conservan modo, propietario y grupo (fchown al temporal); si no se puede
    conservar el propietario (no se es root ni dueño) no se escribe nada y se avisa. xattrs y ACL no se conservan."""
    import secrets, stat
    mode = stat.S_IMODE(st.st_mode)
    # nombre del temporal acotado (NAME_MAX = 255): `.<principio del nombre>.fmt-<hex>.tmp`
    stem = os.fsdecode(os.fsencode(base)[:100])
    tmp = None
    try:
        for _ in range(100):
            cand = f".{stem}.fmt-{secrets.token_hex(6)}.tmp"
            try:
                with _Hold():
                    tfd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
                    tmp = cand
            except FileExistsError:
                continue
            break
        else:
            raise OSError("no se pudo crear un archivo temporal")
        try:
            try:
                os.fchown(tfd, st.st_uid, st.st_gid)
            except PermissionError:
                try:
                    os.fchown(tfd, -1, st.st_gid)       # al menos el grupo, si el usuario pertenece a él
                except PermissionError:
                    pass
                cur = os.fstat(tfd)
                if cur.st_uid != st.st_uid or cur.st_gid != st.st_gid:
                    raise OSError(f"no se puede conservar el propietario ({st.st_uid}:{st.st_gid}) del archivo: no se reescribe "
                                  "(ejecuta tenaxo fmt --write con el mismo usuario o como root)")
            view = memoryview(data)
            while view:
                view = view[os.write(tfd, view):]
            os.fchmod(tfd, mode)            # después de fchown (chown quita setuid/setgid)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        with _Hold():
            try:
                cur = os.stat(base, dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                raise OSError("el archivo desapareció mientras se formateaba: no se escribe") from None
            if not same_file(cur, st):
                raise OSError("el archivo cambió mientras se formateaba: no se escribe (vuelve a ejecutar tenaxo fmt)")
            os.rename(tmp, base, src_dir_fd=dfd, dst_dir_fd=dfd)
            tmp = None
        try:        # fsync no admite un descriptor O_PATH: se abre la misma carpeta para leer (si tiene `r`)
            sfd = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=dfd)
        except PermissionError:
            return
        try:
            os.fsync(sfd)
        finally:
            os.close(sfd)
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass


def open_regular(dfd, base, nofollow):
    """(H8 r1 m6) Lee el archivo regular `base` de la carpeta `dfd` SIN abrir nunca una FIFO, un dispositivo ni un socket: se abre con
    O_PATH (no activa el nodo), se mira con fstat y solo si es regular se reabre el mismo inodo por /proc/self/fd. nofollow: no
    sigue un enlace final. Devuelve (bytes leídos, os.stat_result) o un texto con el motivo del rechazo."""
    import stat
    pfd = os.open(base, os.O_PATH | os.O_CLOEXEC | (os.O_NOFOLLOW if nofollow else 0), dir_fd=dfd)
    try:
        st = os.fstat(pfd)
        if stat.S_ISLNK(st.st_mode):
            return "es un enlace simbólico (--write no los sigue)"
        fd = reopen_regular(pfd)
        if fd is None:
            return "no es un archivo regular"
    finally:
        os.close(pfd)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(MAX_SOURCE_BYTES + 1), st
    finally:
        os.close(fd)


def run_fmt(path, flags, flag_list, allows, prog_args):
    """tenaxo fmt ARCHIVO [--check] [--write]: sin opciones escribe el resultado en stdout; --check sale con 1 si el archivo cambiaría
    (no escribe nada); --write lo reemplaza de forma atómica. Una entrada inválida da su error K0## y no toca nada."""
    as_json = "--json" in flags
    check, write = "--check" in flags, "--write" in flags
    if allows or prog_args is not None:
        print("tenaxo: --allow y los argumentos no tienen efecto con `fmt`", file=sys.stderr)
        return 2
    if check and write:
        print("tenaxo: --check y --write no se combinan (--check no escribe nada)", file=sys.stderr)
        return 2
    dfd = None      # la carpeta se abre UNA vez: con este descriptor se lee, se comprueba y se escribe (m2)
    try:
        dfd = open_dir(path)
        return _run_fmt(dfd, path, as_json, check, write)
    except OSError as e:
        unreadable(path, e.strerror or "error", as_json)
        return 1
    finally:
        if dfd is not None:
            os.close(dfd)


def _run_fmt(dfd, path, as_json, check, write):
    import stat
    base = os.path.basename(path)
    try:
        got = open_regular(dfd, base, nofollow=write)
        if isinstance(got, str):
            print(f"tenaxo: no se puede formatear {safe_path(path)}: {got}", file=sys.stderr)
            return 2
        src, st = got
        old = _limit_self()
        try:
            text = fmt_source(src)
        finally:
            _restore_self(old)
    except TenaxoError as e:
        report(e, path, as_json)
        return 3 if e.code == "K910" else 1
    except OSError as e:
        import errno
        why = "es un enlace simbólico (no se siguen con --write)" if e.errno == errno.ELOOP else (e.strerror or "error")
        unreadable(path, why, as_json)
        return 1
    except (MemoryError, RecursionError):
        report(TenaxoError("K025", "el programa es demasiado complejo para formatearlo dentro de los límites", 1, 1), path, as_json)
        return 1
    except StdoutError:
        raise
    except Exception as e:  # nunca mostrar trazas internas
        report_k900(e, path, as_json)
        return 3
    data = text.encode("utf-8")
    if check:
        if data == src:
            if as_json:
                print_json({"ok": True, "file": raw_path(path), "formatted": True})
            return 0
        if as_json:
            print_json({"ok": False, "file": raw_path(path), "formatted": False})
        else:
            print(f"{safe_path(path)}: necesita formato (tenaxo fmt {safe_path(path)} --write)", file=sys.stderr)
        return 1
    if write:
        if data == src:
            return 0
        if not (st.st_mode & 0o222) or not os.access(base, os.W_OK, dir_fd=dfd, effective_ids=True):
            print(f"tenaxo: no se reescribe {safe_path(path)}: es de solo lectura (modo {stat.S_IMODE(st.st_mode):04o}); "
                  "dale permiso de escritura (chmod u+w) o usa tenaxo fmt sin --write", file=sys.stderr)
            return 2
        # (H8 fix2 n2) sin permiso de escritura (y paso) en la carpeta no se intenta nada: error claro, código 2, ningún temporal
        d = os.path.dirname(path) or "."
        if not os.access(".", os.W_OK | os.X_OK, dir_fd=dfd, effective_ids=True):
            print(f"tenaxo: no se reescribe {safe_path(path)}: no hay permiso de escritura en la carpeta {safe_path(d)} "
                  "(--write crea un temporal ahí y lo renombra); dale permiso de escritura (chmod u+w) o usa tenaxo fmt sin --write",
                  file=sys.stderr)
            return 2
        try:
            atomic_write(dfd, base, data, st)
        except PermissionError:
            print(f"tenaxo: no se reescribe {safe_path(path)}: no hay permiso de escritura en la carpeta {safe_path(d)}", file=sys.stderr)
            return 2
        except OSError as e:
            print(f"tenaxo: no se puede escribir {safe_path(path)}: {e.strerror or safe(str(e))}", file=sys.stderr)
            return 2
        return 0
    sys.stdout.flush()
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


TEST_TIMEOUT = 60       # segundos por test (un test que no acaba cuenta como fallo)
TEST_OUT_CAP = 1 << 20      # (H8 r1 M2) bytes que se conservan por flujo (stdout y stderr) de cada test: el comienzo
TEST_OUT_TAIL = 1 << 18     # ... más el final de stderr (ahí está el registro del assert fallido)
TEST_OUT_HARD = 64 << 20    # un test que escribe más de esto en un flujo se mata y falla ("inundó la salida")


TEST_CHAN_CAP = 16384   # (H8 fix2 n1) bytes que se conservan del canal de diagnóstico (un mensaje ocupa < 1,5 KiB)


def run_capped(cmd, env, timeout=TEST_TIMEOUT, cap=TEST_OUT_CAP, tail=TEST_OUT_TAIL, hard=TEST_OUT_HARD, chan=False):
    """Ejecuta `cmd` leyendo stdout/stderr de forma incremental con memoria acotada (cap+tail por flujo, nunca todo lo que
    escriba el hijo). Devuelve (rc, out, err, info): rc = -999 plazo, -998 inundación; `info` = {flujo: bytes totales leídos}.
    chan=True (H8 fix2 n1): además abre una tubería de diagnóstico que el hijo hereda (descriptor >= 10, en la variable
    TENAXO_TEST_CHAN); lo que llegue por ella (hasta TEST_CHAN_CAP bytes) va en info["chan"]. Solo la escribe el runtime de Tenaxo."""
    import selectors, time
    wfd = None
    if chan:
        import fcntl
        rfd, w0 = os.pipe2(os.O_CLOEXEC)
        try:
            wfd = fcntl.fcntl(w0, fcntl.F_DUPFD_CLOEXEC, 10)       # >= 10: nunca 0-2 aunque el invocador tenga cerrados esos números
        finally:
            os.close(w0)
        env = dict(env)
        env["TENAXO_TEST_CHAN"] = str(wfd)
    try:
        p = spawn(cmd, True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                  pass_fds=(wfd,) if chan else ())
    except BaseException:
        if chan:
            os.close(rfd)
        raise
    finally:
        if chan:
            os.close(wfd)          # el extremo de escritura solo lo conserva el hijo: su cierre da EOF al canal
    sel = selectors.DefaultSelector()
    st = {}
    for name, f in (("out", p.stdout), ("err", p.stderr)):
        os.set_blocking(f.fileno(), False)
        sel.register(f, selectors.EVENT_READ, name)
        st[name] = {"head": bytearray(), "tail": b"", "total": 0}
    cbuf = bytearray()
    if chan:
        os.set_blocking(rfd, False)
        sel.register(rfd, selectors.EVENT_READ, "chan")
    deadline = time.monotonic() + timeout
    rc = None
    try:
        while sel.get_map() and rc is None:
            left = deadline - time.monotonic()
            if left <= 0:
                rc = -999
                break
            for key, _ in sel.select(min(left, 1.0)):
                try:
                    data = os.read(key.fd, 1 << 18)
                except BlockingIOError:
                    continue
                if key.data == "chan":
                    if not data:
                        sel.unregister(key.fileobj)
                    elif len(cbuf) < TEST_CHAN_CAP:
                        cbuf += data[:TEST_CHAN_CAP - len(cbuf)]
                    continue
                s_ = st[key.data]
                if not data:
                    sel.unregister(key.fileobj)
                    continue
                s_["total"] += len(data)
                room = cap - len(s_["head"])
                if room > 0:
                    s_["head"] += data[:room]
                    data = data[room:]
                if data:
                    s_["tail"] = (s_["tail"] + data)[-tail:]
                if s_["total"] > hard:
                    rc = -998
                    break
        if rc is None:                          # los dos flujos se cerraron: esperar el final del proceso dentro del plazo
            try:
                rc = p.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                rc = -999
    finally:
        p.poll()
        kill_child(p)           # si sigue vivo (plazo, inundación, señal a Tenaxo): él y todo su grupo
        sel.close()
        p.stdout.close()
        p.stderr.close()
        if chan:
            # lo que quede en la tubería (el hijo ya terminó o está muerto): se recoge sin bloquear
            try:
                while len(cbuf) < TEST_CHAN_CAP:
                    data = os.read(rfd, 1 << 14)
                    if not data:
                        break
                    cbuf += data[:TEST_CHAN_CAP - len(cbuf)]
            except OSError:
                pass
            os.close(rfd)
    if rc not in (-999, -998):
        rc = p.returncode
    res = {}
    for name in ("out", "err"):
        s_ = st[name]
        res[name] = bytes(s_["head"]) + ((b"\n" + s_["tail"]) if s_["tail"] else b"")
    info = {"out": st["out"]["total"], "err": st["err"]["total"]}
    if chan:
        info["chan"] = bytes(cbuf)
    return rc, res["out"], res["err"], info


def cannot_exec(e, binary):
    """OSError al arrancar el programa ya compilado -> EnvProblem con lo que se puede hacer."""
    d = safe_path(os.path.dirname(binary))
    if isinstance(e, PermissionError):
        return EnvProblem(f"no se puede ejecutar el programa compilado en {d}: la carpeta temporal no permite ejecutar (¿montada con noexec?); "
                          "indica otra con TMPDIR")
    return EnvProblem(f"no se puede ejecutar el programa compilado en {d}: {e.strerror or e}")


def show_line(s, width=300):
    """Una línea de la salida de un test para mostrarla: sin caracteres de control (\\r, escapes de terminal...) y acotada."""
    s = vis(s.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace"), keep="\t")
    return s if len(s) <= width else s[:width] + f"… (+{len(s) - width} caracteres)"


def _run_test_procs(binary, sel, allow_args, jobs):
    """(v0.4) Arranca el proceso de cada test; con jobs > 1, hasta `jobs` a la vez (hilos que solo esperan a su hijo). Devuelve
    los resultados EN EL ORDEN de `sel` (el informe no depende de cuál acabe antes). Una señal se atiende en el hilo principal:
    Interrupted sale de aquí y cleanup_all mata a los hijos que sigan vivos."""
    def one(i):
        env = dict(os.environ)
        env["TENAXO_TEST_INDEX"] = str(i)
        try:
            return run_capped([binary] + allow_args, env, chan=True)
        except OSError as e:
            raise cannot_exec(e, binary) from None       # es del equipo (noexec, sin procesos...), no del test: K903, no «falló»
    if jobs <= 1 or len(sel) <= 1:
        for i, _, _ in sel:
            _check_signal()
            yield one(i)
        return
    import concurrent.futures as cf
    ex = cf.ThreadPoolExecutor(max_workers=min(jobs, len(sel)))
    try:
        futs = [ex.submit(one, i) for i, _, _ in sel]
        for f in futs:
            while True:
                _check_signal()
                try:
                    r = f.result(timeout=0.2)
                    break
                except cf.TimeoutError:
                    continue
            yield r
    finally:
        for f in futs if "futs" in locals() else ():
            f.cancel()
        if _SIGST["seen"] is not None or sys.exc_info()[0] is not None:
            for p_, _ in list(_CHILDREN.values()):      # los que siguen corriendo: fuera antes de esperar a los hilos
                try:
                    os.killpg(p_.pid, __import__('signal').SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        ex.shutdown(wait=True)


def run_tests(binary, path, allows, filt, jobs=1):
    """tenaxo test: ejecuta cada `test fn` en SU PROCESO (el ejecutable se arranca una vez por test con TENAXO_TEST_INDEX=N): un assert
    fallido (código 72), un error de ejecución (70), una señal o un test que no acaba no impiden los demás. stdin es /dev/null.
    La salida de cada test se lee con tope (`run_capped`): un test que inunda la salida falla solo ese test."""
    sel = [(i, n, ln) for i, (n, ln) in enumerate(LAST_TESTS) if not filt or filt[0] in n]
    ok = bad = 0
    sp = safe_path(path)
    allow_args = [x for a in allows for x in ("--allow", a)]
    if filt and not sel:        # (o3) una errata en el filtro no debe pasar por «todo bien» en silencio
        print(f"tenaxo: ningún test contiene '{safe_path(filt[0])[:60]}' en su nombre (--filter): no se ejecutó ninguno", file=sys.stderr)
    for (i, name, line), (rc, out_b, err_b, tot) in zip(sel, _run_test_procs(binary, sel, allow_args, jobs)):
        err = err_b.decode("utf-8", "replace")
        # (H8 fix2 n1) el diagnóstico de un test sale SOLO del canal del runtime (nunca de lo que el test escribió en stderr:
        # sin «última línea», sin falsificación, aunque stderr se haya truncado, cerrado o acabe sin salto de línea)
        clines = [l for l in tot["chan"].decode("utf-8", "replace").split("\n") if l.strip()]
        rec_lines = [l for l in clines if l.startswith("\x01TENAXO-TEST\t")]
        msg_lines = [l for l in clines if not l.startswith("\x01TENAXO-TEST\t")]
        diag = msg_lines[-1].strip() if msg_lines else ""
        trunc = [(n_, tot[k]) for n_, k in (("stdout", "out"), ("stderr", "err")) if tot[k] > TEST_OUT_CAP]
        if rc == 0:
            ok += 1
            print(f"  ok      {name}")
            continue
        bad += 1
        if rc == 72 and rec_lines:
            rec = rec_lines[-1].split("\t")[1:]
            ln = rec[0] if rec and rec[0].isdigit() else "?"
            what = rec[1] if len(rec) > 1 else "assert"
            detail = rec[2] if len(rec) > 2 else ""
            print(f"  FALLO   {name}")
            print(f"          {sp}:{ln}: {show_line(what)}" + (f": {show_line(detail)}" if detail else " falló"))
        elif rc == 70:
            print(f"  PÁNICO  {name}")
            print(f"          {show_line(diag or 'error de ejecución (el programa no dejó mensaje)')}")
        elif rc == -999:
            print(f"  FALLO   {name}")
            print(f"          no terminó en {TEST_TIMEOUT} s")
        elif rc == -998:
            print(f"  FALLO   {name}")
            print(f"          inundó la salida (más de {TEST_OUT_HARD >> 20} MiB en un flujo): se detuvo el test")
        elif rc < 0:
            print(f"  FALLO   {name}")
            print(f"          terminó por la señal {-rc}")
        else:
            print(f"  FALLO   {name}")
            print(f"          terminó con el código {rc}" + (f": {show_line(diag)}" if diag else ""))
        if out_b.strip():
            for ln_ in out_b.decode("utf-8", "replace").rstrip("\n").split("\n")[:10]:      # solo \n separa líneas (un \r se escapa al mostrarlo)
                print(f"          | {show_line(ln_)}")
        for n_, t_ in trunc:
            print(f"          (salida truncada en {n_}: {t_} bytes escritos; solo se conserva el principio y el final)")
    print(f"{ok} pasados, {bad} fallados")
    sys.stdout.flush()
    return 0 if bad == 0 else 1


def main(argv):
    # --allow CAP / --allow=CAP (se repite): capacidades de E/S del programa (solo con `run`; ver SPEC §5b)
    rest, allows, roots, i, prog_args = [], [], [], 1, None
    while i < len(argv):
        a = argv[i]
        if a == "--":                      # lo que sigue son los argumentos del programa (H6b), no opciones de tenaxo
            prog_args = argv[i + 1:]
            break
        if a == "--allow":
            if i + 1 >= len(argv):
                print("tenaxo: --allow necesita un valor: read, write, stderr, args, clock, read:DIR o write:DIR", file=sys.stderr)
                return 2
            allows.append(argv[i + 1])
            i += 2
            continue
        if a == "--root":
            if i + 1 >= len(argv):
                print("tenaxo: --root necesita la carpeta raíz del proyecto", file=sys.stderr)
                return 2
            roots.append(argv[i + 1])
            i += 2
            continue
        if a.startswith("--allow="):
            allows.append(a[8:])
        elif a.startswith("--root="):
            roots.append(a[7:])
        else:
            rest.append(a)
        i += 1
    args = [a for a in rest if not a.startswith("--")]
    flag_list = [a for a in rest if a.startswith("--")]
    flags = set(flag_list)
    if len(args) < 2 or args[0] not in ("run", "build", "check", "c", "fmt", "test"):
        print(__doc__)
        return 2
    if any("\0" in a for a in argv):        # (imposible desde un shell; sí desde quien llame a main() como biblioteca)
        print("tenaxo: un argumento contiene un byte nulo", file=sys.stderr)
        return 2
    cmd, path = args[0], args[1]
    root = key = None
    if roots:
        if cmd not in ("check", "test") or len(roots) > 1:
            print("tenaxo: opción repetida '--root'" if len(roots) > 1 else "tenaxo: --root solo se usa con `check` y `test`", file=sys.stderr)
            return 2
        root, key, bad = project_root(roots[0], path)
        if bad:
            print(f"tenaxo: --root {safe_path(roots[0])[:200]}: {bad}", file=sys.stderr)
            return 2
    # (m5) nada desconocido se ignora: una errata como --alow=write no puede dar un programa «sin permisos» en silencio
    for f in flag_list:
        if not (f in ("--json", "--sanitize", "--debug", "--fast") or f.startswith("--mem-limit=") or (cmd == "build" and f == "--wasm")
                or (cmd == "fmt" and f in ("--check", "--write")) or (cmd == "test" and f.startswith(("--filter=", "--jobs=")))):
            print(f"tenaxo: opción desconocida '{safe_path(f[:60])}'", file=sys.stderr)
            return 2
    # (r2) una opción repetida no se acepta en silencio (--sanitize --sanitize, --mem-limit=16 --mem-limit=32) ni una opción
    # sin efecto en ese subcomando: solo run y build compilan el binario (--sanitize, --debug, --mem-limit); --json
    # vale en todos (da formato JSON al error de compilación o al OK de check)
    seen = set()
    for f in flag_list:
        opt = f.split("=", 1)[0]
        if opt in seen:
            print(f"tenaxo: opción repetida '{safe_path(opt)}'", file=sys.stderr)
            return 2
        seen.add(opt)
        if opt == "--jobs":          # (v0.4) tests a la vez: 1..64 en ASCII (por defecto 1, uno tras otro)
            v = f.split("=", 1)[1]
            if not (v.isascii() and v.isdigit() and 1 <= int(v) <= 64):
                print(f"tenaxo: --jobs necesita un número entre 1 y 64, no '{safe_path(v[:20])}'", file=sys.stderr)
                return 2
            continue
        if opt in ("--check", "--write", "--filter"):
            continue
        if opt != "--json" and args[0] not in ("run", "build", "test"):
            print(f"tenaxo: la opción '{opt}' no tiene efecto con `{args[0]}` (solo `run`, `build` y `test` compilan el binario)", file=sys.stderr)
            return 2
    extra = args[2:]
    if cmd == "build":
        if extra and not (extra[0] == "-o" and len(extra) <= 2):
            print(f"tenaxo: argumento no reconocido '{safe_path((extra[2] if extra[0] == '-o' else extra[0])[:60])}' (build admite solo -o RUTA)", file=sys.stderr)
            return 2
    elif extra:
        print(f"tenaxo: argumento no reconocido '{safe_path(extra[0][:60])}' ({cmd} admite un solo archivo; las capacidades van con --allow)", file=sys.stderr)
        return 2
    if cmd == "fmt":
        return run_fmt(path, flags, flag_list, allows, prog_args)
    if len(set(allows)) != len(allows):
        print("tenaxo: capacidad repetida en --allow", file=sys.stderr)
        return 2
    for a in allows:
        if not (a in ("read", "write", "stderr", "args", "clock", "net") or re.fullmatch(r"(read|write):[^\0]+", a)
                or re.fullmatch(r"net:[A-Za-z0-9.-]{1,253}", a)):
            print(f"tenaxo: capacidad no válida '{safe_path(a)[:200]}' (use: read, write, stderr, args, clock, net, net:HOST, read:DIR, "
                  "write:DIR)", file=sys.stderr)
            return 2
    for d in ("read:", "write:"):
        if sum(a.startswith(d) for a in allows) > 1:
            print(f"tenaxo: solo se admite un directorio capa {d}DIR por ejecución", file=sys.stderr)
            return 2
    if prog_args is not None and cmd not in ("run",):
        print("tenaxo: los argumentos del programa (después de `--`) solo se usan con `run` (un binario construido los recibe "
              "al arrancar: ./programa --allow args -- ARG...)", file=sys.stderr)
        return 2
    if allows and cmd not in ("run", "test"):
        print("tenaxo: --allow solo se usa con `run` y `test` (un binario construido recibe las capacidades al arrancar: "
              "./programa --allow ...)", file=sys.stderr)
        return 2
    as_json = "--json" in flags
    mem = [f.split("=", 1)[1] for f in flags if f.startswith("--mem-limit=")]
    # (m7) la forma se mira antes que el valor: int() de miles de cifras es un error de Python
    if "--wasm" in flags and "--sanitize" in flags:
        print("tenaxo: --wasm y --sanitize no se combinan (ASan no existe en WebAssembly)", file=sys.stderr)
        return 2
    if mem and not (re.fullmatch(r"0*[0-9]{1,4}", mem[0], re.A) and 16 <= int(mem[0][-4:]) <= 1024):
        print("tenaxo: --mem-limit=MB debe estar entre 16 y 1024", file=sys.stderr)
        return 2
    out = None
    if cmd == "build":
        given = "-o" in args[2:]
        if given:
            i = args.index("-o", 2)
            if i + 1 >= len(args):
                print("tenaxo: falta la ruta del binario después de -o", file=sys.stderr)
                return 2
            out = args[i + 1]
        else:
            out = os.path.splitext(path)[0] + (".wasm" if "--wasm" in flags else "")
        bad = out_path_problem(out, path, default=not given)
        if bad:
            print(f"tenaxo: no se puede escribir el binario en {safe_path(out)}: {bad}", file=sys.stderr)
            return 2
    try:
        with open(path, "rb") as fh:
            src = fh.read(MAX_SOURCE_BYTES + 1)
        old = _limit_self()
        try:
            csrc = compile_src(src, path, tests={"test": "run", "check": "check"}.get(cmd, "ignore"), root=root, key=key)
        finally:
            _restore_self(old)
    except TenaxoError as e:
        report(e, path, as_json)
        return 1
    except OSError as e:
        unreadable(path, e.strerror, as_json)
        return 1
    except (MemoryError, RecursionError):
        report(TenaxoError("K025", "el programa es demasiado complejo para compilarlo dentro de los límites "
                         f"({COMPILER_MEM >> 30} GiB)", 1, 1, "divide el programa en funciones más pequeñas"), path, as_json)
        return 1
    except Exception as e:  # nunca mostrar trazas internas
        report_k900(e, path, as_json)
        return 3
    if cmd == "build":
        for mp in LAST_MODULES:      # H7: el binario tampoco puede pisar el fuente de un módulo
            try:
                if os.path.exists(out) and os.path.samefile(mp, out):
                    print(f"tenaxo: no se puede escribir el binario en {safe_path(out)}: es el fuente de un módulo", file=sys.stderr)
                    return 2
            except OSError:
                pass
    if cmd == "check":
        if as_json:
            print_json({"ok": True, "file": raw_path(path), **({"modules": [raw_path(m) for m in LAST_MODULES]} if LAST_MODULES else {})})
        else:
            print(f"{safe_path(path)}: OK" + (f" ({len(LAST_MODULES)} módulos)" if LAST_MODULES else ""))
        return 0
    if cmd == "c":
        print(csrc)
        return 0
    if cmd == "test" and allows and not LAST_IO:
        print("tenaxo: el programa no declara `use io`: --allow no tiene efecto en sus tests", file=sys.stderr)
        return 2
    if cmd == "run" and (allows or prog_args) and not LAST_IO:
        print("tenaxo: el programa no declara `use io`: --allow y los argumentos no tienen efecto (los programas sin "
              "`use io` no reciben capacidades ni argumentos)", file=sys.stderr)
        return 2
    try:
        if "--wasm" in flags and "\n#define K_FILES " in csrc:
            print("tenaxo: --wasm todavía no admite programas con `use io` (sí print y read_line)", file=sys.stderr)
            return 2
        return build_and_go(cmd, path, csrc, out, flags, allows, prog_args, int(mem[0][-4:]) if mem else None, as_json)
    except EnvProblem as e:
        report_fault("K903", f"K903: {e}", path, as_json)
        return EXIT_ENV


def project_root(root, path):
    """--root DIR: (raíz, clave del archivo dentro de ella, None) o (None, None, motivo). El archivo tiene que estar dentro de DIR; como
    sin la opción, su carpeta es la de la ruta tal como se dio. Los import siguen confinados: `read_confined` parte de DIR."""
    if not root or not os.path.isdir(root):
        return None, None, "no es una carpeta"
    try:
        base, d = os.path.realpath(root), os.path.realpath(os.path.dirname(path) or ".")
    except OSError as e:        # la carpeta actual ya no existe
        return None, None, f"no se puede saber dónde está ({e.strerror})"
    if os.path.commonpath([base, d]) != base:
        return None, None, f"{safe_path(path)} no está dentro de esa carpeta"
    return root, os.path.normpath(os.path.join(os.path.relpath(d, base), os.path.basename(path))), None


def report_k900(e, path, as_json):
    """Fallo interno: tipo de excepción y línea de tenaxo.py (para el informe de error), nunca una traza."""
    tb, where = e.__traceback__, "?"
    while tb is not None:
        if tb.tb_frame.f_code.co_filename == __file__:
            where = tb.tb_lineno
        tb = tb.tb_next
    report_fault("K900", f"error interno K900 ({type(e).__name__}, línea {where} de tenaxo.py); por favor, repórtalo", path, as_json,
                 internal=type(e).__name__)


def build_and_go(cmd, path, csrc, out, flags, allows, prog_args, mem_mb, as_json):
    """run, build y test: compila el C en una carpeta temporal privada y ejecuta el programa o lo coloca en `out`."""
    sanitize = "--sanitize" in flags
    d = make_temp("tenaxo-")
    binary = os.path.join(d, "prog")
    try:
        if cmd != "build" and os.statvfs(d).f_flag & getattr(os, "ST_NOEXEC", 0):
            raise cannot_exec(PermissionError(), binary)       # se sabe antes de compilar
        r = build_c(csrc, d, sanitize=sanitize, mem_mb=mem_mb, fast="--fast" in flags, wasm="--wasm" in flags)
        if r.returncode:
            limit_hit = ("out of memory", "virtual memory", "Killed signal", "terminated program", "CPU time limit",
                         "cannot allocate memory", "Cannot allocate memory", "memory exhausted",
                         "unable to execute command: Killed")   # (v0.4) clang: su cc1 muerto por RLIMIT_CPU/AS
            if r.returncode == 124 or r.returncode < 0 or any(m in r.stderr for m in limit_hit):
                gm, gc, gw = gcc_limits(sanitize)
                report(TenaxoError("K902", "programa demasiado grande para compilar dentro de los límites de gcc "
                                 f"({gm >> 30} GiB, {gc} s de CPU, {gw} s en total)", 1, 1, "divide el programa en funciones más pequeñas"),
                       path, as_json)
                return 1
            report_fault("K901", "error interno K901 al compilar el C generado; por favor, repórtalo", path, as_json)
            if "--debug" in flags:
                print(vis(r.stderr, keep="\n\t"), file=sys.stderr)
            return 3
        if "--debug" in flags and r.stderr.strip():
            print(vis(r.stderr, keep="\n\t"), file=sys.stderr)       # avisos de gcc que no son errores (FLOW_WARNINGS)
        if cmd == "build":
            try:
                install_binary(binary, out)
            except OSError as e:
                print(f"tenaxo: no se puede escribir el binario en {safe_path(out)}: {e.strerror or e}", file=sys.stderr)
                return 2
            print(f"binario: {safe_path(out)}")
            return 0
        if cmd == "test":
            return run_tests(binary, path, allows, [f.split("=", 1)[1] for f in flags if f.startswith("--filter=")],
                             next((int(f.split("=", 1)[1]) for f in flags if f.startswith("--jobs=")), 1))
        sys.stdout.flush()
        try:
            p = spawn([binary] + [x for a in allows for x in ("--allow", a)] + (["--"] + prog_args if prog_args is not None else []), False)
        except OSError as e:
            raise cannot_exec(e, binary) from None
        try:
            rc = p.wait()
        finally:
            kill_child(p)
        if rc < 0:
            print(f"tenaxo: el programa terminó por la señal {-rc}", file=sys.stderr)
            return 75
        return rc
    finally:
        drop_temp(d)


class _RawOut:
    """Escritura directa en el descriptor 1: todo fallo es StdoutError. Una tubería no bloqueante llena se espera (no es un fallo)."""

    @staticmethod
    def write(data):
        import select
        view = memoryview(data)
        while view:
            try:
                view = view[os.write(1, view):]
            except BlockingIOError:
                select.select([], [1], [], 1.0)
            except OSError as e:
                raise StdoutError(e.errno) from None


class Out:
    """stdout de Tenaxo: siempre UTF-8 (sea cual sea el locale), con búfer; `buffer.write` admite bytes, como el de Python."""
    encoding, errors = "utf-8", "backslashreplace"

    def __init__(self):
        self._b, self.buffer = bytearray(), self
        self._tty = os.isatty(1)

    def write(self, s):
        self._b += s.encode("utf-8", "backslashreplace") if isinstance(s, str) else s
        if len(self._b) > 1 << 16 or (self._tty and self._b.endswith(b"\n")):
            self.flush()
        return len(s)

    def flush(self):
        data, self._b = self._b, bytearray()
        _RawOut.write(data)

    def isatty(self):
        return self._tty

    def fileno(self):
        return 1


class Err(Out):
    """stderr de Tenaxo: UTF-8, línea a línea; si no se puede escribir (cerrado, lleno) se pierde el mensaje, no el código de salida."""

    def __init__(self):
        super().__init__()
        self._tty = True

    def flush(self):
        data, self._b = memoryview(bytes(self._b)), bytearray()
        try:
            while data:
                data = data[os.write(2, data):]
        except OSError:
            pass

    def fileno(self):
        return 2


def _std_streams():
    """Los descriptores 0-2 que el invocador cerró se ocupan con /dev/null abierto SOLO PARA LEER y no heredable: ningún archivo de Tenaxo
    puede caer en ese número, escribir en él sigue siendo un error (74) y el programa lanzado los sigue viendo cerrados."""
    for fd in (0, 1, 2):
        try:
            os.fstat(fd)
        except OSError:
            os.open(os.devnull, os.O_RDONLY)
    sys.stdout, sys.stderr = Out(), Err()


def _flush_quiet():
    try:
        sys.stdout.flush()
    except StdoutError:
        pass


def entry(argv):
    """main() con los flujos, las señales y la limpieza puestos. Última barrera: ninguna excepción sale como traza de Python."""
    import signal
    rc = 3
    try:
        _std_streams()
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            if signal.getsignal(sig) != signal.SIG_IGN:        # (nohup: una señal ignorada se sigue ignorando)
                signal.signal(sig, _on_signal)
        try:
            rc = main(argv)
            sys.stdout.flush()
            _check_signal()
        except StdoutError as e:
            import errno
            if e.errno != errno.EPIPE:      # (H8) `tenaxo fmt f | head`: la tubería se cerró; en silencio
                print("tenaxo: error al escribir la salida", file=sys.stderr)
            rc = 74
        except Exception as e:
            rc = 3
            _flush_quiet()
            report_k900(e, argv[2] if len(argv) > 2 else "", False)
    except Interrupted as e:
        _flush_quiet()              # lo ya escrito (los tests que terminaron) sale antes del aviso
        print(f"tenaxo: interrumpido por la señal {e.sig}", file=sys.stderr)
        rc = 128 + e.sig
    finally:
        _SIGST["hold"] += 1         # la limpieza no se interrumpe
        cleanup_all()
    return rc


if __name__ == "__main__":
    sys.setrecursionlimit(20000)
    if re.fullmatch(r"[0-9]{1,6}", os.environ.get("TENAXO_TEST_GCC_CPU", ""), re.A):   # solo para la batería de pruebas
        GCC_CPU = int(os.environ["TENAXO_TEST_GCC_CPU"])
    STRICT_C = os.environ.get("TENAXO_TEST_STRICT_C") == "1"   # solo para la batería de pruebas (SPEC §5.6)
    sys.exit(entry(sys.argv))
