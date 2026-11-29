#!/bin/bash
# Abre o Tradutor de Livros: arranca o servidor (se ainda não estiver a correr) e abre a página.
#   bash ~/.tradutor-livros/abrir.sh          abre
#   bash ~/.tradutor-livros/abrir.sh parar    desliga o servidor
DIR="$(cd "$(dirname "$0")" && pwd)"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
PY="$("$UV" tool dir)/pdf2zh-next/bin/python"
URL="http://127.0.0.1:8765"
LOG="$HOME/Tradutor de Livros/servidor.log"
mkdir -p "$HOME/Tradutor de Livros"

if [ "$1" = "parar" ]; then
  pkill -f "tradutor-livros/servidor.py" && echo "Tradutor de Livros desligado." || echo "Não estava a correr."
  exit 0
fi

if curl -s -m 2 "$URL/api/ping" >/dev/null; then
  echo "O Tradutor de Livros já está a correr."
else
  echo "A arrancar o Tradutor de Livros…"
  cd "$DIR" || exit 1
  nohup "$PY" "$DIR/servidor.py" >> "$LOG" 2>&1 &
  for i in $(seq 1 120); do
    sleep 0.5
    curl -s -m 1 "$URL/api/ping" >/dev/null && break
    if ! kill -0 $! 2>/dev/null; then
      echo "O servidor parou com um erro. Últimas linhas do registo ($LOG):"
      tail -n 15 "$LOG"
      exit 1
    fi
  done
fi
echo "Aberto em $URL  (para desligar: bash ~/.tradutor-livros/abrir.sh parar)"
open "$URL" 2>/dev/null || true
