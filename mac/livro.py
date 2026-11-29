"""Tudo o que mexe no PDF: analisar o livro, dividir em capítulos, corrigir o índice,
unir as partes, OCR e ligações do índice.

Usa só o PyMuPDF (já vem com o PDFMathTranslate-next). As traduções de títulos são feitas
pelo Google Tradutor (sem chave) ou pelo Gemini (chave grátis), através de `traduzir_textos`.
"""
from __future__ import annotations

import html
import json
import re
import statistics
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf

# ----------------------------------------------------------------------------- índice
LIDER = re.compile(r"^(?P<titulo>.*?\S)\s*(?:[.·•…_‥]\s*){3,}\s*(?P<num>\d{1,4}|[ivxlcdm]{1,7})\s*$", re.I)
NUM = re.compile(r"^(\d{1,4}|[ivxlcdm]{1,7})$", re.I)
PREFIXO = re.compile(r"^((?:\d+(?:\.\d+)*\.?|[A-Z]\.|[IVX]+\.)\s+)")
# linha de uma lista de capítulos sem número de página: «1 Op Amp Basics», «H Op Amp History», «▸ 2 Specialty…»
LISTA_SEM_NUM = re.compile(r"^(?P<pre>[^\w\s]{0,2}\s*(?:\d{1,2}(?:\.\d{1,2})?|[A-Z]|[IVX]{1,4})\.?\s+)(?P<tit>[A-Za-zÀ-ÿ].{2,70})$")


def _linhas(page: pymupdf.Page) -> list[dict]:
    """Agrupa os pedaços de texto da página em linhas (mesma linha de base)."""
    spans = []
    for b in page.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                if s["text"].strip():
                    spans.append(s)
    spans.sort(key=lambda s: (round(s["origin"][1], 1), s["origin"][0]))
    linhas: list[list[dict]] = []
    for s in spans:
        y = s["origin"][1]
        if linhas and abs(linhas[-1][0]["origin"][1] - y) <= max(2.5, s["size"] * 0.3):
            linhas[-1].append(s)
        else:
            linhas.append([s])
    out = []
    for ss in linhas:
        ss.sort(key=lambda s: s["origin"][0])
        texto = ""
        for i, s in enumerate(ss):
            if i and s["bbox"][0] - ss[i - 1]["bbox"][2] > 1.5 and not texto.endswith(" "):
                texto += " "
            texto += s["text"]
        r = pymupdf.Rect(ss[0]["bbox"])
        for s in ss[1:]:
            r |= pymupdf.Rect(s["bbox"])
        tamanhos = [s["size"] for s in ss if s["text"].strip()]
        negrito = sum(len(s["text"]) for s in ss if (s["flags"] & 16) or "bold" in s["font"].lower()) > len(texto) / 2
        out.append({"texto": texto.strip(), "rect": r, "spans": ss, "tam": statistics.median(tamanhos), "negrito": negrito,
                    "y": ss[0]["origin"][1]})
    return out


LISTA = re.compile(r"\b(figur|figure|fig\.|table|tabela|tabla|illustra|ilustra|lista? de|list of)", re.I)


def entradas_indice(page: pymupdf.Page, cab: str = "") -> list[dict]:
    """Linhas do tipo «Título ........ 12» (ou título e número afastado à direita).
    `cab` é o último título de secção visto (ex.: «Contents», «List of Figures»)."""
    res = []
    for ln in _linhas(page):
        m = LIDER.match(ln["texto"])
        if m:
            titulo, num = m.group("titulo"), m.group("num")
        else:
            ss = ln["spans"]
            ult = ss[-1]["text"].strip()
            if len(ss) < 2 or not NUM.match(ult) or ss[-1]["bbox"][0] - ss[-2]["bbox"][2] < 25:
                if len(ln["texto"]) < 60:
                    cab = ln["texto"]
                continue
            titulo = "".join(s["text"] for s in ss[:-1]).strip().rstrip(".· ")
            num = ult
        if len(titulo) < 2 or not re.search(r"[A-Za-zÀ-ÿ]", titulo):
            continue
        prefixo = ""
        mp = PREFIXO.match(titulo)
        if mp:
            prefixo, titulo = mp.group(1), titulo[mp.end():]
        res.append({"titulo": titulo.strip(), "prefixo": prefixo, "num": num, "rect": list(ln["rect"]),
                    "tam": ln["tam"], "negrito": ln["negrito"], "x0": ln["rect"].x0,
                    "lista": bool(LISTA.search(cab) or LISTA.match(titulo)), "cab": cab})
    return res


