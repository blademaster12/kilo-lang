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
