# Tenaxo

*From Latin **tenax**: holding fast.*

**A small, statically typed language that compiles to native binaries through C, with exact decimals, explicit errors and no ambient authority.**

[![CI](https://github.com/blademaster12/tenaxo/actions/workflows/ci.yml/badge.svg)](https://github.com/blademaster12/tenaxo/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**English** · [Español](README.es.md)

> [!WARNING]
> **Experimental (v0.4.0).** Linux only. Tenaxo was built with AI agents and tested adversarially by other AI agents. **No human security expert has audited it.** Don't use it yet for money, for production, or to compile code from people you don't trust.

```tenaxo
pure fn apr(rate8h: Dec) -> Dec {
    return rate8h * 3.0 * 365.0
}

fn parse(line: Text) -> Maybe[Text] {
    let cols = split(line, ",")
    if len(cols) != 2 { return None }
    let rate = parse_dec(trim(cols[1]))?
    return Some("\(cols[0]): \(apr(rate))")
}

fn main() {
    for line in ["BTC,0.0001", "oops"] {
        match parse(line) {
            Some(t) => { print(t) }
            None => { print("bad line:", line) }
        }
    }
    print(0.1 + 0.2 == 0.3)
}
```

```text
BTC: 0.1095
bad line: oops
true
```

## Why Tenaxo

- **Honest numbers.** `Int` is 64-bit and overflow stops the program instead of wrapping. `Dec` is an exact decimal with 12 fractional digits, so `0.1 + 0.2` is `0.3`. The two never mix implicitly.
- **No null, no exceptions.** A missing value is `Maybe[T]`, a failure is `Result[T]`, `?` propagates both, and `match` must cover every case.
- **Purity is checked.** A `pure fn` cannot perform effects, not even through a generic function or a callback.
- **Capabilities, not ambient authority.** A program that declares `use io` can't touch files, arguments, stderr or the clock until you grant it with `--allow`. There is no networking, no process spawning and no access to environment variables.
- **Memory is managed for you.** Reference counting without a garbage collector. Updates happen in place when nobody else holds the value.
- **Errors for people and tools.** Every error has a stable code, a position and a hint. `--json` gives the same thing to editors and agents.
- **One file.** The compiler is `tenaxo.py`: Python standard library and `gcc`, nothing else.

## Quick start

You need Linux, Python 3 and `gcc`.

```sh
git clone https://github.com/blademaster12/tenaxo.git
cd tenaxo
./tenaxo.py run ejemplos/hola.tnax        # compile and run
./tenaxo.py build ejemplos/funding.tnax   # native binary: ejemplos/funding
./tenaxo.py check ejemplos/funding.tnax   # type-check only (add --json for tools)
./tenaxo.py test ejemplos/pruebas.tnax    # run its `test fn`
./tenaxo.py fmt ejemplos/pruebas.tnax     # canonical formatting
```

Granting capabilities:

```sh
./tenaxo.py run ejemplos/cli_args.tnax --allow args --allow write --allow stderr --allow read:ejemplos/datos -- funding.csv
```

Run `./tenaxo.py` directly when you can: it starts Python in isolated mode, which `python3 tenaxo.py` does not.

New in 0.4:

```sh
./tenaxo.py build ejemplos/hola.tnax --wasm      # WebAssembly; run it with: node tools/run-wasm.mjs ejemplos/hola.wasm
./tenaxo.py run prog.tnax --allow net:api.example.com   # http_get / http_post, only to that host
./tenaxo.py run ejemplos/hola.tnax --fast        # no optimisation, faster compile while developing
./tenaxo.py test ejemplos/pruebas.tnax --jobs=4  # tests in parallel
TENAXO_CC=clang ./tenaxo.py run ejemplos/hola.tnax
python3 tools/tnpkg.py std json                  # JSON from the standard library into deps/
python3 tools/tnpkg.py add https://github.com/USER/REPO --as lib   # a package pinned to a commit
```

Rebuilding an unchanged program reuses the binary from `~/.cache/tenaxo` (`TENAXO_NO_CACHE=1` turns it off).
Editor: VS Code extension in [`editors/textmate`](editors/textmate) (colours, live errors, formatting, outline).

## A quick tour

```tenaxo
enum Shape {
    Circle(Dec)
    Rect(Dec, Dec)
}

pure fn area(s: Shape) -> Dec {
    match s {
        Circle(r) => { return 3.14159 * r * r }
        Rect(w, h) => { return w * h }
    }
}

fn largest[T](xs: List[T], score: pure fn(T) -> Dec) -> Maybe[T] {
    var best = get(xs, 0)?
    for x in xs {
        if score(x) > score(best) { best = x }
    }
    return Some(best)
}

test fn rect_area() {
    assert_eq(area(Rect(2.0, 3.5)), 7.0)
}

fn main() {
    let shapes = [Circle(1.0), Rect(2.0, 3.5)]
    print(largest(shapes, area))
    print(map(shapes, area))
}
```

There are also structs, `Map[K, V]`, lambdas, modules (`import "util.tnax" as u`, with `pub` exports) and a text library. The [Spanish guide](README.es.md) is a longer tutorial, and [`SPEC.md`](SPEC.md) is the full reference. Every program in [`ejemplos/`](ejemplos) runs.

## Good to know

- **The compiler speaks Spanish.** Error messages, the specification and the code comments are in Spanish. Error codes are stable. Translating the messages is one of the most useful things you could contribute.
- **Tested on Linux with glibc**: x86-64 with gcc 11, 12, 13, 14 and 16, and ARM64 with gcc 13. The full test battery runs in CI on x86-64 with gcc 16 (Kali rolling container); the core sections also run with clang. Deep *mutual* recursion with owned structs is only a C tail call with gcc 16 (see SPEC §5). musl, macOS and Windows are untested.
- **Known limits** are listed in `SPEC.md`, section 5 («Límites»), including three kinds of valid generic programs that the compiler still rejects.
- **Tenaxo was called Kilo** for its first hours in public. The language is the same; only the name, the file extension (`.tnax`) and the command changed.

## Tests

```sh
./test.sh                                 # quick check, under a minute or two
python3 tests/run_tests.py --only special # one section
python3 tests/run_tests.py --fuzz 300     # everything: fuzzers, ASan and UBSan; about two hours on 2 cores
python3 tests/run_tests.py --shard 2/6    # one sixth of it (CI runs the six shards in parallel)
```

## Roadmap

Ideas, not promises. Open an issue if you want to take one:

- English error messages, selectable by language
- `use io` (files, clock) for WebAssembly builds
- Mutual tail calls that do not depend on the C optimizer (#10)
- musl and macOS support
- Checked `requires` / `ensures` contracts
- Version ranges in `tnpkg`

## Contributing

Bug reports, small programs that break the compiler, documentation and features are all welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md). For security problems, please follow [SECURITY.md](SECURITY.md) instead of opening an issue.

## License

[MIT](LICENSE)
