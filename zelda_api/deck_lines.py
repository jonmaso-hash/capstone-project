"""
The sentences of one chunk of deck text, each with the slide heading it sits under.

Found on the Interlink Foundry draft deck (QA order 77639357 / ee93a752): a
text-first PDF whose fifteen numbered slides share two pages. The analyzer split
every line break as a sentence end, so

  * a PDF soft wrap cut sentences in half -- "Raising $100,000 Friends & Family
    at a $2.4M" lost "pre-money valuation", and the Problem statement ended at
    "while public markets have";
  * a slide's heading and its body were unrelated lines -- "13. Founder" and
    "Jonathan Mason -- veteran, full-stack engineer, solo builder" are one
    statement, but no single line said so, and the Team category found neither;
  * a page held many slides, so the chunk title ("Interlink Foundry") was the
    only citation a statement could carry.

Two narrow rules, nothing inferred:

  SOFT WRAP. A line is rejoined to the line before it only when it starts in
  lower case and the line before is a long line of prose (SOFT_WRAP_MIN_CHARS
  and five words or more) with no closing punctuation. A short line is never
  extended, so a figure alone on its line ("500M" / "messages/month") is left to
  usage_basis.join_split_usage_lines, which decides who owns it.

  SLIDE HEADING. A numbered title line ("13. Founder") -- a number, then at most
  five capitalised words with no digits or closing punctuation -- labels the
  line after it: "Founder: Jonathan Mason ...". A body that already carries its
  own label ("Use of funds: ...") keeps it. A heading with no body (another
  heading follows, or the chunk ends) is kept as an ordinary line, so a short
  numbered list loses nothing. Every sentence carries the latest heading as its
  citation ("13. Founder"), or None before the first.

  SLIDE TITLE. A deck exported one slide per page has no numbers: its title is
  the page's first line ("Problem", "The Ask") and the body follows. Found on a
  fictional QA deck (IC Memo order 92c51177): the Problem slide's body names no
  Problem keyword, so the memo reported "No problem statement was extracted",
  and the "Funding to Date" slide's pre-seed round was never seen. When a chunk
  has no numbered heading at all, its first non-empty line -- if it has the
  shape of a heading without the number -- is that slide's heading under the
  same rules. A chunk with numbered headings is read exactly as before.
"""
import re

# An honorific's period is not a sentence end: "Who we are: Dr. Imani Okoro, founder and CEO" split
# at "Dr." and left the founder line without its name (QA deck Brindle Bay, slide 6).
# Nor is the period of a one-letter abbreviation: "U.S. warehouse management software market: $4.1 billion" split at
# "U.S." and the market record lost which market it sizes (QA deck Pallet Ledger, slide 5; fixture order 997863e9).
SENTENCE_END = re.compile(r'(?<!\d)(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bProf)(?<!\bSt)(?<!\b[A-Z])[.!?](?!\d)')
SLIDE_HEADING = re.compile(r"^\s*(\d{1,2})[.)]\s+([A-Z][A-Za-z&/'’ -]{0,40}?)\s*$")
SLIDE_TITLE = re.compile(r"^\s*([A-Z][A-Za-z&/'’ -]{0,40}?)\s*$")
SOFT_WRAP_MIN_CHARS = 40

# "Use of funds: ..." / "use of proceeds" -- what a raise is for, never an amount.
# Or in prose: "About half of the round will go to district sales; the rest to tutor recruiting and
# product" (QA deck Brindle Bay, slide 10), where the memo said no use of proceeds was disclosed.
USE_OF_FUNDS = re.compile(r'(?P<label>\buse\s+of\s+(?:funds|proceeds)\b)'
                          r'|\b(?:of|from)\s+(?:the|this)\s+(?:round|raise|proceeds|capital|investment)\s+'
                          r'(?:will|would|is\s+to|are\s+to)\s+(?:go|be\s+(?:used|spent|allocated|invested)|fund)\b',
                          re.IGNORECASE)


def _heading(line):
    match = SLIDE_HEADING.match(line or '')
    if not match or len(match.group(2).split()) > 5:
        return None
    return match.group(1), match.group(2).strip()


