"""Multiple-choice quizzes: choose the material and check what the AI wrote. Pure rules, no database or network."""

from __future__ import annotations

import random
import re
from typing import Any, Optional

MAX_ITEMS_IN_PROMPT = 80
MIN_QUESTIONS = 3
KINDS = {"meaning", "gap", "term", "fact", "apply", "calculate"}
_OPTION_LABEL = re.compile(r"^\s*(?:[A-Da-d]|[1-4])[\).:]\s+")


def pick_items(items: list[dict[str, Any]], rng: Optional[random.Random] = None) -> list[tuple[int, dict[str, Any]]]:
    """At most MAX_ITEMS_IN_PROMPT items with their original index. The app sends weak items first, so those are kept."""
    indexed = list(enumerate(items))
    if len(indexed) <= MAX_ITEMS_IN_PROMPT:
        return indexed
    head = indexed[: MAX_ITEMS_IN_PROMPT // 2]
    rest = (rng or random).sample(indexed[MAX_ITEMS_IN_PROMPT // 2 :], MAX_ITEMS_IN_PROMPT - len(head))
    return head + sorted(rest)


def material(picked: list[tuple[int, dict[str, Any]]]) -> str:
    lines = []
    for index, item in picked:
        line = f"{index}. {str(item['front'])[:200]} — {str(item['back'])[:400]}"
        if str(item.get("extra", "")).strip():
            line += f" (e.g. {str(item['extra'])[:200]})"
        lines.append(line)
    return "\n".join(lines)


def _key(text: str) -> str:
    return " ".join(text.casefold().split()).strip(" .!?;:")


def _words(text: str) -> set[str]:
    """Words of at least four letters. Shorter ones ("in", "an") often exist in both languages."""
    return {word for word in re.findall(r"[^\W\d_]+", text.casefold()) if len(word) >= 4}


def wrong_language(options: list[str], right: str, context: str, items: list[dict[str, Any]]) -> bool:
    """A gap sentence in the practised language whose options are words of the learner's own language.

    Two signs: the right option is a word of the translated sentence in 'context', or options are words that
    only occur on the learner's side of the vocabulary list. The example sentences don't count: they can be in either language.
    """
    if _words(right) & _words(context):
        return True
    own = set().union(*(_words(str(item["front"])) for item in items)) if items else set()
    practised = set().union(*(_words(str(item["back"])) for item in items)) if items else set()
    return any(_words(option) & (own - practised) for option in options)


def clean(raw: Any, count: int, item_count: int, rng: Optional[random.Random] = None,
          vocabulary: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """Keep only well-formed questions and shuffle their options, so the right answer is not always in the same place.

    `vocabulary` (front = learner's language, back = practised language) also drops gap questions with options in the wrong language.
    """
    rng = rng or random.Random()
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        question = str(entry.get("question", "")).strip()
        if not question:
            question = " ".join(part for part in (str(entry.get("instruction", "")).strip(), str(entry.get("focus", "")).strip()) if part)
        # „A) …“ vor einer Option entfernen: Die App setzt eigene Buchstaben davor.
        options = [_OPTION_LABEL.sub("", str(option)).strip() for option in entry.get("options") or [] if str(option).strip()]
        correct = entry.get("correct")
        if not question or len(options) != 4 or not isinstance(correct, int) or not 0 <= correct < 4:
            continue
        if len({_key(option) for option in options}) != 4 or _key(question) in seen:
            continue
        if any(_key(option) in {"all of the above", "none of the above", "alle genannten", "keine der genannten"} for option in options):
            continue
        seen.add(_key(question))
        right = options[correct]
        rng.shuffle(options)
        source = entry.get("source")
        kind = str(entry.get("kind", "")).strip().lower()
        focus = str(entry.get("focus", "")).strip()[:400]
        instruction = str(entry.get("instruction", "")).strip()[:200] or question
        context = str(entry.get("context", "")).strip()[:300]
        if kind == "gap" and "___" not in focus:
            # Lücke ohne Lückensatz: als normale Frage zeigen, sonst sähe man eine Lücke ohne Satz.
            kind = "fact" if "___" not in question else "gap"
            if kind == "gap":
                focus = question[:400]
        if kind == "gap" and vocabulary is not None and wrong_language(options, right, context, vocabulary):
            continue
        result.append({
            "kind": kind if kind in KINDS else "fact",
            "instruction": instruction,
            "focus": focus,
            "context": context if _key(context) not in {_key(right)} else "",
            "question": question[:600],
            "options": [option[:300] for option in options],
            "correct": options.index(right),
            "explanation": str(entry.get("explanation", "")).strip()[:800],
            "source": source if isinstance(source, int) and 0 <= source < item_count else None,
        })
        if len(result) == count:
            break
    return result
