#!/usr/bin/env python3
"""Fuzz de recortes y recorridos con char_len/byte_at (H5, ronda 2 del árbitro: M1-r2).
Cada programa tiene helpers de recorrido (nchars, revc, take, drop, chunk, splitc, nth, pal, rebuild) que recortan
`s[i..i+k]` con k de char_len, y una `main` que los llama con literales (incluido "" y recortes de literales: gcc
conoce el tamaño del texto en compilación, que fue lo que provocaba K901 en kt_slice). Se compara con un modelo
de Python. Uso: fuzz7.py N SEMILLA0 DIR [--san-all]. Un tercio de los programas (o todos) va con --sanitize.
Sale con 1 si hay algún fallo o algún K901. Nunca modifica nada fuera de DIR."""
import random, subprocess, sys, os

K = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tenaxo.py")
ALPH = ["a", "b", "z", "é", "€", "𝄞", "\"", "\\", "\n", "\t", "\r", "\0", "(", "\x7f", "0", " ", "ñ", "ß", "😀", "\x01", "日", ",", ","]


def lit(s):
    o = []
    for ch in s:
        o.append({"\\": "\\\\", "\"": "\\\"", "\n": "\\n", "\t": "\\t", "\r": "\\r", "\0": "\\0"}.get(ch, ch))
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


def lst(xs):
    return b"[" + b", ".join(quote(x.encode()) for x in xs) + b"]"


HDR = """fn largo(s: Text, i: Int) -> Int {
    match char_len(s, i) {
        Some(q) => { return q }
        None => { return 1 }
    }
}
fn nchars(s: Text) -> Int {
    var n = 0
    var i = 0
    while i < len(s) {
        i = i + largo(s, i)
        n = n + 1
    }
    return n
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
fn take(s: Text, n: Int) -> Text {
    var i = 0
    var c = 0
    while i < len(s) and c < n {
        i = i + largo(s, i)
        c = c + 1
    }
    return s[0..i]
}
fn drop(s: Text, n: Int) -> Text {
    var i = 0
    var c = 0
    while i < len(s) and c < n {
        i = i + largo(s, i)
        c = c + 1
    }
    return s[i..len(s)]
}
fn chunk(s: Text, n: Int) -> List[Text] {
    var out: List[Text] = []
    var rest = s
    while len(rest) > 0 {
        out = push(out, take(rest, n))
        rest = drop(rest, n)
    }
    return out
}
fn splitc(s: Text, sep: Int) -> List[Text] {
    var out: List[Text] = []
    var ini = 0
    var i = 0
    while i < len(s) {
        match byte_at(s, i) {
            Some(b) => {
                if b == sep {
                    out = push(out, s[ini..i])
                    ini = i + 1
                }
            }
            None => { }
        }
        i = i + 1
    }
    out = push(out, s[ini..len(s)])
    return out
}
fn nth(s: Text, n: Int) -> Text {
    var i = 0
    var c = 0
    while i < len(s) {
        let k = largo(s, i)
        if c == n { return s[i..i + k] }
        i = i + k
        c = c + 1
    }
    return s[len(s)..len(s)]
}
fn rebuild(s: Text) -> Text {
    var out = ""
    var i = 0
    while i < len(s) {
        let k = largo(s, i)
        out = out + s[i..i + k]
        i = i + k
    }
    return out
}
fn pal(s: Text) -> Bool {
    return revc(s) == s
}
fn cut(s: Text, a: Int, b: Int) -> Text {
    return s[a..b]
}
"""


def rnd_str(r, mx=7):
    return "".join(r.choice(ALPH) for _ in range(r.randint(0, mx)))


