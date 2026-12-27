"""One classifier for dbGaP code labels, shared by every rule that reads them (3.9, 3.17, 3.18).

Every rule that asks "is this code a skip, a No, a Yes?" asks this module, so two rules never
read one label two ways. The vocabulary is plain English for missing, hedged, negative and
affirmative answers. It names no study, table, variable or code, so a study HV-Lint has not seen
is read the same way.

Kinds, checked in this order (the first that matches wins):

- ``"unknown"``  -- the participant was asked and gave no usable answer: don't know, do not
  remember, refused, unsure, unknown, not known / stated / specified, indeterminate. Under the
  missing-vs-unknown ruling these map to UNKNOWN.
- ``"missing"``  -- no answer was collected: missing, not asked, not applicable, N/A, blank,
  not recorded / reported / done / ascertained / obtainable / attempted / tested / usable, not
  filled in,
  did not take / respond / attend, no show, no photo, no data, no responses, contradictory
  answers. Under the same ruling: no row.
- ``"hedged"``   -- a Yes or No that qualifies itself. The hedge is either the whole answer
  ("Possible", "Maybe", "Borderline", "Probably true") or a qualifier after a yes/no opener
  ("Yes, doubtful", "Yes, but not now", "Present, but not in center"); a qualified Yes whose
  only qualifier is a non-answer ("Yes, unknown", "YES, NOT CONFIRMED", "yes, blank"); or a
  negative and an affirmative in one label ("No/Yes"). A hedging word anywhere else is part of a
  category ("SOME COLLEGE BUT NO DEGREE", "At least 1 hour, but less than 6 hours"): None.
- ``"negative"`` -- a clean No: no, none, never, negative, absent, denies, did not ...
- ``"affirmative"`` -- a clean Yes: yes, present, positive, took, currently taking.
- ``None``       -- anything else (a category such as "White", "Some college", "2-3 times").

Patterns are anchored and word-bounded: "American Indian or Alaska Native" and "Angina" are not
an ``N/A``.

**Only "unknown" and "missing" are non-answers** (``is_non_answer``): a rule may lower the
severity of a dropped code only for those. A hedged label records an answer, so it is judged like
any other answer by its row share.

**A non-answer word that qualifies an answer does not make the label a non-answer.** In
"Yes, age unknown", "TOOK, TIME NOT RECORDED", "ASTHMA, AGE OF ONSET UNKNOWN", "ISCHEMIC STROKE
OF UNKNOWN CAUSE" or "Present but onset unknown" the participant answered; only a detail is
unknown. Such a label is ``"affirmative"`` when it opens with yes / present / positive / took /
taking, ``"hedged"`` when it opens with a negative ("No, but not sure"), and None otherwise. The
qualifier is recognised by its place, never by a disease name: after a substantive lead and a
comma, ``;``, ``but`` or ``with``; after ``of`` or ``for`` ("HOSPITALIZED FOR UNKNOWN REASON");
after an affirmative opener; or as "unknown" / "indeterminate" opening the label and naming an
attribute of an event that happened ("UNKNOWN STROKE TYPE", "Unknown Cancer Site"). A
non-answer offered as an ALTERNATIVE ("No/Unknown", "No/Not reported", "Fully paced or
unknown") is still a non-answer: the code covers participants who gave none.
When in doubt this module answers None rather than a non-answer, because a rule may drop a
non-answer code silently and a wrong one hides data loss.
"""

from __future__ import annotations

import re

_UNKNOWN_RE = re.compile(
    r"don'?t know|do not know|\bdk\b|not sure|unsure|uncertain|unknown|refus|declin|"
    r"(?:don'?t|do not|can'?t|cannot) remember|\bnot (?:known|stated|specified)\b|"
    r"\bindeterminate\b(?!\s*[A-Za-z])",
    re.IGNORECASE,
)

