"""What a ``value_mappings`` key, or an observed value, means: the one resolver rules 3.9, 3.11,
3.15, 3.17 and 3.18 share.

linkml-map matches a key against the source value as an exact string, so a key is whatever the
data holds: a dbGaP code ('1'), its label written out ('Yes', as JHS releases it), or the code
followed by its label ('1. Yes'). Every rule that asks what a key means asks here, so a key spelled
as a label is read the same way by every rule.

A key resolves, in this order, to

1. the label of the code it equals;
2. the declared label it equals (whitespace collapsed), read with that label's code;
3. the declared label it spells after its code (``_labels.strip_code_prefix``: "2. No",
   "2 = No" for code 2 = "No"). A key numbered ``"<code>. <text>"``, ``"<code>) <text>"``,
   ``"<code> = <text>"`` or ``"<code>: <text>"`` with a declared code is judged against that
   code's label (``numbered_agrees``): a spelling of it ("1. yes", "2. Doctor's office" for
   "Doctor office") resolves to the code, and text that contradicts it ("1. No" for 1 = "Yes",
   or any text after a code declared with an empty label) resolves to no code, as ``via``
   "contradiction" with no answer kind. The prefix alone never decides what the key means;
4. its own text (``own_text``). A declared code whose label is empty, written alone ("9"), also
   resolves here, keeping its code: the data dictionary does not say what it means. When the
   variable's observed values are known and the key is not one of them, it resolves to nothing:
   no row carries it, so it has no meaning to judge.

"Status slot" is decided from the slot's range, not its name (``STATUS_SLOTS``).
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _labels  # noqa: E402

# A value numbered with its code: "1. Yes", "2) No", "1 = Yes", "2: No". The separator must be
# followed by whitespace, so a decimal ("1.5") or a time ("1:30") is never read as a code and its
# label, and "-" is no separator, so neither is a range ("1-2 times"). The AI pipeline reads
# published values with the same pattern (``answer_publication.numbered_answer``): change both.
_NUMBERED_RE = re.compile(r"^\s*(\w+)\s*[.):=]\s+(\S.*)$", re.DOTALL)
# English negative contractions, so "Don't know", "Dont know" and "Do not know" compare equal.
_CONTRACTION_RE = re.compile(
    r"\b(do|does|did|is|are|was|were|has|have|had|could|would|should)n'?t\b")
# Words too common to show that two labels say the same thing.
_FUNCTION_WORDS = frozenset({"a", "an", "and", "at", "by", "for", "in", "of", "on", "or", "per",
                             "the", "to", "with"})
#: ``KeyLabel.via`` for a numbered key whose text contradicts its code's label.
CONTRADICTION = "contradiction"

# The leading token a value may echo as its code ("3" in "3. Other"). It only proposes the
# code; ``_labels.strip_code_prefix`` decides whether a separator follows it and strips it.
_LEADING_TOKEN_RE = re.compile(r"\s*([^\s=:.)\-]+)")

# The slots whose range is the BDCHM PRESENT / ABSENT / HISTORICAL status enum. Rules 3.9 (status
# floors), 3.11 (skip), 3.17 and 3.18 read only these. The range decides, not a ``_status``
# suffix: ``vital_status`` ranges over Alive / Dead, where a Yes / No polarity means nothing.
STATUS_SLOTS = frozenset({"condition_status", "exposure_status", "procedure_status"})


def is_status_slot(slot_name: str) -> bool:
    """True for a slot whose range is the PRESENT / ABSENT / HISTORICAL status enum."""
    return slot_name in STATUS_SLOTS


def _norm(text) -> str:
    return " ".join(str(text).split())


@dataclass(frozen=True)
class KeyLabel:
    """A resolved key: the declared ``code`` it names ("" when it names none), the ``label`` it is
    read as, and ``via``, which of the four steps resolved it: "code", "label", "prefix" or
    "text", or ``CONTRADICTION`` for a numbered key whose text contradicts the label of the code
    it is numbered with (``contradicts``)."""
    code: str
    label: str
    via: str
    contradicts: str = ""

    @property
    def documented(self) -> bool:
        """True when the data dictionary says what the key means: steps 1-3, with a label."""
        return self.via not in ("text", CONTRADICTION) and bool(self.label)

    @property
    def kind(self) -> str | None:
        """``_labels.classify`` of the label the key is read as. None for a contradiction: the
        code says one answer and the text another, and neither is the key's meaning."""
        if self.via == CONTRADICTION:
            return None
        return _labels.classify(self.label, self.code)


