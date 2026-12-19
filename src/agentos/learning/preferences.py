"""Opt-in detection of owner preferences that recur across conversations.

The owner keeps asking for the same thing ("review before you merge",
"keep the report short", "trả lời bằng tiếng Việt") in conversation after
conversation. This module notices that, with no model call and without keeping
what was said:

* A small fixed catalog (:data:`CATALOG`) of preferences, each with a few
  variants, is matched against the text the owner typed with plain regular
  expressions, in English and Vietnamese (with or without diacritics). Quoted
  text, code and negated phrasing ("no need to review before merge") do not
  match.
* Only a salted hash of each conversation's session id is kept per matched
  variant, at most :data:`MAX_SESSIONS_PER_KEY` of them. No message text, no
  session key, nothing the owner typed is ever written.
* Once one variant is seen in :data:`MIN_SESSIONS` distinct conversations of
  the same agent, one suggestion is raised, carrying the count and a reason.
  Nothing applies it: only the owner can accept it, from the CLI.
* An accepted preference reaches the model as the catalog's own fixed sentence
  in the per-turn system context, never as a message and never as a copy in
  ``USER.md``; and only while learning stays enabled.

Beyond the catalog, a small compositional action grammar (:func:`parse_actions`)
reads each clause of the owner's request as one canonical ``verb:object``
token from a closed English/Vietnamese vocabulary (:data:`VERBS`,
:data:`OBJECTS`), e.g. "giao việc code cho Codex, sau đó xem lại rồi góp ý"
is ``delegate:code``, ``review:result``, ``feedback:result``. Words outside the
vocabulary are never kept. Per conversation only the last
:data:`MAX_SEQUENCE` tokens are kept (under the same session hash), so a
sequence spread over several turns counts too. A single action seen in
:data:`MIN_SESSIONS` conversations becomes a ``behavior`` suggestion, an
ordered run of 2-4 actions a ``workflow`` suggestion with an export-only skill
draft (:attr:`Item.draft`, never installed). A different choice repeated after
one was accepted becomes a ``correction`` that replaces the accepted item only
when the owner accepts it. What reaches the model is always a sentence built
from fixed templates, never text the owner typed.

Everything is off until the owner turns it on (``enabled``); while off nothing
is read from a turn and nothing is written. All state lives in one small file,
``<state>/learning/preferences.json``, so ``clear`` removes every trace.

Who counts as the owner is not decided here: the engine passes in only text a
proved owner turn typed (``permission_judge.owner_request_from_context``).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import structlog

from agentos.learning.store import learning_dir, now_iso
from agentos.memory.atomic_write import atomic_write_text

log = structlog.get_logger(__name__)

STATE_VERSION: Final = 2
#: Distinct conversations of one agent before a preference is suggested.
MIN_SESSIONS: Final = 3
#: Session hashes kept per (preference, variant); the oldest drop first.
MAX_SESSIONS_PER_KEY: Final = 8
#: Agents tracked at most; a new agent past this is not counted.
MAX_AGENTS: Final = 32
#: Longest message the detector looks at; owner requests are short anyway.
MAX_TEXT_CHARS: Final = 2_000
#: Action tokens kept per conversation (newest last), across its turns.
MAX_SEQUENCE: Final = 6
#: Conversations whose action tokens are kept per agent; the oldest drop first.
MAX_RECENT_SESSIONS: Final = 16
#: Learned (behavior/workflow) patterns counted per agent at most.
MAX_PATTERNS_PER_AGENT: Final = 64
#: Steps of a learned workflow.
MIN_STEPS: Final = 2
MAX_STEPS: Final = 4
#: Actions read from one message at most.
MAX_ACTIONS_PER_TEXT: Final = 8
#: Accepted items rendered into the system context at most.
MAX_CONTEXT_ITEMS: Final = 16
#: Suggestions (corrections included) waiting for review per agent at most.
#: Past it nothing new is raised; the evidence keeps counting, so a held-back
#: suggestion is raised on its next sighting once the owner decided one.
MAX_PENDING_PER_AGENT: Final = 16

PENDING: Final = "pending"
ACCEPTED: Final = "accepted"

PREFERENCE: Final = "preference"
BEHAVIOR: Final = "behavior"
WORKFLOW: Final = "workflow"
CORRECTION: Final = "correction"
_CORRECTION_SLOT: Final = "correction:"

CONTEXT_SECTION: Final = "Owner Preferences"


# -- catalog ----------------------------------------------------------------


@dataclass(frozen=True)
class Variant:
    key: str
    label: str
    #: The one sentence the model sees once accepted; never the owner's words.
    instruction: str
    #: Patterns over folded text (lowercase, no diacritics, single spaces).
    patterns: tuple[str, ...]


@dataclass(frozen=True)
class Preference:
    id: str
    label: str
    variants: tuple[Variant, ...]

    def variant(self, key: str) -> Variant | None:
        return next((v for v in self.variants if v.key == key), None)


# Words that may sit between a verb and its object ("review the PR first").
_GAP = r"(?:\s+[\w']+){0,4}?"

CATALOG: Final[tuple[Preference, ...]] = (
    Preference(
        id="workflow.review_before_merge",
        label="review before merge",
        variants=(
            Variant(
                key="required",
                label="wait for my review before merging",
                instruction=(
                    "Before merging any change, show the owner the diff or a short review "
                    "summary and wait for their explicit go-ahead."
                ),
                patterns=(
                    rf"\b(?:review|check|look over|go over|show me){_GAP}\s+before\s+"
                    r"(?:you\s+|we\s+|i\s+)?merg(?:e|es|ing)\b",
                    r"\b(?:do not|don't|dont|never)\s+merge\b(?:\s+[\w']+){0,3}?\s+"
                    r"(?:until|before|without)\s+(?:i\s+|you\s+|we\s+)?(?:\w+\s+)?"
                    r"(?:review|check|approv)",
                    r"\bwait for (?:my |a |the )?(?:review|approval|go-ahead) before merg",
                    rf"\b(?:review|xem lai|kiem tra(?: lai)?|ra soat|duyet){_GAP}\s+"
                    r"truoc khi\s+(?:\w+\s+)?(?:merge|gop|hop nhat)\b",
                    r"\b(?:dung|khong duoc)\s+merge\b(?:\s+[\w']+){0,3}?\s+"
                    r"(?:khi chua|truoc khi|neu chua)\s+(?:\w+\s+){0,2}?"
                    r"(?:review|xem|kiem tra|duyet)",
                ),
            ),
        ),
    ),
    Preference(
        id="reporting.style",
        label="report style",
        variants=(
            Variant(
                key="concise",
                label="concise reports",
                instruction=(
                    "Keep reports and status updates concise: lead with the outcome, "
                    "then only the details that matter."
                ),
                patterns=(
                    r"\b(?:keep|make)\s+(?:it|them|this|the\s+\w+|your\s+\w+|reports?|"
                    r"answers?|replies|responses?|updates?|summar(?:y|ies))\s+"
                    r"(?:short|brief|concise|tight)\b",
                    r"\bbe\s+(?:more\s+)?(?:brief|concise|succinct)\b",
                    r"\b(?:short|brief|concise)\s+(?:reports?|answers?|replies|responses?|"
                    r"summar(?:y|ies)|updates?)\b",
                    r"\bngan gon\b",
                    r"\b(?:tra loi|bao cao|tom tat|viet)\s+(?:\w+\s+){0,2}?ngan\b",
                ),
            ),
            Variant(
                key="bullets",
                label="bullet-point reports",
                instruction="Format reports and status updates as short bullet points.",
                patterns=(
                    r"\b(?:use|using|in|as|with)\s+(?:a\s+)?(?:short\s+)?"
                    r"bullet(?:s|ed list| points?| list)\b",
                    r"\bbulleted list\b",
                    r"\bgach (?:dau )?dong\b",
                    r"\bdang (?:danh sach|liet ke)\b",
                ),
            ),
        ),
    ),
    Preference(
        id="reporting.language",
        label="reply language",
        variants=(
            Variant(
                key="vi",
                label="reply in Vietnamese",
                instruction="Reply to the owner in Vietnamese unless they ask otherwise.",
                patterns=(
                    r"\b(?:reply|respond|answer|write|talk|speak|report)\s+(?:to me\s+)?"
                    r"in\s+vietnamese\b",
                    r"\b(?:tra loi|noi|viet|bao cao)\s+(?:\w+\s+){0,2}?(?:bang\s+)?tieng viet\b",
                ),
            ),
            Variant(
                key="en",
                label="reply in English",
                instruction="Reply to the owner in English unless they ask otherwise.",
                patterns=(
                    r"\b(?:reply|respond|answer|write|talk|speak|report)\s+(?:to me\s+)?"
                    r"in\s+english\b",
                    r"\b(?:tra loi|noi|viet|bao cao)\s+(?:\w+\s+){0,2}?(?:bang\s+)?tieng anh\b",
                ),
            ),
        ),
    ),
)

_BY_ID: Final = {p.id: p for p in CATALOG}
_COMPILED: Final = [
    (pref.id, variant.key, re.compile(pattern))
    for pref in CATALOG
    for variant in pref.variants
    for pattern in variant.patterns
]


def catalog_preference(pref_id: str) -> Preference | None:
    return _BY_ID.get(pref_id)


# -- detection --------------------------------------------------------------

# Text the owner did not say in their own voice: fenced and inline code, quoted
# passages, and quoted lines. Single quotes only when not an apostrophe.
_QUOTED = re.compile(
    r"```.*?```|`[^`\n]*`|\"[^\"\n]*\"|“[^”\n]*”|„[^“”\n]*[“”]|«[^»\n]*»|‘[^’\n]*’"
    r"|(?<!\w)'[^'\n]{1,200}'(?!\w)",
    re.DOTALL,
)
_QUOTE_LINE = re.compile(r"^\s*>.*$", re.MULTILINE)
_CLAUSE_SPLIT = re.compile(r"[.;:!?\n]+|\s+(?:but|however|nhung|tuy nhien)\s+")
_NEGATION_BEFORE = re.compile(
    r"\b(?:not|no|don't|dont|do not|never|without|stop|skip|needn't|neednt|no need|"
    r"isn't|doesn't|shouldn't|won't|no longer|khong|dung|chang|chua|khoi|thoi|bo qua)\b"
)
# "Don't forget to review before merge" asks for it.
_REMINDER = re.compile(r"\b(?:(?:don't|dont|do not|never) forget|dung quen)\b")
_NEGATION_AFTER = re.compile(
    r"^\W*(?:is\s+|are\s+)?(?:not needed|not necessary|unnecessary|no longer needed|"
    r"khong can(?: thiet)?|la khong can)"
)


def fold(text: str) -> str:
    """Lowercase, strip Vietnamese diacritics and collapse whitespace."""
    text = text.replace("’", "'").replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"[ \t]+", " ", stripped.lower())


def _negated(clause: str, start: int, end: int) -> bool:
    before = clause[:start].split()[-5:]
    window = " ".join(before)
    if _REMINDER.search(window):
        window = _REMINDER.sub(" ", window)
    if _NEGATION_BEFORE.search(window):
        return True
    return bool(_NEGATION_AFTER.match(clause[end:]))


def detect(text: str) -> set[tuple[str, str]]:
    """The catalog ``(preference id, variant)`` pairs *text* asks for.

    A preference whose variants disagree within one message (both languages)
    is dropped: the message asks for neither.
    """
    if not isinstance(text, str) or not text.strip():
        return set()
    text = text[:MAX_TEXT_CHARS]
    text = _QUOTE_LINE.sub(" . ", _QUOTED.sub(" . ", text))
    found: set[tuple[str, str]] = set()
    for clause in _CLAUSE_SPLIT.split(fold(text)):
        clause = clause.strip()
        if not clause:
            continue
        for pref_id, variant, pattern in _COMPILED:
            for match in pattern.finditer(clause):
                if not _negated(clause, match.start(), match.end()):
                    found.add((pref_id, variant))
                    break
    by_pref: dict[str, set[str]] = {}
    for pref_id, variant in found:
        by_pref.setdefault(pref_id, set()).add(variant)
    return {(p, next(iter(vs))) for p, vs in by_pref.items() if len(vs) == 1}


# -- action grammar ---------------------------------------------------------


@dataclass(frozen=True)
class Verb:
    key: str
    #: Imperative phrase with ``{obj}``; what the model and the draft read.
    phrase: str
    #: Object when the clause names none (only when ``needs_object`` is false).
    default: str


@dataclass(frozen=True)
class _VerbForm:
    verb: str
    pattern: re.Pattern[str]
    #: Weak forms ("check", "write") count only with an object from :data:`OBJECTS`.
    needs_object: bool


VERBS: Final[dict[str, Verb]] = {
    v.key: v
    for v in (
        Verb("delegate", "delegate {obj} to a coding agent or subagent", "task"),
        Verb("plan", "plan {obj}", "task"),
        Verb("research", "research {obj}", "task"),
        Verb("write", "write {obj}", "code"),
        Verb("fix", "fix {obj}", "code"),
        Verb("test", "run the tests on {obj}", "code"),
        Verb("review", "review {obj}", "result"),
        Verb("feedback", "give feedback on {obj}", "result"),
        Verb("update", "update {obj}", "docs"),
        Verb("summarize", "summarize {obj}", "result"),
        Verb("commit", "commit {obj}", "code"),
    )
}

#: Object key → (phrase, pattern over folded text).
OBJECTS: Final[dict[str, tuple[str, str]]] = {
    "code": (
        "the code changes",
        r"code|coding|codebase|implementation|changes?|patch|diff|prs?|pull requests?|"
        r"features?|bugs?|refactor(?:ing)?|ma nguon|lap trinh|(?<!tra )loi",
    ),
    "tests": ("the tests", r"(?:unit )?tests?|test cases?|kiem thu"),
    "docs": ("the documentation", r"docs?|documentation|readme|changelog|tai lieu"),
    "plan": ("the plan", r"plan|ke hoach|roadmap"),
    "task": ("the task", r"task|job|nhiem vu|cong viec"),
    "result": (
        "the result",
        r"results?|outputs?|work|it|that|this|them|ket qua|san pham|cai do|cai nay",
    ),
}


def _form(verb: str, pattern: str, *, needs_object: bool = False) -> _VerbForm:
    return _VerbForm(verb, re.compile(rf"\b(?:{pattern})\b"), needs_object)


_VERB_FORMS: Final[tuple[_VerbForm, ...]] = (
    _form(
        "delegate",
        r"delegate|hand(?:ed|ing)? (?:it |this |that )?off|offload|outsource|assign|"
        r"(?:use|spawn) (?:a )?(?:sub-?agent|coding agent)|uy (?:quyen|thac)|"
        # "giao ... cho X", not "giao dich" (trade) or "giao dien" (interface).
        r"giao(?: viec)?(?! (?:dich|dien|tiep|thong|luu|hang))(?=(?: \S+){0,4}? cho\b)",
    ),
    _form("plan", r"plan(?: out)?|lap ke hoach|len ke hoach"),
    _form("research", r"research|investigate|look into|tim hieu|nghien cuu"),
    _form("write", r"write|viet|draft", needs_object=True),
    _form("fix", r"fix|repair|sua|khac phuc", needs_object=True),
    _form("test", r"run(?: the| all)?(?: unit)? tests?|test|chay(?: \w+)? test|kiem thu"),
    _form("review", r"review|xem lai|ra soat|duyet|look over|go over|audit"),
    _form("review", r"check|inspect|kiem tra|danh gia", needs_object=True),
    _form(
        "feedback",
        r"(?:give|send|leave|provide|write)(?: [\w']+){0,2}? feedback|feedback on|gop y|nhan xet",
    ),
    _form("update", r"update|cap nhat", needs_object=True),
    _form("summarize", r"summari[sz]e|sum up|recap|tom tat|tong ket"),
    _form("commit", r"commit"),
)
_OBJECT_PATTERNS: Final = tuple(
    (key, re.compile(rf"\b(?:{pattern})\b")) for key, (_phrase, pattern) in OBJECTS.items()
)

_SENTENCE = re.compile(r"[^.!?;\n]+[.!?;\n]*")
# Sequence connectors: each clause between them holds at most one action.
_CONNECTOR = re.compile(
    r",|\s+(?:and then|and also|then|after that|afterwards|next|finally|and|"
    r"va sau do|sau do|xong roi|xong|roi|tiep theo|cuoi cung|va)\s+"
)
# A verb further into its clause than this is not what the clause asks for.
_MAX_PREFIX_WORDS: Final = 3
# Not a request to the agent: the owner saying what they will do themselves.
_FIRST_PERSON = re.compile(r"\b(?:i|i'll|i'm|i've|we|we'll|toi se|minh se|de toi|de minh)\b")
# "the plan", "this test", "your review": a noun, not a request.
_DETERMINER_BEFORE = re.compile(
    r"\b(?:the|a|an|this|that|these|those|my|your|our|his|her|its|their|cai|nhung|cac)\s*$"
)
_NEGATED_REST = re.compile(
    r"\b(?:not needed|not necessary|unnecessary|no longer needed|khong can(?: thiet)?)\b"
)
# A question asks about the past, not for work; a polite request is not one.
_QUESTION_START = re.compile(r"^\W*(?:did|have|has|are|is|was|were|does|why|who|which)\b")
_POLITE_QUESTION = re.compile(r"^\W*(?:(?:can|could|would|will) you|please)\b|duoc khong\W*$")


def _clauses(text: str) -> Iterator[str]:
    for match in _SENTENCE.finditer(text):
        sentence = match.group(0)
        stripped = sentence.strip()
        if stripped.endswith("?") or _QUESTION_START.match(stripped):
            if not _POLITE_QUESTION.search(stripped.rstrip("?").strip()):
                continue
        for clause in _CONNECTOR.split(sentence.strip(" .!?;\n")):
            clause = clause.strip()
            if clause:
                yield clause


def _clause_action(clause: str) -> str | None:
    best: tuple[int, int, _VerbForm] | None = None
    for form in _VERB_FORMS:
        m = form.pattern.search(clause)
        if m is None:
            continue
        # Earliest verb wins; at the same place, the longer form ("write feedback").
        rank = (m.start(), -(m.end() - m.start()))
        if best is None or rank < best[:2]:
            best = (rank[0], rank[1], form)
    if best is None:
        return None
    start, neg_len, form = best
    end = start - neg_len
    prefix = clause[:start]
    if len(prefix.split()) > _MAX_PREFIX_WORDS:
        return None
    window = prefix
    if _REMINDER.search(window):
        window = _REMINDER.sub(" ", window)
    if (
        _NEGATION_BEFORE.search(window)
        or _FIRST_PERSON.search(prefix)
        or _DETERMINER_BEFORE.search(prefix)
    ):
        return None
    rest = clause[end:]
    if _NEGATED_REST.search(rest):
        return None
    found: tuple[int, str] | None = None
    for key, pattern in _OBJECT_PATTERNS:
        m = pattern.search(rest)
        if m is not None and (found is None or m.start() < found[0]):
            found = (m.start(), key)
    if found is None and form.needs_object:
        return None
    obj = found[1] if found is not None else VERBS[form.verb].default
    return f"{form.verb}:{obj}"


def parse_actions(text: str) -> list[str]:
    """The ordered ``verb:object`` actions the owner asks for in *text*.

    One action per clause, clauses split on punctuation and sequence words
    ("then", "and", "sau đó", "rồi"). Quoted text, code, questions about what
    happened, negated requests and what the catalog already covers ("review
    before merge") yield nothing. Only tokens from :data:`VERBS` and
    :data:`OBJECTS` come out; no other word of *text* does.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    text = text[:MAX_TEXT_CHARS]
    text = _QUOTE_LINE.sub(" . ", _QUOTED.sub(" . ", text))
    actions: list[str] = []
    for clause in _clauses(fold(text)):
        if detect(clause):
            continue
        action = _clause_action(clause)
        if action is not None:
            actions.append(action)
            if len(actions) >= MAX_ACTIONS_PER_TEXT:
                break
    return actions


def valid_action(token: Any) -> bool:
    if not isinstance(token, str) or token.count(":") != 1:
        return False
    verb, obj = token.split(":")
    return verb in VERBS and obj in OBJECTS


def action_phrase(token: str) -> str:
    verb, obj = token.split(":")
    return VERBS[verb].phrase.format(obj=OBJECTS[obj][0])


def _learned_key(steps: list[str] | tuple[str, ...]) -> str:
    kind = BEHAVIOR if len(steps) == 1 else WORKFLOW
    return f"{kind}:{'>'.join(steps)}"


def _key_steps(key: str) -> list[str] | None:
    """The steps of a learned ``behavior:``/``workflow:`` key, or ``None``."""
    kind, sep, body = key.partition(":")
    if not sep or kind not in (BEHAVIOR, WORKFLOW):
        return None
    steps = body.split(">")
    if not all(valid_action(s) for s in steps):
        return None
    if (kind == BEHAVIOR) != (len(steps) == 1) or len(steps) > MAX_STEPS:
        return None
    return steps


def _contains(outer: list[str], inner: list[str] | tuple[str, ...]) -> bool:
    n = len(inner)
    return any(tuple(outer[i : i + n]) == tuple(inner) for i in range(len(outer) - n + 1))


BEHAVIOR_VARIANTS: Final = ("offer", "always")
WORKFLOW_VARIANTS: Final = ("ordered", "confirm", "suggest")


def _numbered(steps: list[str]) -> str:
    return "; ".join(f"{n}) {action_phrase(s)}" for n, s in enumerate(steps, 1))


def learned_instruction(steps: list[str], variant: str) -> str:
    """The fixed sentence an accepted behavior or workflow adds; ``""`` if invalid."""
    if not steps or not all(valid_action(s) for s in steps):
        return ""
    if len(steps) == 1:
        phrase = action_phrase(steps[0])
        if variant == "offer":
            return f"When it fits the owner's request, offer to {phrase}."
        if variant == "always":
            return f"When it fits the owner's request, {phrase} without waiting to be asked."
        return ""
    head = "When the owner asks for this kind of work, "
    if variant == "ordered":
        return f"{head}follow these steps in order: {_numbered(steps)}."
    if variant == "confirm":
        return (
            f"{head}follow these steps in order and check with the owner before each "
            f"step: {_numbered(steps)}."
        )
    if variant == "suggest":
        return f"{head}propose these steps and wait for the owner to choose: {_numbered(steps)}."
    return ""


_DRAFT_INTRO: Final = {
    "ordered": "Follow these steps in order.",
    "confirm": "Follow these steps in order and check with the owner before each step.",
    "suggest": "Propose these steps and wait for the owner to choose.",
}


def skill_draft(steps: list[str], variant: str, count: int) -> str:
    """An inert SKILL.md draft for a workflow; ``""`` when there is none.

    Built only from the fixed vocabulary. ``disable-model-invocation`` keeps
    it out of the model's reach even if the owner installs it as is; nothing
    here installs it.
    """
    from agentos.learning.apply import skill_scan_verdict
    from agentos.tools.builtin.skill_tools import _render_skill_md

    if len(steps) < MIN_STEPS or variant not in _DRAFT_INTRO:
        return ""
    if not all(valid_action(s) for s in steps):
        return ""
    name = ("learned-" + "-".join(s.replace(":", "-") for s in steps))[:64].rstrip("-")
    phrases = [action_phrase(s) for s in steps]
    body = "\n".join(
        [
            "# Learned workflow (draft)",
            "",
            "Exported from AgentOS preference learning. This draft is not installed and",
            "does nothing until you review it and install it yourself.",
            "",
            f"The owner asked for these steps, in this order, in {count} separate conversations.",
            "",
            "## Steps",
            "",
            _DRAFT_INTRO[variant],
            "",
            *(f"{n}. {p[0].upper()}{p[1:]}." for n, p in enumerate(phrases, 1)),
            "",
            "## Limits",
            "",
            "- The owner's current request wins when it asks for something else.",
            "- This grants no permissions: every step still needs the approvals it needs today.",
            "",
        ]
    )
    description = "Learned workflow draft - " + ", then ".join(phrases)
    markdown = _render_skill_md(name, description, body)
    head, sep, tail = markdown.partition("\n---\n")
    markdown = f"{head}\ndisable-model-invocation: true{sep}{tail}"
    if skill_scan_verdict(markdown) == "dangerous":
        return ""
    return markdown


_PORTABLE_NAME: Final = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def portable_skill(steps: list[str], variant: str, count: int) -> str:
    """A workflow as a skill other agent runtimes accept; ``""`` when there is none.

    Unlike :func:`skill_draft` it has no ``disable-model-invocation`` guard
    (strict validators reject that key): the frontmatter is only ``name`` and
    ``description``, so once someone installs it an agent may invoke it on
    its own. Built from the fixed vocabulary only; the CLI offers it for
    accepted workflows alone, and nothing here installs it.
    """
    from agentos.learning.apply import skill_scan_verdict

    if len(steps) < MIN_STEPS or variant not in _DRAFT_INTRO:
        return ""
    if not all(valid_action(s) for s in steps):
        return ""
    name = ("learned-" + "-".join(s.replace(":", "-") for s in steps))[:64].rstrip("-")
    phrases = [action_phrase(s) for s in steps]
    description = (
        "Learned workflow - " + ", then ".join(phrases) + ". Use when the owner asks for "
        "this kind of work."
    )
    if not _PORTABLE_NAME.match(name) or any(c in description for c in "<>:\n"):
        return ""
    markdown = "\n".join(
        [
            "---",
            f"name: {name}",
            f"description: {description}",
            "---",
            "",
            "# Learned workflow",
            "",
            f"The owner asked for these steps, in this order, in {count} separate conversations.",
            "",
            "## Steps",
            "",
            _DRAFT_INTRO[variant],
            "",
            *(f"{n}. {p[0].upper()}{p[1:]}." for n, p in enumerate(phrases, 1)),
            "",
            "## Limits",
            "",
            "- The owner's current request wins when it asks for something else.",
            "- This grants no permissions: every step still needs the approvals it needs today.",
            "",
        ]
    )
    if skill_scan_verdict(markdown) == "dangerous":
        return ""
    return markdown


# -- state ------------------------------------------------------------------


class PreferenceError(ValueError):
    """An operator action on preferences cannot be done."""


class PreferenceConflictError(PreferenceError):
    """The decision was made on a view that is no longer current."""


def _empty_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "enabled": False, "agents": {}}


