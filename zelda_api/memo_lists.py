"""
List-valued memo sections, read and written one way (RA-002, RA-107 / BW-004).

The memo model may answer a section such as questions_for_management with a
list. IntelligenceMemo stores every section in a TextField, and a TextField
saves a Python list as its repr, so ManyChat's memo holds
"['The company states …', '…']". Ben & Jerry's memo holds the model's own
JSON text, '["What are …", "…"]'. Both reached the IC memo page, its Markdown
export and the memo API as raw list syntax.

By default, three things are recognised as a list:

    a native list or tuple of strings
    a JSON list of strings, or a Python list literal of strings
      (parsed with json.loads / ast.literal_eval -- never eval -- and only
      when no longer than MAX_LITERAL_CHARS)
    "- " bullet text as written below: each item starts at column 0 with
      "- ", and an item's further lines are indented two spaces

The chart reader also accepts the "• " bullets found in saved memo prose.

Anything else -- prose, prose with [S1] citations, a malformed, oversized or
unsupported value -- is not a list and is shown exactly as stored. Brackets
are never stripped: a citation is a bracket, and only a whole-value list is
unwrapped.
"""
import ast
import json
import re

# Parsing is safe but not free: a memo section is a few KB, so a longer value
# is never handed to either parser and is shown as stored.
MAX_LITERAL_CHARS = 50_000
# What a parser may raise on hostile or pathological input (deep nesting).
_PARSE_ERRORS = (ValueError, SyntaxError, TypeError, MemoryError, RecursionError)

# An item starts at column 0 with "- "; its further lines are indented two
# spaces (Markdown list continuation), so an item may contain newlines.
_BULLET = re.compile(r'^-\s+(\S.*?)\s*$')
_DISPLAY_BULLET = re.compile(r'^[-•]\s+(\S.*?)\s*$')
_CONTINUATION = '  '


def _string_items(value):
    if not isinstance(value, (list, tuple)):
        return None
    if not all(isinstance(item, str) for item in value):
        return None                      # unsupported: shown as stored, never dropped
    return [item.strip() for item in value if item.strip()]


def _parsed_items(text):
    if len(text) > MAX_LITERAL_CHARS:
        return None
    for parse in (json.loads, ast.literal_eval):
        try:
            return _string_items(parse(text))
        except _PARSE_ERRORS:
            continue
    return None


def _bullet_items(text, pattern):
    items = []
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            items.append([match.group(1)])
        elif items and line.startswith(_CONTINUATION):
            items[-1].append(line[len(_CONTINUATION):])
        elif items and not line.strip():
            items[-1].append('')
        elif line.strip():
            return None                  # an unindented non-bullet line: prose
    return ['\n'.join(parts).strip() for parts in items] or None


def memo_list_items(value, *, allow_display_bullets=False):
    """The section's items in order, or None when the value is not a list."""
    if isinstance(value, (list, tuple)):
        return _string_items(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith('[') and text.endswith(']'):
        return _parsed_items(text)
    return _bullet_items(text, _DISPLAY_BULLET if allow_display_bullets else _BULLET)


# A scenario section (upside/base/downside) is three labelled lines. The model
# sometimes answers one as an object -- {"disclosed": ..., "missing": ...,
# "a_reviewer_could_ask": ...} -- and memo_text then stored and showed it as
# raw JSON (IC Memo QA order 7482f0b1). Such an object, native or as JSON
# text, reads as the same three lines a plain-text scenario uses. Only an
# object whose every key is one of these labels and whose every value is text
# qualifies; anything else is handled exactly as before.
SCENARIO_LABELS = (
    ('Disclosed', ('disclosed',)),
    ('Missing', ('missing',)),
    ('A reviewer could ask', ('a_reviewer_could_ask', 'reviewer_could_ask', 'a_reviewer_could_ask_',
                              'reviewer_question', 'question')),
)
_SCENARIO_KEYS = {alias: label for label, aliases in SCENARIO_LABELS for alias in aliases}


def _scenario_key(key):
    return re.sub(r'[^a-z]+', '_', key.lower()).strip('_') if isinstance(key, str) else None


def scenario_lines(value):
    """The scenario object as "Disclosed: ..." lines, or None when it is not one."""
    if isinstance(value, str):
        text = value.strip()
        if not (text.startswith('{') and text.endswith('}')) or len(text) > MAX_LITERAL_CHARS:
            return None
        try:
            value = json.loads(text)
        except _PARSE_ERRORS:
            return None
    if not isinstance(value, dict) or not value:
        return None
    found = {}
    for key, part in value.items():
        label = _SCENARIO_KEYS.get(_scenario_key(key))
        if label is None or label in found:
            return None
        items = memo_list_items(part) if isinstance(part, (list, tuple)) else None
        if items is not None:
            part = '; '.join(items)
        if not isinstance(part, str):
            return None
        found[label] = ' '.join(part.split())
    return '\n'.join(f'{label}: {found[label]}' for label, _ in SCENARIO_LABELS
                     if found.get(label))


def memo_text(value):
    """
    The section as plain text: a list becomes one "- item" line per item, with
    an item's further lines indented two spaces, so it reads as bullets in
    Markdown, the admin, the memo API and anything else that prints the field,
    and reads back as the same items. Every other value is returned unchanged;
    a value that is neither text nor a list of strings is serialised whole as
    JSON rather than repr'd or dropped.
    """
    scenario = scenario_lines(value)
    if scenario is not None:
        return scenario
    items = memo_list_items(value)
    if items is not None:
        return '\n'.join('- ' + item.replace('\n', '\n' + _CONTINUATION) for item in items)
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)
