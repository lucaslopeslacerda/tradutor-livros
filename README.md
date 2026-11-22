# Tradutor de Livros

Tradutor de livros PDF e EPUB que corre dentro do Claude. Foi pensado para livros grandes (até mil páginas) e para manuais técnicos.

**Página do projeto:** https://lucaslopeslacerda.github.io/tradutor-livros/
**Abrir o tradutor:** https://claude.ai/artifact/Cs1irnwcrmT94m7osaYqG6

## O que faz

- **Livros grandes:** traduz bloco a bloco (cerca de 3 páginas por bloco) e guarda cada bloco no browser. Quando o limite do plano Claude acaba, fica em espera e retoma sozinho.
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

## Porque é que só traduz dentro do Claude

O tradutor pede as traduções através da capacidade `sample` dos artifacts do Claude (`claude.use("sample")`), que usa o plano da pessoa que o abre. Fora do Claude, por exemplo no GitHub Pages, essa capacidade não existe, por isso o ficheiro `app/index.html` abre mas não consegue traduzir.

Para publicar uma nova versão, envia os ficheiros de `app/` para o artifact.

## Bibliotecas

[pdf.js](https://mozilla.github.io/pdf.js/), [pdf-lib](https://pdf-lib.js.org/) com [fontkit](https://github.com/Hopding/fontkit), [JSZip](https://stuk.github.io/jszip/), [MathJax](https://www.mathjax.org/) e as fontes [DejaVu](https://dejavu-fonts.github.io/) (licença em `app/fonts/LICENSE-DejaVu.txt`).
