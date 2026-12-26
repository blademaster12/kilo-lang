# ---------------------------------------------------------------- biblioteca de texto (H5b)
# C de cada función (solo se emite la usada). Todas puras y totales: sin abortos salvo «memoria agotada» / «texto demasiado
# grande» (resultado de más de 2^63-1 bytes o del límite de memoria). Trabajan sobre bytes; la noción de «carácter» es la de
# k_u8_len (UTF-8 estricto RFC 3629); un byte que no empieza un carácter válido cuenta como un carácter de 1 byte.
TEXT_DEPS = {"split": ("list",), "chars": ("list",), "upper": ("case",), "lower": ("case",), "trim": ("ws",), "trim_start": ("ws",), "trim_end": ("ws",),
             "pad_left": ("pad",), "pad_right": ("pad",)}
TEXT_C = {
"base": r"""
/* ---------- biblioteca de texto (H5b) ---------- */
extern void *memmem(const void *, size_t, const void *, size_t);
/* M1-r6: cada función de texto que ve el programa (find split join trim… fmt_dec) es una barrera de optimización: `noipa` = ni se
   integra en main ni gcc propaga a su interior los argumentos constantes (IPA-CP, SRA). Con un literal en la llamada, gcc
   integraba el helper, «veía» el literal dentro de k_t_ws_at/k_u8_len/memset y avisaba de lecturas fuera del literal en
   ramas muertas (K901: trim_end(" "), pad_left("a", 3, ""), repeat("ab", 2^62)). El coste es UNA llamada por uso de la función
   (no una por byte: los bucles internos siguen integrados); medido en SPEC §5.6. Excepción: starts_with/ends_with, que solo
   hacen un memcmp con longitud k_sz (la misma forma que kt_eq/kt_cmp, ya sin avisos) y que gcc puede sacar de un bucle. */
#define K_LIB static __attribute__((noipa))
static const unsigned char k_ascii_tab[128] = { """ + ", ".join(str(i) for i in range(128)) + r""" };
/* +1: copia (o referencia) de los bytes [a, b) de t, sin comprobar límites de carácter (misma política de compartir que s[a..b]) */
static ktext k_t_sub(ktext t, int64_t a, int64_t b) {
    if (b <= a) return K_EMPTY;
    if (a == 0 && b == t.n) return k_ret_Text(t);
    if (!t.b) return (ktext){ t.p + k_sz(a), b - a, NULL };
    if ((b - a) * 2 >= t.b->used) { k_inc(&t.b->h); return (ktext){ t.p + k_sz(a), b - a, t.b }; }
    return k_copy(t.p + k_sz(a), b - a);
}
/* +1: siempre copia (los trozos de split/chars no retienen el texto grande); un carácter ASCII no reserva memoria */
static ktext k_t_piece(ktext t, int64_t a, int64_t b) {
    if (b <= a) return K_EMPTY;
    if (b - a == 1 && t.p[k_sz(a)] < 128) return (ktext){ &k_ascii_tab[t.p[k_sz(a)]], 1, NULL };
    return k_copy(t.p + k_sz(a), b - a);
}
static ktext k_t_alloc(int64_t n, ktbuf **out) {      /* texto nuevo de n > 0 bytes sin rellenar */
    ktbuf *nb = k_new_tbuf(n); nb->used = n; *out = nb; return (ktext){ nb->data, n, nb };
}
/* índice del primer `sub` (no vacío) en s a partir de pos, o -1.
   Solo con --sanitize (TENAXO_CHECK_LEAKS / ASan; en modo normal, búsqueda directa, m-b r2).
   Ventanas que se duplican (m1-r6): memmem sobre TODO el resto del texto es lineal en glibc, pero el interceptor de ASan
   (--sanitize) comprueba el rango entero en cada llamada: con una coincidencia por byte, split/replace eran cuadráticos
   (800 k → 3,3 s, 10 MiB > 40 s). Con ventanas de sub.n+256 bytes que se duplican en cada fallo, cada llamada cuesta
   O(distancia hasta la coincidencia + sub.n): el total sigue siendo lineal también bajo ASan. Una coincidencia que cruza el
   borde de una ventana no se pierde: la siguiente ventana empieza en from+len-sub.n+1. */
#if defined(__SANITIZE_ADDRESS__) || defined(TENAXO_CHECK_LEAKS)
static int64_t k_t_next(ktext s, int64_t pos, ktext sub) {
    if (sub.n > s.n - pos) return -1;
    int64_t from = pos, w = sub.n > INT64_MAX - 256 ? INT64_MAX : sub.n + 256;
    for (;;) {
        int64_t rest = s.n - from, len = rest < w ? rest : w;
        const unsigned char *q = memmem(s.p + k_sz(from), k_sz(len), sub.p, k_sz(sub.n));
        if (q) return (int64_t)(q - s.p);
        if (len >= rest) return -1;
        from += len - sub.n + 1;
        w = w > INT64_MAX / 2 ? INT64_MAX : w * 2;
    }
}
#else
/* modo normal (m-b, r2): una sola llamada a memmem sobre el resto del texto, como antes de las ventanas (en glibc es lineal;
   las ventanas solo hacían falta bajo el interceptor de ASan y costaban hasta 1,8× en entradas con coincidencias densas) */
static int64_t k_t_next(ktext s, int64_t pos, ktext sub) {
    if (sub.n > s.n - pos) return -1;
    const unsigned char *q = memmem(s.p + k_sz(pos), k_sz(s.n - pos), sub.p, k_sz(sub.n));
    return q ? (int64_t)(q - s.p) : -1;
}
#endif
/* bytes de un carácter (1..4) que empieza en i; un byte que no empieza un carácter válido es un «carácter» de 1 byte */
static inline int64_t k_t_clen(ktext s, int64_t i) { int l = k_u8_len(s.p + k_sz(i), s.n - i); return l ? l : 1; }
static int64_t k_t_cps(ktext s) { int64_t c = 0; for (int64_t i = 0; i < s.n; i += k_t_clen(s, i)) c++; return c; }
""",
"list": r"""
static @LT@ k_t_list_new(int64_t n) {
    if (n <= 0) return (@LT@){0};
    @LT@ r = @LT@_grow((@LT@){0}, n);
    r.b->used = n; r.len = n;
    return r;
}
""",
"find": r"""
K_LIB @MI@ k_t_find(ktext s, ktext sub) {
    if (sub.n == 0) return (@MI@){ .has = true, .v = 0 };
    int64_t i = k_t_next(s, 0, sub);
    return i < 0 ? (@MI@){ .has = false } : (@MI@){ .has = true, .v = i };
}
""",
"chars": r"""
K_LIB @LT@ k_t_chars(ktext s) {
    int64_t cnt = k_t_cps(s);
    @LT@ r = k_t_list_new(cnt);
    int64_t k = 0;
    for (int64_t i = 0; i < s.n; ) { int64_t l = k_t_clen(s, i); r.b->data[k_sz(k++)] = k_t_piece(s, i, i + l); i += l; }
    return r;
}
""",
"split": r"""
K_LIB @LT@ k_t_split(ktext s, ktext sep) {
    if (sep.n == 0) {          /* separador vacío: un elemento por carácter (como chars; split("", "") == []) */
        int64_t cnt = k_t_cps(s);
        @LT@ r = k_t_list_new(cnt);
        int64_t k = 0;
        for (int64_t i = 0; i < s.n; ) { int64_t l = k_t_clen(s, i); r.b->data[k_sz(k++)] = k_t_piece(s, i, i + l); i += l; }
        return r;
    }
    int64_t cnt = 1, pos = 0, q;
    while ((q = k_t_next(s, pos, sep)) >= 0) { cnt++; pos = q + sep.n; }
    @LT@ r = k_t_list_new(cnt);
    int64_t k = 0; pos = 0;
    while ((q = k_t_next(s, pos, sep)) >= 0) { r.b->data[k_sz(k++)] = k_t_piece(s, pos, q); pos = q + sep.n; }
    r.b->data[k_sz(k)] = k_t_piece(s, pos, s.n);
    return r;
}
""",
"bytes": r"""
K_LIB @LI@ k_t_bytes(ktext s) {
    if (s.n <= 0) return (@LI@){0};
    @LI@ r = @LI@_grow((@LI@){0}, s.n);
    for (int64_t i = 0; i < s.n; i++) r.b->data[k_sz(i)] = s.p[k_sz(i)];
    r.b->used = s.n; r.len = s.n;
    return r;
}
""",
"join": r"""
K_LIB ktext k_t_join(@LT@ xs, ktext sep) {
    if (xs.len == 0) return K_EMPTY;
    if (xs.len == 1) return k_ret_Text(xs.b->data[0]);
    int64_t tot = 0;
    if (__builtin_mul_overflow(sep.n, xs.len - 1, &tot)) k_panic(0, "texto demasiado grande");
    for (int64_t i = 0; i < xs.len; i++) if (__builtin_add_overflow(tot, xs.b->data[k_sz(i)].n, &tot)) k_panic(0, "texto demasiado grande");
    if (tot == 0) return K_EMPTY;
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    unsigned char *w = nb->data;
    for (int64_t i = 0; i < xs.len; i++) {
        if (i && sep.n > 0) { memcpy(w, sep.p, k_sz(sep.n)); w += sep.n; }
        ktext e = xs.b->data[k_sz(i)];
        if (e.n > 0) { memcpy(w, e.p, k_sz(e.n)); w += e.n; }
    }
    return r;
}
""",
"replace": r"""
K_LIB ktext k_t_replace(ktext s, ktext a, ktext b) {
    if (a.n == 0) return k_ret_Text(s);       /* patrón vacío: no se cambia nada (Python insertaría entre cada carácter) */
    int64_t cnt = 0, pos = 0, q;
    while ((q = k_t_next(s, pos, a)) >= 0) { cnt++; pos = q + a.n; }
    if (cnt == 0) return k_ret_Text(s);
    int64_t tot, d;
    if (__builtin_sub_overflow(b.n, a.n, &d) || __builtin_mul_overflow(d, cnt, &d) || __builtin_add_overflow(s.n, d, &tot))
        k_panic(0, "texto demasiado grande");
    if (tot == 0) return K_EMPTY;
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    unsigned char *w = nb->data; pos = 0;
    while ((q = k_t_next(s, pos, a)) >= 0) {
        if (q > pos) { memcpy(w, s.p + k_sz(pos), k_sz(q - pos)); w += q - pos; }
        if (b.n > 0) { memcpy(w, b.p, k_sz(b.n)); w += b.n; }
        pos = q + a.n;
    }
    if (s.n > pos) memcpy(w, s.p + k_sz(pos), k_sz(s.n - pos));
    return r;
}
""",
"starts_with": r"""
static bool k_t_starts_with(ktext s, ktext p) { return p.n <= s.n && (p.n == 0 || memcmp(s.p, p.p, k_sz(p.n)) == 0); }
""",
"ends_with": r"""
static bool k_t_ends_with(ktext s, ktext p) { return p.n <= s.n && (p.n == 0 || memcmp(s.p + k_sz(s.n - p.n), p.p, k_sz(p.n)) == 0); }
""",
"case": r"""
static ktext k_t_case(ktext s, bool up) {      /* solo ASCII: los bytes >= 0x80 no cambian */
    unsigned char lo = up ? 'a' : 'A', hi = up ? 'z' : 'Z';
    int64_t i = 0;
    while (i < s.n && !(s.p[k_sz(i)] >= lo && s.p[k_sz(i)] <= hi)) i++;
    if (i == s.n) return k_ret_Text(s);
    ktbuf *nb; ktext r = k_t_alloc(s.n, &nb);
    memcpy(nb->data, s.p, k_sz(s.n));
    for (; i < s.n; i++) if (nb->data[k_sz(i)] >= lo && nb->data[k_sz(i)] <= hi) nb->data[k_sz(i)] = (unsigned char)(nb->data[k_sz(i)] ^ 0x20);
    return r;
}
""",
"upper": r"""
K_LIB ktext k_t_upper(ktext s) { return k_t_case(s, true); }
""",
"lower": r"""
K_LIB ktext k_t_lower(ktext s) { return k_t_case(s, false); }
""",
"ws": r"""
/* Unicode White_Space completo: U+0009–000D, 0020, 0085, 00A0, 1680, 2000–200A, 2028, 2029, 202F, 205F, 3000 */
static int k_t_ws_at(const unsigned char *p, int64_t n) {       /* bytes del espacio que empieza en p (0 si no hay) */
    if (n <= 0) return 0;
    unsigned c = p[0];
    if (c == 32 || (c >= 9 && c <= 13)) return 1;
    if (c == 0xC2) return (n >= 2 && (p[1] == 0x85 || p[1] == 0xA0)) ? 2 : 0;
    if (n < 3) return 0;
    if (c == 0xE1) return (p[1] == 0x9A && p[2] == 0x80) ? 3 : 0;
    if (c == 0xE2) {
        if (p[1] == 0x80) return ((p[2] >= 0x80 && p[2] <= 0x8A) || p[2] == 0xA8 || p[2] == 0xA9 || p[2] == 0xAF) ? 3 : 0;
        return (p[1] == 0x81 && p[2] == 0x9F) ? 3 : 0;
    }
    if (c == 0xE3) return (p[1] == 0x80 && p[2] == 0x80) ? 3 : 0;
    return 0;
}
static int k_t_ws_end(const unsigned char *p, int64_t n) {      /* bytes del espacio que termina en p+n (0 si no hay) */
    if (n >= 1 && k_t_ws_at(p + k_sz(n - 1), 1) == 1) return 1;
    if (n >= 2 && k_t_ws_at(p + k_sz(n - 2), 2) == 2) return 2;
    if (n >= 3 && k_t_ws_at(p + k_sz(n - 3), 3) == 3) return 3;
    return 0;
}
""",
"trim": r"""
static ktext k_t_trim_x(ktext s, bool st, bool en) {
    int64_t a = 0, b = s.n, l;
    if (st) while (a < b && (l = k_t_ws_at(s.p + k_sz(a), b - a)) > 0) a += l;
    if (en) while (b > a && (l = k_t_ws_end(s.p + k_sz(a), b - a)) > 0) b -= l;
    return k_t_sub(s, a, b);
}
K_LIB ktext k_t_trim(ktext s) { return k_t_trim_x(s, true, true); }
""",
"trim_start": r"""
K_LIB ktext k_t_trim_start(ktext s) {
    int64_t a = 0, l;
    while (a < s.n && (l = k_t_ws_at(s.p + k_sz(a), s.n - a)) > 0) a += l;
    return k_t_sub(s, a, s.n);
}
""",
"trim_end": r"""
K_LIB ktext k_t_trim_end(ktext s) {
    int64_t b = s.n, l;
    while (b > 0 && (l = k_t_ws_end(s.p, b)) > 0) b -= l;
    return k_t_sub(s, 0, b);
}
""",
"repeat": r"""
K_LIB ktext k_t_repeat(ktext s, int64_t n) {
    if (n <= 0 || s.n == 0) return K_EMPTY;
    if (n == 1) return k_ret_Text(s);
    int64_t tot;
    if (__builtin_mul_overflow(s.n, n, &tot)) k_panic(0, "texto demasiado grande");
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    if (s.n == 1) memset(nb->data, s.p[0], k_sz(tot));
    else {
        memcpy(nb->data, s.p, k_sz(s.n));
        int64_t have = s.n;
        while (have < tot) { int64_t c = have < tot - have ? have : tot - have; memcpy(nb->data + k_sz(have), nb->data, k_sz(c)); have += c; }
    }
    return r;
}
""",
"pad": r"""
/* relleno: p caracteres tomados cíclicamente de `fill` (desde su primer carácter); fill vacío o ancho <= largo: no se cambia */
static ktext k_t_pad(ktext s, int64_t w, ktext fill, bool left) {
    int64_t cps = k_t_cps(s);
    if (w <= cps || fill.n == 0) return k_ret_Text(s);
    int64_t p = w - cps, fcp = k_t_cps(fill), full = p / fcp, rem = p % fcp, rb = 0;
    for (int64_t j = 0; j < rem; j++) rb += k_t_clen(fill, rb);
    int64_t padb, tot;
    if (__builtin_mul_overflow(full, fill.n, &padb) || __builtin_add_overflow(padb, rb, &padb) || __builtin_add_overflow(padb, s.n, &tot))
        k_panic(0, "texto demasiado grande");
    ktbuf *nb; ktext r = k_t_alloc(tot, &nb);
    unsigned char *w0 = nb->data + (left ? 0 : k_sz(s.n));
    if (!left && s.n > 0) memcpy(nb->data, s.p, k_sz(s.n));
    if (fill.n == 1) memset(w0, fill.p[0], k_sz(padb));
    else {
        unsigned char *q = w0;
        for (int64_t j = 0; j < full; j++) { memcpy(q, fill.p, k_sz(fill.n)); q += fill.n; }
        if (rb > 0) memcpy(q, fill.p, k_sz(rb));
    }
    if (left && s.n > 0) memcpy(nb->data + k_sz(padb), s.p, k_sz(s.n));
    return r;
}
""",
"pad_left": r"""
K_LIB ktext k_t_pad_left(ktext s, int64_t w, ktext fill) { return k_t_pad(s, w, fill, true); }
""",
"pad_right": r"""
K_LIB ktext k_t_pad_right(ktext s, int64_t w, ktext fill) { return k_t_pad(s, w, fill, false); }
""",
"fmt_dec": r"""
/* fmt_dec(d, n): d con exactamente n decimales, redondeo bancario (mitad al par, como round); n < 0 se toma como 0; n > 12
   añade ceros a la derecha (un Dec solo tiene 12). Un resultado 0 no lleva signo («-0.00» no existe). */
/* (fuera de línea a propósito: con n constante gcc cree que el destino es más corto de lo que es y -Werror=stringop-overflow aborta) */
static __attribute__((noinline)) void k_t_zeros(unsigned char *p, int64_t n) { memset(p, '0', k_sz(n)); }
K_LIB ktext k_t_fmt_dec(kdec v, int64_t n) {
    int k = n < 0 ? 0 : (n > 12 ? 12 : (int)n);
    int64_t z = n > 12 ? n - 12 : 0;
    kud u = kd_abs(v), dv = 1, sc = 1;
    for (int i = k; i < 12; i++) dv *= 10;
    for (int i = 0; i < k; i++) sc *= 10;
    kud q = u / dv, r = u % dv;
    if (dv > 1) { kud half = dv / 2; if (r > half || (r == half && (q & 1))) q++; }
    kud ip = q / sc, fp = q % sc;
    char tmp[96]; int m = 0;
    if (v < 0 && q != 0) tmp[m++] = '-';
    char ib[48]; int in = 0;
    do { ib[in++] = (char)('0' + (int)(ip % 10)); ip /= 10; } while (ip);
    while (in) tmp[m++] = ib[--in];
    if (k > 0) {
        tmp[m++] = '.';
        for (int i = k - 1; i >= 0; i--) { tmp[m + i] = (char)('0' + (int)(fp % 10)); fp /= 10; }
        m += k;
    }
    int64_t tot;
    if (__builtin_add_overflow((int64_t)m, z, &tot)) k_panic(0, "texto demasiado grande");
    if (z == 0) return k_copy((const unsigned char *)tmp, m);
    ktbuf *nb; ktext rt = k_t_alloc(tot, &nb);
    memcpy(nb->data, tmp, (size_t)m);
    k_t_zeros(nb->data + m, z);
    return rt;
}
""",
}