def lista_sem_numeros(page: pymupdf.Page) -> list[dict]:
    """Páginas com a lista dos capítulos mas sem números de página (só «1 Título», «2 Título»…).
    O motor junta estas linhas num parágrafo; aqui ficam marcadas para serem reescritas uma a uma."""
    linhas = [ln for ln in _linhas(page) if ln["y"] > page.rect.height * 0.08]  # ignora o cabeçalho
    res = []
    for ln in linhas:
        t = "".join(ch for ch in ln["texto"] if ch.isprintable() or ch == " ").strip()
        m = LISTA_SEM_NUM.match(t)
        if m and len(t) <= 80:
            res.append({"titulo": m.group("tit").strip(), "prefixo": m.group("pre").strip() + " ", "num": "",
                        "rect": list(ln["rect"]), "tam": ln["tam"], "negrito": ln["negrito"], "x0": ln["rect"].x0,
                        "lista": False, "cab": "", "sem_numero": True})
    texto_total = sum(len(l["texto"]) for l in linhas) or 1
    if len(res) >= 4 and sum(len(r["prefixo"] + r["titulo"]) for r in res) / texto_total > 0.6:
        return res
    return []


def paginas_indice(doc: pymupdf.Document, limite: int = 40) -> dict[int, list[dict]]:
    """Procura as páginas de índice nas primeiras páginas do livro (≥4 entradas)."""
    achadas: dict[int, list[dict]] = {}
    cab = ""
    for i in range(min(limite, doc.page_count)):
        ents = entradas_indice(doc[i], cab if achadas else "")
        if ents:
            cab = ents[-1]["cab"]
        if len(ents) < 4 and i < 15:
            ents = lista_sem_numeros(doc[i]) or ents
        if len(ents) >= 4:
            achadas[i] = ents
        elif achadas and i - max(achadas) > 1:
            break  # o índice acabou
    return achadas


def _romano(s: str) -> int | None:
    v = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    s = s.lower()
    if not s or any(c not in v for c in s):
        return None
    tot = 0
    for a, b in zip(s, s[1:] + " "):
        tot += -v[a] if b != " " and v[a] < v[b] else v[a]
    return tot


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def mapa_paginas(doc: pymupdf.Document, entradas: list[dict], depois: int) -> dict:
    """Como passar do número impresso no índice para o número real da página no PDF."""
    rotulos = {}
    for i in range(doc.page_count):
        try:
            lab = doc[i].get_label()
        except Exception:
            lab = ""
        if lab:
            rotulos.setdefault(lab.strip().lower(), i)
    if len(rotulos) > doc.page_count * 0.5:
        return {"tipo": "rotulos", "rotulos": rotulos}
    votos = Counter()
    textos = {}
    for e in [e for e in entradas if e["num"].isdigit()][:25]:
        alvo = _norm(e["titulo"])[:40]
        if len(alvo) < 6:
            continue
        n = int(e["num"])
        for i in range(depois, doc.page_count):
            if i not in textos:
                textos[i] = _norm(doc[i].get_text()[:600])
            if alvo in textos[i]:
                votos[i - n] += 1
                break
    if votos:
        off, n = votos.most_common(1)[0]
        if n >= 2 or len(votos) == 1:
            return {"tipo": "desvio", "desvio": off}
    return {"tipo": "desvio", "desvio": 0, "incerto": True}


