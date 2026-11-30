# Tradutor de Livros

Tradutor de livros PDF e EPUB que traduz com o Google Gemini (chave grátis) ou com o Claude. Foi pensado para livros grandes (até mil páginas) e para manuais técnicos.

**Página do projeto:** https://lucaslopeslacerda.github.io/tradutor-livros/
**Tradutor (Gemini):** https://lucaslopeslacerda.github.io/tradutor-livros/app/
**Tradutor no Claude:** https://claude.ai/artifact/Cs1irnwcrmT94m7osaYqG6

## O que faz

- **Google Tradutor** através de um Google Apps Script do próprio utilizador (`LanguageApp.translate`, 5 000 pedidos/dia grátis), com os termos do glossário protegidos por `notranslate`.
- **Outros motores:** tradutor nativo do Chrome (Translator API: rápido, grátis, sem limites) com Gemini ou Claude só para as páginas com fórmulas; só Gemini (chave grátis do Google AI Studio); ou Claude (dentro do artifact).
- **Livros grandes:** traduz bloco a bloco (cerca de 3 páginas por bloco) e guarda cada bloco no browser. Quando o limite ou a quota diária acaba, fica em espera e retoma sozinho.
- **Glossário vivo:** procura no livro inteiro os nomes e termos que se repetem e mantém-nos iguais do início ao fim. Os termos novos são acrescentados durante a tradução.
- **Modo técnico:** segue a convenção dos manuais da área (flip-flop fica flip-flop, op-amp passa a amplificador operacional (AmpOp)) e não mexe em código, unidades, pinos nem referências de componentes.
- **Modo visão:** as páginas com fórmulas, tabelas ou sem texto (digitalizadas) vão para o Claude como imagem. As fórmulas voltam em LaTeX.
- **Exportação:** PDF só tradução, PDF bilingue (páginas originais intercaladas com a tradução), EPUB (com MathML) e TXT.
- **Entrada:** PDF e EPUB.

## Tradutor para Mac (livros grandes, mantém a paginação)

Na pasta `mac/` está uma segunda versão, que corre no Mac e usa o motor do
[PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next) (BabelDOC, licença AGPL-3.0)
para devolver o PDF com o aspeto original. Instalar ou atualizar (Terminal):

```bash
curl -fsSL https://raw.githubusercontent.com/lucaslopeslacerda/tradutor-livros/main/mac/instalar.sh | bash
```

Cria a app **Tradutor de Livros** em `~/Applications`. Os livros ficam em `~/Tradutor de Livros/`.

1. **Analisar:** encontra o índice e os capítulos (pelos marcadores do PDF ou pelo índice) e divide o livro em partes.
2. **Índice:** os títulos do índice são traduzidos à parte (Google Tradutor ou Gemini) e cada linha é reescrita com os pontinhos e o número da página.
3. **1.ª parte:** é traduzida e mostrada para avaliares (aprovar ou refazer com outro serviço).
4. **Traduzir:** parte a parte; um erro só afeta essa parte, que se pode repetir. Retoma onde parou.
5. **Unir:** junta as partes; pré-visualizar e aprovar.
6. **OCR e ligações:** OCR (reconhecimento de texto do macOS) nas páginas digitalizadas, cada linha do índice passa a ligar à sua página e o PDF ganha marcadores traduzidos.

