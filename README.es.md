# Kilo — guía en español

[English](README.md) · **Español**

> **Experimental (v0.3).** Solo Linux. Desarrollado con agentes de IA y revisado por otros agentes de IA; ninguna persona experta en seguridad lo ha auditado. No lo uses todavía para dinero, producción ni para ejecutar código de desconocidos.

Lenguaje de programación: seguro por diseño, rápido (compila a C → binario nativo) y fácil de leer para humanos e IAs. Diseño y estudio: `DISENO.md`.

```sh
./kilo.py run ejemplos/funding.kilo     # compila y ejecuta
./kilo.py build ejemplos/funding.kilo   # binario nativo (~26 KB)
./kilo.py check ejemplos/funding.kilo --json   # errores en JSON para agentes IA
./test.sh                               # tests rápidos (ejemplos + errores)
python3 tests/run_tests.py [--fuzz N]   # batería completa (ASan+UBSan, fugas, RSS, fuzz)
```

Garantías básicas: tipos estáticos con inferencia, `let` inmutable / `var` mutable, sin ocultar variables, `Int` con desbordamiento detectado, `Dec` decimal exacto (0.1+0.2 = 0.3), sin mezclas implícitas Int/Dec, división por cero detectada, `pure fn` sin efectos (tampoco a través de genéricas o de funciones recibidas como valor), valores no ignorables, todas las ramas devuelven, sin código inalcanzable, errores con código estable `Kxxx` + ayuda.

Requisitos: Linux, python3 y gcc. Nada más (`./kilo.py` usa `env -S`, de coreutils 8.30 o posterior; `python3 kilo.py` no lo necesita). Si falta algo en el equipo (gcc, sitio o permiso de ejecución en la carpeta temporal) Kilo lo dice con K903 y código 69; los códigos de salida están en `SPEC.md` §6.

v0.3 (`SPEC.md`): memoria con conteo de referencias, `enum` con datos, `Map[K, V]`, funciones como valores y lambdas, genéricos en funciones, `map/filter/fold/sort/sort_by`, operador `?`. Ejemplos nuevos: `ejemplos/expresiones.kilo`, `funcional.kilo`, `palabras.kilo`.

v0.3 H5b/H6b (`SPEC.md` §4b y §5b): biblioteca de texto (`find split join trim upper lower replace starts_with ends_with chars bytes pad_left pad_right repeat fmt_dec`), argumentos (`args(ctx)`, `--allow args -- a b`), `write_err` (`--allow stderr`), `now_ms` (`--allow clock`) y código de salida con `fn main(ctx: Ctx) -> Int`. Ejemplos nuevos: `ejemplos/cli_args.kilo`, `funding.kilo` y `cartera.kilo` con la biblioteca de texto.

```sh
./kilo.py run ejemplos/cli_args.kilo --allow args --allow write --allow stderr --allow read:ejemplos/datos -- funding.csv
```
Los datos de ejemplo están en `ejemplos/datos/`: `funding.csv` es el CSV para `cli_args.kilo` (3 activos; lleva un comentario `#`, una línea vacía y ETH, que `funding.kilo` no tiene); `finanzas.csv` tiene los 2 activos que `funding.kilo` y `finanzas/` llevan escritos dentro del programa; `cartera.csv` es el de `io_csv.kilo`.

## Tutorial corto (v0.3 H8)

Todo se hace con `./kilo.py ORDEN archivo.kilo`. Detalle y garantías en `SPEC.md` (§5c módulos, §5b E/S, §5d herramientas).

### 1. Hola mundo
```kilo
fn main() {
    print("Hola, soy Kilo")
}
```
```sh
./kilo.py run ejemplos/hola.kilo      # compila a C, enlaza y ejecuta
./kilo.py check ejemplos/hola.kilo    # solo comprueba (añade --json para máquinas)
./kilo.py build ejemplos/hola.kilo    # deja un binario nativo: ejemplos/hola (otro sitio: -o RUTA); necesita permiso de escritura en la carpeta
```
Si te equivocas, el error trae código estable y una ayuda, a veces con sugerencia:
```
hola.kilo:3:11: error K020: la variable 'contado' no existe
  ayuda: declárala antes con let o var. ¿quisiste decir 'contador'?
```

