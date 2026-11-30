"""Motor de teste: não traduz nada, só copia a parte e escreve «[PT]» em cada página.
Usado com TRADUTOR_FALSO=1 para testar o servidor sem internet.
TRADUTOR_FALHAR=3 faz a parte 3 falhar."""
import json
import os
import sys
import time
from pathlib import Path

import pymupdf

entrada, saida = Path(sys.argv[1]), Path(sys.argv[2])
saida.mkdir(parents=True, exist_ok=True)
falhar = os.environ.get("TRADUTOR_FALHAR", "")
bloq = os.environ.get("TRADUTOR_429", "")
marca = entrada.parent / "ja429"
if bloq and entrada.stem == f"{int(bloq):03d}" and not marca.exists():
    marca.write_text("1")
    print(json.dumps({"tipo": "erro", "texto": "HTTPError: 429 Client Error: Too Many Requests"}), flush=True)
    sys.exit(2)
if falhar and entrada.stem == f"{int(falhar):03d}":
    print(json.dumps({"tipo": "erro", "texto": "Erro simulado"}), flush=True)
    sys.exit(2)
for _ in range(3000):
    print("INFO " + "x" * 100, file=sys.stderr)
doc = pymupdf.open(entrada)
for i, p in enumerate(doc):
    p.insert_text((20, 20), "[PT] página traduzida", fontsize=9, color=(1, 0, 0))
    print(json.dumps({"tipo": "progresso", "pct": int(100 * (i + 1) / doc.page_count), "etapa": "Traduzir"}), flush=True)
    time.sleep(float(os.environ.get("TRADUTOR_LENTO", "0.05")))
out = saida / f"{entrada.stem}.pt.mono.pdf"
doc.save(out)
print(json.dumps({"tipo": "fim", "ficheiro": str(out)}), flush=True)
