"""Traduz UM ficheiro PDF (uma parte do livro) com o PDFMathTranslate-next e escreve o progresso
em linhas JSON no stdout. O servidor corre isto num processo à parte para cada parte:
se uma parte falhar, só essa falha.

Uso: python motor.py ENTRADA.pdf PASTA_SAIDA --servico siliconflowfree|google|bing|gemini|deepseek|agy --de en --para pt
                     [--chave CHAVE] [--glossario ficheiro.csv]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path


def dizer(**k):
    print(json.dumps(k, ensure_ascii=False), flush=True)


SERVICOS = {
    # serviço: (opção do pdf2zh_next, opção da chave)
    "siliconflowfree": ("--siliconflowfree", None),
    "google": ("--google", None),
    "bing": ("--bing", None),
    "gemini": ("--gemini", "--gemini-api-key"),
    "deepseek": ("--deepseek", "--deepseek-api-key"),
    # Antigravity CLI (agy): o motor fala «OpenAI compatível» com a ponte local (agy_ponte.py), que usa a
    # sessão Google do utilizador (quota da subscrição Google AI Pro), sem chave da API
    "agy": ("--openaicompatible", None),
}


# O Google e o Bing não usam o glossário do motor. Este remendo troca os termos do glossário
# ANTES de enviar o texto (ex.: «weighted summer» → «somador ponderado»), e o tradutor mantém-nos.
# Vai num sitecustomize.py para valer também nos processos que o motor lança.
REMENDO = r'''
import csv, os, re
_f = os.environ.get("TRADUTOR_GLOSSARIO_GOOGLE")
if _f and os.path.exists(_f):
    try:
        with open(_f, encoding="utf-8") as fh:
            _pares = [(r["source"].strip(), r["target"].strip()) for r in csv.DictReader(fh) if r.get("source") and r.get("target")]
        _pares.sort(key=lambda x: -len(x[0]))
        _re = [(re.compile(r"(?<![\w-])" + re.escape(a) + r"(?![\w-])", re.I), b) for a, b in _pares]

        def _aplicar(texto):
            if not isinstance(texto, str):
                return texto
            for padrao, novo in _re:
                texto = padrao.sub(lambda m, n=novo: (n[:1].upper() + n[1:]) if m.group(0)[:1].isupper() else n, texto)
            return texto

        def _remendar(mod, classe):
            try:
                m = __import__(mod, fromlist=[classe])
                c = getattr(m, classe)
                if not getattr(c, "_glossario", False):
                    antigo = c.do_translate
                    c.do_translate = lambda self, text, *a, **k: antigo(self, _aplicar(text), *a, **k)
                    c._glossario = True
            except Exception:
                pass

        _remendar("pdf2zh_next.translator.translator_impl.google", "GoogleTranslator")
        _remendar("pdf2zh_next.translator.translator_impl.bing", "BingTranslator")
    except Exception:
        pass
'''


# Correções da saída do Google/Bing de espanhol para português. O Google traduz palavra a palavra entre línguas
# parecidas: «la gráfica» → «a gráfica» (em português é «o gráfico»), deixa falsos amigos («acotada», «asíntota»)
# e pedaços curtos ficam em espanhol («ecuación», «Al completar»). (padrão, substituição), aplicados por ordem.
_PART = r"(sugerid|desenhad|obtid|traçad|mostrad|representad|esboçad|localizad|dad|chamad|denominad|simétric|limitad|acotad|determinad|definid|descrit|tabelad|apresentad|indicad|construíd|deslocad|refletid|rodad)"
CORRECOES_ES_PT = [
    # «gráfica» (es) = «gráfico» (pt), com o artigo e o adjetivo no masculino
    (r"\bas suas gráficas\b", "os seus gráficos"), (r"\ba sua gráfica\b", "o seu gráfico"),
    (r"\bsuas gráficas\b", "seus gráficos"), (r"\bsua gráfica\b", "seu gráfico"),
    (r"\bdas gráficas\b", "dos gráficos"), (r"\bda gráfica\b", "do gráfico"),
    (r"\bnas gráficas\b", "nos gráficos"), (r"\bna gráfica\b", "no gráfico"),
    (r"\bàs gráficas\b", "aos gráficos"), (r"\bà gráfica\b", "ao gráfico"),
    (r"\bpelas gráficas\b", "pelos gráficos"), (r"\bpela gráfica\b", "pelo gráfico"),
    (r"\bumas gráficas\b", "uns gráficos"), (r"\buma gráfica\b", "um gráfico"),
    (r"\bestas gráficas\b", "estes gráficos"), (r"\besta gráfica\b", "este gráfico"),
    (r"\bessas gráficas\b", "esses gráficos"), (r"\bessa gráfica\b", "esse gráfico"),
    (r"\baquela gráfica\b", "aquele gráfico"), (r"\bcuja gráfica\b", "cujo gráfico"),
    (r"\bcujas gráficas\b", "cujos gráficos"), (r"\bas gráficas\b", "os gráficos"), (r"\ba gráfica\b", "o gráfico"),
    (r"\bgráficas\b", "gráficos"), (r"\bgráfica\b", "gráfico"),
    (r"\b(gráficos?(?:\s+(?:é|está|fica|será|seria|foi|parece))?\s+(?:também\s+|então\s+|assim\s+)?)" + _PART + r"a(s?)\b", r"\1\2o\3"),
    # «origem» é feminino em português
    (r"\bdo origem\b", "da origem"), (r"\bno origem\b", "na origem"), (r"\bo origem\b", "a origem"),
    (r"\bao origem\b", "à origem"), (r"\bpelo origem\b", "pela origem"),
    # palavras que ficaram em espanhol (ou meio traduzidas)
    (r"\becuaç(ão|ões)\b", r"equaç\1"), (r"\becuación\b", "equação"), (r"\becuaciones\b", "equações"),
    (r"\bcuadrantes?\b", lambda m: "quadrante" + ("s" if m.group(0).endswith("s") else "")),
    (r"\bcuadrados?\b", lambda m: "quadrado" + ("s" if m.group(0).endswith("s") else "")),
    (r"\basíntota", "assíntota"), (r"\bacotad([oa]s?)\b", r"limitad\1"),
    (r"\b[Pp]or tanto\b", lambda m: m.group(0)[0] + "ortanto"),
    (r"\b(?:A|a) diferença d([oa]s?)\b", r"ao contrário d\1"),
    (r"\bAl (?=\w+(?:ar|er|ir)\b)", "Ao "), (r"(?<=[a-zà-ú] )al (?=\w+(?:ar|er|ir)\b)", "ao "),
    (r"(?<=[a-zà-ú,] )en(?= [a-zà-ú])", "em"),
    (r"\bem a\b", "na"), (r"\bem o\b", "no"), (r"\bem as\b", "nas"), (r"\bem os\b", "nos"),
    (r"\bse observa\b", "observa-se"), (r"\bse demonstra\b", "demonstra-se"), (r"\bse obtém\b", "obtém-se"),
    (r"\bse deduz\b", "deduz-se"), (r"\bse verifica\b", "verifica-se"),
    (r"\bfunción\b", "função"), (r"\bfunciones\b", "funções"), (r"\brecta\b", "reta"), (r"\brectas\b", "retas"),
    (r"\bpendiente\b", "declive"), (r"\beje\b", "eixo"), (r"\bejes\b", "eixos"),
    (r"\bpunto\b", "ponto"), (r"\bpuntos\b", "pontos"), (r"\blímite\b", "limite"), (r"\blímites\b", "limites"),
    (r"\bentonces\b", "então"), (r"\btambién\b", "também"), (r"\babscisas?\b", lambda m: "abcissa" + ("s" if m.group(0).endswith("s") else "")),
    (r"\bcociente\b", "quociente"), (r"\bcreciente\b", "crescente"), (r"\bdecreciente\b", "decrescente"),
    (r"\bdesigualdad\b", "desigualdade"), (r"\bdesigualdades\b", "desigualdades"), (r"\braíz\b", "raiz"), (r"\braíces\b", "raízes"),
    (r"\bcero\b", "zero"), (r"\bizquierda\b", "esquerda"), (r"\bderecha\b", "direita"),
]


def corrigir_es_pt(texto: str) -> str:
    if not isinstance(texto, str):
        return texto
    for padrao, novo in _CORRECOES:
        texto = padrao.sub(lambda m, n=novo: _manter_maiuscula(m, n(m) if callable(n) else m.expand(n)), texto)
    return texto


def _manter_maiuscula(m, novo: str) -> str:
    if len(m.group(0)) > 1 and m.group(0).isupper():
        return novo.upper()
    return (novo[:1].upper() + novo[1:]) if m.group(0)[:1].isupper() and novo[:1].islower() else novo


_CORRECOES = [(re.compile(p, 0 if p.startswith(r"\bAl ") or "(?<=" in p else re.I), n) for p, n in CORRECOES_ES_PT]

# a correção vai também no sitecustomize, para valer dentro dos processos que o motor lança
REMENDO_SAIDA = r'''
import os
import re
if os.environ.get("TRADUTOR_CORRIGIR_ES_PT") and os.environ.get("TRADUTOR_MOTOR_PY"):
    try:
        import importlib.util as _u
        _sp = _u.spec_from_file_location("_motor_correcoes", os.environ["TRADUTOR_MOTOR_PY"])
        _mc = _u.module_from_spec(_sp); _sp.loader.exec_module(_mc)

        def _rem_saida(mod, classe):
            try:
                m = __import__(mod, fromlist=[classe])
                c = getattr(m, classe)
                if not getattr(c, "_corrigido", False):
                    antigo = c.do_translate
                    c.do_translate = lambda self, text, *a, **k: _mc.corrigir_es_pt(antigo(self, text, *a, **k))
                    # traduções antigas guardadas na cache do motor também passam pela correção
                    if hasattr(c, "translate"):
                        ant_t = c.translate
                        c.translate = lambda self, text, *a, **k: _mc.corrigir_es_pt(ant_t(self, text, *a, **k))
                    c._corrigido = True
            except Exception:
                pass
        _rem_saida("pdf2zh_next.translator.translator_impl.google", "GoogleTranslator")
        _rem_saida("pdf2zh_next.translator.translator_impl.bing", "BingTranslator")
    except Exception:
        pass
'''


def preparar_remendos(glossario: str = "", corrigir_es_pt: bool = False) -> None:
    """Glossário antes de traduzir e/ou correções espanhol→português depois (Google e Bing)."""
    import tempfile
    pasta = Path(tempfile.gettempdir()) / "tradutor-glossario"
    pasta.mkdir(exist_ok=True)
    (pasta / "sitecustomize.py").write_text(REMENDO + "\n" + REMENDO_SAIDA)
    if glossario:
        os.environ["TRADUTOR_GLOSSARIO_GOOGLE"] = str(Path(glossario).resolve())
    if corrigir_es_pt:
        os.environ["TRADUTOR_CORRIGIR_ES_PT"] = "1"
        os.environ["TRADUTOR_MOTOR_PY"] = str(Path(__file__).resolve())
    os.environ["PYTHONPATH"] = str(pasta) + os.pathsep + os.environ.get("PYTHONPATH", "")
    # e também neste processo (o motor pode traduzir aqui mesmo, sem lançar outros)
    exec(compile(REMENDO + "\n" + REMENDO_SAIDA, "remendos", "exec"), {"__name__": "remendos"})


def preparar_glossario_google(glossario: str) -> None:
    import tempfile
    pasta = Path(tempfile.gettempdir()) / "tradutor-glossario"
    pasta.mkdir(exist_ok=True)
    (pasta / "sitecustomize.py").write_text(REMENDO)
    os.environ["TRADUTOR_GLOSSARIO_GOOGLE"] = str(Path(glossario).resolve())
    os.environ["PYTHONPATH"] = str(pasta) + os.pathsep + os.environ.get("PYTHONPATH", "")
    exec(compile(REMENDO, "remendo", "exec"), {})  # também neste processo


def ler_csv(f) -> list[tuple[str, str]]:
    import csv
    try:
        with open(f, encoding="utf-8") as fh:
            return [(r["source"].strip(), r["target"].strip()) for r in csv.DictReader(fh)
                    if (r.get("source") or "").strip() and (r.get("target") or "").strip()]
    except Exception:
        return []


def escrever_csv(f, pares) -> None:
    import csv
    with open(f, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "target"])
        w.writerows(pares)


def juntar_glossario(base: str, livro: str, destino: Path) -> str:
    """Glossário fixo (eletrotecnia) + glossário do livro (termos que o motor encontrou nas partes anteriores).
    O fixo ganha quando os dois têm o mesmo termo."""
    pares, vistos = [], set()
    for f in (base, livro):
        for a, b in (ler_csv(f) if f and Path(f).exists() else []):
            if a.lower() not in vistos:
                vistos.add(a.lower())
                pares.append((a, b))
    if not pares:
        return ""
    escrever_csv(destino, pares)
    return str(destino)


def guardar_termos_novos(saida: Path, livro: str) -> int:
    """Depois de uma parte, junta ao glossário do livro os termos que o motor extraiu (para as partes
    seguintes usarem a mesma tradução)."""
    novos = []
    for f in saida.glob("*.glossary.csv"):
        novos += ler_csv(f)
    if not novos or not livro:
        return 0
    atuais = ler_csv(livro) if Path(livro).exists() else []
    conhecidos = {a.lower() for a, _ in atuais}
    juntar = [(a, b) for a, b in novos if a.lower() not in conhecidos and len(a) < 80]
    if juntar:
        escrever_csv(livro, atuais + juntar)
    return len(juntar)


def argumentos(a) -> list[str]:
    flag, flag_chave = SERVICOS[a.servico]
    args = [str(a.entrada), flag, "--lang-in", a.de, "--lang-out", a.para, "--output", str(a.saida),
            "--no-dual", "--watermark-output-mode", "no_watermark", "--split-short-lines"]
    if not a.estilos:
        # sem marcas de itálico/negrito no meio das frases: o tradutor recebe a frase inteira e não troca a ordem das palavras
        args += ["--disable-rich-text-translate"]
    if flag_chave:
        if not a.chave:
            raise SystemExit(f"Falta a chave para {a.servico}.")
        args += [flag_chave, a.chave]
    if a.servico == "gemini" and a.modelo:
        args += ["--gemini-model", a.modelo]
    if a.servico == "agy":
        args += ["--openai-compatible-base-url", a.base_url or "http://127.0.0.1:9/v1",
                 "--openai-compatible-api-key", "local", "--openai-compatible-model", a.modelo or "agy",
                 "--openai-compatible-timeout", "300",
                 # o agy demora alguns segundos por pedido e a quota é diária: poucos pedidos de cada vez
                 "--qps", "1", "--pool-max-workers", "2"]
    if a.servico not in ("google", "bing") and a.glossario_livro:
        args += ["--save-auto-extracted-glossary"]  # termos novos ficam guardados para as partes seguintes
    # páginas digitalizadas: se o livro for sobretudo imagens, o motor usa OCR para as conseguir traduzir
    args += ["--auto-enable-ocr-workaround"]
    if a.servico in ("google", "bing"):
        # tradutores web gratuitos: poucos pedidos por segundo, um de cada vez, para não serem bloqueados
        args += ["--qps", str(int(a.qps or 2)), "--pool-max-workers", "1"]
    # o Google e o Bing recusam --glossaries; para eles o glossário é aplicado pelo REMENDO (antes de traduzir)
    if a.glossario and Path(a.glossario).exists() and a.servico not in ("google", "bing"):
        args += ["--glossaries", str(a.glossario)]
    return args


async def correr(args: list[str], entrada: Path, a_livro: str = ""):
    import babeldoc.assets.assets
    from pdf2zh_next.config import ConfigManager
    from pdf2zh_next.high_level import do_translate_async_stream

    sys.argv = ["pdf2zh_next"] + args
    settings = ConfigManager().initialize_config()
    dizer(tipo="etapa", texto="A preparar o motor")
    babeldoc.assets.assets.warmup()
    ultimo = -1
    async for ev in do_translate_async_stream(settings, entrada):
        t = ev.get("type")
        if t in ("progress_update", "progress_start", "progress_end"):
            pct = int(ev.get("overall_progress") or 0)
            if pct != ultimo:
                ultimo = pct
                dizer(tipo="progresso", pct=pct, etapa=ev.get("stage", ""))
        elif t == "error":
            dizer(tipo="erro", texto=str(ev.get("error") or ev))
            return 2
        elif t == "finish":
            r = ev.get("translate_result")
            if isinstance(r, dict):
                mono = r.get("no_watermark_mono_pdf_path") or r.get("mono_pdf_path")
            else:
                mono = getattr(r, "no_watermark_mono_pdf_path", None) or getattr(r, "mono_pdf_path", None)
            if mono and a_livro:
                n = guardar_termos_novos(Path(mono).parent, a_livro)
                if n:
                    dizer(tipo="etapa", texto=f"{n} termos novos no glossário do livro")
            dizer(tipo="fim", ficheiro=str(mono) if mono else "")
            return 0 if mono else 3
    dizer(tipo="erro", texto="O motor terminou sem devolver o ficheiro traduzido.")
    return 3


def main():
    p = argparse.ArgumentParser()
    p.add_argument("entrada", type=Path)
    p.add_argument("saida", type=Path)
    p.add_argument("--servico", default="siliconflowfree", choices=list(SERVICOS))
    p.add_argument("--de", default="en")
    p.add_argument("--para", default="pt")
    p.add_argument("--chave", default="")
    p.add_argument("--modelo", default="")
    p.add_argument("--glossario", default="")
    p.add_argument("--glossario-livro", default="", help="glossário próprio deste livro (lido e atualizado)")
    p.add_argument("--qps", type=float, default=0)
    p.add_argument("--estilos", action="store_true", help="manter itálicos/negritos dentro das frases")
    p.add_argument("--so-argumentos", action="store_true", help="mostra os argumentos e sai (para testes)")
    a = p.parse_args()
    a.base_url = ""
    if a.servico == "agy" and not a.so_argumentos:
        try:
            from agy_ponte import arrancar
            a.base_url = arrancar(a.modelo)
        except Exception as e:  # noqa: BLE001
            dizer(tipo="erro", texto=str(e))
            return 1
        dizer(tipo="etapa", texto="Ligado ao Antigravity CLI (subscrição Google)")
    a.saida.mkdir(parents=True, exist_ok=True)
    if a.glossario_livro:
        a.glossario = juntar_glossario(a.glossario, a.glossario_livro, a.saida / "glossario-usado.csv") or a.glossario
    args = argumentos(a)
    if a.so_argumentos:
        from pdf2zh_next.config import ConfigManager
        sys.argv = ["pdf2zh_next"] + args
        s = ConfigManager().initialize_config()
        dizer(tipo="config", servico=s.translate_engine_settings.translate_engine_type,
              para=s.translation.lang_out, saida=s.translation.output, glossario=s.translation.glossaries,
              split=s.pdf.split_short_lines, dual=not s.pdf.no_dual)
        return 0
    logging.basicConfig(level=logging.WARNING)
    if a.servico in ("google", "bing"):
        gl = a.glossario if a.glossario and Path(a.glossario).exists() else ""
        es_pt = a.de.lower().startswith("es") and a.para.lower().startswith("pt")
        if gl or es_pt:
            preparar_remendos(gl, es_pt)
            if es_pt:
                dizer(tipo="etapa", texto="Correções espanhol→português ligadas")
    try:
        return asyncio.run(correr(args, a.entrada, a.glossario_livro))
    except Exception as e:  # noqa: BLE001
        dizer(tipo="erro", texto=f"{type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
