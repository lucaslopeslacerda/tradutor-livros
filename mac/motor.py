"""Traduz UM ficheiro PDF (uma parte do livro) com o PDFMathTranslate-next e escreve o progresso
em linhas JSON no stdout. O servidor corre isto num processo à parte para cada parte:
se uma parte falhar, só essa falha.

Uso: python motor.py ENTRADA.pdf PASTA_SAIDA --servico siliconflowfree --de en --para pt
                     [--chave CHAVE] [--glossario ficheiro.csv]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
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
}


def argumentos(a) -> list[str]:
    flag, flag_chave = SERVICOS[a.servico]
    args = [str(a.entrada), flag, "--lang-in", a.de, "--lang-out", a.para, "--output", str(a.saida),
            "--no-dual", "--watermark-output-mode", "no_watermark", "--split-short-lines"]
    if flag_chave:
        if not a.chave:
            raise SystemExit(f"Falta a chave para {a.servico}.")
        args += [flag_chave, a.chave]
    if a.servico == "gemini" and a.modelo:
        args += ["--gemini-model", a.modelo]
    if a.servico in ("google", "bing"):
        # tradutores web gratuitos: poucos pedidos por segundo, um de cada vez, para não serem bloqueados
        args += ["--qps", str(a.qps or 2), "--pool-max-workers", "1"]
    if a.glossario and Path(a.glossario).exists():
        args += ["--glossaries", str(a.glossario)]
    return args


async def correr(args: list[str], entrada: Path):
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
    p.add_argument("--qps", type=float, default=0)
    p.add_argument("--so-argumentos", action="store_true", help="mostra os argumentos e sai (para testes)")
    a = p.parse_args()
    a.saida.mkdir(parents=True, exist_ok=True)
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
    try:
        return asyncio.run(correr(args, a.entrada))
    except Exception as e:  # noqa: BLE001
        dizer(tipo="erro", texto=f"{type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
