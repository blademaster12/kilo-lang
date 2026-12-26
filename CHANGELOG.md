# Changelog

The detailed history, in Spanish, is in section 7 of [`SPEC.md`](SPEC.md).

## 0.4.0 — 2026-12-26

New
- `std/json.tnax`: strict JSON parser and printer written in Tenaxo (checked against Python's `json` on 820 random documents), plus `from_code()` for `\uXXXX`.
- `http_get` / `http_post` (libcurl). A program reaches only the hosts given with `--allow net:HOST` (or any host with `--allow net`).
- `tenaxo.py build --wasm`: WebAssembly (wasm32-wasi) with clang. `node tools/run-wasm.mjs prog.wasm` runs it; the website runs the examples in the browser.
- Build cache in `~/.cache/tenaxo`: rebuilding an unchanged program does not call gcc (0.66 s → 0.16 s). `TENAXO_NO_CACHE=1` turns it off.
- `--fast` (no optimisation, for development), `TENAXO_CC=clang`, and `tenaxo test --jobs=N` (tests in parallel, same report).
- Language server (`tools/lsp/tenaxo_lsp.py`): live errors, formatting, outline. The VS Code extension (0.2) uses it.
- Package manager `tools/tnpkg.py`: `add` from a git URL pinned to a commit, `install`, `verify` (sha256 of every file), `remove`, `std`.
- `src/`: the compiler split by stage; `tools/bundle.py` rebuilds the single `tenaxo.py`.

Fixed
- With clang: `--sanitize` reported a stack overflow as an ASan error instead of exit 70, and a C compiler killed by the CPU limit was reported as an internal error instead of K902.

Tests and CI
- Full battery in CI, in 6 parallel shards (gcc 16 container), core sections with clang, nightly fuzzing.
- The test harness handles SIGINT itself (a battery started with `nohup` no longer fails the SIGINT cases).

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
