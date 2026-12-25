#!/usr/bin/env python3
"""Fuzz «una llamada con literales» sobre TODA la biblioteca de Tenaxo (M1 de la ronda r6, SPEC §5.6).

Con argumentos constantes gcc integra el helper del preludio en main, propaga el literal y avisa de accesos que el programa nunca
ejecuta (-Warray-bounds, -Wstringop-*, -Walloc-size-larger-than…): con -Werror era un K901 en un programa válido (kt_cmp,
kt_slice, trim_end(" "), pad_left(…, ""), repeat con un Int enorme). Valores leídos de stdin o 30 llamadas por programa no lo
muestran. Cada programa tiene UNA llamada (o dos) con literales, en tres formas: literal directo, `let` y paso por una función
identidad. Cubre: las 17 funciones de texto (generador y modelo de tfz.py), parse_int/parse_dec, byte_at/char_len, recortes
s[a..b], comparaciones (Text/Int/Dec/Bool, también x == x), len, text(), interpolación, + - * / % de Int y Dec, dec/int/round,
List (push/set/get/xs[i]/sort/map/filter/fold/sort_by) y Map (put/get/remove/has/keys/values/len), concatenación.
Comprueba: nunca K9xx (fallo interno), código de salida 0 o 70 (el que prevé el modelo), salida idéntica a Python.

uso: fuzz_lit.py SEED0 N OUTDIR [--sanitize] [--strict] [--calls K]
imprime «programas N fallos F k901 K»; sale con 1 si hay fallos. --strict: TENAXO_TEST_STRICT_C=1 (los avisos de flujo de gcc
son errores: cuenta cuántos programas habría rechazado el compilador sin FLOW_WARNINGS).
"""
import os, random, subprocess, sys
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_EVEN, getcontext

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tfz  # noqa: E402

getcontext().prec = 200
K = os.environ.get('TENAXO', os.path.join(HERE, '..', '..', 'tenaxo.py'))
DMAX = tfz.DMAX
IMIN, IMAX = -(2 ** 63), 2 ** 63 - 1
Q12 = Decimal(1).scaleb(-12)


class Abort(Exception):
    pass


class CErr(Exception):
    pass


def dstr(d):
    s = format(d.quantize(Q12), 'f')
    if '.' in s:
        s = s.rstrip('0')
        if s.endswith('.'): s += '0'
    else:
        s += '.0'
    if s.startswith('-') and Decimal(s) == 0: s = s[1:]
    return s


def dchk(d):
    if abs(d) > DMAX: raise Abort()
    return d


def tstr(s):            # texto dentro de un contenedor: entrecomillado y escapado (SPEC §2)
    return tfz.quote(s.encode()).decode('latin-1').encode('latin-1')


def qs(s):
    return tfz.quote(s.encode())


ALPHA = tfz.ALPHA + ['abc', 'hello', ' ', '\t', 'x y', '\n', '\x01', '\\n', '"q"']


def rtxt(R, mx=8):
    return ''.join(R.choice(ALPHA) for _ in range(R.choice([0, 0, 1, 1, 2, 3, mx])))


def rint2(R):
    x = R.random()
    if x < 0.35: return R.choice([0, 1, -1, 2, 3, 7, 10, IMAX, IMIN, IMAX - 1, IMIN + 1, 2 ** 31, -(2 ** 31), 2 ** 32, 3037000500, -3037000500, 10 ** 18, 5 * 10 ** 18, 4611686018427387904])
    return R.randint(-20, 30)


def rdec2(R):
    x = R.random()
    if x < 0.25: return R.choice([Decimal(0), Decimal('0.5'), Decimal('1.5'), Decimal('2.5'), Decimal('-2.5'), Decimal('0.000000000001'), DMAX, -DMAX,
                                  Decimal('1000000000000'), Decimal('99999999999999.999999999999'), Decimal('3'), Decimal('1E13')])
    return tfz.rdec(R) if x < 0.6 else Decimal(R.randint(-10 ** 6, 10 ** 6)) / (Decimal(10) ** R.randint(0, 6))


