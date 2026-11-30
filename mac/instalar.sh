#!/bin/bash
# Instala (ou atualiza) o Tradutor de Livros no Mac.
#   curl -fsSL https://raw.githubusercontent.com/lucaslopeslacerda/tradutor-livros/main/mac/instalar.sh | bash
set -e
REPO="lucaslopeslacerda/tradutor-livros"
# usa a versão exata mais recente (o endereço «main» pode vir de uma cópia em cache com uns minutos)
SHA="$(curl -fsSL "https://api.github.com/repos/$REPO/commits/main" 2>/dev/null | grep -m1 '"sha"' | cut -d'"' -f4)"
BASE="https://raw.githubusercontent.com/$REPO/${SHA:-main}/mac"
DIR="$HOME/.tradutor-livros"
echo "== Tradutor de Livros: instalação =="

if ! command -v uv >/dev/null && [ ! -x "$HOME/.local/bin/uv" ]; then
  echo "-> A instalar o uv"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"

echo "-> A instalar o motor (PDFMathTranslate-next) e o OCR do macOS"
"$UV" tool install --python 3.12 pdf2zh-next --with "gradio>=5.20,<6" --with ocrmac --force

echo "-> A descarregar o Tradutor"
mkdir -p "$DIR"
for f in servidor.py livro.py motor.py remoto.py gemini_ponte.py pagina.html glossario-eletrotecnia.csv abrir.sh; do
  curl -fsSL "$BASE/$f?v=$(date +%s)" -o "$DIR/$f"
done
chmod +x "$DIR/abrir.sh"

# se o servidor antigo estiver a correr, desliga-o para usar a versão nova
pkill -f "tradutor-livros/servidor.py" 2>/dev/null || true
lsof -ti tcp:8765 2>/dev/null | xargs kill 2>/dev/null || true
sleep 1

echo "-> A criar a app «Tradutor de Livros»"
APP="$HOME/Applications/Tradutor de Livros.app"
mkdir -p "$HOME/Applications"
rm -rf "$APP"
osacompile -o "$APP" -e 'do shell script "/bin/bash \"$HOME/.tradutor-livros/abrir.sh\" > /dev/null 2>&1 &"'

if ! command -v gemini >/dev/null && [ ! -x /opt/homebrew/bin/gemini ] && [ ! -x /usr/local/bin/gemini ]; then
  echo
  echo "Opcional: para traduzir com a tua subscrição Google AI Pro (serviço «Gemini CLI»), instala o Gemini CLI:"
  echo "   brew install gemini-cli   e depois corre   gemini   uma vez para entrares com a conta Google."
fi

echo
echo "Pronto. Abre a app «Tradutor de Livros» (Spotlight: Cmd+Espaço → Tradutor)."
echo "Os livros ficam em ~/Tradutor de Livros/."
open "$APP"
