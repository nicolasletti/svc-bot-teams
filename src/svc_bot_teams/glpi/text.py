"""Converte o HTML dos campos do GLPI em texto simples."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

#: Elementos que, no texto corrido, equivalem a uma quebra de linha.
_BLOCKS = {"br", "p", "div", "li", "tr", "ul", "ol", "table", "blockquote", "pre",
           "h1", "h2", "h3", "h4", "h5", "h6"}
#: Elementos cujo conteúdo não é texto para o leitor.
_HIDDEN = {"script", "style"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN:
            self._hidden += 1
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN:
            self._hidden = max(self._hidden - 1, 0)
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def html_to_text(value: str) -> str:
    """Texto sem marcação, uma linha por parágrafo e sem linhas vazias.

    Dependendo da versão, o GLPI devolve o HTML "escapado" (``&#60;p&#62;``); nesse
    caso ele é desfeito antes. Imagens coladas na descrição são ignoradas.
    """
    if "<" not in value:
        value = html.unescape(value)
    extractor = _TextExtractor()
    extractor.feed(value)
    extractor.close()
    lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(extractor.parts).split("\n"))
    return "\n".join(line for line in lines if line)