def label_form(label) -> str:
    """A label as two spellings of one answer compare: case-folded, curly quotes made straight,
    negative contractions expanded ("can't" and "can not" both read "cannot"), and every run of
    non-alphanumerics one space."""
    text = str(label).casefold().replace("\u2019", "'")
    text = _CONTRACTION_RE.sub(r"\1 not", text)
    text = re.sub(r"\bcan'?t\b|\bcan not\b", "cannot", text)
    return " ".join(re.sub(r"[^0-9a-z]+", " ", text).split())


def _content_words(text) -> frozenset[str]:
    words = label_form(text).split()
    return frozenset(w for w in words if w not in _FUNCTION_WORDS) or frozenset(words)


def numbered_agrees(text: str, code: str, declared: dict) -> bool:
    """Whether ``text``, written after ``code`` in a numbered key, is ``code``'s label.

    It is not when it is another code's label, or shares no word but function words with its own
    code's label ("No" after code 1 = "Yes"; JHS SSFB19I publishes "1. Double vision" for 1 =
    "Yes"). A code declared with an empty label agrees with no text: the key says what the data
    dictionary does not. A spelling difference that keeps a content word ("Doctor's office" for
    "Doctor office") still agrees."""
    own, said = label_form(declared[code]), label_form(text)
    if not own:
        return False
    if said == own:
        return True
    if any(label_form(lbl) == said for c, lbl in declared.items() if c != code and lbl):
        return False
    return bool(_content_words(text) & _content_words(declared[code]))


def _echoes_a_code(token: str, declared: dict | None) -> bool:
    """Whether a leading ``token`` can be a code echo: a number, a single character, or a code
    the variable declares. A word ("No" in "NO-MI", "Yes" in "Yes - date unknown") is the
    answer itself, not an echo."""
    return token.isdecimal() or len(token) == 1 or token in (declared or {})


def own_text(value, declared: dict | None = None) -> str:
    """``value`` read as its own text, whitespace collapsed.

    The full text is kept whenever ``_labels.classify`` reads it as an answer kind ("Yes - date
    unknown", "No.", "NO-MI", "REFUSED - SCARED"): stripping it would change what it says.
    Otherwise a leading code echo is stripped when the token is a number, a single character or
    one of the ``declared`` codes ("3. Other" -> "Other", "A) Other" -> "Other").
    """
    text = str(value)
    full = _labels.strip_code_prefix(text)
    if _labels.classify(full) is not None:
        return full
    token = _LEADING_TOKEN_RE.match(text)
    if token is None or not _echoes_a_code(token.group(1), declared):
        return full
    return _labels.strip_code_prefix(text, token.group(1))


def resolve_key(key, declared: dict | None, observed: dict | None = None) -> KeyLabel | None:
    """What ``key`` means against the variable's ``declared`` codes (``{code: label}``) and, when
    known, its ``observed`` values (``{value: rows}``). None when ``observed`` is known, the key
    is not in it and no declared code or label names it."""
    key = str(key)
    declared = {str(c): str(lbl or "") for c, lbl in (declared or {}).items()}
    if key in declared:
        if declared[key]:
            return KeyLabel(key, declared[key], "code")
        return KeyLabel(key, own_text(key, declared), "text")
    norm_key = _norm(key)
    for code, label in declared.items():
        if label and _norm(label) == norm_key:
            return KeyLabel(code, label, "label")
    numbered = _NUMBERED_RE.match(key)
    if numbered and numbered.group(1) in declared:
        code, text = numbered.group(1), numbered.group(2)
        if numbered_agrees(text, code, declared):
            return KeyLabel(code, declared[code], "prefix")
        return KeyLabel("", own_text(key, declared), CONTRADICTION, contradicts=code)
    for code, label in declared.items():
        stripped = _labels.strip_code_prefix(key, code)
        if label and stripped != norm_key and stripped == _norm(label):
            return KeyLabel(code, label, "prefix")
    if observed is not None and key not in {str(v) for v in observed}:
        return None
    return KeyLabel("", own_text(key, declared), "text")


def documented_values(declared: dict | None, observed) -> set[str]:
    """The ``observed`` values the data dictionary documents: steps 1-3 of ``resolve_key``."""
    out = set()
    for value in observed:
        res = resolve_key(value, declared)
        if res is not None and res.documented:
            out.add(str(value))
    return out
