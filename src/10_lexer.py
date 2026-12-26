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


