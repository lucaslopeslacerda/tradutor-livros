"""Traduz UM ficheiro PDF (uma parte do livro) com o PDFMathTranslate-next e escreve o progresso
em linhas JSON no stdout. O servidor corre isto num processo à parte para cada parte:
se uma parte falhar, só essa falha.

Uso: python motor.py ENTRADA.pdf PASTA_SAIDA --servico siliconflowfree|google|bing|gemini|deepseek|geminicli --de en --para pt
                     [--chave CHAVE] [--glossario ficheiro.csv]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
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
    # Gemini CLI: o motor fala «OpenAI compatível» com a ponte local (gemini_ponte.py), que usa a sessão
    # Google do utilizador (quota da subscrição Google AI Pro), sem chave da API
    "geminicli": ("--openaicompatible", None),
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
    if a.servico == "geminicli":
        args += ["--openai-compatible-base-url", a.base_url or "http://127.0.0.1:9/v1",
                 "--openai-compatible-api-key", "local", "--openai-compatible-model", a.modelo or "gemini-cli",
                 "--openai-compatible-timeout", "300",
                 # o CLI demora alguns segundos por pedido e a quota é diária: poucos pedidos de cada vez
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
    if a.servico == "geminicli" and not a.so_argumentos:
        try:
            from gemini_ponte import arrancar
            a.base_url = arrancar(a.modelo)
        except Exception as e:  # noqa: BLE001
            dizer(tipo="erro", texto=str(e))
            return 1
        dizer(tipo="etapa", texto="Ligado ao Gemini CLI (subscrição Google)")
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
    if a.servico in ("google", "bing") and a.glossario and Path(a.glossario).exists():
        preparar_glossario_google(a.glossario)
    try:
        return asyncio.run(correr(args, a.entrada, a.glossario_livro))
    except Exception as e:  # noqa: BLE001
        dizer(tipo="erro", texto=f"{type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