def pagina_destino(mapa: dict, num: str, total: int) -> int | None:
    if mapa.get("tipo") == "rotulos":
        i = mapa["rotulos"].get(num.lower())
        if i is not None:
            return i
    if num.isdigit():
        i = int(num) + mapa.get("desvio", 0)
        return i if 0 <= i < total else None
    return None


# ----------------------------------------------------------------------------- análise e divisão
def analisar(caminho: Path, max_paginas: int = 60) -> dict:
    doc = pymupdf.open(caminho)
    meta = doc.metadata or {}
    idx = paginas_indice(doc)
    entradas = [dict(e, pagina=p) for p, es in idx.items() for e in es]
    depois = (max(idx) + 1) if idx else 0
    mapa = mapa_paginas(doc, entradas, depois) if entradas else {"tipo": "desvio", "desvio": 0, "incerto": True}
    for e in entradas:
        e["destino"] = pagina_destino(mapa, e["num"], doc.page_count)
    esquema = doc.get_toc(simple=True)
    titulo = (meta.get("title") or "").strip()
    if not titulo or len(titulo) < 4:
        lns = [l for l in _linhas(doc[0]) if len(l["texto"]) > 3]
        titulo = max(lns, key=lambda l: l["tam"])["texto"] if lns else caminho.stem
    info = {
        "titulo": titulo[:160], "autor": (meta.get("author") or "").strip()[:120], "paginas": doc.page_count,
        "indice": sorted(idx), "entradas": entradas, "mapa": mapa, "esquema": esquema,
        "sem_texto": sum(1 for i in range(min(doc.page_count, 30)) if len(doc[i].get_text().strip()) < 20),
    }
    info["capitulos"] = capitulos(doc, info)
    info["splits"] = dividir(doc.page_count, info["capitulos"], max_paginas)
    doc.close()
    return info


def capitulos(doc: pymupdf.Document, info: dict) -> list[dict]:
    """Inícios de capítulo: primeiro pelos marcadores do PDF, depois pelo índice."""
    caps = []
    esquema = info["esquema"]
    if esquema:
        nivel = min(e[0] for e in esquema)
        for lvl, tit, pg in esquema:
            if lvl == nivel and pg >= 1:
                caps.append({"titulo": tit.strip(), "inicio": pg - 1, "origem": "marcadores"})
    if len(caps) < 2 and info["entradas"]:
        ents = [e for e in info["entradas"] if e.get("destino") is not None and not e.get("lista")]
        if ents:
            x_min = min(e["x0"] for e in ents)
            topo = [e for e in ents if e["x0"] <= x_min + 4]
            caps = [{"titulo": (e["prefixo"] + e["titulo"]).strip(), "inicio": e["destino"], "origem": "índice"} for e in topo]
    vistos, limpos = set(), []
    for c in sorted(caps, key=lambda c: c["inicio"]):
        if c["inicio"] not in vistos and 0 <= c["inicio"] < doc.page_count:
            vistos.add(c["inicio"])
            limpos.append(c)
    return limpos


