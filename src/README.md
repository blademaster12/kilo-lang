# src/ — tenaxo.py split by stage

`tenaxo.py` is still shipped as one file: copy it and run it. This folder holds
the same code split into parts, so each stage can be read and reviewed alone.

| Part | What it does |
|---|---|
| `00_head.py` | version, early signal setup, imports, `TenaxoError` |
| `10_lexer.py` | tokens |
| `20_parser.py` | syntax tree |
| `30_checker_codegen.py` | type checker, ownership analysis, C generator |
| `40_c_runtime.py` | the C runtime that goes into every binary |
| `50_textlib.py` | text library (UTF-8) |
| `60_modules.py` | `import`, `pub`, project roots |
| `70_fmt.py` | `tenaxo fmt` |
| `80_driver.py` | command line, gcc/clang, cache, signals, `tenaxo test` |

The parts are pieces of one module, not separate Python modules: they share
globals and are not imported on their own.

Workflow: edit the part, then

    python3 tools/bundle.py           # rebuild tenaxo.py
    python3 tools/bundle.py --check   # what CI runs: tenaxo.py must equal the bundle

Commit both the part and the rebuilt `tenaxo.py`.
