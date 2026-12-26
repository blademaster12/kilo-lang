# Contributing to Tenaxo

Thanks for helping. Issues and pull requests are welcome in English or Spanish.

*¿Hablas español? Escribe en español sin problema: el compilador y la especificación ya lo están.*

## Reporting a bug

The most useful report is a small `.tnax` program and what happened. Please include:

- the smallest program that shows the problem
- the command you ran, its full output and its exit code
- what you expected
- your distribution and the output of `gcc --version` and `python3 --version`

These are always bugs, however strange the program:

- a wrong result with no error
- error `K900`, `K901` or `K910`, exit code 3, or a Python traceback
- exit code 71 (a memory error or leak in the generated program)
- `tenaxo fmt` changing what a program does

Security problems go through [SECURITY.md](SECURITY.md).

## Making a change

1. For anything larger than a fix, open an issue first so we can agree on the design.
2. Change the part in `src/` (see [`src/README.md`](src/README.md)), then run `python3 tools/bundle.py` to rebuild `tenaxo.py`. Commit both. `tenaxo.py` stays a single file that uses only the Python standard library; CI checks that it equals the bundle.
3. Add a regression test that fails without your change.
4. If behaviour changes, update `SPEC.md` and `CHANGELOG.md`.
5. Run `./test.sh` and the sections of `tests/run_tests.py` you touched (`--only SECTION`).

### Where things live

| Path | What it is |
|---|---|
| `tenaxo.py` | The whole compiler in one file (built from `src/` by `tools/bundle.py`) |
| `src/` | The same code split by stage: lexer, parser, checker and C generator, C runtime, text library, modules, formatter, driver |
| `std/` | Standard library written in Tenaxo (`json.tnax`) |
| `tools/` | Language server (`lsp/`), package manager (`tnpkg.py`), WebAssembly runner, bundler |
| `editors/` | VS Code extension (syntax highlighting) |
| `SPEC.md` | Language reference and security model (Spanish) |
| `ejemplos/` | Example programs |
| `tests/errores/` | Programs that must fail; the file name starts with the expected error code |
| `tests/runtime/` | Programs with their expected output and exit code in a `.json` next to them |
| `tests/rendimiento/` | Programs that must finish within a time limit |
| `tests/tools/` | Fuzzers, generators and reference models |

### Design rules

- A program never gives a wrong result silently. If something can't be right, it's an error.
- One way to write each thing.
- Any new effect needs a capability, and is denied by default.
- Text from the user's program never reaches the generated C, `gcc` or the terminal unescaped.

Parts of the compiler that must agree (checker, liveness, generator, formatter) are where most past bugs came from. If you change one, check the others.

## AI-assisted contributions

They're fine; Tenaxo itself was built that way. You are responsible for what you submit: understand it, test it, and say in the pull request that you used AI.

By contributing, you agree that your work is released under the [MIT license](LICENSE).