def dividir(total: int, caps: list[dict], max_paginas: int = 60, blocos: int | None = None, min_paginas: int = 8) -> list[dict]:
    """Splits: [início, fim] (páginas a contar de 0, inclusivas)."""
    partes = []
    if blocos or not caps:
        n = blocos or 30
        for a in range(0, total, n):
            partes.append({"titulo": f"Páginas {a + 1}–{min(total, a + n)}", "inicio": a, "fim": min(total, a + n) - 1})
    else:
        inicios = [c for c in caps]
        if inicios[0]["inicio"] > 0:
            inicios.insert(0, {"titulo": "Início do livro", "inicio": 0})
        for k, c in enumerate(inicios):
            fim = (inicios[k + 1]["inicio"] - 1) if k + 1 < len(inicios) else total - 1
            if fim < c["inicio"]:
                continue
            tam = fim - c["inicio"] + 1
            if tam > max_paginas:
                n = -(-tam // max_paginas)
                passo = -(-tam // n)
                for j in range(n):
                    a = c["inicio"] + j * passo
                    b = min(fim, a + passo - 1)
                    partes.append({"titulo": f"{c['titulo']} ({j + 1}/{n})", "inicio": a, "fim": b})
            else:
                partes.append({"titulo": c["titulo"], "inicio": c["inicio"], "fim": fim})
    # capítulos muito pequenos juntam-se ao seguinte (menos pedidos, menos pausas)
    juntas = []
    if blocos or not caps:
        juntas = partes
    for p in ([] if juntas else partes):
        if juntas and (juntas[-1]["fim"] - juntas[-1]["inicio"] + 1) < min_paginas \
                and (p["fim"] - juntas[-1]["inicio"] + 1) <= max_paginas:
            juntas[-1]["fim"] = p["fim"]
            juntas[-1]["ultimo"] = p["titulo"]
        else:
            juntas.append(dict(p))
    if not (blocos or not caps) and len(juntas) > 1 and (juntas[-1]["fim"] - juntas[-1]["inicio"] + 1) < min_paginas \
            and (juntas[-1]["fim"] - juntas[-2]["inicio"] + 1) <= max_paginas:
        ult = juntas.pop()
        juntas[-1]["fim"] = ult["fim"]
        juntas[-1]["ultimo"] = ult.get("ultimo", ult["titulo"])
    for p in juntas:
        if p.get("ultimo"):
            p["titulo"] = f"{p['titulo']} … {p.pop('ultimo')}"
    partes = juntas
    for i, p in enumerate(partes):
        p["n"] = i + 1
        p["estado"] = "pendente"
    return partes


def extrair(original: Path, inicio: int, fim: int, destino: Path) -> None:
    src = pymupdf.open(original)
    out = pymupdf.open()
    out.insert_pdf(src, from_page=inicio, to_page=fim)
    out.save(destino, garbage=3, deflate=True)
    out.close()
    src.close()


# ----------------------------------------------------------------------------- traduzir títulos
UA = {"User-Agent": "Mozilla/4.0 (compatible;MSIE 6.0;Windows NT 5.1;SV1;.NET CLR 1.1.4322;.NET CLR 2.0.50727;.NET CLR 3.0.04506.30)"}


class Bloqueado(RuntimeError):
    """O Google recusou pedidos (429): bloqueio temporário por excesso de pedidos."""


def _google(texto: str, lang_in: str, lang_out: str) -> str:
    import time

    import requests
    for tentativa in range(4):
        r = requests.get("https://translate.google.com/m", params={"tl": lang_out, "sl": lang_in, "q": texto[:4900]},
                         headers=UA, timeout=30)
        if r.status_code != 429 and "/sorry/" not in r.url:
            break
        time.sleep(4 * (tentativa + 1))
    else:
        raise Bloqueado("O Google Tradutor bloqueou temporariamente os pedidos deste computador (demasiados pedidos).")
    r.raise_for_status()
    m = re.findall(r'(?s)class="(?:t0|result-container)">(.*?)<', r.text)
    if not m:
        raise RuntimeError("O Google Tradutor não devolveu tradução.")
    return html.unescape(m[0]).strip()


def _gemini(textos: list[str], lang_in: str, lang_out: str, chave: str, modelo: str, glossario: list[tuple[str, str]]) -> list[str]:
    import requests
    gl = "\n".join(f"- {a} → {b}" for a, b in glossario[:150])
    prompt = (f"Traduz estes títulos de um índice de um livro técnico de {lang_in} para {lang_out} "
              f"({'português europeu' if lang_out.startswith('pt') else lang_out}). Mantém números, siglas e fórmulas. "
              "Responde só com uma lista JSON de strings, pela mesma ordem e com o mesmo número de elementos.\n"
              + (f"Usa sempre estes termos:\n{gl}\n" if gl else "") + json.dumps(textos, ensure_ascii=False))
    import time
    corpo = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
             "generationConfig": {"responseMimeType": "application/json"}}
    # se o modelo estiver sobrecarregado (503) ou no limite (429), espera e tenta; depois tenta um modelo mais leve
    modelos = [modelo] + [m for m in ("gemini-3.5-flash-lite", "gemini-3.8-flash") if m != modelo]
    r = None
    for m in modelos:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        for espera in (0, 5, 15, 30):
            time.sleep(espera)
            r = requests.post(url, headers={"x-goog-api-key": chave}, timeout=120, json=corpo)
            if r.status_code not in (429, 500, 503):
                break
        if r.status_code == 200:
            break
        if r.status_code in (400, 401, 403):
            break
    if r.status_code != 200:
        raise RuntimeError(f"Gemini: {r.status_code} {r.text[:200]}")
    txt = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
    lst = json.loads(txt)
    if not isinstance(lst, list) or len(lst) != len(textos):
        raise RuntimeError("O Gemini devolveu um número diferente de títulos.")
    return [str(x) for x in lst]


def ler_glossario(caminho: Path | None) -> list[tuple[str, str]]:
    import csv
    if not caminho or not Path(caminho).exists():
        return []
    with open(caminho, encoding="utf-8") as f:
        return [(r["source"], r["target"]) for r in csv.DictReader(f) if r.get("source") and r.get("target")]


def traduzir_textos(textos: list[str], via: str, lang_in: str, lang_out: str, chave_gemini: str = "",
                    modelo_gemini: str = "gemini-3.8-flash", glossario: list[tuple[str, str]] | None = None) -> list[str]:
    unicos = list(dict.fromkeys(t for t in textos if t.strip()))
    if not unicos:
        return list(textos)
    fontes = {t: t for t in unicos}
    if glossario and via != "gemini":  # o Gemini recebe o glossário no pedido
        multi = sorted([(a, b) for a, b in glossario if " " in a or "-" in a or a.lower() in ("op amp", "op amps")],
                       key=lambda x: -len(x[0]))
        for t in unicos:
            x = t
            for a, b in multi:
                x = re.sub(rf"\b{re.escape(a)}\b", b, x, flags=re.I)
            fontes[t] = x
    if via == "gemini":
        if not chave_gemini:
            raise RuntimeError("Falta a chave do Gemini (Definições).")
        trad = []
        for k in range(0, len(unicos), 80):
            trad += _gemini(unicos[k:k + 80], lang_in, lang_out, chave_gemini, modelo_gemini, glossario or [])
    elif via == "google":
        import time
        trad = []
        for t in unicos:  # um de cada vez e com pausa, para o Google não bloquear
            trad.append(_google(fontes[t], lang_in, lang_out))
            time.sleep(0.35)
        for a, b in (glossario or []):  # o Google não conhece o glossário: corrige os termos que ficaram em inglês
            trad = [re.sub(rf"\b{re.escape(a)}\b", b, t, flags=re.I) for t in trad]
    else:  # siliconflowfree (ou outro serviço do motor)
        trad = _motor([fontes[t] for t in unicos], via, lang_in, lang_out, glossario or [])
    d = {t: limpar(x) or t for t, x in zip(unicos, trad)}
    return [d.get(t, t) for t in textos]


def _motor(textos: list[str], servico: str, lang_in: str, lang_out: str, glossario) -> list[str]:
    """Traduz com um serviço do próprio PDFMathTranslate-next (ex.: SiliconFlowFree, grátis e sem chave).
    Manda os títulos em lotes numerados, para fazer poucos pedidos."""
    import sys as _sys

    from pdf2zh_next.config import ConfigManager
    from pdf2zh_next.translator import get_translator
    import tempfile
    falso = Path(tempfile.gettempdir()) / "tradutor-titulos.pdf"
    if not falso.exists():
        d = pymupdf.open()
        d.new_page()
        d.save(falso)
    antigo = _sys.argv
    _sys.argv = ["pdf2zh_next", str(falso), f"--{servico}", "--lang-in", lang_in, "--lang-out", lang_out]
    try:
        tr = get_translator(ConfigManager().initialize_config())
    finally:
        _sys.argv = antigo
    gl = "; ".join(f"{a} = {b}" for a, b in glossario[:80])
    idioma = "European Portuguese (Portugal)" if lang_out.startswith("pt") else lang_out
    out = []
    for k in range(0, len(textos), 40):
        lote = textos[k:k + 40]
        # o SiliconFlowFree grátis só aceita o pedido normal do motor (um texto de cada vez): sem lotes
        if servico != "siliconflowfree" and hasattr(tr, "do_llm_translate"):
            prompt = (f"Translate each numbered line (titles from a technical book's table of contents) from {lang_in} "
                      f"into {idioma}. Keep the numbering, one line per title, same count ({len(lote)} lines). "
                      "Output ONLY the numbered translated lines." + (f" Use these terms: {gl}." if gl else "") + "\n\n"
                      + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(lote)))
            try:
                resp = tr.do_llm_translate(prompt)
                linhas = {}
                for l in str(resp).splitlines():
                    m = re.match(r"\s*(\d+)[.)]\s*(.+)", l)
                    if m:
                        linhas[int(m.group(1))] = m.group(2).strip()
                if all(i + 1 in linhas for i in range(len(lote))):
                    out += [linhas[i + 1] for i in range(len(lote))]
                    continue
            except Exception:  # noqa: BLE001 — o serviço pode recusar o lote; tenta um a um
                pass
        with ThreadPoolExecutor(4) as ex:  # um a um, como o próprio motor faz
            out += list(ex.map(tr.translate, lote))
    return out