class Prog:
    """Construye un programa: V(tipo, valor) devuelve la expresión del literal según la forma (directa, let o por identidad)."""

    def __init__(self, form):
        self.form = form
        self.pre = []
        self.n = 0
        self.direct = form == 'direct'

    def V(self, ty, val):
        lit = {'t': tfz.klit, 'i': tfz.kint, 'd': tfz.kdec, 'b': lambda b: 'true' if b else 'false'}[ty](val)
        if self.form == 'direct': return lit
        if self.form == 'param': return 'id_%s(%s)' % (ty, lit)
        self.n += 1
        nm = 'v%d' % self.n
        self.pre.append('    let %s = %s\n' % (nm, lit))
        return nm

    def VL(self, ty, xs, name='xs'):
        """lista literal (nunca vacía) -> expresión"""
        f = {'t': tfz.klit, 'i': tfz.kint, 'd': tfz.kdec}[ty]
        lit = '[' + ', '.join(f(x) for x in xs) + ']'
        if self.form == 'direct': return lit
        self.n += 1
        nm = 'l%d' % self.n
        self.pre.append('    let %s = %s\n' % (nm, lit))
        return nm

    def empty(self, kt):
        self.n += 1
        nm = 'e%d' % self.n
        self.pre.append('    let %s: %s = []\n' % (nm, kt))
        return nm


HDR = '''fn id_t(s: Text) -> Text {
    return s
}
fn id_i(n: Int) -> Int {
    return n
}
fn id_d(d: Dec) -> Dec {
    return d
}
fn id_b(b: Bool) -> Bool {
    return b
}
'''


# ---------------------------------------------------------------- modelo de las funciones que no son de texto
def u8len(b, i):
    n = len(b)
    if i < 0 or i >= n: return None
    c = b[i]
    if c < 0x80: return 1
    if 0xC2 <= c <= 0xDF: return 2 if i + 1 < n and (b[i + 1] & 0xC0) == 0x80 else None
    if 0xE0 <= c <= 0xEF:
        if i + 2 >= n or (b[i + 1] & 0xC0) != 0x80 or (b[i + 2] & 0xC0) != 0x80: return None
        if c == 0xE0 and b[i + 1] < 0xA0: return None
        if c == 0xED and b[i + 1] > 0x9F: return None
        return 3
    if 0xF0 <= c <= 0xF4:
        if i + 3 >= n or any((b[i + k] & 0xC0) != 0x80 for k in (1, 2, 3)): return None
        if c == 0xF0 and b[i + 1] < 0x90: return None
        if c == 0xF4 and b[i + 1] > 0x8F: return None
        return 4
    return None


def mb(x):                       # Maybe a texto
    return b'None' if x is None else b'Some(%s)' % x