### 2. Módulos
Cada archivo es un módulo; `import` usa una ruta entre comillas relativa a la carpeta del archivo principal, y lo que se exporta se marca `pub`:
```kilo
// util.kilo
pub fn doble(x: Int) -> Int { return x * 2 }
fn auxiliar() -> Int { return 1 }       // privado: nadie de fuera lo ve (ni se sugiere)

// main.kilo
import "util.kilo" as u
fn main() { print(u.doble(21)) }        // 42
```
Ejemplo completo: `./kilo.py run ejemplos/finanzas/main.kilo`.

### 3. E/S con capacidades
Un programa no toca archivos, argumentos, stderr ni reloj salvo que lo declare (`use io`) **y** se le conceda al ejecutarlo:
```kilo
use io

fn di(ctx: Ctx, s: Text) {
    match write_line(ctx, s) {      // escribir devuelve un Result: no se ignora
        Ok(n) => { }
        Err(e) => { }
    }
}

fn main(ctx: Ctx) {
    match read_file(ctx, "datos.txt") {
        Ok(t) => { di(ctx, "bytes: \(len(t))") }
        Err(e) => { di(ctx, "no se pudo leer: \(e)") }
    }
}
```
Sin `--allow` no hay E/S: `read_file` da un `Err` (K090) y, como `write_line` tampoco está concedido, el programa no muestra nada (código 0). Con las capacidades que pide cada ejemplo:
```sh
./kilo.py run ejemplos/cli_args.kilo --allow args --allow write --allow stderr --allow read:ejemplos/datos -- funding.csv 5   # «MOVR»
mkdir -p /tmp/kilo-salida
./kilo.py run ejemplos/io_csv.kilo --allow write --allow read:ejemplos/datos --allow write:/tmp/kilo-salida   # «total 118343.5»
```
(`MIN_APR`, el segundo argumento, es una fracción —`5` = 500 %— y la tabla muestra porcentajes; con `--allow stderr` los errores salen por stderr.)

### 4. Tests (`kilo test`)
`test fn` + `assert(cond)` / `assert_eq(a, b)` (solo dentro de un test). Cada test corre en su propio proceso: un fallo o un error de ejecución en uno no impide los demás. `run` y `build` ignoran los tests.
```kilo
pure fn limita(x: Int, lo: Int, hi: Int) -> Int {
    if x < lo { return lo }
    if x > hi { return hi }
    return x
}
test fn limita_dentro_del_rango() {
    assert_eq(limita(15, 0, 10), 10)
}
```
```sh
./kilo.py test ejemplos/pruebas.kilo        # «3 pasados, 0 fallados»; código 0 si todos pasan, 1 si no
./kilo.py test ejemplos/pruebas.kilo --filter=media        # «2 pasados, 0 fallados»: solo los tests cuyo nombre contiene «media»
```
Los tests de un módulo en una subcarpeta que importa otros módulos necesitan la raíz del proyecto: `./kilo.py test proy/lib/a.kilo --root proy`.
Un fallo se ve así: `t.kilo:9: assert_eq(double(2), 5): izquierda: 4  derecha: 5`. Los tests no tienen E/S salvo `--allow` explícitos (y `use io` + `test fn x(ctx: Ctx)`).

### 5. Formateador (`kilo fmt`)
```sh
./kilo.py fmt ejemplos/pruebas.kilo              # escribe el programa formateado en stdout
./kilo.py fmt ejemplos/pruebas.kilo --check      # código 1 si cambiaría (para CI), no escribe nada
./kilo.py fmt ejemplos/pruebas.kilo --write      # lo reemplaza de forma atómica (no sigue enlaces simbólicos)
```
Es idempotente (formatear lo formateado no cambia nada) y conserva los saltos de línea que el autor puso dentro de listas, llamadas y literales y además los parte en una línea por elemento cuando pasan de 100 columnas (no reajusta expresiones largas ni listas de parámetros), conserva todos los comentarios y **comprueba antes de escribir** que el AST no cambió; si no puede garantizarlo (K910) no toca nada.