# ----------------------------------------------------------------------------- reescrever o índice
_FONTES: dict = {}
SUBST = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...", "\u00a0": " "})


def limpar(t: str) -> str:
    """Tira mudanças de linha e espaços a mais que os tradutores às vezes devolvem."""
    t = " ".join(str(t or "").split())
    return t.strip(' "\'«»')


def _fonte(negrito: bool) -> tuple[str, str | None, pymupdf.Font]:
    """Usa a fonte Noto que o PDFMathTranslate já descarregou (tem todos os acentos e símbolos);
    se não existir, usa a Helvetica do PDF."""
    chave = "b" if negrito else "r"
    if chave not in _FONTES:
        pasta = Path.home() / ".cache" / "babeldoc" / "fonts"
        ttf = pasta / ("GoNotoKurrent-Bold.ttf" if negrito else "GoNotoKurrent-Regular.ttf")
        if ttf.exists():
            _FONTES[chave] = ("tl" + chave, str(ttf), pymupdf.Font(fontfile=str(ttf)))
        else:
            nome = "hebo" if negrito else "helv"
            _FONTES[chave] = (nome, None, pymupdf.Font(nome))
    return _FONTES[chave]


def _escrever(page, pos, texto, negrito, tam):
    nome, ficheiro, f = _fonte(negrito)
    if ficheiro is None:
        texto = texto.translate(SUBST)
    page.insert_text(pos, texto, fontname=nome, fontfile=ficheiro, fontsize=tam)


