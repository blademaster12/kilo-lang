# Tenaxo — diseño del lenguaje (documento original de la v0.1)

> Documento histórico: explica las decisiones de partida. Lo que hace hoy el lenguaje está en `SPEC.md`.

Objetivo: un lenguaje para todo, seguro, fiable, rápido, ligero, fácil de entender para humanos **y** para IAs.

Honestidad: «sin errores» absoluto no existe. Tenaxo hace **imposibles por diseño** clases enteras de fallos y convierte el resto en errores claros, con línea y código estable.

## 1. Estudio: qué tomamos y qué evitamos

| Lenguaje | Tomamos | Evitamos |
|---|---|---|
| Python | Legibilidad, pocas palabras clave | Tipos dinámicos (errores en producción), floats para dinero |
| Go | Una sola forma de hacer las cosas, compilación rápida, binario único | `nil`, errores ignorables (`_ = err`) |
| Rust | Seguridad de memoria, `Option/Result`, inmutable por defecto, mensajes de error buenos | Curva de aprendizaje (lifetimes, macros) |
| Zig | Desbordamientos detectados, sin magia oculta, compila a C/nativo | Gestión manual de memoria |
| TypeScript | Inferencia de tipos cómoda | Tipos que se pueden saltar (`any`), JS debajo |
| Swift / Kotlin | Null-safety, sintaxis limpia | Runtime pesado (JVM) / plataforma cerrada |
| Elm / Gleam | Sin excepciones, funciones puras, mensajes de error amables | Nicho, limitado fuera de la web/BEAM |
| Ada / SPARK | Rangos y contratos para software crítico | Verbosidad |
| Rattle (Anthropic) | Contratos `requires/ensures` probados | 16 GB RAM, complejidad de pruebas |
| COBOL / Java BigDecimal | Decimal exacto para dinero | Verbosidad |

## 2. Principios de Tenaxo

1. **Una sola forma** de escribir cada cosa → humanos e IAs generan el mismo código, menos ambigüedad.
2. **Tipos estáticos con inferencia**: `let x = 5` ya es `Int`. Nada de `any`.
3. **Inmutable por defecto**: `let` no cambia; `var` sí, y se ve.
4. **Sin null, sin excepciones** (v0.2: `Maybe` / `Result` obligatorios de tratar).
5. **Números honestos**: `Int` de 64 bits con desbordamiento detectado siempre; `Dec` decimal exacto (12 decimales) para dinero. Sin conversiones implícitas Int↔Dec.
6. **Efectos visibles**: `pure fn` no puede imprimir ni llamar a funciones impuras (el compilador lo comprueba).
7. **Errores para humanos y para IAs**: `archivo:línea:col: error K104: mensaje + cómo arreglarlo`, y `tenaxo check --json` para agentes.
8. **Rápido y ligero**: compila a C → binario nativo de pocos KB, velocidad de C. El compilador es un único archivo.

## 3. Sintaxis v0.1

```tenaxo
pure fn apr(rate8h: Dec) -> Dec {
    return rate8h * 3.0 * 365.0
}

fn main() {
    let r = 0.0001          // 0,01 % cada 8 h
    print("APR:", apr(r))   // APR: 0.1095
    var total = 0
    for i in 1..11 { total = total + i }
    print("suma 1..10 =", total)
}
```

Tipos: `Int`, `Dec`, `Bool`, `Text`. Control: `if/else`, `while`, `for i in a..b` (b excluido), `return`. Conversiones explícitas: `dec(i)`, `int(d)` (trunca).

## 4. Hoja de ruta

Hecho: v0.1 a v0.3 (ver `CHANGELOG.md`). Las ideas para lo siguiente están en el `README.md`, apartado «Roadmap».
