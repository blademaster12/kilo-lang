#!/usr/bin/env python3
"""Valida gen_prop.py: cada mutante de tenaxo.py rompe la regla de propiedad en un sitio; prop_diff.py debe encontrarlo.
  prop_mutantes.py [SEMILLAS] [--dir CARPETA] [--solo N]"""
import os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(HERE, "..", "..", "tenaxo.py"), encoding="utf-8").read()
M = [
    ("temporal cedido sin anular", '            return f"{c} = {self.zero(t)};"\n        key', '            return f"(void){c};"\n        key'),
    ("variable cedida sin anular", 'return f"{c} = {self.zero(t)};" if self.own_var_c(node["name"]) == c else None', 'return f"(void){c};" if self.own_var_c(node["name"]) == c else None'),
    ("campo cedido sin anular", '        return f"{p} = {self.zero(t)};"', '        return f"(void){p};"'),
    ("cede una variable viva después", 'if n not in out and n + "*" not in out and not any(q in out for q in self.prefixes(n)))', ")"),
    ("cede una variable con un campo vivo", ' and n + "*" not in out', ""),
    ("cede un campo con la variable viva", " and not any(q in out for q in self.prefixes(n)))", ")"),
    ("cede con una lectura posterior en la expresión", "if all(post[r] < t_use for r in reads.get(n, ())):", "if True:"),
    ("cede con dos usos completos", "if len(us) != 1 or v in blocked", "if v in blocked"),
    ("cede lo que captura una lambda", "len(us) != 1 or v in blocked or", "len(us) != 1 or"),
    ("cede un campo y la variable entera", " or any(q in full for q in self.prefixes(n)):", ":"),
    ("elemento leído sin retener", "if key is not None and self.managed(t) and any(self.ceded(q)", "if False and any(self.ceded(q)"),
    ("campo leído sin retener", "if gone and self.managed(t) else self.temp(t, c)", "if False else self.temp(t, c)"),
    ("consumidor que no retiene lo que no se cede", "        return self.retain(t, c), None\n\n    def take", "        return c, None\n\n    def take"),
    ("campo sacado de un temporal sin anular", 'return self.make(ft, c, [f"{c} = {self.zero(ft)};"]), ft', "return self.make(ft, c, []), ft"),
    ("? sin anular el envoltorio", 'return self.make(t[1], f"({c}).v", [z]), t[1]', 'return self.make(t[1], f"({c}).v", []), t[1]'),
    ("temporal dueño que nadie suelta", '{n} KCLEAN(k_relp_{self.mangle(t)}) = {code};")\n            self.own', '{n} = {code};")\n            self.own'),
    ("push en el sitio sobre un búfer compartido", "if (xs.b && xs.b->h.rc == 1) {{", "if (xs.b) {{"),
    ("put en el sitio sobre un Map compartido", "if (m.b->h.rc != 1) {{ {m} r = {m}_put(", "if (0) {{ {m} r = {m}_put("),
    ("clave repetida sin soltar", '(void)old; {lk_("k")} return; }}', "(void)old; return; }}"),
    ("fold no recibe la referencia del inicial", "(ic,), post = self.take([(args[1], init[0], rt)])", "(ic,), post = (init[0],), []"),
    ("sujeto de match sin referencia propia", "self.stmt_close(mark, [(t, name, *self.consume(node, c, t))])", "self.stmt_close(mark, [(t, name, c, None)])"),
    ("cola: argumento prestado soltado antes de tiempo", "v, z = (c, None) if owned_type(pt) else self.consume(a, c, pt)", "v, z = c, None"),
    ("prefijo compartido con elemento que contiene la lista", 'share = "0" if self.list_may_cycle(t) else "1"', 'share = "1"'),
    ("B1 de r3: la actualización de dentro de una lambda borra la de fuera, sin comprobarlo",
     SRC[SRC.index("        finally:\n            self.upd = outer\n"):SRC.index("        return () if mark[2] else (c, t)\n") + 41],
     "        finally:\n            self.upd = None\n        return ()\n"),
]


def main(a):
    n = a[0] if a and a[0].isdigit() else "150"
    d = a[a.index("--dir") + 1] if "--dir" in a else "/tmp/tenaxo-mut"
    solo = int(a[a.index("--solo") + 1]) if "--solo" in a else None
    os.makedirs(d, exist_ok=True)
    vivos = 0
    for i, (name, old, new) in enumerate(M):
        if solo is not None and i != solo:
            continue
        assert SRC.count(old) == 1, (name, SRC.count(old))
        p = os.path.join(d, f"mut{i}.py")
        open(p, "w", encoding="utf-8").write(SRC.replace(old, new))
        t = time.time()
        r = subprocess.run([sys.executable, os.path.join(HERE, "prop_diff.py"), "0", n, "--tenaxo", p, "--ref", os.path.join(HERE, "..", "..", "tenaxo.py"),
                            "--dir", os.path.join(d, "p"), "--modo", "san", "--para"], capture_output=True, text=True)
        hit = [l for l in r.stdout.splitlines() if l.startswith(("DIF", "GCC"))]
        vivos += not hit
        print(f"{i:2} {'cazado' if hit else 'VIVO  '} {time.time() - t:5.0f} s  {name}: {(hit or r.stdout.splitlines()[-1:] or [r.stderr[-300:]])[0][:150]}", flush=True)
    print(f"mutantes: {len(M) if solo is None else 1}, vivos: {vivos}")
    return 1 if vivos else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