def _larg(texto, negrito, tam):
    nome, ficheiro, f = _fonte(negrito)
    if ficheiro is None:
        texto = texto.translate(SUBST)
    return f.text_length(texto, fontsize=tam)


def reescrever_indice(page: pymupdf.Page, entradas: list[dict], traducoes: dict[str, str]) -> None:
    """Apaga as linhas do índice (e o que a tradução automática lá deixou) e volta a escrevê-las:
    título traduzido, pontinhos e número da página."""
    if not entradas:
        return
    larg = page.rect.width
    rects = [pymupdf.Rect(e["rect"]) for e in entradas]
    # blocos contínuos: apaga também os espaços entre linhas e tudo à direita (texto que transbordou)
    blocos, atual = [], [rects[0]]
    for r in rects[1:]:
        if r.y0 - atual[-1].y1 < max(r.height, 6) * 2.2:
            atual.append(r)
        else:
            blocos.append(atual)
            atual = [r]
    blocos.append(atual)
    for b in blocos:
        x0 = min(r.x0 for r in b) - 2
        caixa = pymupdf.Rect(x0, b[0].y0 - 1.5, larg, b[-1].y1 + 1.5)
        page.add_redact_annot(caixa, fill=None)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    for e in entradas:
        r = pymupdf.Rect(e["rect"])
        tam, neg, num = e["tam"], e["negrito"], e["num"]
        if not num:  # lista sem números de página: só o título, com o mesmo tamanho de letra
            titulo = e["prefixo"] + limpar(traducoes.get(e["titulo"]) or e["titulo"])
            t = tam
            while _larg(titulo, neg, t) > (page.rect.width - r.x0 - 20) and t > tam * 0.7:
                t -= 0.25
            _escrever(page, (r.x0, r.y1 - (r.height - tam) / 2 - tam * 0.22), titulo, neg, t)
            continue
        x_num = r.x1 - _larg(num, neg, tam)
        titulo = e["prefixo"] + limpar(traducoes.get(e["titulo"]) or e["titulo"])
        espaco = x_num - r.x0 - tam * 1.5
        t = tam
        while _larg(titulo, neg, t) > espaco and t > tam * 0.72:
            t -= 0.25
        while _larg(titulo, neg, t) > espaco and len(titulo) > 4:
            titulo = titulo[:-2].rstrip() + "…"
        base = r.y1 - (r.height - tam) / 2 - tam * 0.22
        _escrever(page, (r.x0, base), titulo, neg, t)
        fim_titulo = r.x0 + _larg(titulo, neg, t) + tam * 0.35
        passo = _larg(" .", False, tam)
        n_pontos = int((x_num - tam * 0.35 - fim_titulo) / passo)
        if n_pontos > 0:
            _escrever(page, (x_num - tam * 0.35 - n_pontos * passo, base), " ." * n_pontos, False, tam)
        _escrever(page, (x_num, base), num, neg, tam)