**Traduzir com a subscrição Google AI Pro (Antigravity CLI):** em «Livro traduzido por», escolhe **Antigravity CLI**.
O tradutor passa os pedidos ao [Antigravity CLI](https://antigravity.google/docs/cli/headless/) (`agy`), que usa a tua
sessão Google e a quota da subscrição, sem chave da API e sem custo extra. Só funciona neste Mac.
(O Gemini CLI deixou de servir contas pessoais e Google AI Pro a 18/06/2026; o `agy` é o sucessor.) Preparar uma vez, no Terminal:

```bash
curl -fsSL https://antigravity.google/cli/install.sh | bash
agy           # entra com a conta Google que tem o Google AI Pro; depois sai
```

Como funciona: `agy_ponte.py` arranca uma ponte local (127.0.0.1, formato «OpenAI compatível») e o motor envia
vários parágrafos por pedido, por isso um livro gasta centenas de pedidos e não milhares. Cada pedido corre
`agy -p … --output-format json --mode default --sandbox` numa pasta vazia (o agente não mexe nos teus ficheiros).
Quando a quota acaba, o livro fica em pausa e retoma sozinho mais tarde. Em Definições podes fixar o modelo
(vazio = o que o agy escolher; a lista sai de `agy models`).
O botão **📊 Consumo** mostra o que o tradutor gastou hoje e nos últimos 7 dias (pedidos e tokens de entrada e saída, registados
em `~/Tradutor de Livros/uso-agy.jsonl`) e, em «Ver quota no Google», o estado da quota da conta (`agy -p /usage`).

**Onde traduzir:** neste Mac ou no **Google Colab**. No Colab, o Mac põe as partes no Google Drive
(`TradutorLivros/<livro>/`), o caderno [`Tradutor_Colab.ipynb`](https://colab.research.google.com/github/lucaslopeslacerda/tradutor-livros/blob/main/mac/Tradutor_Colab.ipynb)
traduz cada parte nos servidores da Google (`colab_trabalhador.py`) e o Mac continua o resto (aprovação, união, OCR).
Precisa da app Google Drive para computador.

Ficheiros: `servidor.py` (servidor local e etapas), `remoto.py` (troca de partes com o Colab pelo Drive), `livro.py` (índice, divisão, união, OCR, ligações),
`motor.py` (traduz uma parte com o PDFMathTranslate-next), `agy_ponte.py` (ponte para o Antigravity CLI), `pagina.html` (interface),
`glossario-eletrotecnia.csv`, `instalar.sh`, `abrir.sh`. Testes sem internet: `TRADUTOR_FALSO=1 python servidor.py`.

## Estrutura

```
index.html        página do projeto (GitHub Pages)
app/index.html    o tradutor (artifact do Claude)
app/fonts/        fontes DejaVu usadas no PDF exportado
assets/           capturas usadas na página
mac/              tradutor para Mac (PDFMathTranslate-next + índice, partes, OCR)
```

## Motores de tradução

- **Chrome nativo:** usa a [Translator API](https://developer.chrome.com/docs/ai/translator-api) do Chrome para computador (138+). Traduz parágrafo a parágrafo no próprio computador. Os termos do glossário são trocados por marcadores antes de traduzir e repostos depois; se um marcador se perder, o parágrafo é traduzido sem proteção. As páginas com imagem vão para o Gemini ou o Claude.
- **Gemini:** a página chama a API do Gemini diretamente do browser (`streamGenerateContent`), com a chave guardada só no `localStorage` de quem a usa. Escolhe automaticamente um modelo Flash da lista que a chave tem disponível. Respeita os limites por minuto (`RetryInfo`) e por dia (renova à meia-noite do Pacífico).
- **Claude:** dentro de um artifact, usa a capacidade `sample` (`claude.use("sample")`). Dentro do Claude a página não pode contactar o Gemini, por causa da política de segurança dos artifacts.

Para publicar uma nova versão no Claude, envia os ficheiros de `app/` para o artifact.


## Bibliotecas

[pdf.js](https://mozilla.github.io/pdf.js/), [pdf-lib](https://pdf-lib.js.org/) com [fontkit](https://github.com/Hopding/fontkit), [JSZip](https://stuk.github.io/jszip/), [MathJax](https://www.mathjax.org/) e as fontes [DejaVu](https://dejavu-fonts.github.io/) (licença em `app/fonts/LICENSE-DejaVu.txt`).

## Última versão

Versão atualizada e melhorada, introduza no terminal: echo 'alias tradutor="bash ~/.tradutor-livros/abrir.sh"' >> ~/.zshrc && source ~/.zshrc
ou simplesmente tradutor

