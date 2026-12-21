"""
Whether every sentence of a deck was read into an evidence record.

"Not disclosed in the deck" is a finding about the whole deck. The memo may state it only when the deck
says so itself or when extraction read every content sentence; otherwise it is narrowed to "not found in
the statements extracted from the deck" (memo_synthesis.narrow_absences). Found on the prose deck Brindle
Bay (fixture order 0a7ffdfa), where ten records came from ten slides and the memo called the use of
proceeds, pricing and the problem statement undisclosed.

Counted at ingest, inside the analyzer (the chunk boundary's allowlisted reader), from the chunk text as the
analyzer reads it (boilerplate removed, slide labels attached), and stored on the document as a number. Nothing
here reaches the model and nothing reads chunk text at memo time.
"""
import re

from .deck_lines import deck_sentences, repeated_lines, without_repeated

MIN_WORDS = 3


def _norm(text):
    return ' '.join(re.findall(r'[a-z0-9$%]+', (text or '').lower()))


def _content(sentence, heading):
    label = re.sub(r'^\d{1,2}\.\s+', '', heading or '').strip()
    body = sentence.strip()
    if label and body.startswith(f'{label}:'):
        body = body[len(label) + 1:].strip()
    if label and _norm(body) == _norm(label):
        return ''
    return body if len(re.findall(r'[A-Za-z]+', body)) >= MIN_WORDS else ''


def uncovered_sentences(chunk_texts, record_texts):
    """The content sentences of these chunks that no record text contains (or nearly all of)."""
    chunk_texts = list(chunk_texts)
    repeated = repeated_lines(chunk_texts)
    records = [_norm(t) for t in record_texts if t]
    out = []
    for text in chunk_texts:
        for sentence, heading in deck_sentences(without_repeated(text, repeated)):
            body = _content(sentence, heading)
            if not body:
                continue
            key = _norm(body)
            if not any(key in r or (len(r) >= 0.8 * len(key) and r in key) for r in records):
                out.append(body)
    return out