# ----------------------------------------------------------------------------- limpar
def apagar_texto(caminho: Path, termo: str, aplicar: bool = False) -> dict:
    """Procura (e, se aplicar=True, apaga) um texto em todas as páginas — por ex. uma marca de água.
    Só tira as letras: não desenha caixas brancas nem mexe em imagens ou linhas (a capa fica intacta)."""
    termo = termo.strip()
    if len(termo) < 3:
        raise ValueError("Escreve pelo menos 3 letras.")
    doc = pymupdf.open(caminho)
    total, paginas = 0, []
    for pg in doc:
        rs = pg.search_for(termo)
        if not rs:
            continue
        total += len(rs)
        paginas.append(pg.number + 1)
        if aplicar:
            for r in rs:
                pg.add_redact_annot(r, fill=None)
            pg.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    if aplicar and total:
        tmp = Path(str(caminho) + ".tmp")
        doc.save(tmp, garbage=3, deflate=True)
        doc.close()
        tmp.replace(caminho)
    else:
        doc.close()
    return {"total": total, "paginas": paginas[:30], "n_paginas": len(paginas)}


# ----------------------------------------------------------------------------- unir, OCR, ligações
def unir(original: Path, partes: list[tuple[dict, Path | None]], destino: Path, entradas: list[dict],
         traducoes: dict[str, str]) -> list[str]:
    """Junta as partes traduzidas pela ordem. Uma parte sem tradução (ou com páginas a menos)
    entra com as páginas originais. Depois corrige as páginas do índice."""
    avisos = []
    src = pymupdf.open(original)
    out = pymupdf.open()
    for p, ficheiro in partes:
        n = p["fim"] - p["inicio"] + 1
        usado = False
        if ficheiro and Path(ficheiro).exists():
            t = pymupdf.open(ficheiro)
            if t.page_count == n:
                out.insert_pdf(t)
                usado = True
            else:
                avisos.append(f"Parte {p['n']}: a tradução tem {t.page_count} páginas em vez de {n}; ficou o original.")
            t.close()
        if not usado:
            out.insert_pdf(src, from_page=p["inicio"], to_page=p["fim"])
            if not ficheiro:
                avisos.append(f"Parte {p['n']} ({p['titulo']}): sem tradução, ficou o original.")
    por_pagina: dict[int, list[dict]] = {}
    for e in entradas:
        por_pagina.setdefault(e["pagina"], []).append(e)
    for pg, es in por_pagina.items():
        if pg < out.page_count:
            reescrever_indice(out[pg], es, traducoes)
    out.save(destino, garbage=3, deflate=True)
    out.close()
    src.close()
    return avisos


