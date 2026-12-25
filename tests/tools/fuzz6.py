#!/usr/bin/env python3
# Fuzz diferencial H5 ampliado (árbitro r2): concat, recortes (constantes y calculados en funciones),
# interpolación (Int, Text, List[Text], Maybe), comparaciones, sort/sort_by de textos (0..7 elementos),
# Map[Text, Int] (put/get/has/remove/keys/len), byte_at/char_len con índices de borde, funciones con Text.
import random, subprocess, sys, os
# TENAXO o TENAXO_TEST_TARGET: otra copia de tenaxo.py; si no, la de este mismo árbol
K = (os.environ.get("TENAXO") or os.environ.get("TENAXO_TEST_TARGET")
     or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tenaxo.py"))
ALPH = ["a", "b", "z", "é", "€", "𝄞", "\"", "\\", "\n", "\t", "\r", "\0", "(", "\x7f", "0", " ", "ñ", "ß", "😀", "\x01", "ÿ", "日"]
NV = 6
I64MAX = 2**63 - 1

def lit(s):
    o = []
    for ch in s:
        if ch == "\\": o.append("\\\\")
        elif ch == "\"": o.append("\\\"")
        elif ch == "\n": o.append("\\n")
        elif ch == "\t": o.append("\\t")
        elif ch == "\r": o.append("\\r")
        elif ch == "\0": o.append("\\0")
        else: o.append(ch)
    return "\"" + "".join(o) + "\""

def quote(b):
    o = bytearray(b'"')
    for x in b:
        if x == 10: o += b"\\n"
        elif x == 9: o += b"\\t"
        elif x == 92: o += b"\\\\"
        elif x == 34: o += b'\\"'
        elif x < 32 or x == 127: o += b"\\x%02x" % x
        else: o.append(x)
    o += b'"'
    return bytes(o)

def rnd_str(r, mx=6):
    return "".join(r.choice(ALPH) for _ in range(r.randint(0, mx)))

def bounds(b):
    return [i for i in range(len(b) + 1) if i == len(b) or (b[i] & 0xC0) != 0x80]

def charlen(b, i):
    if i < 0 or i >= len(b): return None
    try:
        for k in (1, 2, 3, 4):
            if i + k <= len(b):
                try:
                    b[i:i + k].decode("utf-8")
                    return k
                except UnicodeDecodeError:
                    pass
        return None
    except Exception:
        return None

def mb(x): return b"None" if x is None else b"Some(%d)" % x

def idx(r, n):
    return r.choice([-1, -2, 0, 1, n - 1, n, n + 1, n // 2, I64MAX, -I64MAX - 1, r.randint(0, n + 2)])

def ilit(v):
    if v == -I64MAX - 1: return "(-9223372036854775808)"
    if v < 0: return f"(0 - {-v})"
    return str(v)

HDR = """fn nchars(s: Text) -> Int {
    var n = 0
    var i = 0
    while i < len(s) {
        match char_len(s, i) {
            Some(k) => { i = i + k }
            None => { i = i + 1 }
        }
        n = n + 1
    }
    return n
}
fn cut(s: Text, a: Int, b: Int) -> Text {
    return s[a..b]
}
fn revc(s: Text) -> Text {
    var out = ""
    var i = 0
    while i < len(s) {
        var k = 1
        match char_len(s, i) {
            Some(q) => { k = q }
            None => { k = 1 }
        }
        out = s[i..i + k] + out
        i = i + k
    }
    return out
}
fn mayor(a: Text, b: Text) -> Bool {
    return a > b
}
fn lenlt(a: Text, b: Text) -> Bool {
    return len(a) < len(b)
}
"""

def nchars(b):
    n = i = 0
    while i < len(b):
        k = charlen(b, i); i += k if k else 1; n += 1
    return n

def revc(b):
    out = b""; i = 0
    while i < len(b):
        k = charlen(b, i) or 1
        out = b[i:i + k] + out; i += k
    return out

def gen(seed):
    r = random.Random(seed)
    vals = [rnd_str(r).encode() for _ in range(NV)]
    L = ["fn main() {"]
    for i in range(NV):
        L.append(f"    var v{i} = {lit(vals[i].decode())}")
    L.append("    var m: Map[Text, Int] = {}")
    m = {}
    out = []
    for step in range(r.randint(15, 50)):
        op = r.random()
        i, j, k = r.randrange(NV), r.randrange(NV), r.randrange(NV)
        if op < 0.10:
            L.append(f"    v{i} = v{j} + v{k}"); vals[i] = vals[j] + vals[k]
        elif op < 0.16:
            s = rnd_str(r)
            L.append(f"    v{i} = {lit(s)} + v{j}"); vals[i] = s.encode() + vals[j]
        elif op < 0.26:
            b = bounds(vals[j]); a = r.choice(b); c = r.choice([x for x in b if x >= a])
            if r.random() < 0.5:
                L.append(f"    v{i} = v{j}[{a}..{c}]")
            else:
                L.append(f"    v{i} = cut(v{j}, {a}, {c})")
            vals[i] = vals[j][a:c]
        elif op < 0.30:
            L.append(f"    v{i} = revc(v{j})"); vals[i] = revc(vals[j])
        elif op < 0.38:
            pre, mid = rnd_str(r, 3), rnd_str(r, 3)
            kind = r.randrange(4)
            if kind == 0:
                e, ev = f"len(v{k})", str(len(vals[k])).encode()
            elif kind == 1:
                e, ev = f"[v{j}, v{k}]", b"'[" + quote(vals[j]) + b", " + quote(vals[k]) + b"]'"
            elif kind == 2:
                e, ev = f"get(m, v{k})", b"'" + mb(m.get(vals[k])) + b"'"
            else:
                e, ev = f"nchars(v{k})", str(nchars(vals[k])).encode()
            s = lit(pre)[:-1] + "\\(v" + str(j) + ")" + lit(mid)[1:-1] + "\\(" + e + ")\""
            L.append(f"    v{i} = {s}")
            vals[i] = pre.encode() + vals[j] + mid.encode() + ev
        elif op < 0.46:
            o = r.choice(["<", "<=", ">", ">=", "==", "!="])
            a, b2 = vals[i], vals[j]
            res = {"<": a < b2, "<=": a <= b2, ">": a > b2, ">=": a >= b2, "==": a == b2, "!=": a != b2}[o]
            if r.random() < 0.3 and o == ">":
                L.append(f"    print(mayor(v{i}, v{j}))")
            else:
                L.append(f"    print(v{i} {o} v{j})")
            out.append(b"true" if res else b"false")
        elif op < 0.54:
            n = r.randint(0, 7)
            items = [r.randrange(NV) for _ in range(n)]
            if n == 0:
                L.append("    let e" + str(step) + ": List[Text] = []")
                L.append(f"    print(sort(e{step}))")
                out.append(b"[]")
            else:
                lst = "[" + ", ".join(f"v{x}" for x in items) + "]"
                if r.random() < 0.5:
                    L.append(f"    print(sort({lst}))")
                    sv = sorted(vals[x] for x in items)
                else:
                    L.append(f"    print(sort_by({lst}, lenlt))")
                    sv = sorted((vals[x] for x in items), key=len)
                out.append(b"[" + b", ".join(quote(x) for x in sv) + b"]")
        elif op < 0.64:
            q = r.randrange(5)
            if q == 0:
                L.append(f"    m = put(m, v{i}, {step})"); m[vals[i]] = step
            elif q == 1:
                L.append(f"    m = remove(m, v{i})"); m.pop(vals[i], None)
            elif q == 2:
                L.append(f"    print(has(m, v{i}))"); out.append(b"true" if vals[i] in m else b"false")
            elif q == 3:
                L.append(f"    print(keys(m))"); out.append(b"[" + b", ".join(quote(x) for x in m) + b"]")
            else:
                L.append(f"    print(len(m))"); out.append(str(len(m)).encode())
        elif op < 0.80:
            n = len(vals[i]); x = idx(r, n)
            if r.random() < 0.5:
                L.append(f"    print(byte_at(v{i}, {ilit(x)}))")
                out.append(mb(vals[i][x] if 0 <= x < n else None))
            else:
                L.append(f"    print(char_len(v{i}, {ilit(x)}))")
                out.append(mb(charlen(vals[i], x)))
        elif op < 0.88:
            L.append(f"    print(nchars(v{i}))"); out.append(str(nchars(vals[i])).encode())
        elif op < 0.94:
            L.append(f"    print(v{i})"); out.append(vals[i])
        else:
            L.append(f"    print(len(v{i}))"); out.append(str(len(vals[i])).encode())
    for i in range(NV):
        L.append(f"    print(v{i})"); out.append(vals[i])
    L.append("}")
    return HDR + "\n".join(L) + "\n", b"".join(x + b"\n" for x in out)

def run(src, exp, d, san):
    p = os.path.join(d, "f.tnax"); open(p, "w").write(src)
    args = ["python3", K, "run", p] + (["--sanitize"] if san else [])
    res = subprocess.run(args, capture_output=True, timeout=300)
    return res.returncode == 0 and res.stdout == exp, res

if __name__ == "__main__":
    n = int(sys.argv[1]); s0 = int(sys.argv[2]); d = sys.argv[3]
    os.makedirs(d, exist_ok=True)
    bad = k901 = 0
    for s in range(s0, s0 + n):
        src, exp = gen(s)
        for san in (False, True) if s % 3 == 0 else (False,):
            ok, res = run(src, exp, d, san)
            if not ok:
                bad += 1
                if b"K901" in res.stderr: k901 += 1
                open(os.path.join(d, f"bad_{s}_{int(san)}.tnax"), "w").write(src)
                open(os.path.join(d, f"bad_{s}_{int(san)}.exp"), "wb").write(exp)
                open(os.path.join(d, f"bad_{s}_{int(san)}.got"), "wb").write(res.stdout + b"\n--stderr--\n" + res.stderr)
                print("FALLO", s, san, res.returncode, res.stderr[:300], file=sys.stderr, flush=True)
    print("casos", n, "fallos", bad, "k901", k901)
