"""Corre no Google Colab: traduz as partes que o Tradutor de Livros (Mac) deixou no Google Drive.

Para cada livro em  /content/drive/MyDrive/TradutorLivros/<livro>/ :
  partes/NNN.pdf  →  resultados/NNN.pt.pdf   (com o progresso em estado/NNN.json)
A 1.ª parte é traduzida primeiro; as outras só depois de a aprovares no Mac (controlo.json).
Pode ser interrompido a qualquer momento: ao voltar a correr, continua onde ficou.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(os.environ.get("TRADUTOR_DRIVE_COLAB", "/content/drive/MyDrive/TradutorLivros"))
LOCAL = Path(os.environ.get("TRADUTOR_TMP", "/content/tradutor"))
MOTOR = Path(os.environ.get("TRADUTOR_MOTOR") or Path(__file__).resolve().parent / "motor.py")
ESPERA_APROVACAO = int(os.environ.get("TRADUTOR_ESPERA_APROVACAO", str(3 * 3600)))
INTERVALO = float(os.environ.get("TRADUTOR_INTERVALO", "20"))


def ler(f: Path) -> dict:
    try:
        return json.loads(f.read_text())
    except Exception:
        return {}


def escrever(f: Path, d: dict) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    tmp.replace(f)


def sinal_de_vida(texto=""):
    escrever(BASE / "colab.json", {"visto": time.time(), "texto": texto})


def traduzir(livro: Path, ped: dict, n: int) -> None:
    est_f = livro / "estado" / f"{n:03d}.json"
    entrada_drive = livro / "partes" / f"{n:03d}.pdf"
    trab = LOCAL / livro.name
    shutil.rmtree(trab / f"{n:03d}-pt", ignore_errors=True)
    trab.mkdir(parents=True, exist_ok=True)
    entrada = trab / f"{n:03d}.pdf"
    shutil.copyfile(entrada_drive, entrada)
    cmd = [sys.executable, str(MOTOR), str(entrada), str(trab / f"{n:03d}-pt"),
           "--servico", ped.get("servico", "google"), "--de", ped.get("de", "en"), "--para", ped.get("para", "pt"),
           "--qps", "4"]
    if ped.get("estilos"):
        cmd += ["--estilos"]
    cmd += ["--glossario-livro", str(livro / "glossario-do-livro.csv")]
    if ped.get("glossario") and (livro / "glossario.csv").exists():
        cmd += ["--glossario", str(livro / "glossario.csv")]
    print(f"  ▶ {ped.get('titulo', livro.name)} — parte {n}", flush=True)
    escrever(est_f, {"estado": "a traduzir", "pct": 0, "etapa": "A preparar o motor", "inicio": time.time()})
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=open(trab / f"{n:03d}.log", "w"), text=True)
    erro, ficheiro, ultimo = "", "", 0.0
    for linha in proc.stdout:
        try:
            m = json.loads(linha)
        except Exception:
            continue
        if m.get("tipo") == "progresso" and time.time() - ultimo > 5:
            ultimo = time.time()
            escrever(est_f, {"estado": "a traduzir", "pct": m.get("pct", 0), "etapa": m.get("etapa", "")})
            sinal_de_vida(f"parte {n}: {m.get('pct', 0)}%")
        elif m.get("tipo") == "erro":
            erro = m.get("texto", "erro")
        elif m.get("tipo") == "fim":
            ficheiro = m.get("ficheiro", "")
    proc.wait()
    if ficheiro and Path(ficheiro).exists() and not erro:
        shutil.copyfile(ficheiro, livro / "resultados" / f"{n:03d}.pt.pdf")
        escrever(est_f, {"estado": "feito", "pct": 100, "fim": time.time()})
        print(f"  ✓ parte {n} pronta", flush=True)
        return
    linhas = [l for l in (trab / f"{n:03d}.log").read_text(errors="ignore").splitlines() if l.strip()]
    if not erro:
        erro = linhas[-1] if linhas else f"O motor terminou com o código {proc.returncode}."
    detalhe = "\n".join(linhas[-15:])
    servico = ped.get("servico", "google")
    bloqueio = re.search(r"\b429\b|Too Many Requests|/sorry/|rate.?limit", erro + detalhe, re.I) or (
        servico in ("google", "bing") and re.search(r"RetryError|HTTPError", erro))
    anterior = ler(est_f)
    if bloqueio:
        vezes = anterior.get("bloqueios", 0) + 1
        if vezes <= 3:
            escrever(est_f, {"estado": "espera", "pct": 0, "ate": time.time() + 900, "bloqueios": vezes,
                             "etapa": f"o {servico} recusou pedidos ({vezes}.ª vez); nova tentativa em 15 min"})
            print(f"  ⏸ o {servico} recusou os pedidos do Colab: volto a tentar daqui a 15 minutos", flush=True)
            return
        erro = (f"O {servico} está a bloquear este Colab. Escolhe «SiliconFlowFree» em «Refazer com», "
                f"ou desliga e elimina o ambiente de execução do Colab (dá outro endereço) e tenta de novo. Detalhe: {erro}")
    escrever(est_f, {"estado": "erro", "erro": erro[:600], "detalhe": detalhe[-1500:]})
    print(f"  ✗ parte {n}: {erro[:200]}", flush=True)


def proxima() -> tuple[Path, dict, int] | str:
    """Próxima parte a traduzir, ou o motivo para esperar ("aprovacao", "espera", "nada")."""
    motivo = "nada"
    for livro in sorted(d for d in BASE.iterdir() if d.is_dir()) if BASE.exists() else []:
        ped, ctrl = ler(livro / "pedido.json"), ler(livro / "controlo.json")
        if not ped or ctrl.get("pausa"):
            continue
        for parte in ped.get("partes", []):
            n = parte["n"]
            est = ler(livro / "estado" / f"{n:03d}.json")
            if est.get("estado") == "feito" and (livro / "resultados" / f"{n:03d}.pt.pdf").exists():
                continue
            if est.get("estado") == "erro":
                continue  # o Mac apaga o estado quando pedes para repetir
            if est.get("estado") == "espera" and est.get("ate", 0) > time.time():
                motivo = "espera"
                break
            if n > 1 and not ctrl.get("aprovado"):
                motivo = "aprovacao" if motivo == "nada" else motivo
                break
            if not (livro / "partes" / f"{n:03d}.pdf").exists():
                motivo = "espera"
                break
            return livro, ped, n
    return motivo


def main():
    if not BASE.exists():
        print(f"Não há livros em {BASE}. Escolhe «No Google Colab» no Tradutor de Livros (Mac) primeiro.")
        return
    print("Tradutor de Livros — Colab. Podes deixar este separador aberto; o Mac mostra o progresso.\n", flush=True)
    desde_trabalho = time.time()
    while True:
        sinal_de_vida()
        r = proxima()
        if isinstance(r, tuple):
            traduzir(*r)
            desde_trabalho = time.time()
            continue
        if r == "nada":
            print("\nNada mais para traduzir. Podes fechar o Colab.", flush=True)
            sinal_de_vida("terminado")
            return
        if r == "aprovacao" and time.time() - desde_trabalho > ESPERA_APROVACAO:
            print("\nÀ espera da tua aprovação há muito tempo: paro aqui. Depois de aprovares, corre outra vez.")
            return
        sinal_de_vida("à espera da aprovação da 1.ª parte" if r == "aprovacao" else "à espera")
        time.sleep(INTERVALO)


if __name__ == "__main__":
    main()