def fazer_ocr(doc: pymupdf.Document, idiomas=("pt-PT", "en-US"), progresso=None) -> int:
    """Páginas sem texto (digitalizadas): OCR com o reconhecimento de texto do próprio macOS
    (ocrmac) e uma camada de texto invisível por cima, para pesquisar e copiar."""
    alvo = [i for i in range(doc.page_count)
            if len(doc[i].get_text().strip()) < 20 and doc[i].get_images()]
    if not alvo:
        return 0
    try:
        from ocrmac import ocrmac  # só existe no Mac
        from PIL import Image
    except Exception:
        return -1
    import io
    feitas = 0
    for k, i in enumerate(alvo):
        page = doc[i]
        pix = page.get_pixmap(dpi=200)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        try:
            res = ocrmac.OCR(img, language_preference=list(idiomas)).recognize()
        except Exception:
            continue
        W, H = page.rect.width, page.rect.height
        for texto, _conf, (x, y, w, h) in res:
            tam = max(4, h * H * 0.85)
            larg = pymupdf.get_text_length(texto, fontname="helv", fontsize=tam) or 1
            esc = (w * W) / larg
            page.insert_text((x * W, (1 - y) * H - h * H * 0.18), texto, fontname="helv", fontsize=tam * min(esc, 1.6),
                             render_mode=3)
        feitas += 1
        if progresso:
            progresso(k + 1, len(alvo))
    return feitas


def ligar_indice(doc: pymupdf.Document, entradas: list[dict], traducoes: dict[str, str], esquema: list,
                 trad_esquema: dict[str, str]) -> int:
    """Cada linha do índice passa a ser clicável e o PDF ganha marcadores (barra lateral)."""
    n = 0
    for e in entradas:
        if e.get("destino") is None or e["pagina"] >= doc.page_count:
            continue
        doc[e["pagina"]].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(e["rect"]),
                                       "page": e["destino"], "to": pymupdf.Point(0, 0)})
        n += 1
    if esquema:
        doc.set_toc([[lvl, limpar(trad_esquema.get(t) or t), pg] for lvl, t, pg in esquema])
    else:
        ents = [e for e in entradas if e.get("destino") is not None and not e.get("lista")]
        if ents:
            xs = sorted({round(e["x0"] / 6) for e in ents})
            nivel = {x: min(i + 1, 3) for i, x in enumerate(xs)}
            toc, ant = [], 0
            for e in sorted(ents, key=lambda e: (e["pagina"], e["rect"][1])):
                lvl = nivel[round(e["x0"] / 6)]
                lvl = min(lvl, ant + 1) if toc else 1
                toc.append([lvl, (e["prefixo"] + limpar(traducoes.get(e["titulo"]) or e["titulo"])).strip(), e["destino"] + 1])
                ant = lvl
            try:
                doc.set_toc(toc)
            except Exception:
                pass
    return n
