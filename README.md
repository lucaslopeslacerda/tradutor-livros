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

## Estrutura

```
index.html        página do projeto (GitHub Pages)
app/index.html    o tradutor (artifact do Claude)
app/fonts/        fontes DejaVu usadas no PDF exportado
assets/           capturas usadas na página
```

## Motores de tradução

- **Chrome nativo:** usa a [Translator API](https://developer.chrome.com/docs/ai/translator-api) do Chrome para computador (138+). Traduz parágrafo a parágrafo no próprio computador. Os termos do glossário são trocados por marcadores antes de traduzir e repostos depois; se um marcador se perder, o parágrafo é traduzido sem proteção. As páginas com imagem vão para o Gemini ou o Claude.
- **Gemini:** a página chama a API do Gemini diretamente do browser (`streamGenerateContent`), com a chave guardada só no `localStorage` de quem a usa. Escolhe automaticamente um modelo Flash da lista que a chave tem disponível. Respeita os limites por minuto (`RetryInfo`) e por dia (renova à meia-noite do Pacífico).
- **Claude:** dentro de um artifact, usa a capacidade `sample` (`claude.use("sample")`). Dentro do Claude a página não pode contactar o Gemini, por causa da política de segurança dos artifacts.

Para publicar uma nova versão no Claude, envia os ficheiros de `app/` para o artifact.

## Bibliotecas

[pdf.js](https://mozilla.github.io/pdf.js/), [pdf-lib](https://pdf-lib.js.org/) com [fontkit](https://github.com/Hopding/fontkit), [JSZip](https://stuk.github.io/jszip/), [MathJax](https://www.mathjax.org/) e as fontes [DejaVu](https://dejavu-fonts.github.io/) (licença em `app/fonts/LICENSE-DejaVu.txt`).