def gen_other(R, P):
    """(expresión, salida esperada en bytes | 'abort' | 'cerr')"""
    c = R.randrange(24)
    V = P.V
    if c == 0:       # parse_int
        s = R.choice(['0', '-0', '123', '-9223372036854775808', '9223372036854775807', '9223372036854775808', '-9223372036854775809', '+1', '1_0', '', ' 1', '1 ', '007', '--1', '-', '١',
                      '99999999999999999999', '1e3', '0x10', '-007', '12345678901234567890']) if R.random() < 0.7 else \
            ''.join(R.choice('0123456789') for _ in range(R.randint(1, 21))) + R.choice(['', '', '-', ' ', 'a'])
        if R.random() < 0.15: s = '-' + s
        ok = s.lstrip('-')
        import re
        v = int(s) if re.fullmatch(r'-?[0-9]+', s) and s.isascii() else None
        if v is not None and not (IMIN <= v <= IMAX): v = None
        return 'parse_int(%s)' % V('t', s), mb(None if v is None else b'%d' % v)
    if c == 1:       # parse_dec
        import re
        cands = ['0', '-0', '1.5', '-0.50', '1234567890123456789012345.1', '170141183460469231731687303.715884105727', '170141183460469231731687303.715884105728',
                 '0.1234567890123', '0.123456789012', '.5', '5.', '1e3', '', '-', '1.2.3', '00.10', '-170141183460469231731687303.715884105727', '999999999999999999999999999',
                 '1_0', '12', '0.000000000001', '0.0000000000001']
        s = R.choice(cands)
        v = None
        if re.fullmatch(r'-?[0-9]+(\.[0-9]+)?', s) and s.isascii():
            d = Decimal(s)
            frac = s.split('.')[1] if '.' in s else ''
            if len(frac) <= 12 and abs(d) <= DMAX: v = d
        return 'parse_dec(%s)' % V('t', s), mb(None if v is None else dstr(v).encode())
    if c in (2, 3):  # byte_at / char_len
        s = rtxt(R, 6); b = s.encode()
        i = R.choice([-1, 0, 1, 2, 3, len(b) - 1, len(b), len(b) + 1, IMAX, IMIN]) if R.random() < 0.8 else R.randint(-2, len(b) + 2)
        if c == 2:
            return 'byte_at(%s, %s)' % (V('t', s), V('i', i)), mb(None if not (0 <= i < len(b)) else b'%d' % b[i])
        l = u8len(b, i) if 0 <= i < len(b) else None
        return 'char_len(%s, %s)' % (V('t', s), V('i', i)), mb(None if l is None else b'%d' % l)
    if c == 4:       # recorte s[a..b]  (con let/param los límites no son literales a la vez: error de ejecución)
        s = rtxt(R, 6); b = s.encode()
        a = R.choice([0, 0, 1, 2, len(b), len(b) + 1, -1, 3]) ; e = R.choice([0, 1, 2, 3, len(b), len(b) + 1, a, 5])
        ok = 0 <= a <= e <= len(b) and (a == len(b) or (b[a] & 0xC0) != 0x80) and (e == len(b) or (b[e] & 0xC0) != 0x80)
        if P.direct:      # s literal y límites literales: K082/K083 en compilación (un negativo es `0 - n`: de ejecución)
            ex = '[%s[%s..%s]]' % (tfz.klit(s), tfz.kint(a), tfz.kint(e))
            if ok: return ex, tfz.T1(b[a:e].decode())
            return ex, ('abort' if a < 0 or e < 0 else 'cerr')
        sv = V('t', s)
        return '[%s[%s..%s]]' % (sv, V('i', a), V('i', e)), (tfz.T1(b[a:e].decode()) if ok else 'abort')
    if c in (5, 6):  # comparaciones
        ty = R.choice('tidb') if c == 5 else R.choice('ti')
        op = R.choice(['==', '!=', '<', '<=', '>', '>='])
        if ty == 't':
            x = rtxt(R, 4); y = x if R.random() < 0.3 else (x + rtxt(R, 2) if R.random() < 0.4 else rtxt(R, 4))
            xs, ys = x.encode(), y.encode()
        elif ty == 'i':
            x = rint2(R); y = x if R.random() < 0.3 else rint2(R); xs, ys = x, y
        elif ty == 'd':
            x = rdec2(R); y = x if R.random() < 0.3 else rdec2(R); xs, ys = x, y
        else:
            x = R.random() < 0.5; y = R.random() < 0.5
            if op not in ('==', '!='): op = '=='
            xs, ys = x, y
        res = {'==': xs == ys, '!=': xs != ys, '<': xs < ys, '<=': xs <= ys, '>': xs > ys, '>=': xs >= ys}[op]
        return '%s %s %s' % (V(ty, x), op, V(ty, y)), b'true' if res else b'false'
    if c == 7:       # len de texto / lista / map
        k = R.randrange(3)
        if k == 0:
            s = rtxt(R, 6); return 'len(%s)' % V('t', s), b'%d' % len(s.encode())
        xs = [R.randint(-5, 5) for _ in range(R.randint(1, 5))]
        if k == 1: return 'len(%s)' % P.VL('i', xs), b'%d' % len(xs)
        keys = list(dict.fromkeys(R.choice(['a', 'b', 'c', 'dd', ''] ) for _ in range(R.randint(1, 4))))
        return 'len(%s)' % mapexpr(P, keys, 't'), b'%d' % len(keys)
    if c == 8:       # text() / interpolación
        ty = R.choice('tidb')
        v = {'t': lambda: rtxt(R, 4), 'i': lambda: rint2(R), 'd': lambda: rdec2(R), 'b': lambda: R.random() < 0.5}[ty]()
        txt = {'t': lambda: v.encode(), 'i': lambda: b'%d' % v, 'd': lambda: dstr(v).encode(), 'b': lambda: b'true' if v else b'false'}[ty]()
        if R.random() < 0.5: return 'text(%s)' % V(ty, v), txt
        if ty == 't' and '"' in v: pass
        return '"<\\(%s)>"' % V(ty, v), b'<' + txt + b'>'
    if c == 9:       # Int + - * / %
        op = R.choice('+-*/%'); x = rint2(R); y = rint2(R)
        try:
            r = {'+': lambda: x + y, '-': lambda: x - y, '*': lambda: x * y,
                 '/': lambda: (_ for _ in ()).throw(Abort()) if y == 0 else int(abs(x) // abs(y)) * (1 if (x < 0) == (y < 0) else -1),
                 '%': lambda: (_ for _ in ()).throw(Abort()) if y == 0 else (abs(x) % abs(y)) * (1 if x >= 0 else -1)}[op]()
            if not (IMIN <= r <= IMAX): raise Abort()
            return '%s %s %s' % (V('i', x), op, V('i', y)), b'%d' % r
        except Abort:
            return '%s %s %s' % (V('i', x), op, V('i', y)), 'abort'
    if c == 10:      # Dec + - * /
        op = R.choice('+-*/'); x = rdec2(R); y = rdec2(R)
        ex = '%s %s %s' % (V('d', x), op, V('d', y))
        try:
            if op == '+': r = x + y
            elif op == '-': r = x - y
            elif op == '*': r = (x * y).quantize(Q12, rounding=ROUND_DOWN)
            else:
                if y == 0: raise Abort()
                r = (x / y).quantize(Q12, rounding=ROUND_DOWN)
            return ex, dstr(dchk(r)).encode()
        except Abort:
            return ex, 'abort'
    if c == 11:      # dec(i), int(d), round(d, n)
        k = R.randrange(3)
        if k == 0:
            n = rint2(R); return 'dec(%s)' % V('i', n), dstr(Decimal(n)).encode()
        if k == 1:
            d = rdec2(R); t = int(d)
            return 'int(%s)' % V('d', d), (b'%d' % t if IMIN <= t <= IMAX else 'abort')
        d = rdec2(R); n = R.choice([0, 1, 2, 5, 12, 13, -1, 11, 3])
        ex = 'round(%s, %s)' % (V('d', d), V('i', n))
        if not (0 <= n <= 12): return ex, 'abort'
        try:
            return ex, dstr(dchk(d.quantize(Decimal(1).scaleb(-n), rounding=ROUND_HALF_EVEN))).encode()
        except Exception:
            return ex, 'abort'
    if c in (12, 13, 14, 15):   # listas
        ty = R.choice('ti') if c != 15 else 'i'
        gen = (lambda: rtxt(R, 3)) if ty == 't' else (lambda: R.randint(-9, 9) if R.random() < 0.8 else rint2(R))
        xs = [gen() for _ in range(R.randint(1, 5))]
        def lst(a): return b'[' + b', '.join((qs(v) if ty == 't' else b'%d' % v) for v in a) + b']'
        def el(v): return qs(v) if ty == 't' else b'%d' % v
        if c == 12:  # push / set / len(push)
            k = R.randrange(3)
            v = gen()
            if k == 0: return 'push(%s, %s)' % (P.VL(ty, xs), V(ty, v)), lst(xs + [v])
            if k == 1:
                i = R.choice([0, 1, len(xs) - 1, len(xs), -1, 7])
                ex = 'set(%s, %s, %s)' % (P.VL(ty, xs), V('i', i), V(ty, v))
                if not (0 <= i < len(xs)): return ex, 'abort'
                ys = list(xs); ys[i] = v; return ex, lst(ys)
            e = P.empty('List[Text]' if ty == 't' else 'List[Int]')
            return 'push(%s, %s)' % (e, V(ty, v)), lst([v])
        if c == 13:  # get / xs[i]
            i = R.choice([0, 1, len(xs) - 1, len(xs), -1, 9, IMAX, IMIN])
            if R.random() < 0.5:
                return 'get(%s, %s)' % (P.VL(ty, xs), V('i', i)), mb(el(xs[i]) if 0 <= i < len(xs) else None)
            l = P.VL(ty, xs)
            if P.direct:
                P.n += 1
                P.pre.append('    let lz%d = %s\n' % (P.n, l)); l = 'lz%d' % P.n
            ex = '%s[%s]' % (l, V('i', i))
            return ex, ((xs[i].encode() if ty == 't' else el(xs[i])) if 0 <= i < len(xs) else 'abort')
        if c == 14:  # sort
            return 'sort(%s)' % P.VL(ty, xs), lst(sorted(xs, key=(lambda s: s.encode()) if ty == 't' else None))
        # c == 15: map / filter / fold / sort_by con lambdas (Int)
        k = R.randrange(4)
        xs = [R.randint(-9, 9) for _ in range(R.randint(1, 5))]
        L = P.VL('i', xs)
        if k == 0:
            m = R.choice([2, 3, -1]); return 'map(%s, fn(x: Int) -> Int { return x * %s })' % (L, tfz.kint(m)), lst([x * m for x in xs])
        if k == 1:
            t = R.choice([0, 1, -3]); return 'filter(%s, fn(x: Int) -> Bool { return x > %s })' % (L, tfz.kint(t)), lst([x for x in xs if x > t])
        if k == 2:
            return 'fold(%s, 0, fn(a: Int, x: Int) -> Int { return a + x })' % L, b'%d' % sum(xs)
        return 'sort_by(%s, fn(a: Int, b: Int) -> Bool { return a > b })' % L, lst(sorted(xs, reverse=True))
    if c in (16, 17, 18, 19):  # Map
        kt = R.choice('ti')
        pool = (['a', 'b', 'c', 'dd', '', 'é'] if kt == 't' else [0, 1, -1, 2, 7, IMAX, IMIN])
        keys = list(dict.fromkeys(R.choice(pool) for _ in range(R.randint(1, 4))))
        vals = {k: R.randint(-5, 5) for k in keys}
        M = mapexpr(P, keys, kt, vals)
        q = R.choice(pool); KQ = lambda: P.V(kt, q)
        def mp(d):
            return b'{' + b', '.join(((qs(k) if kt == 't' else b'%d' % k) + b': %d' % v) for k, v in d.items()) + b'}'
        k = R.randrange(7)
        if k == 0: return 'put(%s, %s, %s)' % (M, KQ(), V('i', 42)), mp({**vals, q: 42})
        if k == 1: return 'get(%s, %s)' % (M, KQ()), mb(b'%d' % vals[q] if q in vals else None)
        if k == 2:
            d = dict(vals); d.pop(q, None); return 'remove(%s, %s)' % (M, KQ()), mp(d)
        if k == 3: return 'has(%s, %s)' % (M, KQ()), b'true' if q in vals else b'false'
        if k == 4: return 'keys(%s)' % M, b'[' + b', '.join((qs(k_) if kt == 't' else b'%d' % k_) for k_ in vals) + b']'
        if k == 5: return 'values(%s)' % M, b'[' + b', '.join(b'%d' % v for v in vals.values()) + b']'
        return 'len(%s)' % M, b'%d' % len(vals)
    if c in (20, 21):  # concatenación, repetida
        a, b_ = rtxt(R, 4), rtxt(R, 4)
        return '%s + %s' % (V('t', a), V('t', b_)), (a + b_).encode()
    if c == 22:        # Some / Ok / Err de literales
        t = rtxt(R, 3)
        k = R.randrange(3)
        if k == 0: return 'Some(%s)' % V('t', t), b'Some(' + qs(t) + b')'
        if k == 1: return 'Ok(%s)' % V('t', t), b'Ok(' + qs(t) + b')'
        P.n += 1
        nm = 'rr%d' % P.n
        lit = V('t', t)         # (V puede crear su propio `let` y mover P.n: el nombre se fija antes)
        P.pre.append('    let %s: Result[Int] = Err(%s)\n' % (nm, lit))
        return nm, b'Err(' + qs(t) + b')'
    # c == 23: not / and / or
    a, b_ = R.random() < 0.5, R.random() < 0.5
    k = R.randrange(3)
    if k == 0: return 'not %s' % V('b', a), b'false' if a else b'true'
    if k == 1: return '%s and %s' % (V('b', a), V('b', b_)), b'true' if a and b_ else b'false'
    return '%s or %s' % (V('b', a), V('b', b_)), b'true' if a or b_ else b'false'


def mapexpr(P, keys, kt, vals=None):
    vals = vals or {k: i for i, k in enumerate(keys)}
    f = tfz.klit if kt == 't' else tfz.kint
    lit = '{' + ', '.join('%s: %s' % (f(k), tfz.kint(vals[k])) for k in keys) + '}'
    if P.direct: return lit
    P.n += 1
    nm = 'm%d' % P.n
    P.pre.append('    let %s = %s\n' % (nm, lit))
    return nm


def build(seed, ncalls_opt):
    R = random.Random(seed * 31 + 7)
    form = R.choice(['direct', 'direct', 'direct', 'let', 'param'])
    P = Prog(form)
    ncalls = R.choice([1, 1, 1, 1, 1, 1, 1, 2]) if ncalls_opt is None else ncalls_opt
    lines, exp, abort, cerr = [], [], False, False
    for _ in range(ncalls):
        if R.random() < 0.55:
            e, o = tfz.gen_call(R, P.V, False)
            if o.startswith(b'[') and not e.startswith(('split', 'chars', 'bytes')): e = '[' + e + ']'
            if 'empty_l()' in e:          # tfz usa una función auxiliar; aquí es una variable `let e: List[Text] = []`
                e = e.replace('empty_l()', P.empty('List[Text]'), 1)
        else:
            e, o = gen_other(R, P)
        if o == 'abort':
            if ncalls > 1:
                continue
            abort = True
        elif o == 'cerr':
            if ncalls > 1:
                continue
            cerr = True
        lines.append(e); exp.append(o)
        if abort or cerr: break
    if not lines:
        e, o = 'len("abc")', b'3'; lines, exp = [e], [o]
    src = HDR + 'fn main() {\n' + ''.join(P.pre) + ''.join('    print(%s)\n' % e for e in lines) + '}\n'
    kind = 'abort' if abort else 'cerr' if cerr else 'ok'
    return src, (b'\n'.join(exp) + b'\n' if kind == 'ok' else b''), kind


def main():
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    s0, n, outdir = int(a[0]), int(a[1]), a[2]
    san = '--sanitize' in sys.argv
    strict = '--strict' in sys.argv
    nc = int(sys.argv[sys.argv.index('--calls') + 1]) if '--calls' in sys.argv else None
    os.makedirs(outdir, exist_ok=True)
    env = dict(os.environ)
    if strict: env['TENAXO_TEST_STRICT_C'] = '1'
    bad = k901 = 0
    kinds = {'ok': 0, 'abort': 0, 'cerr': 0}
    for seed in range(s0, s0 + n):
        src, exp, kind = build(seed, nc)
        kinds[kind] += 1
        f = os.path.join(outdir, 'l%d.tnax' % seed)
        open(f, 'w').write(src)
        r = subprocess.run([sys.executable, K, 'run'] + (['--sanitize'] if san else []) + [f], capture_output=True, timeout=600, env=env)
        err = r.stderr
        if b'error interno' in err or r.returncode == 3 or b'K901' in err or b'K900' in err:
            k901 += 1; bad += 1
            print('K901 seed', seed, f, err[:200]); continue
        good = (r.returncode == 70 and r.stdout == b'' and b'tenaxo: error' in err) if kind == 'abort' else \
            (r.returncode == 1 and b'K08' in err) if kind == 'cerr' else (r.returncode == 0 and r.stdout == exp)
        if not good:
            bad += 1
            open(f + '.exp', 'wb').write(exp if kind == 'ok' else kind.encode())
            print('DIFF seed', seed, f, 'rc', r.returncode, 'esperado', kind, '\n  exp', exp[:200], '\n  got', r.stdout[:200], err[:200])
            continue
        os.unlink(f)
    print('programas %d fallos %d k901 %d (ok %d, abort %d, cerr %d)%s%s' % (n, bad, k901, kinds['ok'], kinds['abort'], kinds['cerr'],
          ' sanitize' if san else '', ' strict' if strict else ''))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