def gen(seed):
    r = random.Random(seed)
    NV = 5
    vals = [rnd_str(r) for _ in range(NV)]
    if r.random() < 0.6:
        vals[0] = ""                   # texto vacío conocido en compilación: la forma que dio K901 en kt_slice
    L = ["fn main() {"]
    for i, v in enumerate(vals):
        L.append(f"    let v{i} = {lit(v)}")
    out = []
    tiny = False
    if vals[0] == "" and r.random() < 0.7:
        L.append("    print(v0[0..0])"); out.append(b"")
        L.append("    print(revc(v0))"); out.append(b"")
        tiny = True
    # llamadas con literales directos (gcc las pliega) y con variables
    tiny = tiny or r.random() < 0.5    # programas mínimos como el del árbitro (pocas llamadas, helpers de un llamador)
    for step in range(r.randint(1, 3) if tiny else r.randint(12, 40)):
        i = r.randrange(NV)
        direct = r.random() < 0.4
        sv = r.choice(["", vals[i]]) if direct else vals[i]
        arg = lit(sv) if direct else f"v{i}"
        op = r.randrange(11)
        n = r.choice([0, 1, 2, 3, 5, 9, 100])
        if op == 0:
            L.append(f"    print(nchars({arg}))"); out.append(str(len(sv)).encode())
        elif op == 1:
            L.append(f"    print(revc({arg}))"); out.append(sv[::-1].encode())
        elif op == 2:
            L.append(f"    print(take({arg}, {n}))"); out.append(sv[:n].encode())
        elif op == 3:
            L.append(f"    print(drop({arg}, {n}))"); out.append(sv[n:].encode())
        elif op == 4:
            m = max(n, 1)
            L.append(f"    print(chunk({arg}, {m}))")
            out.append(lst([sv[j:j + m] for j in range(0, len(sv), m)]))
        elif op == 5:
            sep = r.choice([44, 44, 10, 32])
            L.append(f"    print(splitc({arg}, {sep}))"); out.append(lst(sv.split(chr(sep))))
        elif op == 6:
            L.append(f"    print(nth({arg}, {n}))"); out.append((sv[n] if n < len(sv) else "").encode())
        elif op == 7:
            L.append(f"    print(rebuild({arg}) == {arg})"); out.append(b"true")
        elif op == 8:
            L.append(f"    print(pal({arg}))"); out.append(b"true" if sv[::-1] == sv else b"false")
        elif op == 9:
            # recorte de un literal / de un recorte de literal, con límites en bordes de carácter
            bs = [0]
            for ch in sv: bs.append(bs[-1] + len(ch.encode()))
            a = r.choice(bs); c = r.choice([x for x in bs if x >= a])
            e = sv.encode()
            if r.random() < 0.5:
                L.append(f"    print(cut({arg}, {a}, {c}))")
            else:
                L.append(f"    print({arg}[{a}..{c}])")
            out.append(e[a:c])
        else:
            L.append(f"    print(revc(drop({arg}, {n})), nchars(take({arg}, {n})))")
            out.append(sv[n:][::-1].encode() + b" " + str(len(sv[:n])).encode())
    L.append("}")
    body = "\n".join(L) + "\n"
    # solo los helpers que se usan (con sus dependencias): así gcc ve funciones de un único llamador e integra o
    # clona (constprop) con el texto constante, como en el programa mínimo del árbitro (invierte(""))
    funcs = {}
    for blk in HDR.split("\nfn ")[0:]:
        blk = blk if blk.startswith("fn ") else "fn " + blk
        funcs[blk.split("(")[0][3:]] = blk.rstrip("\n") + "\n"
    deps = {"nchars": ["largo"], "take": ["largo"], "drop": ["largo"], "chunk": ["take", "drop"], "nth": ["largo"],
            "rebuild": ["largo"], "pal": ["revc"]}
    use = set(n for n in funcs if (n + "(") in body)
    for _ in range(3):
        for n in list(use):
            use.update(deps.get(n, []))
    if r.random() < 0.3:
        use = set(funcs)               # todos, como antes
    hdr = "".join(funcs[n] for n in funcs if n in use)
    return hdr + body, b"".join(x + b"\n" for x in out)


def run(src, exp, d, san):
    p = os.path.join(d, "f.tnax"); open(p, "w").write(src)
    args = ["python3", K, "run", p] + (["--sanitize"] if san else [])
    res = subprocess.run(args, capture_output=True, timeout=300)
    return res.returncode == 0 and res.stdout == exp, res


if __name__ == "__main__":
    n = int(sys.argv[1]); s0 = int(sys.argv[2]); d = sys.argv[3]
    san_all = "--san-all" in sys.argv
    os.makedirs(d, exist_ok=True)
    bad = k901 = ran = 0
    for s in range(s0, s0 + n):
        src, exp = gen(s)
        for san in ((False, True) if (san_all or s % 3 == 0) else (False,)):
            ok, res = run(src, exp, d, san)
            ran += 1
            if not ok:
                bad += 1
                if b"K901" in res.stderr: k901 += 1
                open(os.path.join(d, f"bad_{s}_{int(san)}.tnax"), "w").write(src)
                open(os.path.join(d, f"bad_{s}_{int(san)}.exp"), "wb").write(exp)
                open(os.path.join(d, f"bad_{s}_{int(san)}.got"), "wb").write(res.stdout + b"\n--stderr--\n" + res.stderr)
                print("FALLO", s, san, res.returncode, res.stderr[:300], file=sys.stderr, flush=True)
    print("programas", n, "ejecuciones", ran, "fallos", bad, "k901", k901)
    sys.exit(1 if bad else 0)
