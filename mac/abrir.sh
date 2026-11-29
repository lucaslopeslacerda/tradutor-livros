#!/bin/bash
# Abre o Tradutor de Livros: arranca o servidor (se ainda não estiver a correr) e abre a página.
DIR="$(cd "$(dirname "$0")" && pwd)"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
PY="$("$UV" tool dir)/pdf2zh-next/bin/python"
URL="http://127.0.0.1:8765"
mkdir -p "$HOME/Tradutor de Livros"
if ! curl -s -m 2 "$URL/api/ping" >/dev/null; then
  cd "$DIR" || exit 1
  nohup "$PY" "$DIR/servidor.py" >> "$HOME/Tradutor de Livros/servidor.log" 2>&1 &
  for i in $(seq 1 60); do sleep 0.5; curl -s -m 1 "$URL/api/ping" >/dev/null && break; done
fi
open "$URL"
