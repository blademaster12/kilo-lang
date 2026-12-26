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