def _empty_agent() -> dict[str, Any]:
    return {"evidence": {}, "items": {}, "suppressed": {}, "recent": {}}


def _evidence_key(pref_id: str, variant: str) -> str:
    return f"{pref_id}={variant}"


def _reason(pref: Preference, variant: Variant, count: int) -> str:
    return (
        f"You asked for '{variant.label}' in {count} separate conversations; "
        f"accept to make it a standing {pref.label} preference."
    )


def _learned_reason(steps: list[str], count: int) -> str:
    if len(steps) == 1:
        return (
            f"You asked me to {action_phrase(steps[0])} in {count} separate conversations; "
            "accept to make it a standing habit."
        )
    return (
        f"You asked for these {len(steps)} steps in this order in {count} separate "
        "conversations; accept to make it a standing workflow."
    )


def _correction_reason(raw: dict[str, Any], target: dict[str, Any], count: int) -> str:
    pref = catalog_preference(str(raw.get("pref_id")))
    if pref is not None:
        new = pref.variant(str(raw.get("variant")))
        old = pref.variant(str(target.get("variant")))
        if new is not None and old is not None:
            return (
                f"In {count} separate conversations you asked for '{new.label}' instead of "
                f"the accepted '{old.label}'; accept to replace it."
            )
    return (
        f"In {count} separate conversations you asked for different steps than the "
        "accepted workflow; accept to replace it."
    )


