# Tenaxo — guía en español

[English](README.md) · **Español**

> **Experimental (v0.4.0).** Solo Linux. Desarrollado con agentes de IA y revisado por otros agentes de IA; ninguna persona experta en seguridad lo ha auditado. No lo uses todavía para dinero, producción ni para ejecutar código de desconocidos.

Lenguaje de programación: seguro por diseño, rápido (compila a C → binario nativo) y fácil de leer para humanos e IAs. Diseño y estudio: `DISENO.md`.

```sh
./tenaxo.py run ejemplos/funding.tnax     # compila y ejecuta
./tenaxo.py build ejemplos/funding.tnax   # binario nativo (~26 KB)
./tenaxo.py check ejemplos/funding.tnax --json   # errores en JSON para agentes IA
./test.sh                               # tests rápidos (ejemplos + errores)
python3 tests/run_tests.py [--fuzz N]   # batería completa (ASan+UBSan, fugas, RSS, fuzz)
```

Garantías básicas: tipos estáticos con inferencia, `let` inmutable / `var` mutable, sin ocultar variables, `Int` con desbordamiento detectado, `Dec` decimal exacto (0.1+0.2 = 0.3), sin mezclas implícitas Int/Dec, división por cero detectada, `pure fn` sin efectos (tampoco a través de genéricas o de funciones recibidas como valor), valores no ignorables, todas las ramas devuelven, sin código inalcanzable, errores con código estable `Kxxx` + ayuda.

Requisitos: Linux, python3 y gcc. Nada más (`./tenaxo.py` usa `env -S`, de coreutils 8.30 o posterior; `python3 tenaxo.py` no lo necesita). Si falta algo en el equipo (gcc, sitio o permiso de ejecución en la carpeta temporal) Tenaxo lo dice con K903 y código 69; los códigos de salida están en `SPEC.md` §6.

v0.3 (`SPEC.md`): memoria con conteo de referencias, `enum` con datos, `Map[K, V]`, funciones como valores y lambdas, genéricos en funciones, `map/filter/fold/sort/sort_by`, operador `?`. Ejemplos nuevos: `ejemplos/expresiones.tnax`, `funcional.tnax`, `palabras.tnax`.

v0.3 H5b/H6b (`SPEC.md` §4b y §5b): biblioteca de texto (`find split join trim upper lower replace starts_with ends_with chars bytes pad_left pad_right repeat fmt_dec`), argumentos (`args(ctx)`, `--allow args -- a b`), `write_err` (`--allow stderr`), `now_ms` (`--allow clock`) y código de salida con `fn main(ctx: Ctx) -> Int`. Ejemplos nuevos: `ejemplos/cli_args.tnax`, `funding.tnax` y `cartera.tnax` con la biblioteca de texto.

```sh
./tenaxo.py run ejemplos/cli_args.tnax --allow args --allow write --allow stderr --allow read:ejemplos/datos -- funding.csv
```
Los datos de ejemplo están en `ejemplos/datos/`: `funding.csv` es el CSV para `cli_args.tnax` (3 activos; lleva un comentario `#`, una línea vacía y ETH, que `funding.tnax` no tiene); `finanzas.csv` tiene los 2 activos que `funding.tnax` y `finanzas/` llevan escritos dentro del programa; `cartera.csv` es el de `io_csv.tnax`.

## Tutorial corto (v0.3 H8)

Todo se hace con `./tenaxo.py ORDEN archivo.tnax`. Detalle y garantías en `SPEC.md` (§5c módulos, §5b E/S, §5d herramientas).

### 1. Hola mundo
```tenaxo
fn main() {
    print("Hola, soy Tenaxo")
}
```
```sh
./tenaxo.py run ejemplos/hola.tnax      # compila a C, enlaza y ejecuta
./tenaxo.py check ejemplos/hola.tnax    # solo comprueba (añade --json para máquinas)
./tenaxo.py build ejemplos/hola.tnax    # deja un binario nativo: ejemplos/hola (otro sitio: -o RUTA); necesita permiso de escritura en la carpeta
```
Si te equivocas, el error trae código estable y una ayuda, a veces con sugerencia:
```
hola.tnax:3:11: error K020: la variable 'contado' no existe
  ayuda: declárala antes con let o var. ¿quisiste decir 'contador'?
```

### 2. Módulos
Cada archivo es un módulo; `import` usa una ruta entre comillas relativa a la carpeta del archivo principal, y lo que se exporta se marca `pub`:
```tenaxo
// util.tnax
pub fn doble(x: Int) -> Int { return x * 2 }
fn auxiliar() -> Int { return 1 }       // privado: nadie de fuera lo ve (ni se sugiere)

// main.tnax
import "util.tnax" as u
fn main() { print(u.doble(21)) }        // 42
```
Ejemplo completo: `./tenaxo.py run ejemplos/finanzas/main.tnax`.

### 3. E/S con capacidades
Un programa no toca archivos, argumentos, stderr ni reloj salvo que lo declare (`use io`) **y** se le conceda al ejecutarlo:
```tenaxo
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
./tenaxo.py run ejemplos/cli_args.tnax --allow args --allow write --allow stderr --allow read:ejemplos/datos -- funding.csv 5   # «MOVR»
mkdir -p /tmp/tenaxo-salida
./tenaxo.py run ejemplos/io_csv.tnax --allow write --allow read:ejemplos/datos --allow write:/tmp/tenaxo-salida   # «total 118343.5»
```
(`MIN_APR`, el segundo argumento, es una fracción —`5` = 500 %— y la tabla muestra porcentajes; con `--allow stderr` los errores salen por stderr.)

### 4. Tests (`tenaxo test`)
`test fn` + `assert(cond)` / `assert_eq(a, b)` (solo dentro de un test). Cada test corre en su propio proceso: un fallo o un error de ejecución en uno no impide los demás. `run` y `build` ignoran los tests.
```tenaxo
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
./tenaxo.py test ejemplos/pruebas.tnax        # «3 pasados, 0 fallados»; código 0 si todos pasan, 1 si no
./tenaxo.py test ejemplos/pruebas.tnax --filter=media        # «2 pasados, 0 fallados»: solo los tests cuyo nombre contiene «media»
```
Los tests de un módulo en una subcarpeta que importa otros módulos necesitan la raíz del proyecto: `./tenaxo.py test proy/lib/a.tnax --root proy`.
Un fallo se ve así: `t.tnax:9: assert_eq(double(2), 5): izquierda: 4  derecha: 5`. Los tests no tienen E/S salvo `--allow` explícitos (y `use io` + `test fn x(ctx: Ctx)`).

### 5. Formateador (`tenaxo fmt`)
```sh
./tenaxo.py fmt ejemplos/pruebas.tnax              # escribe el programa formateado en stdout
./tenaxo.py fmt ejemplos/pruebas.tnax --check      # código 1 si cambiaría (para CI), no escribe nada
./tenaxo.py fmt ejemplos/pruebas.tnax --write      # lo reemplaza de forma atómica (no sigue enlaces simbólicos)
```
Es idempotente (formatear lo formateado no cambia nada) y conserva los saltos de línea que el autor puso dentro de listas, llamadas y literales y además los parte en una línea por elemento cuando pasan de 100 columnas (no reajusta expresiones largas ni listas de parámetros), conserva todos los comentarios y **comprueba antes de escribir** que el AST no cambió; si no puede garantizarlo (K910) no toca nada.