def _title(line):
    """The unnumbered slide title "Problem" / "The Ask" -> (None, label), else None."""
    match = SLIDE_TITLE.match(line or '')
    if not match or len(match.group(1).split()) > 5:
        return None
    return None, match.group(1).strip()


def _unwrap(text):
    lines = []
    for line in (text or '').split('\n'):
        stripped = line.strip()
        prev = lines[-1].rstrip() if lines else ''
        if (stripped[:1].islower() and len(prev) >= SOFT_WRAP_MIN_CHARS and len(prev.split()) >= 5
                and not re.search(r'[.!?:;]$', prev) and _heading(prev) is None):
            lines[-1] = prev + ' ' + stripped
        else:
            lines.append(line)
    return lines


def deck_sentences(text):
    """[(sentence, heading)] for one chunk, in order. `heading` is "13. Founder" or None."""
    out = []
    heading = None            # the citation for what follows
    pending = None            # (raw heading line, label) still waiting for its body

    def emit(line, cited):
        for sentence in SENTENCE_END.split(line):
            out.append((sentence, cited))

    lines = _unwrap(text)
    # One slide per page: no numbered heading anywhere in the chunk, so its
    # first non-empty line may be the slide's title.
    title_at = None
    if not any(_heading(line) for line in lines):
        title_at = next((i for i, line in enumerate(lines) if line.strip()), None)

    for i, line in enumerate(lines):
        found = _heading(line) or (_title(line) if i == title_at else None)
        if found is not None:
            if pending is not None:
                emit(pending[0], heading)  # a heading with no body stays a line, under itself
            heading = f'{found[0]}. {found[1]}' if found[0] else found[1]
            pending = (line, found[1])
            continue
        if not line.strip():
            emit(line, heading)
            continue
        if pending is not None:
            label = pending[1]
            pending = None
            if ':' not in line:
                line = f'{label}: {line.strip()}'
        emit(line, heading)
    if pending is not None:
        emit(pending[0], heading)
    return out


# --- the source a deck gives for one line -----------------------------------
#
# Slide 2 of the QA deck Pallet Ledger reads "... lose an estimated 2.1% of shipped inventory value to mis-picks" /
# "Source: Pallet Ledger survey of 40 warehouse operators, May 2026" / "Mis-picks cause chargebacks ... $180 per
# incident". Extraction kept both figures and dropped the source, and the memo said neither had one (fixture order
# 52478ad9). A "Source:" line belongs to the content line directly above it, and an inline "(Source: ...)" to its own
# line; the next figure on the slide has no source unless it carries its own.
_SOURCE_LINE = re.compile(r'^\s*(?:data\s+)?sources?\s*:\s*(?P<src>\S.*?)\s*\.?\s*$', re.IGNORECASE)
_INLINE_SOURCE = re.compile(r'[(\[]\s*sources?\s*:\s*(?P<src>[^)\]]+?)\s*[)\]]|\s[—–-]\s*sources?\s*:\s*(?P<tail>.+?)\s*\.?\s*$',
                            re.IGNORECASE)


def _words(text):
    return ' '.join(re.findall(r'[a-z0-9$%]+', (text or '').lower()))


def stated_source(text, sentence):
    """The source the deck states for `sentence` in this chunk's text, or ''."""
    key = _words(sentence)
    if len(key.split()) < 3:
        return ''
    lines = _unwrap(text)
    for i, line in enumerate(lines):
        own = _words(line)
        if not own or not (key in own or (len(own.split()) >= 3 and own in key)):
            continue
        inline = _INLINE_SOURCE.search(line)
        if inline:
            return (inline.group('src') or inline.group('tail')).strip()
        following = next((nxt for nxt in lines[i + 1:] if nxt.strip()), '')
        match = _SOURCE_LINE.match(following)
        return match.group('src').strip() if match else ''
    return ''


# --- lines every slide repeats ---------------------------------------------
#
# A deck footer ("Fictional company created for software QA. Not a real
# offering. Slide 4") is on every slide. Read as content, its "Not a real
# offering" was the Product statement of both QA decks (IC Memo orders
# 76e92d96 / ecfc3180), and the memo described the product from it. A line is
# boilerplate when it recurs, with only its numbers changed, on at least
# REPEATED_MIN_CHUNKS chunks and on half or more of them. Short decks (under
# three chunks) keep every line: nothing there can be told apart from content.
REPEATED_MIN_CHUNKS = 3