def _base_kind(pref_id: str) -> str:
    if catalog_preference(pref_id) is not None:
        return PREFERENCE
    steps = _key_steps(pref_id)
    if steps is None:
        return ""
    return BEHAVIOR if len(steps) == 1 else WORKFLOW


@dataclass(frozen=True)
class Item:
    """A suggested or accepted preference, as the CLI and the console show it."""

    id: str
    agent_id: str
    pref_id: str
    variant: str
    status: str
    count: int
    reason: str
    created_at: str
    decided_at: str
    kind: str = PREFERENCE
    #: For a correction (and what it became once accepted): the id it replaces.
    supersedes: str = ""

    @property
    def base_kind(self) -> str:
        return _base_kind(self.pref_id)

    @property
    def steps(self) -> list[str]:
        return _key_steps(self.pref_id) or []

    @property
    def instruction(self) -> str:
        pref = catalog_preference(self.pref_id)
        if pref is not None:
            v = pref.variant(self.variant)
            return v.instruction if v else ""
        return learned_instruction(self.steps, self.variant)

    @property
    def variants(self) -> list[str]:
        pref = catalog_preference(self.pref_id)
        if pref is not None:
            return [v.key for v in pref.variants]
        kind = self.base_kind
        if kind == BEHAVIOR:
            return list(BEHAVIOR_VARIANTS)
        if kind == WORKFLOW:
            return list(WORKFLOW_VARIANTS)
        return []

    @property
    def draft(self) -> str:
        """The export-only skill draft of a workflow, else ``""``."""
        if self.base_kind != WORKFLOW:
            return ""
        return skill_draft(self.steps, self.variant, self.count)

    @property
    def portable(self) -> str:
        """The portable skill of an accepted workflow, else ``""``.

        Never offered for a suggestion the owner has not accepted, and kept out
        of :meth:`to_dict`: only the CLI's explicit ``export --portable`` has it.
        """
        if self.status != ACCEPTED or self.base_kind != WORKFLOW:
            return ""
        return portable_skill(self.steps, self.variant, self.count)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "agentId": self.agent_id,
            "preference": self.pref_id,
            "variant": self.variant,
            "variants": self.variants,
            "status": self.status,
            "count": self.count,
            "reason": self.reason,
            "instruction": self.instruction,
            "createdAt": self.created_at,
            "decidedAt": self.decided_at,
            "kind": self.kind,
        }
        if self.supersedes:
            out["supersedes"] = self.supersedes
        if self.base_kind in (BEHAVIOR, WORKFLOW):
            out["steps"] = self.steps
        draft = self.draft
        if draft:
            out["draft"] = draft
        return out


