"""Slide text of a fixture deck, read from the HTML the deck PDF was printed from (decks/*.html)."""
import html
import os
import re
from html.parser import HTMLParser

DECK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'decks')
_BLOCK = {'h1', 'h2', 'h3', 'p', 'li', 'div', 'br'}


class _Slides(HTMLParser):
    def __init__(self):
        super().__init__()
        self.slides, self.depth, self.parts = [], 0, None

    def handle_starttag(self, tag, attrs):
        if tag == 'div' and ('class', 's') in attrs and self.parts is None:
            self.parts, self.depth = [], 1
            return
        if self.parts is not None:
            if tag == 'div':
                self.depth += 1
            if tag in _BLOCK:
                self.parts.append('\n')

    def handle_endtag(self, tag):
        if self.parts is None:
            return
        if tag in _BLOCK:
            self.parts.append('\n')
        if tag == 'div':
            self.depth -= 1
            if self.depth == 0:
                text = re.sub(r'[ \t]+', ' ', html.unescape(''.join(self.parts)))
                self.slides.append('\n'.join(line.strip() for line in text.splitlines() if line.strip()))
                self.parts = None

    def handle_data(self, data):
        if self.parts is not None:
            self.parts.append(data)


def slides(deck_file):
    """Slide texts in order; slide n is slides(...)[n - 1]."""
    with open(os.path.join(DECK_DIR, deck_file), encoding='utf-8') as f:
        parser = _Slides()
        parser.feed(f.read())
    return parser.slides


def deck_text(deck_file):
    return '\n'.join(slides(deck_file))


_FOOTER_LINE = re.compile(r'Fictional company|^Slide \d+$')


def content_text(deck_file):
    """The deck's text without the per-slide footer and slide number (neither is company evidence)."""
    return '\n'.join(line for slide in slides(deck_file) for line in slide.splitlines()
                     if not _FOOTER_LINE.search(line))
