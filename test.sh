#!/bin/sh
# Tests de Kilo: ejemplos con salida esperada + errores con su código.
cd "$(dirname "$0")"; ok=0; bad=0
t() { if [ "$2" = "$3" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "FALLO $1: esperado [$3] obtenido [$2]"; fi; }
t hola "$(./kilo.py run ejemplos/hola.kilo)" "Hola, soy Kilo"
t funding "$(./kilo.py run ejemplos/funding.kilo | tail -1)" "0.1 + 0.2 = 0.3"
t apr "$(./kilo.py run ejemplos/funding.kilo | head -1)" "BTC  APR: 0.1095 -> pagan los largos"
t fib92 "$(./kilo.py run ejemplos/fibonacci.kilo | tail -1)" "fib 92 = 7540113804746346429"
t finanzas "$(./kilo.py run ejemplos/finanzas/main.kilo | head -1)" "BTC  APR: 0.1095 -> pagan los largos"
t overflow "$(./kilo.py run ejemplos/desbordamiento.kilo 2>&1 >/dev/null; echo $?)" "kilo: error en línea 8: desbordamiento en + (Int)
70"
t divcero "$(./kilo.py run ejemplos/division_cero.kilo 2>&1; echo $?)" "kilo: error en línea 4: división por cero
70"
t pruebas "$(./kilo.py test ejemplos/pruebas.kilo | tail -1)" "3 pasados, 0 fallados"
t pruebas_run "$(./kilo.py run ejemplos/pruebas.kilo | head -1)" "limita(15, 0, 10) = 10"
t fmt_check "$(./kilo.py fmt ejemplos/pruebas.kilo --check; echo $?)" "0"
t fmt_idem "$(./kilo.py fmt ejemplos/pruebas.kilo | cmp - ejemplos/pruebas.kilo; echo $?)" "0"
t test_falla "$(./kilo.py test tests/h8/falla.kilo | tail -1)" "1 pasados, 2 fallados"
t test_falla_rc "$(./kilo.py test tests/h8/falla.kilo >/dev/null; echo $?)" "1"
t test_ok_rc "$(./kilo.py test ejemplos/pruebas.kilo >/dev/null; echo $?)" "0"
t panico_sin_salto "$(./kilo.py test tests/h8/fix2_panico_rapido.kilo --allow stderr | head -6)" "  PÁNICO  sin_salto
          kilo: error en línea 15: división por cero
  PÁNICO  progreso
          kilo: error en línea 24: división por cero
  PÁNICO  falsifica
          kilo: error en línea 31: división por cero"
t ident_enorme "$(python3 -c 'print("fn main() {\n    print(" + "x" * 5000 + ")\n}")' > /tmp/kilo-test-sh-$$.kilo; ./kilo.py check /tmp/kilo-test-sh-$$.kilo 2>&1 | awk '{ print (length($0) < 1600) }' | head -1; rm -f /tmp/kilo-test-sh-$$.kilo)" "1"
for f in tests/errores/*.kilo; do
  code=$(basename "$f" | cut -d_ -f1)
  got=$(./kilo.py check "$f" --json | python3 -c 'import sys,json;print(json.load(sys.stdin)["code"])')
  t "$f" "$got" "$code"
done
echo "tests: $ok OK, $bad fallos"; [ $bad -eq 0 ]
