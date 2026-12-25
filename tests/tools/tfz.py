#!/usr/bin/env python3
"""Fuzz diferencial de la biblioteca de texto H5b contra Python. COPIA del árbitro r-v03k (my/tfz.py), con dos cambios: la ruta
de tenaxo.py (TENAXO o la del repositorio) y la carpeta de salida (TFZ_OUT o un directorio temporal). El generador de llamadas
(gen_call) lo reutiliza tests/tools/fuzz_lit.py.
Modos: lit (argumentos literales: gcc ve constantes) y stdin (valores opacos leídos con read_line).
uso: tfz.py MODE SEED0 NPROG CALLS [--sanitize]
"""
import random, subprocess, sys, os, tempfile, re
from decimal import Decimal, ROUND_HALF_EVEN, getcontext
getcontext().prec = 200
K = os.environ.get('TENAXO', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tenaxo.py'))
WS = [0x9, 0xa, 0xb, 0xc, 0xd, 0x20, 0x85, 0xa0, 0x1680] + list(range(0x2000, 0x200b)) + [0x2028, 0x2029, 0x202f, 0x205f, 0x3000]
assert len(WS) == 25
NEAR = [0x200b, 0x180e, 0xfeff, 0x1c, 0x1d, 0x1e, 0x1f, 0x200c, 0x200d, 0x2060, 0x7f, 0x0, 0x1, 0x8, 0xe, 0x1fff, 0x2030, 0x3001, 0x84, 0x86, 0x9f]
ALPHA = ['a', 'b', 'A', 'Z', ',', ';', 'aa', 'ab', 'ba', '"', '\\', '(', ')', 'é', 'ß', 'İ', 'ı', '€', '𝄞', '😀', 'ÿ', 'Ā', '中', '\U0010ffff', '', '߿', 'ࠀ', '￿', '\U00010000', '0', '9', '.', '-']
INTS = [0, 1, 2, 3, 4, 5, 7, 10, 16, 31, 64, 100, -1, -2, -100, -(2**63), 2**63 - 1, 2**31, -(2**31)]
DMAX = Decimal('170141183460469231731687303.715884105727')
WSS = set(WS)


def rchar(R):
    x = R.random()
    if x < 0.25: return chr(R.choice(WS))
    if x < 0.35: return chr(R.choice(NEAR))
    return R.choice(ALPHA)


def rtext(R, nonl=False):
    k = R.choice([0, 0, 1, 1, 2, 3, 4, 6, 10, 20])
    s = ''.join(rchar(R) for _ in range(k))
    if nonl:
        s = s.replace('\n', 'n').replace('\r', 'r')
    return s


def rsub(R, s, nonl=False):
    # sub relacionado con s (solapamientos) o aleatorio
    x = R.random()
    if x < 0.2: return ''
    if x < 0.6 and s:
        cs = list(s); a = R.randrange(len(cs)); b = R.randrange(a, min(len(cs), a + 4) + 1)
        return ''.join(cs[a:b])
    if x < 0.7: return (R.choice(ALPHA)) * R.choice([1, 2, 3])
    return rtext(R, nonl)


def rint(R):
    if R.random() < 0.6: return R.choice(INTS)
    return R.randint(-30, 40)


def rdec(R):
    x = R.random()
    if x < 0.15: return R.choice([DMAX, -DMAX, Decimal(0), Decimal('0.000000000001'), Decimal('-0.000000000001')])
    if x < 0.4:
        # empates
        k = R.randint(0, 11)
        base = Decimal(R.randint(-10**6, 10**6)) / (Decimal(10) ** k)
        return (base + Decimal(5) / (Decimal(10) ** (k + 1))).quantize(Decimal('1e-12'))
    e = R.randint(0, 26)
    v = Decimal(R.randint(-10**18, 10**18)) * (Decimal(10) ** e) / (Decimal(10) ** 12)
    v = v.quantize(Decimal('1e-12'), rounding='ROUND_DOWN')
    if abs(v) > DMAX: v = DMAX if v > 0 else -DMAX
    return v


def klit(s):
    out = ['"']
    for ch in s:
        if ch == '\\': out.append('\\\\')
        elif ch == '"': out.append('\\"')
        elif ch == '\n': out.append('\\n')
        elif ch == '\t': out.append('\\t')
        elif ch == '\r': out.append('\\r')
        elif ch == '\0': out.append('\\0')
        else: out.append(ch)
    out.append('"')
    return ''.join(out)


def kint(n):
    if n == -(2**63): return '(-9223372036854775807 - 1)'
    if n < 0: return '(0 - %d)' % (-n)
    return str(n)


def kdec(d):
    s = format(d, 'f')
    if '.' not in s: s += '.0'
    if s.startswith('-'): return '(0.0 - %s)' % s[1:]
    return s


def quote(b):
    o = bytearray(b'"')
    for c in b:
        if c == 34 or c == 92: o += bytes([92, c])
        elif c == 10: o += b'\\n'
        elif c == 9: o += b'\\t'
        elif c < 32 or c == 127: o += b'\\x%02x' % c
        else: o.append(c)
    o += b'"'
    return bytes(o)


def chars(s):
    return list(s)


# --- referencia (sobre str Python; todo válido UTF-8) ---
def r_trim_s(s):
    i = 0
    while i < len(s) and ord(s[i]) in WSS: i += 1
    return s[i:]


def r_trim_e(s):
    j = len(s)
    while j > 0 and ord(s[j - 1]) in WSS: j -= 1
    return s[:j]


def r_pad(s, w, r, left):
    n = len(s)
    if w <= n or r == '': return s
    need = w - n
    rc = list(r)
    fill = ''.join(rc[i % len(rc)] for i in range(need))
    return fill + s if left else s + fill


def r_fmt(d, k):
    if k < 0: k = 0
    q = Decimal(1).scaleb(-k)
    v = d.quantize(q, rounding=ROUND_HALF_EVEN)
    s = format(v, 'f')
    if v == 0 and s.startswith('-'): s = s[1:]
    return s


def LT(xs):
    return b'[' + b', '.join(quote(x.encode()) for x in xs) + b']'


def T1(x):
    return b'[' + quote(x.encode()) + b']'


def gen_call(R, V, nonl):
    """devuelve (expr_tenaxo, salida_esperada_bytes). V(tipo,val)->expr"""
    f = R.randrange(17)
    s = rtext(R, nonl)
    if f == 0:
        t = rsub(R, s, nonl); b = s.encode().find(t.encode())
        return 'find(%s, %s)' % (V('t', s), V('t', t)), (b'None' if b < 0 else b'Some(%d)' % b)
    if f == 1:
        t = rsub(R, s, nonl)
        if t == '': exp = list(s)
        else: exp = s.split(t)
        return 'split(%s, %s)' % (V('t', s), V('t', t)), LT(exp)
    if f == 2:
        xs = [rtext(R, nonl) for _ in range(R.choice([0, 1, 2, 3, 5]))]; t = rsub(R, s, nonl)
        if not xs:
            return 'join(empty_l(), %s)' % V('t', t), T1('')
        return 'join([%s], %s)' % (', '.join(V('t', x) for x in xs), V('t', t)), T1(t.join(xs))
    if f in (3, 4, 5):
        if R.random() < 0.4:
            s = ''.join(chr(R.choice(WS)) for _ in range(R.randint(0, 3))) + s + ''.join(chr(R.choice(WS)) for _ in range(R.randint(0, 3)))
            if nonl: s = s.replace('\n', ' ').replace('\r', ' ')
        if R.random() < 0.15:
            s = ''.join(chr(R.choice(WS + NEAR)) for _ in range(R.randint(1, 4)))
            if nonl: s = s.replace('\n', ' ').replace('\r', ' ')
        nm = ['trim', 'trim_start', 'trim_end'][f - 3]
        e = {3: lambda: r_trim_e(r_trim_s(s)), 4: lambda: r_trim_s(s), 5: lambda: r_trim_e(s)}[f]()
        return '%s(%s)' % (nm, V('t', s)), T1(e)
    if f == 6:
        return 'upper(%s)' % V('t', s), T1(''.join(c.upper() if 'a' <= c <= 'z' else c for c in s))
    if f == 7:
        return 'lower(%s)' % V('t', s), T1(''.join(c.lower() if 'A' <= c <= 'Z' else c for c in s))
    if f == 8:
        a = rsub(R, s, nonl); b = rtext(R, nonl) if R.random() < 0.7 else ''
        e = s if a == '' else s.replace(a, b)
        return 'replace(%s, %s, %s)' % (V('t', s), V('t', a), V('t', b)), T1(e)
    if f == 9:
        p = rsub(R, s, nonl) if R.random() < 0.7 else s + 'x'
        if R.random() < 0.3 and s: p = s[:R.randint(0, len(s))]
        return 'starts_with(%s, %s)' % (V('t', s), V('t', p)), (b'true' if s.startswith(p) else b'false')
    if f == 10:
        p = rsub(R, s, nonl) if R.random() < 0.7 else 'x' + s
        if R.random() < 0.3 and s: p = s[R.randint(0, len(s)):]
        return 'ends_with(%s, %s)' % (V('t', s), V('t', p)), (b'true' if s.endswith(p) else b'false')
    if f == 11:
        return 'chars(%s)' % V('t', s), LT(list(s))
    if f == 12:
        return 'bytes(%s)' % V('t', s), b'[' + b', '.join(b'%d' % c for c in s.encode()) + b']'
    if f in (13, 14):
        w = rint(R)
        if w > 200: w = R.choice([w, -w]) if R.random() < 0.1 else R.randint(0, 40)
        if w == 2**63 - 1 or w > 10**6: w = R.choice([-(2**63), -5, 0])  # los anchos enormes, en el fuzz de abortos
        r = rtext(R, nonl) if R.random() < 0.85 else ''
        nm = 'pad_left' if f == 13 else 'pad_right'
        return '%s(%s, %s, %s)' % (nm, V('t', s), V('i', w), V('t', r)), T1(r_pad(s, w, r, f == 13))
    if f == 15:
        n = R.choice([0, 1, 2, 3, 5, -1, -(2**63), 17, 0])
        if R.random() < 0.1: s = ''; n = R.choice([2**63 - 1, 2**62, 10**15])
        e = '' if n <= 0 or s == '' else s * n
        return 'repeat(%s, %s)' % (V('t', s), V('i', n)), T1(e)
    d = rdec(R); k = R.choice([0, 1, 2, 3, 5, 11, 12, 13, 14, 20, 40, -1, -(2**63)] + [R.randint(0, 12)] * 3)
    return 'fmt_dec(%s, %s)' % (V('d', d), V('i', k)), T1(r_fmt(d, k))


HDR_LIT = '''fn empty_l() -> List[Text] {
    let e: List[Text] = []
    return e
}
'''

HDR_STDIN = HDR_LIT + '''fn rl() -> Text {
    match read_line() {
        Some(t) => { return t }
        None => { return "<<EOF>>" }
    }
}
fn ri() -> Int {
    match parse_int(rl()) {
        Some(n) => { return n }
        None => { return 777 }
    }
}
fn rd() -> Dec {
    match parse_dec(rl()) {
        Some(n) => { return n }
        None => { return 777.0 }
    }
}
'''


def build(R, mode, ncalls):
    lines = []; exp = []; inp = []
    nonl = (mode == 'stdin')
    def V(ty, val):
        if mode == 'lit':
            return {'t': klit, 'i': kint, 'd': kdec}[ty](val)
        # stdin: valor opaco
        if ty == 't':
            assert '\n' not in val and '\r' not in val
            inp.append(val.encode()); return 'rl()'
        if ty == 'i': inp.append(str(val).encode()); return 'ri()'
        inp.append(format(val, 'f').encode()); return 'rd()'
    body = []
    for _ in range(ncalls):
        e, o = gen_call(R, V, nonl)
        if mode == 'stdin':
            # orden de evaluación: argumentos de izq. a der. (§3). Uno por let para no depender de ello.
            pass
        if o.startswith(b'[') and not e.startswith(('split','chars','bytes')): e = '[' + e + ']'
        body.append(e); exp.append(o)
    src = (HDR_STDIN if mode == 'stdin' else HDR_LIT) + 'fn main() {\n' + ''.join('    print(%s)\n' % e for e in body) + '}\n'
    return src, b'\n'.join(exp) + b'\n', b''.join(x + b'\n' for x in inp)


def main():
    mode = sys.argv[1]; s0 = int(sys.argv[2]); n = int(sys.argv[3]); nc = int(sys.argv[4]); extra = sys.argv[5:]
    d = tempfile.mkdtemp(prefix='tfz-%s-' % mode, dir=os.environ.get('TFZ_OUT'))
    tot = 0; bad = 0; k90 = 0
    for seed in range(s0, s0 + n):
        R = random.Random(seed * 7 + (1 if mode == 'stdin' else 0))
        src, exp, inp = build(R, mode, nc)
        f = os.path.join(d, 'p%d.tnax' % seed)
        open(f, 'w').write(src)
        r = subprocess.run(['python3', K, 'run', *extra, f], input=inp, capture_output=True, timeout=600)
        tot += nc
        if b'K90' in r.stderr:
            k90 += 1; print('K90x seed', seed, f, r.stderr[:200]); continue
        if r.returncode != 0 or r.stdout != exp:
            bad += 1
            open(f + '.exp', 'wb').write(exp); open(f + '.got', 'wb').write(r.stdout); open(f + '.in', 'wb').write(inp)
            el = exp.split(b'\n'); gl = r.stdout.split(b'\n')
            for i, (a, b) in enumerate(zip(el, gl)):
                if a != b:
                    print('DIFF seed', seed, 'linea', i + 1, 'call', body_line(src, i), '\n  exp', a[:300], '\n  got', b[:300]); break
            else:
                print('DIFF seed', seed, 'rc', r.returncode, r.stderr[:300], len(el), len(gl))
            continue
        os.unlink(f)
    print('RESUMEN mode=%s extra=%s programas=%d casos=%d diffs=%d K90x=%d' % (mode, extra, n, tot, bad, k90))


def body_line(src, i):
    ls = [l for l in src.split('\n') if l.startswith('    print(')]
    return ls[i][:300] if i < len(ls) else '?'


if __name__ == '__main__':
    main()