def _revision(state: dict[str, Any]) -> str:
    """A token for every decision-relevant fact; counting alone never changes it."""
    core = {
        "enabled": state.get("enabled") is True,
        "activated_at": state.get("activated_at", ""),
        "agents": {
            aid: {
                "items": {
                    slot: [
                        raw.get("id"),
                        raw.get("status"),
                        raw.get("variant"),
                        raw.get("kind"),
                        raw.get("pref_id"),
                        raw.get("supersedes", ""),
                    ]
                    for slot, raw in sorted(agent.get("items", {}).items())
                },
                "suppressed": sorted(agent.get("suppressed", {})),
            }
            for aid, agent in sorted(state.get("agents", {}).items())
        },
    }
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:16]


def _migrate(data: dict[str, Any]) -> dict[str, Any]:
    """A version-1 state as version 2: every item was a catalog preference."""
    for agent in data.get("agents", {}).values():
        if not isinstance(agent, dict):
            continue
        for raw in agent.get("items", {}).values():
            if isinstance(raw, dict):
                raw.setdefault("kind", PREFERENCE)
    data["version"] = STATE_VERSION
    return data


class PreferenceLearner:
    """Reads and writes ``preferences.json``; every write is locked and atomic."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._cache: tuple[tuple[int, int, int], dict[str, Any]] | None = None

    @property
    def root(self) -> Path:
        return self._root if self._root is not None else learning_dir()

    @property
    def path(self) -> Path:
        return self.root / "preferences.json"

    # -- file access --------------------------------------------------------

    def load(self) -> dict[str, Any]:
        """The current state; a missing or unreadable file reads as disabled."""
        path = self.path
        try:
            st = path.stat()
        except OSError:
            self._cache = None
            return _empty_state()
        # Writes replace the file atomically, so a new inode marks every change
        # even where mtime is coarse.
        mtime = (st.st_mtime_ns, st.st_ino, st.st_size)
        if self._cache is not None and self._cache[0] == mtime:
            return copy.deepcopy(self._cache[1])
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("learning.preferences_unreadable")
            return _empty_state()
        if isinstance(data, dict) and data.get("version") == 1:
            data = _migrate(data)
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            return _empty_state()
        if not isinstance(data.get("agents"), dict):
            data["agents"] = {}
        for aid, agent in list(data["agents"].items()):
            if not isinstance(agent, dict):
                del data["agents"][aid]
                continue
            for field in ("evidence", "items", "suppressed", "recent"):
                if not isinstance(agent.get(field), dict):
                    agent[field] = {}
        state: dict[str, Any] = data
        self._cache = (mtime, state)
        return copy.deepcopy(state)

    @contextmanager
    def _locked(self, expected_revision: str | None = None) -> Iterator[dict[str, Any]]:
        """The state under the file lock, written back if changed.

        With *expected_revision*, a state whose :func:`_revision` differs is
        refused before anything is changed (the caller decided on an older
        view). An exception inside the block writes nothing.
        """
        from agentos.memory.curated import CuratedMemoryStore

        self.root.mkdir(parents=True, exist_ok=True)
        with CuratedMemoryStore._file_lock(self.path):
            self._cache = None
            state = self.load()
            if expected_revision is not None and _revision(state) != expected_revision:
                raise PreferenceConflictError(
                    "preferences changed since they were listed; reload and decide again"
                )
            before = copy.deepcopy(state)
            yield state
            # Skip the rewrite (and fsync) when nothing changed, e.g. a repeat
            # message from a conversation that was already counted.
            if state != before:
                atomic_write_text(self.path, json.dumps(state, indent=2, sort_keys=True))
            self._cache = None

    def is_enabled(self) -> bool:
        return self.load().get("enabled") is True

    def revision(self) -> str:
        """The current revision, to pass back as ``expected_revision``."""
        return _revision(self.load())

    # -- consent ------------------------------------------------------------

    def enable(self, *, expected_revision: str | None = None) -> dict[str, Any]:
        with self._locked(expected_revision) as state:
            if state.get("enabled") is not True:
                state["enabled"] = True
                state["activated_at"] = now_iso()
                # A fresh salt per activation: hashes from an earlier one never match.
                state["salt"] = secrets.token_hex(16)
            return dict(state)

    def disable(self, *, expected_revision: str | None = None) -> None:
        """Stop counting and stop applying; drop evidence and open suggestions.

        Accepted preferences and dismissals stay on disk (inert while off), so
        turning learning back on does not ask again what was already decided.
        """
        if not self.path.exists():
            if expected_revision is not None and expected_revision != _revision(_empty_state()):
                raise PreferenceConflictError(
                    "preferences changed since they were listed; reload and decide again"
                )
            return
        with self._locked(expected_revision) as state:
            state["enabled"] = False
            state.pop("salt", None)
            state.pop("activated_at", None)
            for agent in state["agents"].values():
                agent["evidence"] = {}
                agent["recent"] = {}
                agent["items"] = {
                    k: v for k, v in agent.get("items", {}).items() if v.get("status") == ACCEPTED
                }

    def clear(self, *, expected_revision: str | None = None) -> None:
        """Delete the state file: evidence, suggestions, decisions and consent.

        The empty ``preferences.json.lock`` beside it stays (it holds no data);
        deleting a lock file another process may be waiting on is unsafe.
        """
        from agentos.memory.curated import CuratedMemoryStore

        if not self.root.is_dir():
            if expected_revision is not None and expected_revision != _revision(_empty_state()):
                raise PreferenceConflictError(
                    "preferences changed since they were listed; reload and decide again"
                )
            return
        with CuratedMemoryStore._file_lock(self.path):
            self._cache = None
            if expected_revision is not None and _revision(self.load()) != expected_revision:
                raise PreferenceConflictError(
                    "preferences changed since they were listed; reload and decide again"
                )
            self.path.unlink(missing_ok=True)
            self._cache = None

    # -- counting -----------------------------------------------------------

    def observe(self, *, agent_id: str, session_id: str, text: str) -> list[Item]:
        """Count *text*, typed by the owner in conversation *session_id*.

        Returns the suggestions this call raised. Does nothing, and writes
        nothing, while learning is off or when the text matches no catalog
        entry.
        """
        if not agent_id or not session_id or not self.is_enabled():
            return []
        matches = detect(text)
        actions = parse_actions(text)
        if not matches and not actions:
            return []
        raised: list[Item] = []
        with self._locked() as state:
            if state.get("enabled") is not True or not state.get("salt"):
                return []
            agents = state["agents"]
            if agent_id not in agents and len(agents) >= MAX_AGENTS:
                log.info("learning.preferences_agent_cap", agents=len(agents))
                return []
            agent = agents.setdefault(agent_id, _empty_agent())
            digest = hashlib.sha256(
                f"{state['salt']}\0{agent_id}\0{session_id}".encode()
            ).hexdigest()[:16]
            for pref_id, variant in sorted(matches):
                item = self._record(agent, agent_id, pref_id, variant, digest)
                if item is not None:
                    raised.append(item)
            if actions:
                raised += self._record_actions(agent, agent_id, digest, actions)
        for item in raised:
            log.info(
                "learning.preference_suggested",
                id=item.id,
                kind=item.kind,
                preference=item.pref_id,
                variant=item.variant,
                count=item.count,
            )
        return raised

    @staticmethod
    def _count(agent: dict[str, Any], key: str, digest: str) -> int | None:
        """Add *digest* to *key*'s sessions; the new count, or ``None`` if counted."""
        sessions: list[str] = agent["evidence"].setdefault(key, [])
        if digest in sessions:
            return None
        sessions.append(digest)
        del sessions[:-MAX_SESSIONS_PER_KEY]
        return len(sessions)

    @staticmethod
    def _record(
        agent: dict[str, Any], agent_id: str, pref_id: str, variant: str, digest: str
    ) -> Item | None:
        pref = catalog_preference(pref_id)
        v = pref.variant(variant) if pref else None
        if pref is None or v is None or pref_id in agent["suppressed"]:
            return None
        items = agent["items"]
        current = items.get(pref_id)
        if current is not None and current.get("variant") == variant:
            if current.get("status") == ACCEPTED:
                return None  # decided already
        elif current is not None and current.get("status") != ACCEPTED:
            return None  # another variant is waiting on the owner
        count = PreferenceLearner._count(agent, _evidence_key(pref_id, variant), digest)
        if count is None:
            return None
        if current is not None and current.get("status") == ACCEPTED:
            # Another variant than the accepted one: a correction, on review only.
            slot = _CORRECTION_SLOT + pref_id
            pending = items.get(slot)
            if slot in agent["suppressed"]:
                return None
            if pending is not None:
                if pending.get("variant") == variant:
                    pending["count"] = count
                    pending["reason"] = _correction_reason(pending, current, count)
                return None
            if count < MIN_SESSIONS or not _room(agent):
                return None
            raw = _new_item(pref_id, variant, CORRECTION, count, "")
            raw["supersedes"] = current.get("id", "")
            raw["reason"] = _correction_reason(raw, current, count)
            items[slot] = raw
            return _item(agent_id, raw)
        if current is not None:
            current["count"] = count
            current["reason"] = _reason(pref, v, count)
            return None
        if count < MIN_SESSIONS or not _room(agent):
            return None
        raw = _new_item(pref_id, variant, PREFERENCE, count, _reason(pref, v, count))
        items[pref_id] = raw
        return _item(agent_id, raw)

    # -- learned behaviors and workflows ------------------------------------

    @staticmethod
    def _learned_items(agent: dict[str, Any]) -> list[tuple[str, dict[str, Any], list[str]]]:
        out: list[tuple[str, dict[str, Any], list[str]]] = []
        for slot, raw in agent["items"].items():
            steps = _key_steps(str(raw.get("pref_id", "")))
            if steps is not None:
                out.append((slot, raw, steps))
        return out

    @staticmethod
    def _covered(agent: dict[str, Any], steps: list[str]) -> bool:
        """Whether a suggested, accepted or declined pattern already holds *steps*."""
        for _slot, _raw, held in PreferenceLearner._learned_items(agent):
            if _contains(held, steps):
                return True
        for key in agent["suppressed"]:
            held_steps = _key_steps(key)
            if held_steps is not None and _contains(held_steps, steps):
                return True
        return False

    @staticmethod
    def _evict_patterns(agent: dict[str, Any]) -> None:
        evidence = agent["evidence"]
        held = {str(raw.get("pref_id")) for raw in agent["items"].values()}
        learned = [k for k in evidence if _key_steps(k) is not None and k not in held]
        while len(learned) > MAX_PATTERNS_PER_AGENT:
            # The least seen goes first; among equals, the oldest.
            victim = min(learned, key=lambda k: len(evidence[k]))
            learned.remove(victim)
            del evidence[victim]

    def _record_actions(
        self, agent: dict[str, Any], agent_id: str, digest: str, actions: list[str]
    ) -> list[Item]:
        recent: dict[str, list[str]] = agent["recent"]
        seq = [a for a in recent.pop(digest, []) if valid_action(a)]
        old_len = len(seq)
        for action in actions:
            if not seq or seq[-1] != action:
                seq.append(action)
        drop = max(0, len(seq) - MAX_SEQUENCE)
        seq = seq[drop:]
        first_new = max(0, old_len - drop)
        recent[digest] = seq
        while len(recent) > MAX_RECENT_SESSIONS:
            del recent[next(iter(recent))]

        patterns: set[tuple[str, ...]] = set()
        for end in range(first_new, len(seq)):
            for n in range(1, MAX_STEPS + 1):
                if end - n + 1 < 0:
                    break
                patterns.add(tuple(seq[end - n + 1 : end + 1]))

        items = agent["items"]
        by_key = {str(raw.get("pref_id")): raw for raw in items.values()}
        ready: list[tuple[str, ...]] = []
        # Sorted, so which equally-seen pattern is the oldest (and evicted
        # first) never depends on the interpreter's hash seed.
        for steps in sorted(patterns):
            key = _learned_key(steps)
            if key in agent["suppressed"]:
                continue
            count = self._count(agent, key, digest)
            if count is None:
                continue
            raw = by_key.get(key)
            if raw is not None:
                if raw.get("status") == PENDING:
                    raw["count"] = count
                    raw["reason"] = (
                        _correction_reason(raw, {}, count)
                        if raw.get("kind") == CORRECTION
                        else _learned_reason(list(steps), count)
                    )
                continue
            if count >= MIN_SESSIONS:
                ready.append(steps)

        raised: list[Item] = []
        # Longest first: a workflow is raised, the patterns inside it are not.
        for steps in sorted(ready, key=lambda s: (-len(s), s)):
            step_list = list(steps)
            if self._covered(agent, step_list):
                continue
            key = _learned_key(steps)
            count = len(agent["evidence"].get(key, []))
            target = self._correction_target(agent, step_list)
            if target is not None:
                slot = _CORRECTION_SLOT + str(target.get("pref_id"))
                if slot in agent["suppressed"] or slot in items or not _room(agent):
                    continue
                raw = _new_item(key, WORKFLOW_VARIANTS[0], CORRECTION, count, "")
                raw["supersedes"] = target.get("id", "")
                raw["reason"] = _correction_reason(raw, target, count)
                items[slot] = raw
            else:
                # Suggestions inside the new workflow are folded into it, so
                # they make room for it.
                folded = [
                    slot
                    for slot, other, held in self._learned_items(agent)
                    if other.get("status") == PENDING
                    and other.get("kind") != CORRECTION
                    and _contains(step_list, held)
                ]
                if not _room(agent, freed=len(folded)):
                    continue
                for slot in folded:
                    other = items.pop(slot)
                    raised = [i for i in raised if i.id != other.get("id")]
                variant = BEHAVIOR_VARIANTS[0] if len(steps) == 1 else WORKFLOW_VARIANTS[0]
                kind = BEHAVIOR if len(steps) == 1 else WORKFLOW
                raw = _new_item(key, variant, kind, count, _learned_reason(step_list, count))
                items[key] = raw
            raised.append(_item(agent_id, raw))
        # Only now: a new suggestion holds its own evidence (never evicted
        # before it is raised), and suggestions folded into a new workflow
        # release theirs, which must count against the cap again.
        self._evict_patterns(agent)
        return raised

    @staticmethod
    def _correction_target(agent: dict[str, Any], steps: list[str]) -> dict[str, Any] | None:
        """The accepted workflow *steps* would replace: same first step, or inside it."""
        if len(steps) < MIN_STEPS:
            return None
        for _slot, raw, held in PreferenceLearner._learned_items(agent):
            if raw.get("status") != ACCEPTED or len(held) < MIN_STEPS:
                continue
            if held[0] == steps[0] or _contains(steps, held):
                return raw
        return None

    # -- review -------------------------------------------------------------

    def items(self, status: str | None = None, agent_id: str | None = None) -> list[Item]:
        return _items(self.load(), status=status, agent_id=agent_id)

    def suppressed(self) -> dict[str, list[str]]:
        return _suppressed(self.load())

    def view(self) -> dict[str, Any]:
        """Status, revision, items and what was declined, from one read.

        The wire shape of ``learning.preferences.list`` and of
        ``agentos skills learned preferences --json``.
        """
        state = self.load()
        return {
            "enabled": state.get("enabled") is True,
            "activatedAt": str(state.get("activated_at", "") or ""),
            "revision": _revision(state),
            "items": [i.to_dict() for i in _items(state)],
            "suppressed": _suppressed(state),
        }

    def resolve(self, prefix: str) -> Item | None:
        prefix = prefix.strip().lower()
        if not prefix:
            return None
        matches = [i for i in self.items() if i.id.startswith(prefix)]
        return matches[0] if len(matches) == 1 else None

    @contextmanager
    def _item_for_update(
        self, item_id: str, *, status: str, expected_revision: str | None = None
    ) -> Iterator[tuple[str, dict[str, Any], str, dict[str, Any]]]:
        with self._locked(expected_revision) as state:
            for aid, agent in state["agents"].items():
                for slot, raw in agent.get("items", {}).items():
                    if raw.get("id") == item_id:
                        if raw.get("status") != status:
                            raise PreferenceError(
                                f"preference {item_id} is {raw.get('status')}, not {status}"
                            )
                        yield aid, agent, slot, raw
                        return
            raise PreferenceError(f"no preference {item_id!r}")

    def edit(self, item_id: str, variant: str, *, expected_revision: str | None = None) -> Item:
        """Pick another fixed variant for a pending suggestion; never free text."""
        with self._item_for_update(
            item_id, status=PENDING, expected_revision=expected_revision
        ) as (aid, _agent, _slot, raw):
            choices = _item(aid, raw).variants
            if variant not in choices:
                raise PreferenceError(f"variant must be one of: {', '.join(choices)}")
            if variant != raw["variant"]:
                raw["variant"] = variant
                raw["reason"] = (
                    f"Edited by the owner from a suggestion seen in {raw['count']} "
                    "separate conversations."
                )
        return self._reload(aid, item_id)

    def accept(self, item_id: str, *, expected_revision: str | None = None) -> Item:
        """Accept a suggestion; a correction replaces what it supersedes, atomically."""
        with self._item_for_update(
            item_id, status=PENDING, expected_revision=expected_revision
        ) as (aid, agent, slot, raw):
            items = agent["items"]
            decided = now_iso()
            if raw.get("kind") == CORRECTION:
                found = next(
                    (
                        (s, r)
                        for s, r in items.items()
                        if r.get("id") == raw.get("supersedes") and r.get("status") == ACCEPTED
                    ),
                    None,
                )
                if found is None:
                    raise PreferenceError(
                        f"the preference correction {item_id} would replace is no longer accepted"
                    )
                old_slot, old = found
                del items[old_slot]
                del items[slot]
                if old.get("pref_id") != raw.get("pref_id"):
                    # A replaced workflow is not suggested again, nor is anything inside it.
                    agent["suppressed"][str(old.get("pref_id"))] = decided
                raw["kind"] = _base_kind(str(raw.get("pref_id"))) or PREFERENCE
                slot = str(raw.get("pref_id"))
                items[slot] = raw
            raw["status"] = ACCEPTED
            raw["decided_at"] = decided
            # The evidence did its job; keep no more of it than needed.
            _drop_evidence(agent, str(raw["pref_id"]))
        return self._reload(aid, item_id)

    def dismiss(self, item_id: str, *, expected_revision: str | None = None) -> Item:
        """Decline a suggestion; it is not suggested again until ``clear``."""
        return self._drop(item_id, status=PENDING, expected_revision=expected_revision)

    def revoke(self, item_id: str, *, expected_revision: str | None = None) -> Item:
        """Stop applying an accepted preference; it is not suggested again.

        A correction still waiting to replace it goes with it: with nothing
        left to replace it could never be accepted, only dismissed. It is not
        declined (not suppressed); its steps may be suggested afresh.
        """
        return self._drop(item_id, status=ACCEPTED, expected_revision=expected_revision)

    def _drop(self, item_id: str, *, status: str, expected_revision: str | None = None) -> Item:
        with self._item_for_update(
            item_id, status=status, expected_revision=expected_revision
        ) as (aid, agent, slot, raw):
            snapshot = dict(raw)
            snapshot["status"] = "dismissed" if status == PENDING else "revoked"
            snapshot["decided_at"] = now_iso()
            items = agent["items"]
            del items[slot]
            # A declined correction keeps the accepted one and is not proposed again.
            agent["suppressed"][slot] = snapshot["decided_at"]
            _drop_evidence(agent, str(raw["pref_id"]))
            if status == ACCEPTED:
                for other_slot, other in list(items.items()):
                    if (
                        other.get("kind") == CORRECTION
                        and other.get("status") == PENDING
                        and other.get("supersedes") == item_id
                    ):
                        del items[other_slot]
                        _drop_evidence(agent, str(other.get("pref_id")))
        return _item(aid, snapshot)

    def _reload(self, agent_id: str, item_id: str) -> Item:
        for item in self.items(agent_id=agent_id or None):
            if item.id == item_id:
                return item
        raise PreferenceError(f"no preference {item_id!r}")

    # -- applying -----------------------------------------------------------

    def context_block(self, agent_id: str) -> str | None:
        """The fixed sentences of *agent_id*'s accepted preferences, or ``None``."""
        state = self.load()
        if state.get("enabled") is not True:
            return None
        agent = state["agents"].get(agent_id)
        if not isinstance(agent, dict):
            return None
        lines: list[str] = []
        for pref in CATALOG:
            raw = agent.get("items", {}).get(pref.id)
            if not raw or raw.get("status") != ACCEPTED:
                continue
            variant = pref.variant(str(raw.get("variant")))
            if variant is not None:
                lines.append(f"- {variant.instruction}")
        learned = sorted(
            (
                _item(agent_id, raw)
                for raw in agent.get("items", {}).values()
                if raw.get("status") == ACCEPTED and _key_steps(str(raw.get("pref_id"))) is not None
            ),
            key=lambda i: (i.created_at, i.id),
        )
        for item in learned:
            sentence = item.instruction
            if sentence:
                lines.append(f"- {sentence}")
        lines = lines[:MAX_CONTEXT_ITEMS]
        if not lines:
            return None
        return (
            "Standing preferences the owner accepted. Follow them unless the current "
            "request says otherwise. They never change what needs the owner's approval:\n"
            + "\n".join(lines)
        )