_MISSING_RE = re.compile(
    r"missing|not applicable|\bn/?a\b|\bblank\b|\bskip|"
    r"not (?:asked|done|recorded|reported|available|collected|"
    r"(?:ascertain|assess|obtain)(?:ed|able|ible)|"
    r"answered|coded|interviewed|examined|measured|determined|verified|confirmed|given|"
    r"attempted|usable|tested|filled)\b|"
    r"\b(?:did not|didn'?t) (?:take|taken|respond|attend)\b|\bno[- ]?show\b|"
    r"\bno (?:answer|response|responses|data|info|information|record|form|visit|exam|interview|"
    r"value|reading|result|test|measurement|sample|contact|photo|photos)\b|"
    r"\bcontradictory answers?\b|"
    r"cannot be determined|can'?t be determined",
    re.IGNORECASE,
)

# Hedging words and connectors. They make a label hedged only in the places ``_hedged`` names.
_HEDGED_RE = re.compile(
    r"doubtful|questionable|possibl|probabl|maybe|borderline|suspect|"
    r"\bbut\b|\bnot now\b|\bunless\b",
    re.IGNORECASE,
)
# A label that opens with a hedging word: the hedge is the answer ("Possible", "Probably true").
_HEDGE_LEAD_RE = re.compile(
    r"^(?:doubtful|questionabl|possibl|probabl|maybe|borderline|suspect)", re.IGNORECASE)

_NEGATIVE_RE = re.compile(
    r"^(?:no|none|never|negative|absent|denie[sd]|not"
    r"|(?:did|does|do|has|have|had|was|is|were) not"
    r"|didn'?t|doesn'?t|don'?t|hasn'?t|haven'?t|wasn'?t|isn'?t)\b",
    re.IGNORECASE,
)

# A negative that also carries a positive or a time qualifier is not a clean No: "No/Yes",
# "Not present now, formerly definite" (a history answer HISTORICAL may correctly carry).
_MIXED_RE = re.compile(
    r"\byes\b|\bnow\b|\bcurrently\b|\bat present\b|\bat this time\b|"
    r"\bformerly\b|\bformer\b|\bpreviously\b|\bpast\b|\bused to\b|\bany ?more\b|"
    r"\bno longer\b|\bnot since\b",
    re.IGNORECASE,
)

_AFFIRMATIVE_RE = re.compile(
    r"^(?:yes(?:\W+(?:now|currently|current|definite|definitely|confirmed|"
    r"taking|present))?|(?:currently )?taking|took|present|positive)\W*$",
    re.IGNORECASE,
)

# The hedging words of _HEDGED_RE without its connectors: what makes an answer that carries a
# detail ("Possible MI, date unknown") hedged. "but" there joins the answer to its detail.
_HEDGED_WORD_RE = re.compile(
    r"doubtful|questionable|possibl|probabl|maybe|borderline|suspect", re.IGNORECASE)

# A label that opens with one of these answered Yes, whatever detail follows it.
_AFFIRMATIVE_OPENER_RE = re.compile(r"^(?:yes|present|positive|took|taking)\b", re.IGNORECASE)
# An affirmative opener set off from what follows by a comma, ";", ":", a dash or a parenthesis.
# A "/" or "or" there offers an alternative instead ("Yes/Unknown or refused").
_QUALIFIED_YES_RE = re.compile(
    r"^(?:yes|present|positive|took|taking)\s*[,;:(\-]\s*", re.IGNORECASE)
# What may remain of a qualifier besides its non-answers: connectors, punctuation, a code echo.
_QUALIFIER_FILLER_RE = re.compile(r"\b(?:or|and)\b|[^A-Za-z]+", re.IGNORECASE)
# "unknown" / "indeterminate" opening the label, then a word naming what is unknown about an
# event that happened ("UNKNOWN STROKE TYPE"). A connector or "if" / "whether" there offers the
# non-answer as the answer ("Unknown or not applicable", "UNKNOWN WHETHER SMOKES").
_UNKNOWN_ADJ_RE = re.compile(r"(?:unknown|indeterminate)", re.IGNORECASE)
_NOUN_AFTER_ADJ_RE = re.compile(
    r"\s+(?!(?:or|and|if|whether|for|to|as|at|in|on|of|by|from|with|but|vs|versus)\b)[A-Za-z]",
    re.IGNORECASE)
