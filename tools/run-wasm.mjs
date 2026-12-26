// Run a program built with `tenaxo.py build x.tnax --wasm` under Node's WASI:
//   node tools/run-wasm.mjs x.wasm [args...]
// stdin, stdout and stderr are the process's own. A WebAssembly trap (for example a stack overflow, which hits the
// start of memory because the stack comes first) exits with code 70, like a Tenaxo runtime error.
import { readFile } from 'node:fs/promises';
import { WASI } from 'node:wasi';
import process from 'node:process';

const file = process.argv[2];
if (!file) {
  process.stderr.write('usage: node run-wasm.mjs program.wasm [args...]\n');
  process.exit(2);
}
const wasi = new WASI({ version: 'preview1', args: [file, ...process.argv.slice(3)], env: {}, returnOnExit: true });
const mod = await WebAssembly.compile(await readFile(file));
const inst = await WebAssembly.instantiate(mod, wasi.getImportObject());
let code;
try {
  code = wasi.start(inst);
} catch (e) {
  process.stderr.write(`tenaxo: error: la máquina WebAssembly se detuvo (${e.message})\n`);
  process.exit(70);
}
process.exitCode = code;
