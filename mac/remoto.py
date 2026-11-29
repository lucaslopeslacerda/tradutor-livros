"""Tradução no Google Colab, com o Google Drive como caixa de correio.

O Mac põe as partes do livro em  <Google Drive>/TradutorLivros/<livro>/partes/NNN.pdf
e um pedido.json. O caderno do Colab (colab_trabalhador.py) traduz cada parte e devolve
resultados/NNN.pt.pdf, com o progresso em estado/NNN.json. O Mac espera por cada parte.

controlo.json (escrito pelo Mac): {"aprovado": bool, "pausa": bool}
colab.json   (escrito pelo Colab): {"visto": epoch} — sinal de vida
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

PASTA_COLAB = "TradutorLivros"
NOMES_MEU_DISCO = ("My Drive", "O meu disco", "Meu Drive", "Mi unidad", "Mon Drive", "Il mio Drive")


def pasta_drive() -> Path | None:
    """A pasta do Google Drive no Mac (app Google Drive para computador)."""
    forcada = os.environ.get("TRADUTOR_DRIVE")
    if forcada:
        Path(forcada).mkdir(parents=True, exist_ok=True)
        return Path(forcada)
    raiz = Path.home() / "Library" / "CloudStorage"
    if not raiz.exists():
        return None
    for conta in sorted(raiz.glob("GoogleDrive-*")):
        for nome in NOMES_MEU_DISCO:
            if (conta / nome).is_dir():
                return conta / nome
        for d in sorted(conta.iterdir()):
            if d.is_dir() and not d.name.startswith(".") and "partilh" not in d.name.lower() and "shared" not in d.name.lower():
                return d
    return None


def pasta_trabalho(lid: str) -> Path | None:
    d = pasta_drive()
    return (d / PASTA_COLAB / lid) if d else None


def _ler(f: Path) -> dict:
    try:
        return json.loads(f.read_text())
    except Exception:
        return {}


def _escrever(f: Path, dados: dict) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1))
    tmp.replace(f)


def preparar(e: dict, pasta_local: Path, glossario: Path | None, extrair) -> Path:
    """Copia as partes e o pedido para o Drive (só o que ainda lá não está)."""
    w = pasta_trabalho(e["id"])
    if w is None:
        raise RuntimeError("Não encontrei o Google Drive neste Mac. Instala a app Google Drive para computador.")
    (w / "partes").mkdir(parents=True, exist_ok=True)
    (w / "resultados").mkdir(exist_ok=True)
    (w / "estado").mkdir(exist_ok=True)
    for p in e["splits"]:
        local = pasta_local / "partes" / f"{p['n']:03d}.pdf"
        local.parent.mkdir(exist_ok=True)
        if not local.exists():
            extrair(pasta_local / "original.pdf", p["inicio"], p["fim"], local)
        alvo = w / "partes" / local.name
        if not alvo.exists() or alvo.stat().st_size != local.stat().st_size:
            shutil.copyfile(local, alvo)
    if glossario and glossario.exists() and e["opcoes"].get("glossario"):
        shutil.copyfile(glossario, w / "glossario.csv")
    o = e["opcoes"]
    _escrever(w / "pedido.json", {
        "titulo": e["info"]["titulo"], "servico": o.get("servico_colab", "google"), "de": o["de"], "para": o["para"],
        "glossario": bool(o.get("glossario")), "estilos": bool(o.get("estilos")), "atualizado": time.time(),
        "partes": [{"n": p["n"], "paginas": p["fim"] - p["inicio"] + 1, "titulo": p["titulo"]} for p in e["splits"]]})
    controlo(e["id"], aprovado=e.get("fase") not in ("indice", "amostra", "amostra_pronta"))
    return w


def controlo(lid: str, **mudancas) -> None:
    w = pasta_trabalho(lid)
    if w is None:
        return
    c = _ler(w / "controlo.json")
    c.update(mudancas)
    _escrever(w / "controlo.json", c)


def repetir(lid: str, n: int) -> None:
    """Para o Colab voltar a traduzir uma parte: apaga o resultado e o estado dela."""
    w = pasta_trabalho(lid)
    if w is None:
        return
    for f in (w / "resultados" / f"{n:03d}.pt.pdf", w / "estado" / f"{n:03d}.json"):
        try:
            f.unlink()
        except FileNotFoundError:
            pass


def visto(lid: str) -> float | None:
    """Quando o Colab deu sinal de vida pela última vez."""
    d = pasta_drive()
    if d is None:
        return None
    return _ler(d / PASTA_COLAB / "colab.json").get("visto")


def esperar_parte(e: dict, p: dict, destino: Path, gravar, parar) -> tuple[str, str]:
    """Espera que o Colab devolva a parte. Devolve ("feito"|"erro"|"parado", mensagem)."""
    w = pasta_trabalho(e["id"])
    res = w / "resultados" / f"{p['n']:03d}.pt.pdf"
    est_f = w / "estado" / f"{p['n']:03d}.json"
    ultimo = None
    while True:
        if parar():
            return "parado", ""
        est = _ler(est_f)
        if est.get("estado") == "feito" and res.exists():
            try:
                shutil.copyfile(res, destino)
                return "feito", ""
            except OSError:
                pass  # o ficheiro ainda está a chegar do Drive
        if est.get("estado") == "erro":
            if est.get("detalhe"):
                p["detalhe"] = est["detalhe"]
            return "erro", est.get("erro", "Erro no Colab")
        info = (est.get("pct", 0), est.get("etapa", ""), est.get("estado", ""))
        if info != ultimo:
            ultimo = info
            p["pct"] = est.get("pct", 0)
            etapa = est.get("etapa") or ("à espera do Colab" if not est else "")
            if est.get("estado") == "espera":
                etapa = "o Google pediu uma pausa; o Colab tenta outra vez sozinho"
            p["etapa"] = etapa
            gravar(e)
        time.sleep(3)
