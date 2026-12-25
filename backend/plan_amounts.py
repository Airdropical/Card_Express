"""Wie viele Karten, Vokabeln und Begriffe der Lernende möchte, und was am Vorschlag noch fehlt.

Reine Funktionen (keine Datenbank, kein Netz). Das Sprachmodell zählt unzuverlässig: Deshalb liest der Server die Zahl
selbst aus der Nachricht, kürzt Überzähliges und fragt nach, was fehlt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

KINDS = ("cards", "vocabulary", "terms")
# Mehr passt nicht sinnvoll in einen Vorschlag; die Antwort sagt dann, dass es der erste Teil ist.
MAX_ITEMS = 100
# So viele Einträge auf einmal liefert das Modell zuverlässig.
BATCH = 40

FIELD = {"cards": "cards", "vocabulary": "vocabularyEntries", "terms": "termEntries"}
LABEL = {"cards": "question", "vocabulary": "term", "terms": "term"}
ACTION_KIND = {
    "create_cards": "cards", "create_subdeck": "cards", "create_deck_tree": "cards",
    "create_vocabulary_folder": "vocabulary", "add_vocabulary": "vocabulary",
    "create_term_subject": "terms", "add_terms": "terms",
}

NUMBER_WORDS = {
    "ein": 1, "eine": 1, "einen": 1, "einem": 1, "einer": 1, "eins": 1, "one": 1, "zwei": 2, "two": 2, "drei": 3, "three": 3,
    "vier": 4, "four": 4, "fünf": 5, "fuenf": 5, "funf": 5, "five": 5, "sechs": 6, "six": 6, "sieben": 7, "seven": 7,
    "acht": 8, "eight": 8, "neun": 9, "nine": 9, "zehn": 10, "ten": 10, "elf": 11, "zwölf": 12, "zwoelf": 12, "zwolf": 12,
    "twelve": 12, "dreizehn": 13, "vierzehn": 14, "fünfzehn": 15, "fuenfzehn": 15, "funfzehn": 15, "fifteen": 15,
    "sechzehn": 16, "siebzehn": 17, "achtzehn": 18, "neunzehn": 19, "zwanzig": 20, "twenty": 20, "fünfundzwanzig": 25,
    "dreißig": 30, "dreissig": 30, "thirty": 30, "vierzig": 40, "forty": 40, "fünfzig": 50, "fuenfzig": 50, "fifty": 50,
    "sechzig": 60, "siebzig": 70, "achtzig": 80, "neunzig": 90, "hundert": 100, "dutzend": 12,
}
_NUMBER = r"(?<![\w.,\-/])(\d{1,3}|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"
_NOUN = {
    "cards": r"(?:lern|kartei|flash|frage)?-?(?:kart(?:e|en|n)|cards?)",
    "vocabulary": r"(?:[a-zäöüß]+-?)?(?:vokabeln?|vokablen|vocabs?)|vocabulary(?: words)?|wörter|woerter|words?",
    "terms": r"(?:fach|fremd|grund)?-?begriffe?|(?:fach|fremd)wörter|(?:glossary )?terms?",
}
# Zwischen Zahl und Gegenstand stehen nur Eigenschaftswörter: „fünf kurze Karten“, „10 neue englische Vokabeln“.
_ADJECTIVES = r"((?:[a-zäöüß\-]+\s+){0,3}?)"
_COUNTED = {kind: re.compile(_NUMBER + r"\s+" + _ADJECTIVES + r"(?:" + noun + r")\b", re.IGNORECASE) for kind, noun in _NOUN.items()}
_MENTIONED = {kind: re.compile(r"\b(?:" + noun + r")\b", re.IGNORECASE) for kind, noun in _NOUN.items()}
_ADJECTIVE = re.compile(r"(?:\w+(?:en|er|es|e|em)|short|new|more|other|easy|hard|english|german|useful|important|difficult|simple)$", re.IGNORECASE)
_NOT_ADJECTIVES = {
    "liste", "reihe", "menge", "seite", "seiten", "note", "wochen", "woche", "tage", "tagen", "stunden", "minuten", "monate", "monaten",
    "jahre", "jahren", "klasse", "sätze", "sätzen", "decks", "ordner", "fächer", "unterdecks", "themen", "teile", "einer", "eine", "oder",
    "kapitel", "beispiele", "synonyme", "der", "die", "dieser", "aller", "alle", "meiner", "meine", "deiner", "ihre", "unter", "über",
}
# „aus Unit 3 Vokabeln“, „Klasse 10 Karten“: Die Zahl gehört zum Wort davor.
_NUMBERED = re.compile(r"\b(?:unit|lektion|lesson|kapitel|chapter|klasse|class|grade|seite|page|teil|part|thema|topic|abschnitt|section|aufgabe|level|stufe|nr|nummer|modul|jahrgang|top)\.?\s*$", re.IGNORECASE)
# „die ersten 3 Karten kürzer“ spricht über Vorhandenes und bestellt nichts.
_EXISTING = re.compile(r"\b(?:ersten?|letzten?|obigen?|diese[nr]?|alle[nr]?|die|den|der|first|last|these|those|the)\s*$", re.IGNORECASE)
_LIMIT = re.compile(r"\b(?:höchstens|hoechstens|maximal|max|mindestens|min|bis\s+zu|unter|über|weniger\s+als|mehr\s+als|at\s+most|up\s+to|under|over|than|least|je|pro)\.?\s*$", re.IGNORECASE)
_EACH = re.compile(r"\b(?:je|jeweils|jedes|each)\s*$|\bmit\s+je(?:weils)?\s*$", re.IGNORECASE)
_EACH_AFTER = re.compile(r"^\s*(?:pro|je|per|für\s+jede[ns]?|in\s+jede[ms]?)\s+\w+", re.IGNORECASE)
_PART_OF = re.compile(r"\b(?:davon|darunter|insgesamt|of\s+which|in\s+total|zusammen)\b", re.IGNORECASE)
_UNIT_AFTER = r"(?!\s*(?:%|prozent|uhr|jahre?n?|tagen?|wochen?|monaten?|stunden?|minuten?|min|sätze|punkte|seiten?|wörter|woerter|words|buchstaben|silben|mal\s+am|klasse|\.\s*\w|\.\d|:\d|,\d|\d))"
_BARE = [
    re.compile(r"\b(?:noch(?:\s*mals?|\s+einmal)?|nochmals?|nur|doch|lieber|jetzt|so|ca\.?|etwa|ungefähr|statt\s*dessen|auf|mach(?:e)?(?:\s+mir)?(?:\s+(?:da(?:von|raus)|mal))?|gib(?:\s+mir)?|dazu|another|only|just)\s+" + _NUMBER + r"\b" + _UNIT_AFTER, re.IGNORECASE),
    re.compile(_NUMBER + r"\s+(?:weitere|mehr|davon|dazu|draus|daraus|stück|stueck|stk|neue|andere|more|others?|schwierigere?|schwerere?|leichtere?|einfachere?|kürzere?|längere?)\b", re.IGNORECASE),
]
_ONE_ALONE = re.compile(r"\s*(?:$|[.,;!?]|(?:dazu|mehr|weitere[rns]?|davon|bitte|more|please)\b)", re.IGNORECASE)
_ADDITIVE = re.compile(r"\b(?:noch|nochmals?|weitere[rns]?|mehr|dazu|zusätzlich\w*|hinzu|ergänz\w*|another|more|add)\b", re.IGNORECASE)
_REMOVES = re.compile(r"\b(?:lösch\w*|loesch\w*|entfern\w*|streich\w*|weg|raus|ohne|ersetz\w*|tausch\w*|remove|delete|replace|drop|swap)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Amounts:
    """Gewünschte Mengen. `bare` ist eine Zahl ohne Gegenstand („noch 5“); worauf sie zielt, zeigt erst der Vorschlag."""
    totals: dict[str, int]
    each: frozenset[str] = frozenset()
    bare: int | None = None

    @property
    def empty(self) -> bool:
        return not self.totals and self.bare is None


def _value(token: str) -> int:
    return int(token) if token.isdigit() else NUMBER_WORDS[token.casefold()]


def requested_amounts(message: str) -> Amounts:
    totals: dict[str, int] = {}
    each: set[str] = set()
    for kind, pattern in _COUNTED.items():
        found: list[int] = []
        for match in pattern.finditer(message):
            between = [word.casefold() for word in match.group(2).split()]
            if any(word in _NOT_ADJECTIVES or not _ADJECTIVE.search(word) for word in between):
                continue
            before = message[:match.start()]
            if _NUMBERED.search(before) or _EXISTING.search(before) or _value(match.group(1)) == 0:
                continue
            noun = match.group(0).split()[-1].casefold()
            # „Antwort höchstens 15 Wörter“ begrenzt die Länge und bestellt keine Vokabeln.
            if noun in ("wörter", "woerter", "words", "word") and _LIMIT.search(before):
                continue
            if _EACH.search(before) or _EACH_AFTER.search(message[match.end():]):
                each.add(kind)
            found.append(_value(match.group(1)))
        if found:
            totals[kind] = max(found) if kind in each or _PART_OF.search(message) else sum(found)
    mentioned = mentioned_kinds(message)
    if not totals:
        shared = re.search(r"\b(?:je(?:weils)?|each)\s+" + _NUMBER + r"\b" + _UNIT_AFTER, message, re.IGNORECASE)
        if shared and len(mentioned) > 1:
            # „Vokabeln und Karten zu Tieren, je 4“
            return Amounts({kind: _value(shared.group(1)) for kind in mentioned})
        for pattern in _BARE:
            match = pattern.search(message)
            if match and _value(match.group(1)) > 0 and not _REMOVES.search(message):
                # „noch eine“ ist eine Zahl, „mach mir eine Liste“ und „ein paar“ nicht.
                if not match.group(1).isdigit() and _value(match.group(1)) == 1 and not _ONE_ALONE.match(message[match.end(1):]):
                    continue
                value = _value(match.group(1))
                if len(mentioned) == 1:
                    return Amounts({next(iter(mentioned)): value})
                return Amounts({}, bare=value)
    return Amounts(totals, frozenset(each))


def mentioned_kinds(message: str) -> set[str]:
    """Welche der drei Arten die Nachricht nennt. „Fachwörter“ sind Begriffe, keine Vokabeln."""
    kinds = {kind for kind, pattern in _MENTIONED.items() if pattern.search(message)}
    return kinds


def removes(message: str) -> bool:
    return bool(_REMOVES.search(message))


def only_adds(message: str) -> bool:
    """Reine Nachbestellung, ohne dass am Bisherigen etwas geändert werden soll."""
    changes = re.search(r"\b(?:alle[ns]?|antworten|fragen|formulier\w*|statt\w*|nur|umbenenn\w*|änder\w*|kürz\w*|change|rename|instead|only|answers|questions|shorten)\b", message, re.IGNORECASE)
    return is_additive(message) and not removes(message) and not changes


def is_additive(message: str) -> bool:
    return bool(_ADDITIVE.search(message))


def kind_of(action: dict[str, Any]) -> str | None:
    return ACTION_KIND.get(str(action.get("type")))


def items_of(action: dict[str, Any]) -> list[dict[str, Any]]:
    kind = kind_of(action)
    items = action.get(FIELD[kind]) if kind else None
    return items if isinstance(items, list) else []


def amounts_for_plan(amounts: Amounts, actions: list[dict[str, Any]]) -> Amounts:
    """Eine Zahl ohne Gegenstand gilt der einzigen Art im Vorschlag; bei mehreren Arten bleibt sie offen."""
    if amounts.bare is None:
        return amounts
    kinds = {kind for kind in map(kind_of, actions) if kind}
    return Amounts({next(iter(kinds)): amounts.bare}) if len(kinds) == 1 else Amounts({})


def item_key(text: str) -> str:
    return re.sub(r"[\W_]+", " ", str(text).casefold()).strip()


def names_item(message: str, label: str) -> bool:
    """Steht der Eintrag wörtlich in der Nachricht?"""
    key = item_key(label)
    return bool(key) and f" {key} " in f" {item_key(message)} "


def _other_subject(mine: set[str], theirs: set[str]) -> bool:
    """„Fläche eines Kreises“ und „Fläche eines Dreiecks“: Steht auf beiden Seiten ein eigenes Hauptwort, geht es um etwas anderes."""
    long_mine, long_theirs = [w for w in mine if len(w) >= 5], [w for w in theirs if len(w) >= 5]
    return bool(long_mine and long_theirs) and not any(a[:5] == b[:5] for a in long_mine for b in long_theirs)


class Known:
    """Was es schon gibt. Karten gelten auch bei fast gleicher Frage als bekannt, Wörter und Begriffe nur bei gleichem Wort."""

    def __init__(self, kind: str, labels: list[str]):
        self.kind = kind
        self.keys: set[str] = set()
        self.words: list[set[str]] = []
        for label in labels:
            self.add(label)

    def add(self, label: str) -> None:
        # Vokabeln kommen als „Haus → house“; entscheidend ist das Wort in der Ausgangssprache.
        key = item_key(str(label).split("→")[0] if self.kind == "vocabulary" else label)
        if not key:
            return
        self.keys.add(key)
        if self.kind == "cards":
            self.words.append(set(key.split()))

    def __contains__(self, label: str) -> bool:
        key = item_key(label)
        if key in self.keys:
            return True
        if self.kind != "cards":
            return False
        words = set(key.split())
        # Bei Zahlen und Formeln entscheidet oft ein einziges Zeichen: „Was ist 3 · 4?“ und „Was ist 3 · 5?“ sind verschieden.
        return any(
            len(words & other) >= 0.8 * len(words | other)
            and not _other_subject(words - other, other - words)
            and not any(any(ch.isdigit() for ch in word) or len(word) == 1 for word in words ^ other)
            for other in self.words
        )


_PLACEHOLDER = re.compile(r"^(?:frage|question|karte|card|antwort|answer|begriff|term|wort|word|definition|vokabel|translation|übersetzung|beispiel|example)?\s*(?:\d+|[a-z]|\.{2,}|…|x+)\s*[?.:]?$", re.IGNORECASE)


def is_placeholder(kind: str, item: dict[str, Any]) -> bool:
    """„Frage 1 / Antwort 1“ statt Inhalt."""
    second = {"cards": "answer", "vocabulary": "translation", "terms": "definition"}[kind]
    first = str(item.get(LABEL[kind], "")).strip()
    named = re.match(r"(?:frage|question|karte|card|begriff|term|wort|word|vokabel)\s*(?:\d+|\.{2,}|…)", first, re.IGNORECASE)
    return bool(named and _PLACEHOLDER.match(first) and _PLACEHOLDER.match(str(item.get(second, "")).strip()))


def valid_item(kind: str, item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    second = {"cards": "answer", "vocabulary": "translation", "terms": "definition"}[kind]
    return bool(str(item.get(LABEL[kind], "")).strip() and str(item.get(second, "")).strip()) and not is_placeholder(kind, item)


def trim(actions: list[dict[str, Any]], kind: str, amount: int) -> None:
    """Überzähliges am Ende weglassen, über alle Aktionen dieser Art hinweg."""
    remaining = amount
    for action in actions:
        if kind_of(action) != kind:
            continue
        kept = items_of(action)[:remaining]
        action[FIELD[kind]] = kept
        remaining -= len(kept)


def drop_repeats(actions: list[dict[str, Any]]) -> None:
    """„Ersetze die zweite durch Wal“, obwohl Wal schon dabei ist: derselbe Eintrag bleibt nur einmal."""
    seen: dict[str, set[str]] = {}
    for action in actions:
        kind = kind_of(action)
        if not kind or not items_of(action):
            continue
        keys, kept = seen.setdefault(kind, set()), []
        for item in items_of(action):
            key = item_key(str(item.get(LABEL[kind], "")))
            if key not in keys:
                keys.add(key)
                kept.append(item)
        action[FIELD[kind]] = kept


def target_path(action: dict[str, Any]) -> str:
    names = {
        "create_deck_tree": ("deckName", "subdeckName"), "create_subdeck": ("parentDeck", "deckName"), "create_cards": ("deckName",),
        "create_vocabulary_folder": ("folderName",), "add_vocabulary": ("folderName",),
        "create_term_subject": ("subjectName",), "add_terms": ("subjectName",),
    }[str(action.get("type"))]
    return " › ".join(str(action.get(name, "")).strip() for name in names)


def amount_text(language: str, kind: str, count: int) -> str:
    german = {"cards": ("Karte", "Karten"), "vocabulary": ("Vokabel", "Vokabeln"), "terms": ("Begriff", "Begriffe")}
    english = {"cards": ("card", "cards"), "vocabulary": ("word", "words"), "terms": ("term", "terms")}
    return f"{count} {(german if language == 'German' else english)[kind][0 if count == 1 else 1]}"


def proposal_reply(language: str, actions: list[dict[str, Any]], missing: dict[str, int], capped: bool) -> str:
    """Antwort, deren Zahlen sicher zum Vorschlag passen."""
    parts = [f"{amount_text(language, kind_of(a), len(items_of(a)))} {'für' if language == 'German' else 'for'} „{target_path(a)}“" for a in actions if kind_of(a) and items_of(a)]
    german = language == "German"
    joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + (" und " if german else " and ") + parts[-1] if parts else ""
    text = (f"Ich schlage vor: {joined}." if german else f"My proposal: {joined}.") if joined else ""
    if capped:
        text += (f" Mehr als {MAX_ITEMS} auf einmal gehen nicht. Sag danach einfach „noch mehr“." if german
                 else f" I can do at most {MAX_ITEMS} at a time. Just ask for more afterwards.")
    elif missing:
        text += (" Mehr sinnvolle ohne Wiederholungen habe ich zu diesem Thema nicht gefunden." if german
                 else " I found no further useful ones without repeating myself.")
    return text.strip()