def _new_item(pref_id: str, variant: str, kind: str, count: int, reason: str) -> dict[str, Any]:
    return {
        "id": secrets.token_hex(4),
        "pref_id": pref_id,
        "variant": variant,
        "kind": kind,
        "status": PENDING,
        "count": count,
        "reason": reason,
        "created_at": now_iso(),
        "decided_at": "",
    }


def _room(agent: dict[str, Any], *, freed: int = 0) -> bool:
    """Whether one more suggestion fits under :data:`MAX_PENDING_PER_AGENT`.

    *freed* pending suggestions leave as it arrives (folded into it).
    """
    pending = sum(1 for raw in agent["items"].values() if raw.get("status") == PENDING)
    if pending - freed < MAX_PENDING_PER_AGENT:
        return True
    log.info("learning.preferences_pending_cap", pending=pending)
    return False


def _drop_evidence(agent: dict[str, Any], pref_id: str) -> None:
    for key in list(agent["evidence"]):
        if key == pref_id or key.startswith(pref_id + "="):
            del agent["evidence"][key]


def _items(
    state: dict[str, Any], *, status: str | None = None, agent_id: str | None = None
) -> list[Item]:
    out: list[Item] = []
    for aid, agent in sorted(state["agents"].items()):
        if agent_id is not None and aid != agent_id:
            continue
        for raw in agent.get("items", {}).values():
            if status is None or raw.get("status") == status:
                out.append(_item(aid, raw))
    out.sort(key=lambda i: (i.created_at, i.id))
    return out


def _suppressed(state: dict[str, Any]) -> dict[str, list[str]]:
    return {
        aid: sorted(agent.get("suppressed", {}))
        for aid, agent in sorted(state["agents"].items())
        if agent.get("suppressed")
    }


def _item(agent_id: str, raw: dict[str, Any]) -> Item:
    return Item(
        id=str(raw.get("id", "")),
        agent_id=agent_id,
        pref_id=str(raw.get("pref_id", "")),
        variant=str(raw.get("variant", "")),
        status=str(raw.get("status", "")),
        count=int(raw.get("count", 0) or 0),
        reason=str(raw.get("reason", "")),
        created_at=str(raw.get("created_at", "")),
        decided_at=str(raw.get("decided_at", "")),
        kind=str(raw.get("kind", PREFERENCE) or PREFERENCE),
        supersedes=str(raw.get("supersedes", "") or ""),
    )
