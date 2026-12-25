#!/bin/sh
# Tests de Tenaxo: ejemplos con salida esperada + errores con su código.
cd "$(dirname "$0")"; ok=0; bad=0
t() { if [ "$2" = "$3" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "FALLO $1: esperado [$3] obtenido [$2]"; fi; }
t hola "$(./tenaxo.py run ejemplos/hola.tnax)" "Hola, soy Tenaxo"
t funding "$(./tenaxo.py run ejemplos/funding.tnax | tail -1)" "0.1 + 0.2 = 0.3"
t apr "$(./tenaxo.py run ejemplos/funding.tnax | head -1)" "BTC  APR: 0.1095 -> pagan los largos"
t fib92 "$(./tenaxo.py run ejemplos/fibonacci.tnax | tail -1)" "fib 92 = 7540113804746346429"
t finanzas "$(./tenaxo.py run ejemplos/finanzas/main.tnax | head -1)" "BTC  APR: 0.1095 -> pagan los largos"
t overflow "$(./tenaxo.py run ejemplos/desbordamiento.tnax 2>&1 >/dev/null; echo $?)" "tenaxo: error en línea 8: desbordamiento en + (Int)
70"
t divcero "$(./tenaxo.py run ejemplos/division_cero.tnax 2>&1; echo $?)" "tenaxo: error en línea 4: división por cero
70"
t pruebas "$(./tenaxo.py test ejemplos/pruebas.tnax | tail -1)" "3 pasados, 0 fallados"
t pruebas_run "$(./tenaxo.py run ejemplos/pruebas.tnax | head -1)" "limita(15, 0, 10) = 10"
t fmt_check "$(./tenaxo.py fmt ejemplos/pruebas.tnax --check; echo $?)" "0"
t fmt_idem "$(./tenaxo.py fmt ejemplos/pruebas.tnax | cmp - ejemplos/pruebas.tnax; echo $?)" "0"
t test_falla "$(./tenaxo.py test tests/h8/falla.tnax | tail -1)" "1 pasados, 2 fallados"
t test_falla_rc "$(./tenaxo.py test tests/h8/falla.tnax >/dev/null; echo $?)" "1"
t test_ok_rc "$(./tenaxo.py test ejemplos/pruebas.tnax >/dev/null; echo $?)" "0"
t panico_sin_salto "$(./tenaxo.py test tests/h8/fix2_panico_rapido.tnax --allow stderr | head -6)" "  PÁNICO  sin_salto
          tenaxo: error en línea 15: división por cero
  PÁNICO  progreso
          tenaxo: error en línea 24: división por cero
  PÁNICO  falsifica
          tenaxo: error en línea 31: división por cero"
t ident_enorme "$(python3 -c 'print("fn main() {\n    print(" + "x" * 5000 + ")\n}")' > /tmp/tenaxo-test-sh-$$.tnax; ./tenaxo.py check /tmp/tenaxo-test-sh-$$.tnax 2>&1 | awk '{ print (length($0) < 1600) }' | head -1; rm -f /tmp/tenaxo-test-sh-$$.tnax)" "1"
for f in tests/errores/*.tnax; do
  code=$(basename "$f" | cut -d_ -f1)
  got=$(./tenaxo.py check "$f" --json | python3 -c 'import sys,json;print(json.load(sys.stdin)["code"])')
  t "$f" "$got" "$code"
done
echo "tests: $ok OK, $bad fallos"; [ $bad -eq 0 ]
