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


