"""Ponte local entre o motor (PDFMathTranslate-next) e o Antigravity CLI (`agy`).

O motor fala o formato «OpenAI compatível» (POST /v1/chat/completions). Esta ponte recebe esses pedidos
em 127.0.0.1 e passa cada um ao Antigravity CLI em modo headless (`agy -p … --output-format json`), que usa
a sessão Google do utilizador e, por isso, a quota da subscrição Google AI Pro em vez de uma chave da API.
(O Gemini CLI deixou de servir contas pessoais e Google AI Pro a 18/06/2026; o sucessor é o `agy`.)

O motor envia vários parágrafos por pedido (modo LLM), por isso um livro gasta centenas de pedidos e não
milhares. Quando a quota acaba, a ponte responde 429 e o servidor do tradutor põe o livro em pausa.

Uso no motor:   from agy_ponte import arrancar; url = arrancar(modelo="")   # devolve http://127.0.0.1:PORTA/v1
Teste à mão:    python agy_ponte.py            # arranca e mostra o endereço
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TEMPO_MAX = 300           # segundos por pedido
EM_SIMULTANEO = 2         # pedidos ao Gemini CLI ao mesmo tempo
ERRO_QUOTA = re.compile(r"\b429\b|quota|RESOURCE_EXHAUSTED|rate.?limit|too many requests|exhausted", re.I)
# O agy é um agente de programação; estas instruções vão no início de cada pedido para ele só traduzir.
SISTEMA = (
    "És um motor de tradução de livros técnicos. Segue exatamente as instruções do pedido e responde só "
    "com o resultado pedido (a tradução ou o JSON pedido), sem comentários, sem explicações, sem blocos de "
    "código à volta e sem usar ferramentas.\n"
)


def encontrar_agy() -> str:
    """Caminho do Antigravity CLI. A app do Mac arranca sem o PATH do Terminal, por isso procura também nos
    sítios onde o instalador e o Homebrew o põem."""
    achado = shutil.which("agy")
    if achado:
        return achado
    casa = Path.home()
    candidatos = [str(casa / ".local/bin/agy"), str(casa / ".antigravity/bin/agy"), str(casa / ".agy/bin/agy"),
                  "/opt/homebrew/bin/agy", "/usr/local/bin/agy"]
    candidatos += sorted(glob.glob(str(casa / ".antigravity*/**/bin/agy"), recursive=True))
    for c in candidatos:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def _ambiente(agy: str) -> dict:
    env = dict(os.environ)
    extra = [str(Path(agy).parent), "/opt/homebrew/bin", "/usr/local/bin"]
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "/usr/bin:/bin")])
    env.setdefault("NO_COLOR", "1")
    return env


def _texto(conteudo) -> str:
    if isinstance(conteudo, str):
        return conteudo
    if isinstance(conteudo, list):
        return "\n".join(p.get("text", "") for p in conteudo if isinstance(p, dict))
    return str(conteudo or "")


def montar_prompt(mensagens: list[dict], quer_json: bool) -> str:
    partes = [SISTEMA]
    for m in mensagens:
        t = _texto(m.get("content")).strip()
        if not t:
            continue
        papel = m.get("role", "user")
        partes.append(("INSTRUÇÕES:\n" if papel == "system" else "") + t)
    if quer_json:
        partes.append("Responde só com JSON válido.")
    return "\n\n".join(partes)


def limpar(saida: str, quer_json: bool) -> str:
    """Lê o envelope JSON do agy ({"status", "response", "error", …}) e devolve só o texto da resposta."""
    env = None
    for linha in reversed(saida.strip().splitlines()):
        linha = linha.strip()
        if linha.startswith("{"):
            try:
                env = json.loads(linha)
                break
            except json.JSONDecodeError:
                continue
    if env is None:
        txt = saida.strip()
    else:
        if str(env.get("status", "SUCCESS")).upper() != "SUCCESS" or env.get("error"):
            raise RuntimeError(f"{env.get('status', 'ERROR')}: {env.get('error') or 'sem resposta'}"[:500])
        txt = str(env.get("response") or "")
    if quer_json:
        m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", txt.strip(), re.S)
        if m:
            txt = m.group(1)
    if not txt.strip():
        raise RuntimeError("O Antigravity CLI devolveu uma resposta vazia.")
    return txt.strip()


class _Ponte:
    def __init__(self, modelo: str = "", agy: str = ""):
        self.agy = agy or encontrar_agy()
        if not self.agy:
            raise RuntimeError("Não encontrei o Antigravity CLI (agy). No Terminal: "
                               "curl -fsSL https://antigravity.google/cli/install.sh | bash  e depois corre  agy  "
                               "uma vez para entrares com a tua conta Google.")
        self.modelo = modelo
        self.pasta = Path(tempfile.mkdtemp(prefix="tradutor-agy-"))  # pasta vazia: o agente não vê ficheiros teus
        self.vez = threading.Semaphore(EM_SIMULTANEO)
        self.pedidos = 0

    def pedir(self, prompt: str, quer_json: bool) -> str:
        # modo «default»: comandos e escritas ficam a pedir aprovação, que em headless é recusada; --sandbox por cima
        cmd = [self.agy, "-p", prompt, "--output-format", "json", "--mode", "default", "--sandbox",
               "--print-timeout", f"{TEMPO_MAX}s"]
        if self.modelo:
            cmd += ["--model", self.modelo]
        with self.vez:
            self.pedidos += 1
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=TEMPO_MAX + 20, cwd=str(self.pasta),
                               env=_ambiente(self.agy))
        if r.returncode != 0 and not r.stdout.strip().startswith("{"):
            msg = (r.stderr.strip() or r.stdout.strip() or f"código {r.returncode}")[-600:]
            raise RuntimeError(msg)
        return limpar(r.stdout, quer_json)


def _handler(ponte: _Ponte):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # silencioso: o registo do motor já tem o resto
            pass

        def _responder(self, codigo: int, corpo: dict):
            dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def do_GET(self):
            if self.path.rstrip("/").endswith("/models"):
                self._responder(200, {"object": "list", "data": [{"id": ponte.modelo or "agy", "object": "model"}]})
            else:
                self._responder(404, {"error": {"message": "não encontrado"}})

        def do_POST(self):
            if not self.path.rstrip("/").endswith("/chat/completions"):
                self._responder(404, {"error": {"message": "não encontrado"}})
                return
            try:
                pedido = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0) or 0)) or b"{}")
            except Exception:
                self._responder(400, {"error": {"message": "pedido inválido"}})
                return
            quer_json = (pedido.get("response_format") or {}).get("type") == "json_object"
            try:
                texto = ponte.pedir(montar_prompt(pedido.get("messages") or [], quer_json), quer_json)
            except subprocess.TimeoutExpired:
                self._responder(504, {"error": {"message": f"O Antigravity CLI não respondeu em {TEMPO_MAX} s."}})
                return
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                if ERRO_QUOTA.search(msg):
                    # 429: o cliente do motor trata como «abranda» e o servidor do tradutor põe o livro em pausa
                    self._responder(429, {"error": {"message": "429 Too Many Requests (quota do Antigravity): " + msg[:300],
                                                    "type": "rate_limit_exceeded"}})
                else:
                    self._responder(500, {"error": {"message": "Antigravity CLI: " + msg[:400]}})
                return
            self._responder(200, {
                "id": f"agy-{int(time.time() * 1000)}", "object": "chat.completion", "created": int(time.time()),
                "model": ponte.modelo or "agy",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": texto}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            })
    return H


def arrancar(modelo: str = "", agy: str = "") -> str:
    """Arranca a ponte numa thread (porta livre em 127.0.0.1) e devolve o endereço base para o motor."""
    ponte = _Ponte(modelo, agy)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _handler(ponte))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}/v1"


if __name__ == "__main__":
    import sys
    url = arrancar(sys.argv[1] if len(sys.argv) > 1 else "")
    print(f"Ponte do Antigravity CLI em {url} (Ctrl+C para sair)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