def _line_key(line):
    return re.sub(r'\d+', '#', ' '.join(line.split())).lower()


def repeated_lines(texts):
    """The normalised lines that recur across these chunk texts, as a set of keys."""
    texts = list(texts)
    counts = {}
    for text in texts:
        for key in {_line_key(line) for line in (text or '').split('\n') if line.strip()}:
            counts[key] = counts.get(key, 0) + 1
    floor = max(REPEATED_MIN_CHUNKS, (len(texts) + 1) // 2)
    return {key for key, count in counts.items() if count >= floor}


def without_repeated(text, repeated):
    """The chunk text with its boilerplate lines removed."""
    if not repeated:
        return text
    return '\n'.join(line for line in (text or '').split('\n') if _line_key(line) not in repeated)


# --- a named person and the role the deck gives them -----------------------
#
# "Maya Okafor, CEO — 8 years as operations director at a regional 3PL".
# Only the shape "Name, Role" (or "Name — Role", "Name (Role)") counts: two or
# more capitalised words, then a founder or C-level title. A role with no name
# ("Founder & CEO — agricultural engineer") is not one, so the memo reports the
# name as not stated instead of a name being inferred.
# A name may carry an honorific ("Dr. Imani Okoro") and accented letters ("Tomás Reyna"), and a
# prose deck writes the role in lower case ("founder and CEO", "head of operations") -- QA deck
# Brindle Bay, slide 6, where the memo said no name was stated for the founder.
_UPPER = "A-ZÀ-ÖØ-Þ"
_LOWER = "a-zß-öø-ÿ"
_NAME = (rf"(?:(?:Dr|Mr|Mrs|Ms|Prof)\.?\s+)?[{_UPPER}][{_LOWER}]+"
         rf"(?:[ -](?:[{_UPPER}][{_LOWER}'’-]+|[{_UPPER}]\.))+")
_ROLE = (r"(?:[Cc]o-?[Ff]ounder|[Ff]ounder|CEO|CTO|COO|CFO|CPO|CMO|President|"
         r"Chief\s+[A-Z][a-z]+\s+Officer|[Hh]ead\s+of\s+[A-Za-z]+|VP\s+of\s+[A-Za-z]+|"
         r"[Vv]ice\s+[Pp]resident\s+of\s+[A-Za-z]+)")
FOUNDER_LINE = re.compile(
    rf"^\s*(?:[A-Z][A-Za-z ]{{0,20}}:\s*)?(?P<line>(?P<name>{_NAME})\s*(?:,|—|–|-|\()\s*"
    rf"(?P<role>{_ROLE}(?:\s*(?:&|and|/|,)\s*{_ROLE})*)\b.*)$")


# A role the deck names without a person: "Co-founder & CTO: name to be
# announced" (QA deck Harborline Dental, slide 6). Kept so the memo can say the
# role exists and its holder is not named.
ROLE_UNNAMED = re.compile(
    rf"^\s*(?:[A-Z][A-Za-z ]{{0,20}}:\s*(?=(?:Co-?[Ff]ounder|Founder|C[A-Z]O|President|Chief)))?"
    rf"(?P<line>(?P<role>{_ROLE}(?:\s*(?:&|and|/|,)\s*{_ROLE})*)\s*[:\-—–]\s*"
    r"(?i:(?:name\s+)?(?:to\s+be\s+(?:announced|named|hired|confirmed)|tba|tbd|not\s+(?:yet\s+)?"
    r"(?:named|disclosed|announced|hired)|open|vacant|hiring)\b.*))$")


def role_unnamed(sentence):
    """The role-without-a-name line, without a slide label, or None."""
    match = ROLE_UNNAMED.match(sentence or '')
    return match.group('line').strip() if match else None


def founder_line(sentence):
    """The "Name, Role ..." line this sentence states, without a slide label, or None."""
    match = FOUNDER_LINE.match(sentence or '')
    return match.group('line').strip() if match else None
