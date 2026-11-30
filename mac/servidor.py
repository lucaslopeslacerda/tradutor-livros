"""Tradutor de Livros (Mac): servidor local que guia a tradução de um livro em PDF.

  1. analisa o livro e divide-o em partes (capítulos);
  2. traduz o índice com o Google Tradutor ou o Gemini;
  3. traduz a 1.ª parte e espera que a aproves;
  4. traduz parte a parte (um erro só afeta essa parte; retoma onde ficou);
  5. une as partes e espera pela tua aprovação;
  6. faz OCR das páginas digitalizadas e liga o índice às páginas.

Abre em http://127.0.0.1:8765 (o ícone «Tradutor de Livros» faz isso).
Os livros ficam em ~/Tradutor de Livros/.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
from pathlib import Path

import pymupdf
import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

import livro
import remoto

AQUI = Path(__file__).resolve().parent
PASTA = Path(os.environ.get("TRADUTOR_PASTA", Path.home() / "Tradutor de Livros"))
PASTA.mkdir(parents=True, exist_ok=True)
CONFIG = PASTA / "config.json"
GLOSSARIO = AQUI / "glossario-eletrotecnia.csv"
FALSO = bool(os.environ.get("TRADUTOR_FALSO"))  # testes: não chama a internet
PORTA = int(os.environ.get("TRADUTOR_PORTA", "8765"))
VERSAO = "2026-11-30.4"
COLAB_URL = "https://colab.research.google.com/github/lucaslopeslacerda/tradutor-livros/blob/main/mac/Tradutor_Colab.ipynb"

trinco = threading.RLock()
acordar = threading.Event()
processo_atual: dict = {}


def parar_processo(proc, espera: float = 5) -> None:
    """Para o motor e tudo o que ele lançou: SIGTERM ao grupo e, se não sair, SIGKILL."""
    import signal
    if not proc or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass

    def matar():
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    threading.Timer(espera, matar).start()


# ----------------------------------------------------------------------------- guardar
def ler_config() -> dict:
    try:
        c = json.loads(CONFIG.read_text())
    except Exception:
        c = {}
    c.setdefault("chave_gemini", "")
    c.setdefault("chave_deepseek", "")
    c.setdefault("modelo_gemini", "gemini-3.8-flash")
    c.setdefault("modelo_agy", "")  # vazio = o modelo que o Antigravity CLI escolher
    return c


def tem_agy() -> bool:
    try:
        from agy_ponte import encontrar_agy
        return bool(encontrar_agy())
    except Exception:
        return False


def pasta_livro(lid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]{1,80}", lid):
        raise HTTPException(404, "Livro não encontrado")
    return PASTA / lid


LIVROS: dict[str, dict] = {}  # o mesmo objeto é partilhado pelo trabalhador e pela API


def ler(lid: str) -> dict:
    with trinco:
        if lid in LIVROS:
            return LIVROS[lid]
        f = pasta_livro(lid) / "estado.json"
        if not f.exists():
            raise HTTPException(404, "Livro não encontrado")
        LIVROS[lid] = json.loads(f.read_text())
        return LIVROS[lid]


def gravar(e: dict) -> None:
    with trinco:
        if e.get("fase") == "apagar" and e["id"] not in LIVROS:
            return
        f = pasta_livro(e["id"]) / "estado.json"
        if not f.parent.exists():
            return
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(e, ensure_ascii=False, indent=1))
        tmp.replace(f)


def registar(e: dict, msg: str) -> None:
    e.setdefault("registo", []).append(time.strftime("%H:%M:%S ") + msg)
    e["registo"] = e["registo"][-60:]


def todos() -> list[dict]:
    out = []
    for d in sorted(PASTA.iterdir()):
        if (d / "estado.json").exists():
            try:
                out.append(ler(d.name))
            except Exception:
                pass
    return sorted(out, key=lambda e: -e.get("criado", 0))


def slug(nome: str) -> str:
    s = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:50] or "livro"
    base, k = s, 2
    while (PASTA / s).exists():
        s = f"{base}-{k}"
        k += 1
    return s


# ----------------------------------------------------------------------------- passos
def traduzir_titulos(e: dict, textos: list[str]) -> list[str]:
    if FALSO:
        return ["PT " + t for t in textos]
    c = ler_config()
    gl = livro.ler_glossario(GLOSSARIO) if e["opcoes"].get("glossario") else []
    return livro.traduzir_textos(textos, e["opcoes"]["via_indice"], e["opcoes"]["de"], e["opcoes"]["para"],
                                 c["chave_gemini"], c["modelo_gemini"], gl)


def passo_indice(e: dict) -> None:
    ents = e["info"]["entradas"]
    titulos = list(dict.fromkeys(x["titulo"] for x in ents))
    esquema = list(dict.fromkeys(t for _, t, _ in e["info"]["esquema"]))
    nomes = {"gemini": "o Gemini", "google": "o Google Tradutor", "siliconflowfree": "o SiliconFlowFree", "agy": "o Antigravity CLI"}
    registar(e, f"A traduzir o índice ({len(titulos)} linhas) e {len(esquema)} marcadores com "
                f"{nomes.get(e['opcoes']['via_indice'], e['opcoes']['via_indice'])}.")
    gravar(e)
    # se o tradutor escolhido falhar (bloqueio, sobrecarga), tenta os outros antes de desistir
    escolhido = e["opcoes"]["via_indice"]
    ordem = [escolhido] + [v for v in ("siliconflowfree", "google", "gemini") if v != escolhido]
    if not ler_config()["chave_gemini"]:
        ordem = [v for v in ordem if v != "gemini"]
    erros = []
    for via in ordem:
        try:
            e["opcoes"]["via_indice"] = via
            tr = traduzir_titulos(e, titulos + esquema)
            break
        except Exception as err:  # noqa: BLE001
            msg = f"{type(err).__name__}: {str(err)[:160]}"
            erros.append(f"{nomes.get(via, via)}: {msg}")
            registar(e, f"O índice falhou com {nomes.get(via, via)} ({msg}). A tentar outro tradutor.")
            gravar(e)
    else:
        e["opcoes"]["via_indice"] = escolhido
        raise RuntimeError("Nenhum tradutor conseguiu traduzir o índice agora — " + " | ".join(erros))
    e["trad_indice"] = dict(zip(titulos, tr[:len(titulos)]))
    e["trad_esquema"] = dict(zip(esquema, tr[len(titulos):]))
    registar(e, "Índice traduzido.")


def correr_remoto(e: dict, p: dict) -> None:
    """A parte é traduzida no Google Colab: põe-na no Google Drive e espera pelo resultado."""
    d = pasta_livro(e["id"])
    remoto.preparar(e, d, GLOSSARIO, livro.extrair)
    final = d / "partes" / f"{p['n']:03d}.pt.pdf"
    p.update(estado="a traduzir", pct=0, erro="", etapa="à espera do Colab")
    inicio = time.time()
    gravar(e)
    st, msg = remoto.esperar_parte(e, p, final, gravar,
                                   parar=lambda: e.get("fase") == "apagar" or bool(e.get("pausar")) or bool(e.get("parar_espera")))
    e.pop("parar_espera", None)
    if st == "parado":
        p.update(estado="pendente", pct=0, etapa="")
        return
    p["segundos"] = round(time.time() - inicio)
    if st == "feito":
        n_esperado = p["fim"] - p["inicio"] + 1
        n = pymupdf.open(final).page_count
        if n == n_esperado:
            p.update(estado="feito", pct=100, ficheiro=str(final), erro="", etapa="")
            registar(e, f"Parte {p['n']} traduzida no Colab.")
            return
        msg = f"A tradução saiu com {n} páginas em vez de {n_esperado}."
    p.update(estado="erro", erro=msg or "Erro no Colab", tentativas=p.get("tentativas", 0) + 1)
    registar(e, f"Parte {p['n']} falhou no Colab: {p['erro']}")


def correr_motor(e: dict, p: dict) -> None:
    """Traduz uma parte num processo à parte (ou no Colab, se for essa a escolha)."""
    if e["opcoes"].get("onde") == "colab":
        return correr_remoto(e, p)
    d = pasta_livro(e["id"])
    entrada = d / "partes" / f"{p['n']:03d}.pdf"
    saida = d / "partes" / f"{p['n']:03d}-pt"
    entrada.parent.mkdir(exist_ok=True)
    if not entrada.exists():
        livro.extrair(d / "original.pdf", p["inicio"], p["fim"], entrada)
    if saida.exists():
        shutil.rmtree(saida)
    o, c = e["opcoes"], ler_config()
    if FALSO:
        cmd = [sys.executable, str(AQUI / "testes" / "motor_falso.py"), str(entrada), str(saida)]
    else:
        cmd = [sys.executable, str(AQUI / "motor.py"), str(entrada), str(saida), "--servico", o["servico"],
               "--de", o["de"], "--para", o["para"]]
        if o["servico"] == "gemini":
            cmd += ["--chave", c["chave_gemini"], "--modelo", c["modelo_gemini"]]
        if o["servico"] == "deepseek":
            cmd += ["--chave", c["chave_deepseek"]]
        if o["servico"] == "agy" and c["modelo_agy"]:
            cmd += ["--modelo", c["modelo_agy"]]
        if o.get("glossario") and GLOSSARIO.exists():
            cmd += ["--glossario", str(GLOSSARIO)]
        cmd += ["--glossario-livro", str(d / "glossario-do-livro.csv")]
        if o.get("estilos"):
            cmd += ["--estilos"]
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        cmd = ["caffeinate", "-i"] + cmd  # o Mac não adormece enquanto traduz
    p.update(estado="a traduzir", pct=0, erro="", etapa="")
    inicio = time.time()
    gravar(e)
    # o motor escreve muito no stderr: vai para um ficheiro (um PIPE por ler enche e bloqueia o motor)
    registo_motor = d / "partes" / f"{p['n']:03d}.log"
    logf = open(registo_motor, "w")
    # grupo de processos próprio: pausar/apagar param o caffeinate, o motor e os pedidos que ele lançou (agy…)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=logf, text=True, cwd=str(AQUI),
                            env=dict(os.environ, TRADUTOR_LIVRO=e["id"], TRADUTOR_PASTA=str(PASTA)),
                            start_new_session=True)
    processo_atual[e["id"]] = proc
    erro, ficheiro = "", ""
    for linha in proc.stdout:
        try:
            m = json.loads(linha)
        except Exception:
            continue
        if m.get("tipo") == "progresso":
            with trinco:
                p["pct"], p["etapa"] = m.get("pct", 0), m.get("etapa", "")
                gravar(e)
        elif m.get("tipo") == "etapa":
            p["etapa"] = m.get("texto", "")
        elif m.get("tipo") == "erro":
            erro = m.get("texto", "erro")
        elif m.get("tipo") == "fim":
            ficheiro = m.get("ficheiro", "")
    proc.wait()
    logf.close()
    processo_atual.pop(e["id"], None)
    if e.get("pausar"):
        # pausa imediata: o motor foi interrompido; esta parte volta a «por traduzir» e repete-se ao continuar
        p.update(estado="pendente", pct=0, erro="", etapa="")
        registar(e, f"Parte {p['n']} interrompida pela pausa (volta a ser traduzida ao continuar).")
        return
    if not erro and proc.returncode:
        linhas = [l for l in registo_motor.read_text(errors="ignore").strip().splitlines() if l.strip()]
        erro = (linhas[-1] if linhas else f"O motor terminou com o código {proc.returncode}.")[:400]
    p["segundos"] = round(time.time() - inicio)
    if ficheiro and Path(ficheiro).exists() and not erro:
        final = d / "partes" / f"{p['n']:03d}.pt.pdf"
        shutil.move(ficheiro, final)
        n_esperado = p["fim"] - p["inicio"] + 1
        n = pymupdf.open(final).page_count
        if n != n_esperado:
            erro = f"A tradução saiu com {n} páginas em vez de {n_esperado}."
        else:
            p.update(estado="feito", pct=100, ficheiro=str(final), erro="")
            registar(e, f"Parte {p['n']} traduzida em {p['segundos']} s.")
            return
    if re.search(r"\b429\b|Too Many Requests|/sorry/|rate.?limit|RESOURCE_EXHAUSTED", erro or "", re.I):
        # o serviço pediu para abrandar: a parte volta à fila e o livro espera antes de continuar
        # (no Antigravity CLI é quase sempre a quota da subscrição: espera mais tempo)
        minutos = 45 if o["servico"] in ("google", "bing") else 60 if o["servico"] == "agy" else 10
        e["espera_ate"] = time.time() + minutos * 60
        p.update(estado="pendente", pct=0, erro="", etapa="")
        registar(e, f"O serviço ({o['servico']}) pediu uma pausa (demasiados pedidos). Continua sozinho às "
                    f"{time.strftime('%H:%M', time.localtime(e['espera_ate']))}.")
        return
    p.update(estado="erro", erro=erro or "Sem ficheiro traduzido.", tentativas=p.get("tentativas", 0) + 1)
    registar(e, f"Parte {p['n']} falhou: {p['erro']}")


def criar_amostra(e: dict) -> None:
    """A 1.ª parte traduzida, já com o índice corrigido, para avaliares."""
    d = pasta_livro(e["id"])
    p = e["splits"][0]
    if p["estado"] != "feito":
        return
    doc = pymupdf.open(p["ficheiro"])
    por_pagina: dict[int, list] = {}
    for x in e["info"]["entradas"]:
        if p["inicio"] <= x["pagina"] <= p["fim"]:
            por_pagina.setdefault(x["pagina"] - p["inicio"], []).append(x)
    for pg, es in por_pagina.items():
        livro.reescrever_indice(doc[pg], es, e.get("trad_indice", {}))
    doc.save(d / "amostra.pdf", garbage=3, deflate=True)
    doc.close()


def passo_unir(e: dict) -> None:
    d = pasta_livro(e["id"])
    registar(e, "A unir as partes.")
    gravar(e)
    partes = [(p, p.get("ficheiro") if p["estado"] == "feito" else None) for p in e["splits"]]
    avisos = livro.unir(d / "original.pdf", partes, d / "unido.pdf", e["info"]["entradas"], e.get("trad_indice", {}))
    e["avisos"] = avisos
    registar(e, "Livro unido: falta a tua aprovação." + (f" Avisos: {len(avisos)}." if avisos else ""))


def passo_finalizar(e: dict) -> None:
    d = pasta_livro(e["id"])
    doc = pymupdf.open(d / "unido.pdf")
    registar(e, "OCR das páginas digitalizadas…")
    gravar(e)

    def prog(k, n):
        e["fase_txt"] = f"OCR: página {k} de {n}"
        gravar(e)

    ocr = 0 if FALSO else livro.fazer_ocr(doc, progresso=prog)
    if ocr == -1:
        registar(e, "OCR não disponível neste computador (falta o ocrmac); continuo sem OCR.")
        ocr = 0
    links = livro.ligar_indice(doc, e["info"]["entradas"], e.get("trad_indice", {}), e["info"]["esquema"],
                               e.get("trad_esquema", {}))
    nome = re.sub(r'[\\/:*?"<>|]+', "-", e["info"]["titulo"])[:90].strip() or e["id"]
    final = d / f"{nome} (PT).pdf"
    doc.save(final, garbage=3, deflate=True)
    doc.close()
    e["final"] = str(final)
    e["resumo"] = {"ocr": ocr, "links": links,
                   "marcadores": len(e["info"]["esquema"]) or len([x for x in e["info"]["entradas"] if x.get("destino") is not None and not x.get("lista")])}
    registar(e, f"Concluído: {links} linhas do índice ligadas às páginas, OCR em {ocr} páginas.")


# ----------------------------------------------------------------------------- o trabalhador
def proximo_trabalho():
    agora = time.time()
    for e in todos():
        if e.get("espera_ate", 0) > agora:
            continue
        if e.get("fase") in ("indice", "amostra", "traduzir", "unir", "finalizar"):
            return e["id"]
    return None


def trabalhador():
    while True:
        lid = proximo_trabalho()
        if not lid:
            acordar.wait(5)
            acordar.clear()
            continue
        try:
            e = ler(lid)
            fase = e["fase"]
            if e.get("pausar") and fase in ("indice", "amostra", "traduzir"):
                e["fase_antes_pausa"], e["fase"], e["pausar"] = fase, "pausa", False
                registar(e, "Em pausa: não está a gastar nada.")
                gravar(e)
                continue
            if fase == "indice":
                if e["info"]["entradas"] or e["info"]["esquema"]:
                    passo_indice(e)
                e["fase"] = "amostra"
            elif fase == "amostra":
                correr_motor(e, e["splits"][0])
                if e["splits"][0]["estado"] == "pendente":  # pausa (tua ou do serviço): volta a tentar mais tarde
                    gravar(e)
                    continue
                if e["splits"][0]["estado"] == "feito":
                    criar_amostra(e)
                e["fase"] = "amostra_pronta"
                registar(e, "1.ª parte pronta: falta a tua avaliação.")
            elif fase == "traduzir":
                if True:
                    pend = [p for p in e["splits"] if p["estado"] in ("pendente", "a traduzir")]
                    if pend:
                        correr_motor(e, pend[0])
                    else:
                        falhas = [p for p in e["splits"] if p["estado"] == "erro"]
                        if falhas and not e.get("unir_mesmo_assim"):
                            e["fase"] = "revisao"
                            registar(e, f"{len(falhas)} parte(s) com erro: tenta de novo ou une assim mesmo.")
                        else:
                            e["fase"] = "unir"
            elif fase == "unir":
                passo_unir(e)
                e["fase"] = "unido"
            elif fase == "finalizar":
                passo_finalizar(e)
                e["fase"] = "concluido"
            if e.get("fase") != "apagar":
                gravar(e)
        except Exception as err:  # noqa: BLE001
            try:
                e = ler(lid)
                e["fase_erro"] = e.get("fase")
                e["fase"] = "erro"
                e["erro"] = f"{type(err).__name__}: {err}"
                registar(e, "Erro: " + e["erro"])
                gravar(e)
            except Exception:
                traceback.print_exc()
            time.sleep(1)


# ----------------------------------------------------------------------------- API
app = FastAPI()


@app.get("/", response_class=HTMLResponse)
def pagina():
    return (AQUI / "pagina.html").read_text(encoding="utf-8")


@app.get("/api/ping")
def ping():
    return {"ok": True, "pasta": str(PASTA), "versao": VERSAO}


@app.get("/api/config")
def get_config():
    c = ler_config()
    drv = remoto.pasta_drive()
    return {"versao": VERSAO, "drive": str(drv) if drv else "", "colab_url": COLAB_URL, "tem_gemini": bool(c["chave_gemini"]), "tem_deepseek": bool(c["chave_deepseek"]),
            "tem_agy": tem_agy(), "modelo_agy": c["modelo_agy"],
            "modelo_gemini": c["modelo_gemini"], "pasta": str(PASTA), "glossario": GLOSSARIO.exists()}


# ----------------------------------------------------------------------------- consumo (Antigravity CLI)
def resumo_uso(dias: int = 7) -> dict:
    """Junta o registo da ponte (uso-agy.jsonl) por dia: pedidos, tokens e pausas por quota."""
    f = PASTA / "uso-agy.jsonl"
    hoje = time.strftime("%Y-%m-%d")
    lim = time.time() - (dias + 1) * 86400
    por_dia: dict[str, dict] = {}
    for d in range(dias - 1, -1, -1):
        k = time.strftime("%Y-%m-%d", time.localtime(time.time() - d * 86400))
        por_dia[k] = {"dia": k, "pedidos": 0, "erros": 0, "quota": 0, "in": 0, "out": 0, "think": 0, "total": 0, "seg": 0.0}
    if f.exists():
        for linha in f.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                x = json.loads(linha)
            except Exception:
                continue
            if x.get("t", 0) < lim:
                continue
            k = time.strftime("%Y-%m-%d", time.localtime(x["t"]))
            if k not in por_dia:
                continue
            d = por_dia[k]
            d["pedidos"] += 1
            d["erros"] += 0 if x.get("ok") else 1
            d["quota"] += 1 if x.get("quota") else 0
            for c in ("in", "out", "think", "total"):
                d[c] += int(x.get(c) or 0)
            d["seg"] += float(x.get("seg") or 0)
    lista = list(por_dia.values())
    soma = {c: sum(d[c] for d in lista) for c in ("pedidos", "erros", "quota", "in", "out", "think", "total")}
    return {"hoje": por_dia.get(hoje), "semana": soma, "dias": lista}


@app.get("/api/uso")
def get_uso():
    return resumo_uso()


@app.get("/api/uso/google")
def get_uso_google():
    try:
        from agy_ponte import quota_google
        return {"texto": quota_google()}
    except Exception as err:  # noqa: BLE001
        return {"texto": f"{type(err).__name__}: {err}"}


@app.post("/api/config")
async def set_config(req: Request):
    b = await req.json()
    c = ler_config()
    for k in ("chave_gemini", "chave_deepseek", "modelo_gemini", "modelo_agy"):
        if k in b and b[k] is not None:
            c[k] = str(b[k]).strip()
    CONFIG.write_text(json.dumps(c, indent=1))
    try:
        CONFIG.chmod(0o600)
    except Exception:
        pass
    return get_config()


def resumo(e: dict) -> dict:
    sp = e["splits"]
    feitas = [p for p in sp if p["estado"] == "feito"]
    pags = lambda ps: sum(p["fim"] - p["inicio"] + 1 for p in ps)  # noqa: E731
    seg = sum(p.get("segundos", 0) for p in feitas)
    falta = pags([p for p in sp if p["estado"] != "feito"])
    eta = round(seg / pags(feitas) * falta) if feitas and pags(feitas) else None
    info = {k: v for k, v in e["info"].items() if k not in ("entradas", "esquema", "mapa")}
    info["n_entradas"] = len(e["info"]["entradas"])
    info["n_marcadores"] = len(e["info"]["esquema"])
    info["mapa_incerto"] = bool(e["info"].get("mapa", {}).get("incerto"))
    extra = {}
    if e.get("opcoes", {}).get("onde") == "colab":
        extra["colab_visto"] = remoto.visto(e["id"])
    return {**{k: v for k, v in e.items() if k not in ("info", "trad_esquema")}, "info": info, **extra,
            "progresso": round(100 * pags(feitas) / max(1, pags(sp))), "eta": eta}


@app.get("/api/livros")
def listar():
    return [resumo(e) for e in todos() if e.get("fase") != "apagar"]


@app.post("/api/livros")
async def novo(ficheiro: UploadFile = File(...)):
    nome = Path(ficheiro.filename or "livro.pdf").name
    if not nome.lower().endswith(".pdf"):
        raise HTTPException(400, "Escolhe um ficheiro PDF.")
    lid = slug(Path(nome).stem)
    d = PASTA / lid
    d.mkdir(parents=True)
    with open(d / "original.pdf", "wb") as f:
        while chunk := await ficheiro.read(1 << 20):
            f.write(chunk)
    try:
        info = livro.analisar(d / "original.pdf")
    except Exception as err:  # noqa: BLE001
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, f"Não consegui ler este PDF: {err}")
    splits = info.pop("splits")
    e = {"id": lid, "ficheiro": nome, "criado": time.time(), "info": info, "splits": splits, "fase": "analisado",
         "divisao": {"modo": "capitulos" if info["capitulos"] else "blocos", "max": 60, "blocos": 30},
         "opcoes": {"servico": "siliconflowfree", "de": "en", "para": "pt", "via_indice": "google", "glossario": True,
                    "onde": "mac"}}
    registar(e, f"Livro analisado: {info['paginas']} páginas, {len(info['capitulos'])} capítulos, "
                f"índice em {len(info['indice'])} página(s).")
    gravar(e)
    return resumo(e)


@app.get("/api/livros/{lid}")
def obter(lid: str):
    return resumo(ler(lid))


@app.get("/api/livros/{lid}/indice")
def ver_indice(lid: str):
    e = ler(lid)
    return {"entradas": [{k: x[k] for k in ("titulo", "prefixo", "num", "pagina", "destino", "lista")} |
                         {"traducao": e.get("trad_indice", {}).get(x["titulo"], "")} for x in e["info"]["entradas"]],
            "capitulos": e["info"]["capitulos"]}


@app.post("/api/livros/{lid}/dividir")
async def redividir(lid: str, req: Request):
    b = await req.json()
    with trinco:
        e = ler(lid)
        if e["fase"] not in ("analisado",):
            raise HTTPException(409, "As partes só se mudam antes de começar.")
        modo = b.get("modo", "capitulos")
        mx = max(5, min(300, int(b.get("max", 60))))
        bl = max(5, min(300, int(b.get("blocos", 30))))
        caps = e["info"]["capitulos"] if modo == "capitulos" else []
        e["splits"] = livro.dividir(e["info"]["paginas"], caps, mx, None if caps else bl)
        e["divisao"] = {"modo": "capitulos" if caps else "blocos", "max": mx, "blocos": bl}
        gravar(e)
    return resumo(e)


@app.post("/api/livros/{lid}/apagar-texto")
async def apagar_texto(lid: str, req: Request):
    """Limpar o livro antes de traduzir: procurar ou apagar um texto (marca de água) em todas as páginas."""
    b = await req.json()
    with trinco:
        e = ler(lid)
        if e["fase"] != "analisado":
            raise HTTPException(409, "Só dá para limpar o livro antes de começar.")
        d = pasta_livro(lid)
        aplicar = bool(b.get("aplicar"))
        if aplicar and not (d / "original-sem-limpeza.pdf").exists():
            shutil.copyfile(d / "original.pdf", d / "original-sem-limpeza.pdf")
        try:
            r = livro.apagar_texto(d / "original.pdf", str(b.get("texto", "")), aplicar)
        except ValueError as err:
            raise HTTPException(400, str(err))
        if aplicar and r["total"]:
            e.setdefault("limpezas", []).append(str(b.get("texto")))
            registar(e, f"Apagado «{b.get('texto')}» em {r['n_paginas']} páginas ({r['total']} vezes).")
            gravar(e)
    return r


@app.post("/api/livros/{lid}/comecar")
async def comecar(lid: str, req: Request):
    b = await req.json()
    with trinco:
        e = ler(lid)
        if e["fase"] != "analisado":
            raise HTTPException(409, "Este livro já começou.")
        o = e["opcoes"]
        for k in ("servico", "de", "para", "via_indice", "onde"):
            if b.get(k):
                o[k] = b[k]
        if o.get("onde") == "colab":
            if not remoto.pasta_drive():
                raise HTTPException(400, "Não encontrei o Google Drive neste Mac. Instala a app Google Drive para "
                                         "computador, inicia sessão e tenta de novo.")
            o["servico_colab"] = o["servico"] if o["servico"] in ("google", "bing", "siliconflowfree") else "google"
            o["servico"] = o["servico_colab"]
        o["glossario"] = bool(b.get("glossario", o["glossario"]))
        o["estilos"] = bool(b.get("estilos", False))
        c = ler_config()
        if (o["via_indice"] == "gemini" or o["servico"] == "gemini") and not c["chave_gemini"]:
            raise HTTPException(400, "Falta a chave do Gemini em Definições.")
        if o["servico"] == "deepseek" and not c["chave_deepseek"]:
            raise HTTPException(400, "Falta a chave do DeepSeek em Definições.")
        if o["servico"] == "agy" and not tem_agy():
            raise HTTPException(400, "Não encontrei o Antigravity CLI neste Mac. No Terminal: "
                                     "curl -fsSL https://antigravity.google/cli/install.sh | bash, depois corre agy uma vez "
                                     "e entra com a tua conta Google (a do Google AI Pro).")
        e["fase"] = "indice"
        registar(e, "Começou.")
        gravar(e)
    acordar.set()
    return resumo(e)


@app.post("/api/livros/{lid}/amostra")
async def amostra(lid: str, req: Request):
    """Avaliação da 1.ª parte: aprovar ou refazer (pode trocar o serviço ou o tradutor do índice)."""
    b = await req.json()
    with trinco:
        e = ler(lid)
        if e["fase"] != "amostra_pronta":
            raise HTTPException(409, "Não há nenhuma 1.ª parte à espera de avaliação.")
        if b.get("acao") == "aprovar":
            if e["splits"][0]["estado"] != "feito":
                raise HTTPException(409, "A 1.ª parte não foi traduzida: refaz primeiro.")
            e["fase"] = "traduzir"
            registar(e, "1.ª parte aprovada: a traduzir o resto.")
            if e["opcoes"].get("onde") == "colab":
                remoto.controlo(lid, aprovado=True)
        else:
            refazer_indice = False
            for k in ("servico", "via_indice"):
                if b.get(k) and b[k] != e["opcoes"].get(k):
                    e["opcoes"][k] = b[k]
                    refazer_indice |= k == "via_indice"
            e["splits"][0].update(estado="pendente", pct=0, erro="")
            if e["opcoes"].get("onde") == "colab":
                if b.get("servico"):
                    e["opcoes"]["servico_colab"] = b["servico"]
                remoto.repetir(lid, 1)
            e["fase"] = "indice" if refazer_indice else "amostra"
            registar(e, "A refazer a 1.ª parte.")
        gravar(e)
    acordar.set()
    return resumo(e)


@app.post("/api/livros/{lid}/acao")
async def acao(lid: str, req: Request):
    b = await req.json()
    a = b.get("acao")
    with trinco:
        e = ler(lid)
        if a == "retomar_ja":
            e.pop("espera_ate", None)
            registar(e, "Retomado antes da hora.")
        elif a == "pausar" and e["fase"] in ("indice", "amostra", "traduzir"):
            e["pausar"] = True
            registar(e, "Pausa pedida: a parar já.")
            if e["opcoes"].get("onde") == "colab":
                remoto.controlo(lid, pausa=True)
            # para JÁ: interrompe o motor em curso (a parte volta a «por traduzir») em vez de esperar que acabe
            parar_processo(processo_atual.get(lid))
            if e.get("espera_ate"):
                # estava à espera da quota: passa logo a pausa (não volta a tentar sozinho)
                e.pop("espera_ate", None)
                e["fase_antes_pausa"], e["fase"], e["pausar"] = e["fase"], "pausa", False
        elif a == "continuar" and e["fase"] in ("pausa", "erro"):
            if b.get("via_indice") in ("google", "gemini", "siliconflowfree"):
                e["opcoes"]["via_indice"] = b["via_indice"]
            novo = b.get("servico")
            if novo and novo != e["opcoes"].get("servico") and e["opcoes"].get("onde") != "colab":
                c = ler_config()
                if novo == "gemini" and not c["chave_gemini"]:
                    raise HTTPException(400, "Falta a chave do Gemini em Definições.")
                if novo == "deepseek" and not c["chave_deepseek"]:
                    raise HTTPException(400, "Falta a chave do DeepSeek em Definições.")
                if novo == "agy" and not tem_agy():
                    raise HTTPException(400, "Não encontrei o Antigravity CLI neste Mac.")
                e["opcoes"]["servico"] = novo
                registar(e, f"Serviço trocado para {novo}.")
            anterior = e.pop("fase_erro", None) if e["fase"] == "erro" else e.pop("fase_antes_pausa", None)
            e["fase"] = anterior or "traduzir"
            e["pausar"] = False
            if e["opcoes"].get("onde") == "colab":
                remoto.controlo(lid, pausa=False)
            e.pop("erro", None)
        elif a == "repetir_parte":
            n = int(b.get("n", 0))
            p = next((p for p in e["splits"] if p["n"] == n), None)
            if not p or p["estado"] == "a traduzir":
                raise HTTPException(409, "Parte inválida.")
            p.update(estado="pendente", pct=0, erro="")
            if e["opcoes"].get("onde") == "colab":
                remoto.repetir(lid, n)
            if e["fase"] in ("revisao", "pausa", "unido", "concluido"):
                e["fase"] = "traduzir"
                e.pop("unir_mesmo_assim", None)
        elif a == "repetir_falhas" and e["fase"] == "revisao":
            for p in e["splits"]:
                if p["estado"] == "erro":
                    p.update(estado="pendente", pct=0, erro="")
                    if e["opcoes"].get("onde") == "colab":
                        remoto.repetir(lid, p["n"])
            e["fase"] = "traduzir"
        elif a == "unir_mesmo_assim" and e["fase"] == "revisao":
            e["unir_mesmo_assim"] = True
            e["fase"] = "unir"
        elif a == "aprovar_final" and e["fase"] == "unido":
            e["fase"] = "finalizar"
            registar(e, "Aprovado: a fazer o OCR e a ligar o índice.")
        elif a == "voltar_a_unir" and e["fase"] in ("unido", "concluido"):
            e["fase"] = "unir"
        else:
            raise HTTPException(409, "Ação não disponível agora.")
        gravar(e)
    acordar.set()
    return resumo(e)


@app.delete("/api/livros/{lid}")
def apagar(lid: str):
    with trinco:
        e = ler(lid)
        e["fase"] = "apagar"
        LIVROS.pop(lid, None)
    parar_processo(processo_atual.get(lid), espera=0.2)
    time.sleep(0.5)
    shutil.rmtree(pasta_livro(lid), ignore_errors=True)
    w = remoto.pasta_trabalho(lid)
    if w and w.exists():
        shutil.rmtree(w, ignore_errors=True)
    return {"ok": True}


def _pdf(caminho: Path, nome: str):
    if not caminho.exists():
        raise HTTPException(404, "Ainda não existe.")
    return FileResponse(caminho, media_type="application/pdf",
                        headers={"Content-Disposition": f"inline; filename*=UTF-8''{nome}"})


@app.get("/api/livros/{lid}/pdf/{qual}")
def ver_pdf(lid: str, qual: str, n: int = 0):
    from urllib.parse import quote
    e = ler(lid)
    d = pasta_livro(lid)
    if qual == "original":
        return _pdf(d / "original.pdf", quote(e["ficheiro"]))
    if qual == "amostra":
        return _pdf(d / "amostra.pdf", "amostra.pdf")
    if qual == "unido":
        return _pdf(d / "unido.pdf", "livro-unido.pdf")
    if qual == "final" and e.get("final"):
        return _pdf(Path(e["final"]), quote(Path(e["final"]).name))
    if qual == "parte":
        p = next((p for p in e["splits"] if p["n"] == n and p.get("ficheiro")), None)
        if p:
            return _pdf(Path(p["ficheiro"]), f"parte-{n}.pdf")
    raise HTTPException(404, "Ainda não existe.")


@app.get("/api/livros/{lid}/indice.png")
def indice_png(lid: str, k: int = 0):
    """Pré-visualização de uma página do índice já traduzida (por cima do original)."""
    e = ler(lid)
    pags = e["info"]["indice"]
    if not pags or k >= len(pags):
        raise HTTPException(404, "Sem índice.")
    pg = pags[k]
    src = pymupdf.open(pasta_livro(lid) / "original.pdf")
    doc = pymupdf.open()
    doc.insert_pdf(src, from_page=pg, to_page=pg)
    livro.reescrever_indice(doc[0], [x for x in e["info"]["entradas"] if x["pagina"] == pg], e.get("trad_indice", {}))
    png = doc[0].get_pixmap(dpi=110).tobytes("png")
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/livros/{lid}/mostrar")
def mostrar(lid: str):
    e = ler(lid)
    alvo = e.get("final") or str(pasta_livro(lid))
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", alvo])
    return {"ok": True, "caminho": alvo}


def arrancar():
    # o que estava a meio quando o Mac desligou volta a ficar pendente
    for e in todos():
        mudou = False
        for p in e.get("splits", []):
            if p["estado"] == "a traduzir":
                p["estado"], mudou = "pendente", True
        if e.get("fase") == "apagar":
            shutil.rmtree(PASTA / e["id"], ignore_errors=True)
            continue
        if mudou:
            gravar(e)
        if e.get("fase") == "amostra_pronta":  # refaz a amostra com a versão atual da correção do índice
            try:
                criar_amostra(e)
            except Exception:
                traceback.print_exc()
    threading.Thread(target=trabalhador, daemon=True).start()


if __name__ == "__main__":
    arrancar()
    uvicorn.run(app, host="127.0.0.1", port=PORTA, log_level="warning")