# Text holds a word: something precedes the non-answer.
_LEAD_RE = re.compile(r"[A-Za-z0-9]")
# The non-answer is offered as an ALTERNATIVE to what precedes it ("No/Unknown", "Fully paced or
# unknown", "Fully paced, unknown", "..., or is unknown") when a connector comes right before it
# and no noun right after it. "or" / "/" join alternatives; a comma or ";" may also set off a
# detail ("Neoplasm, malignant, uncertain whether primary"), so after one "if" / "whether" read as
# a noun. "Other or unknown ETIOLOGY" names an attribute, not an alternative.
_OR_BEFORE_RE = re.compile(r"(?:/|\bor|&)\s*(?:(?:is|are|was|were)\s+)?$", re.IGNORECASE)
_COMMA_BEFORE_RE = re.compile(r"[,;]\s*(?:(?:is|are|was|were)\s+)?$")
_NOUN_AFTER_OR_RE = re.compile(r"\s*(?!(?:or|and|if|whether)\b)[A-Za-z]", re.IGNORECASE)
_NOUN_AFTER_COMMA_RE = re.compile(r"\s*(?!(?:or|and)\b)[A-Za-z]", re.IGNORECASE)
# A detail set off from a substantive lead: "<lead>, <detail>", "<lead> but <detail>",
# "<lead> (<attribute> unknown)". A parenthesis that opens with the non-answer glosses the code
# itself ("Invalid data or other (missing data)"), so after "(" a word must come first.
_DETAIL_SEP_RE = re.compile(r"[,;(]|\s(?:but|with)\s", re.IGNORECASE)
# The segment after the last separator opens with "or": another alternative ("Eye absent, or
# gonioscopy not done").
_OR_SEGMENT_RE = re.compile(r"^\s*(?:and/)?or\b", re.IGNORECASE)
# The non-answer names an attribute of the answer: "of unknown cause", "of other or unknown
# etiology".
_OF_BEFORE_RE = re.compile(
    r"\b(?:of|for)\s+(?:(?:an?|the)\s+)?(?:\w+\s+(?:or|and)\s+)?$", re.IGNORECASE)


def _non_answer_spans(text: str) -> list[tuple[int, int]]:
    """Where the unknown / missing phrases of ``text`` sit, each widened to whole words."""
    spans = set()
    for rx in (_UNKNOWN_RE, _MISSING_RE):
        for m in rx.finditer(text):
            end = m.end()
            while end < len(text) and text[end].isalnum():
                end += 1
            spans.add((m.start(), end))
    return sorted(spans)


def _is_detail(text: str, start: int, end: int) -> bool:
    """Whether the non-answer at ``text[start:end]`` qualifies an answer rather than being one."""
    before, after = text[:start], text[end:]
    if not _LEAD_RE.search(before):
        # the label opens with it: an answer, unless it names an attribute of an event
        return bool(_UNKNOWN_ADJ_RE.fullmatch(text[start:end]) and _NOUN_AFTER_ADJ_RE.match(after))
    if _OR_BEFORE_RE.search(before) and not _NOUN_AFTER_OR_RE.match(after):
        return False                                    # "No/Unknown", "Paced or unknown"
    if _AFFIRMATIVE_OPENER_RE.match(text) or _OF_BEFORE_RE.search(before):
        return True
    if _COMMA_BEFORE_RE.search(before) and not _NOUN_AFTER_COMMA_RE.match(after):
        return False                                    # "Fully paced, unknown"
    # A parenthesis sets off only a detail inside it, not text after it closes.
    seps = [m for m in _DETAIL_SEP_RE.finditer(before)
            if m.group() != "(" or ")" not in before[m.end():]]
    if not seps or _OR_SEGMENT_RE.match(before[seps[-1].end():]):
        return False
    if seps[-1].group() == "(" and not _LEAD_RE.search(before[seps[-1].end():]):
        return False                                    # "Other (missing data)"
    lead = before[:seps[0].start()]
    return bool(_LEAD_RE.search(lead)) and not _non_answer_spans(lead)


