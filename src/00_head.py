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


