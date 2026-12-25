# Changelog

The detailed history, in Spanish, is in section 7 of [`SPEC.md`](SPEC.md).

## 0.3.1 — 2026-12-25

- The language is now called **Tenaxo**. It was published as Kilo a few hours earlier.
- The compiler is `tenaxo.py`, source files end in `.tnax` and environment variables start with `TENAXO_`.
- Nothing else changes: apart from the name, the generated C is the same.

## 0.3 — 2026-12-25

First public release.

- Reference-counted memory with in-place updates
- `enum` with data, exhaustive `match`, `Map[K, V]`
- Functions as values, lambdas, generic functions, `map` / `filter` / `fold` / `sort` / `sort_by`
- `?` for `Maybe` and `Result`
- Text library with UTF-8 support, string interpolation and slices
- Capability-based I/O: files, arguments, stderr, clock and exit codes
- Modules with `pub` exports, confined to the project directory
- `tenaxo fmt`, `tenaxo test` and "did you mean" suggestions
- Works where gcc already defines `_FORTIFY_SOURCE` (Ubuntu 22.04)

Versions 0.1 and 0.2 were internal.
