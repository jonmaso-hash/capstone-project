"""Numbers stated in text, normalised so a memo figure can be matched to the deck figure it restates."""
import re
from dataclasses import dataclass

_MONTH = (r'(?:January|February|March|April|May|June|July|August|September|October|November|December|'
          r'Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?')
_DATE = re.compile(rf'\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}\b')
_SCALE = {'thousand': 1e3, 'k': 1e3, 'million': 1e6, 'm': 1e6, 'mm': 1e6, 'billion': 1e9, 'b': 1e9, 'bn': 1e9}
_NUMBER = re.compile(
    r'(?<![\w.])(?<![A-Za-z]-)'                      # not "3PL", "K-12", "S17", "v2.4"
    r'(?P<cur>\$)?\s?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)'
    r'(?:\s?(?P<pct>%|percent\b)|\s?(?P<scale>million|billion|thousand|bn|mm|[MBK])\b)?'
    r'(?![\w])', re.I)


@dataclass(frozen=True)
class Figure:
    value: float
    kind: str      # 'pct', 'year' or 'num' (money and plain counts compare as numbers)
    raw: str
    start: int


def figures(text):
    """Every figure in the text, dates removed first (a date is matched as a date, not as its day number)."""
    text = _DATE.sub(lambda m: ' ' * len(m.group(0)), text)
    out = []
    for m in _NUMBER.finditer(text):
        num = float(m.group('num').replace(',', ''))
        if m.group('pct'):
            out.append(Figure(num, 'pct', m.group(0).strip(), m.start()))
            continue
        scale = (m.group('scale') or '').lower()
        if scale:
            num *= _SCALE[scale]
        elif not m.group('cur') and re.fullmatch(r'(?:19|20)\d{2}', m.group('num')):
            out.append(Figure(num, 'year', m.group(0).strip(), m.start()))
            continue
        out.append(Figure(num, 'num', m.group(0).strip(), m.start()))
    return out


def same(a, b):
    if a.kind != b.kind and 'pct' in (a.kind, b.kind):
        return False
    if a.kind == 'year' or b.kind == 'year':
        return a.value == b.value
    return abs(a.value - b.value) <= max(abs(b.value) * 0.005, 1e-9)


def contains(figure_list, figure):
    return any(same(figure, other) for other in figure_list)