def _answers_with_detail(text: str) -> bool:
    """True when ``text`` has a non-answer phrase and every one qualifies the answer it gives."""
    spans = _non_answer_spans(text)
    return bool(spans) and all(_is_detail(text, a, b) for a, b in spans)


def _qualified_yes(text: str) -> bool:
    """An affirmative opener whose only qualifier is a non-answer ("Yes, unknown", "YES, NOT
    CONFIRMED", "yes, blank"): a Yes the label does not stand behind. Checked before the
    affirmative-opener rule of ``_is_detail``, which would otherwise read it as a clean Yes."""
    m = _QUALIFIED_YES_RE.match(text)
    if not m:
        return False
    rest = text[m.end():]
    spans = _non_answer_spans(rest)
    if not spans or spans[0][0] != 0:
        return False
    pieces, last = [], 0
    for a, b in spans:
        pieces.append(rest[last:a])
        last = b
    pieces.append(rest[last:])
    return not any(_QUALIFIER_FILLER_RE.sub("", p) for p in pieces)


def _hedged(text: str, connectors: bool = True) -> bool:
    """A hedge in an answer's place: ``text`` opens with a hedging word, or a hedging word (with
    ``connectors``, also "but" / "not now" / "unless") follows a yes/no opener."""
    if _HEDGE_LEAD_RE.match(text):
        return True
    m = _AFFIRMATIVE_OPENER_RE.match(text) or _NEGATIVE_RE.match(text)
    rx = _HEDGED_RE if connectors else _HEDGED_WORD_RE
    return bool(m and rx.search(text, m.end()))


def strip_code_prefix(label: str, code: str = "") -> str:
    """The label without a leading echo of its code: "1 = Yes", "2: No", "3. Do not know",
    "4) Never", "5 - Refused" all read as the text after the code."""
    text = str(label or "").strip()
    if code != "":
        text = re.sub(rf"^\s*{re.escape(str(code))}\s*[=:.)\-]\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def classify(label, code: str = "") -> str | None:
    """The kind of answer ``label`` is: "unknown", "missing", "hedged", "negative",
    "affirmative", or None when it is none of these (a category, a count, a range)."""
    text = strip_code_prefix(label, code)
    if not text:
        return None
    if _qualified_yes(text):
        return "hedged"
    if _answers_with_detail(text):
        # a No that carries a non-answer qualifier ("No, but not sure") is not a clean No
        if _hedged(text[:_non_answer_spans(text)[0][0]], connectors=False) \
                or _NEGATIVE_RE.match(text):
            return "hedged"
        return "affirmative" if _AFFIRMATIVE_OPENER_RE.match(text) else None
    if _UNKNOWN_RE.search(text):
        return "unknown"
    if _MISSING_RE.search(text):
        return "missing"
    if _hedged(text):
        return "hedged"
    if _NEGATIVE_RE.match(text):
        return "hedged" if _MIXED_RE.search(text) else "negative"
    if _AFFIRMATIVE_RE.match(text):
        return "affirmative"
    return None


def is_non_answer(label, code: str = "") -> bool:
    """True for a label that records no answer: unknown or missing. A code so labelled may be
    left unmapped without losing a fact about the participant. A hedged label is an answer."""
    return classify(label, code) in ("unknown", "missing")


def nonresponse_word(text) -> str | None:
    """``"unknown"`` or ``"missing"`` when ``text`` holds a don't-know / refused or a missing
    word anywhere ("MI, unknown", "Yes - not recorded"), else None. Unlike ``classify`` it reads
    the whole text, not the answer's place: two spellings of one answer must agree on it."""
    text = str(text or "")
    if _UNKNOWN_RE.search(text):
        return "unknown"
    if _MISSING_RE.search(text):
        return "missing"
    return None
