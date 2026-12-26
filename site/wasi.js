// Minimal WASI preview1 for Tenaxo programs in the browser: stdout/stderr to callbacks, stdin from a string,
// exit codes, random. Nothing else exists (no files, no clock, no network): Tenaxo programs without `use io` need nothing else.
export async function runWasm(bytes, { stdin = "", onOut, onErr }) {
  const enc = new TextEncoder(), dec = [new TextDecoder(), new TextDecoder()];
  const input = enc.encode(stdin);
  let inPos = 0, mem = null;
  class Exit extends Error { constructor(code) { super("exit " + code); this.code = code; } }
  const view = () => new DataView(mem.buffer);
  const ERRNO_BADF = 8, ERRNO_SPIPE = 70;
  const wasi = {
    fd_write(fd, iovs, n, nwritten) {
      if (fd !== 1 && fd !== 2) return ERRNO_BADF;
      let total = 0; const v = view();
      for (let i = 0; i < n; i++) {
        const ptr = v.getUint32(iovs + i * 8, true), len = v.getUint32(iovs + i * 8 + 4, true);
        const text = dec[fd - 1].decode(new Uint8Array(mem.buffer, ptr, len), { stream: true });
        (fd === 1 ? onOut : onErr)(text); total += len;
      }
      v.setUint32(nwritten, total, true); return 0;
    },
    fd_read(fd, iovs, n, nread) {
      if (fd !== 0) return ERRNO_BADF;
      let total = 0; const v = view();
      for (let i = 0; i < n; i++) {
        const ptr = v.getUint32(iovs + i * 8, true), len = v.getUint32(iovs + i * 8 + 4, true);
        const k = Math.min(len, input.length - inPos);
        new Uint8Array(mem.buffer, ptr, k).set(input.subarray(inPos, inPos + k)); inPos += k; total += k;
        if (k < len) break;
      }
      v.setUint32(nread, total, true); return 0;
    },
    fd_fdstat_get(fd, out) {
      if (fd > 2) return ERRNO_BADF;
      const v = view(); for (let i = 0; i < 24; i++) v.setUint8(out + i, 0);
      v.setUint8(out, 2); return 0;            // character device, not a tty
    },
    fd_seek() { return ERRNO_SPIPE; },
    fd_close() { return 0; },
    random_get(buf, len) { crypto.getRandomValues(new Uint8Array(mem.buffer, buf, len)); return 0; },
    proc_exit(code) { throw new Exit(code); },
  };
  const imports = { wasi_snapshot_preview1: new Proxy(wasi, { get: (t, k) => t[k] || (() => 52) }) };   // 52 = ENOSYS
  const { instance } = await WebAssembly.instantiate(bytes, imports);
  mem = instance.exports.memory;
  try { instance.exports._start(); return 0; }
  catch (e) {
    if (e instanceof Exit) return e.code;
    onErr("tenaxo: error: la máquina WebAssembly se detuvo (" + e.message + ")\n"); return 70;
  }
}
