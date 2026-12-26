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


