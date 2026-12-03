"""Minimal, dependency-free HTML table extraction (stdlib html.parser)."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser


class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._stack: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._row_stack: list[list[str] | None] = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
            self._row_stack.append(self._row)
            self._row = None
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(_clean("".join(self._cell)))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._stack:
            self._stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())
            self._row = self._row_stack.pop() if self._row_stack else None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def extract_tables(markup: str) -> list[list[list[str]]]:
    p = _TableParser()
    p.feed(markup)
    p.close()
    return p.tables


def html_to_text(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style).*?</\1>", " ", markup)
    return _clean(re.sub(r"<[^>]+>", " ", markup))
