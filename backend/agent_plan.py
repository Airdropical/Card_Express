"""Tutor Agent planning helpers: intent detection and plan clean-up.

Everything here is pure (no database, no network) so it can be unit-tested directly.
"""

from __future__ import annotations

import re
from typing import Any

from plan_amounts import MAX_ITEMS, requested_amounts


def language_name(value: str) -> str:
    names = {"de": "German", "deutsch": "German", "german": "German", "en": "English", "englisch": "English", "english": "English", "fr": "French", "französisch": "French", "es": "Spanish", "spanisch": "Spanish", "it": "Italian", "italienisch": "Italian", "pt": "Portuguese", "ja": "Japanese", "zh": "Chinese", "nl": "Dutch"}
    return names.get(value.casefold(), value or "German")


def requests_translation_help(message: str, source_language: str) -> bool:
    normalized = message.casefold().strip()
    explicit_requests = (
        "translate", "translation", "übersetz", "uebersetz", "auf deutsch", "in german",
        "what does", "what do you mean", "was heißt", "was bedeutet", "verstehe nicht",
        "versteh ich nicht", "i don't understand", "i dont understand", "don't understand",
    )
    if any(phrase in normalized for phrase in explicit_requests):
        return True
    source_aliases = {
        "german": ("german", "deutsch"), "english": ("english", "englisch"),
        "french": ("french", "französisch", "franzosisch"), "spanish": ("spanish", "español", "spanisch"),
        "italian": ("italian", "italiano", "italienisch"),
    }
    aliases = source_aliases.get(source_language.casefold(), (source_language.casefold(),))
    return any(f"in {name}" in normalized or f"auf {name}" in normalized for name in aliases)


def detect_deck_tree_request(message: str) -> dict[str, Any] | None:
    if not re.search(r"\bdeck\b.*\bunterdeck\b", message, re.IGNORECASE | re.DOTALL):
        return None
    def name_after(pattern: str) -> str | None:
        match = re.search(pattern + r'\s+mit\s+dem\s+namen\s*["“„]?([^"”„\n.]+)', message, re.IGNORECASE)
        return match.group(1).strip().strip('"\'“”„ ').strip() if match else None
    main, child = name_after(r"\bdeck"), name_after(r"\bunterdeck")
    if not main or not child:
        return None
    count = requested_flashcard_count(message) or 10
    return {"deckName": main, "subdeckName": child, "cardCount": count}


def requested_flashcard_count(message: str) -> int | None:
    """Gewünschte Kartenzahl, höchstens MAX_ITEMS."""
    amount = requested_amounts(message).totals.get("cards")
    return None if amount is None else min(amount, MAX_ITEMS)


VOCABULARY_PER_RESPONSE = 60


def valid_cards(cards: Any) -> list[dict[str, Any]]:
    """Cards that have both a non-empty question and a non-empty answer."""
    if not isinstance(cards, list):
        return []
    return [card for card in cards if isinstance(card, dict) and str(card.get("question", "")).strip() and str(card.get("answer", "")).strip()]


def _question_key(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.casefold()).strip()


def drop_known_cards(cards: list[dict[str, Any]], known_questions: list[str]) -> list[dict[str, Any]]:
    """Cards whose question is not already in the target deck. The prompt asks the model to skip them,
    but it does not reliably do so; this is the hard check (case, spaces and punctuation ignored)."""
    known = [set(_question_key(question).split()) for question in known_questions]
    known = [words for words in known if words]
    if not known:
        return cards

    def is_known(question: str) -> bool:
        # Fast gleich zählt auch: Eulio formuliert dieselbe Frage oft minimal anders („… diesen Schritt?“ / „… diesen“).
        words = set(_question_key(question).split())
        return any(len(words & other) >= 0.8 * len(words | other) for other in known)

    return [card for card in cards if not is_known(str(card.get("question", "")))]


def preview_reply(language: str, path: list[str], count: int) -> str:
    target = " › ".join(path)
    if language == "German":
        return f"Vorschau für {target} mit {count} {'Karte' if count == 1 else 'Karten'}."
    return f"Preview for {target} with {count} {'card' if count == 1 else 'cards'}."


def no_action_reply(language: str) -> str:
    if language == "German":
        return "Ich konnte noch keinen umsetzbaren Vorschlag erstellen. Bitte nenne das genaue Ziel-Deck oder präzisiere den Auftrag."
    return "I could not prepare an actionable proposal yet. Please name the exact target deck or clarify the request."


CLAIMS_DONE = re.compile(r"\b(?:vorbereit|erstellt|angelegt|hinzugefügt|added|created|prepared|ready)\w*\b", re.IGNORECASE)


def detect_new_subdeck_request(message: str, decks: list[str]) -> dict[str, Any] | None:
    """Recognize creation of a named subdeck and cards inside an existing parent deck."""
    if not re.search(r"\b(?:erstelle|erstell|lege\s+an|create|add)\b", message, re.IGNORECASE):
        return None
    parent_match = re.search(
        r"\b(?:im|in\s+dem|in)\s+deck\s+[\"“„]?(.+?)[\"”„]?\s+mit\s+dem\s+namen\b",
        message,
        re.IGNORECASE,
    )
    child_match = re.search(
        r"\bmit\s+dem\s+namen\s+[\"“„]?(.+?)[\"”„]?"
        r"(?=\s+und\s+(?:passend|dazu|erstelle|erstell|generiere)|[,;.!?]|$)",
        message,
        re.IGNORECASE,
    )
    if not parent_match or not child_match or not re.search(r"\b(?:unterdeck|subdeck)\b", message, re.IGNORECASE):
        return None
    parent = parent_match.group(1).strip().strip(" '\"“”„")
    child = child_match.group(1).strip().strip(" '\"“”„")
    matching_parents = [str(deck).strip() for deck in decks if str(deck).strip().casefold() == parent.casefold()]
    if len(matching_parents) != 1 or not child:
        return None
    count = requested_flashcard_count(message) or 10
    return {"parentDeck": matching_parents[0], "deckName": child, "cardCount": count}


OTHER_TASKS = re.compile(r"\b(?:unterdecks|unterstapel|subdecks|\w*vokabeln?|vocab\w*|\w*begriffe?|glossar|\w*fach|ordner|folder|termin\w*|kalender\w*|calendar|trag\w*|klausur\s+(?:am|ein)|prüfung\s+am)\b", re.IGNORECASE)


def only_cards_requested(message: str) -> bool:
    """Feste Wege erzeugen nur Karten für ein Ziel. Sobald mehr verlangt ist, plant Eulio alles zusammen."""
    counted = re.findall(r"\b\d{1,3}\s+(?:[a-zäöüß]+e[nrs]?\s+){0,3}(?:lern|kartei|flash)?-?(?:karten?|cards?)\b", message, re.IGNORECASE)
    return not OTHER_TASKS.search(message) and len(counted) <= 1


def detect_existing_deck_cards_request(message: str, decks: list[str]) -> dict[str, Any] | None:
    """Recognize explicit card creation requests aimed at a deck the app already has."""
    if not re.search(r"\b(?:erstelle|erstell|mache|mach|füge|fuege|generiere|create|add|make|generate)\b", message, re.IGNORECASE):
        return None
    if re.search(r"\b(?:erstelle|erstell|create)\s+(?:mir\s+)?(?:ein(?:en)?\s+)?(?:neues?\s+)?unterdeck\b", message, re.IGNORECASE):
        return None
    # A subdeck that is being named is a new one; adding its cards to the parent would be wrong.
    if re.search(r"\b(?:unterdeck|subdeck)\b", message, re.IGNORECASE) and re.search(r"\b(?:mit\s+dem\s+namen|namens|named|called)\b", message, re.IGNORECASE):
        return None
    # „Erstelle in Bio das Unterdeck Zelle mit 5 Karten“ legt etwas an; „… in das Unterdeck Zelle“ füllt Vorhandenes.
    if re.search(r"(?<!\bin )(?<!\binto )\b(?:das|ein|neues|the|a|new)\s+(?:neues\s+|new\s+)?(?:unterdeck|subdeck)\b", message, re.IGNORECASE):
        return None
    if not re.search(r"\b(?:karten|lern?karten|flashcards|cards)\b", message, re.IGNORECASE):
        return None

    explicit_subdeck = re.search(
        r"\b(?:in\s+dem|im|in)\s+unterdeck\s+[\"“„]?([^()\[\],;:!?]+?)[\"”„]?"
        r"(?=\s*(?:\(|,?\s+(?:karten|lern?karten|cards)\b|[:;,.!?]|$))",
        message,
        re.IGNORECASE,
    )
    explicit_parent = re.search(r"\(\s*(?:im|in\s+dem)\s+deck\s+[\"“„]?([^()\n]+?)[\"”„]?\s*\)", message, re.IGNORECASE)
    if explicit_subdeck and explicit_parent:
        target = explicit_subdeck.group(1).strip().strip(" '\"“”„")
        parent = explicit_parent.group(1).strip().strip(" '\"“”„")
        matching_parents = [str(name).strip() for name in decks if str(name).strip().casefold() == parent.casefold()]
        if target and len(matching_parents) == 1:
            count = requested_flashcard_count(message) or 10
            return {"deckName": target, "parentDeck": matching_parents[0], "cardCount": count}

    matches: list[tuple[int, int, str, bool]] = []
    for raw_name in decks:
        name = str(raw_name).strip()
        if not name:
            continue
        for match in re.finditer(r"(?<!\w)" + re.escape(name) + r"(?!\w)", message, re.IGNORECASE):
            prefix = re.split(r"[,;:.!?()\n]", message[:match.start()])[-1]
            is_subdeck_reference = bool(
                re.search(r"\b(?:unterdeck|subdeck)\s*$", prefix, re.IGNORECASE)
                or re.search(r"\b(?:in|im|für|fuer|for)\s+(?:dem\s+|den\s+)?$", prefix, re.IGNORECASE)
            )
            matches.append((match.start(), len(name), name, is_subdeck_reference))

    if not matches:
        return None
    # Prefer an exact deck name explicitly introduced as an Unterdeck; otherwise use the
    # last named existing deck in the request (e.g. "Satzglieder im Deck Deutsch").
    subdeck_matches = [item for item in matches if item[3]]
    candidates = subdeck_matches or matches
    target_match = max(candidates, key=lambda item: (item[0], item[1]))
    target = target_match[2]
    parent_matches = [item for item in matches if item[2].casefold() != target.casefold() and re.search(r"\bdeck\s*$", re.split(r"[,;:.!?()\n]", message[:item[0]])[-1], re.IGNORECASE)]
    parent = max(parent_matches, key=lambda item: item[0])[2] if parent_matches else None
    if sum(1 for name in decks if str(name).strip().casefold() == target.casefold()) > 1 and not parent:
        return None

    count = requested_flashcard_count(message) or 10
    return {"deckName": target, "parentDeck": parent, "cardCount": count}


def detect_new_deck_name(message: str, decks: list[str]) -> str | None:
    """„… in ein neues Deck Zellbiologie“, „neues Deck namens X“: der Name eines neuen Hauptdecks."""
    match = re.search(
        r"\bneue[snm]?\s+(?:haupt)?deck\s+(?:namens\s+|mit\s+dem\s+namen\s+|called\s+|named\s+)?[\"“„']?([^\"“”„'\n,;:!?()]+?)[\"“”']?\s*(?:$|[,;:!?.]|\s+(?:hinzu|an|anlegen|erstellen|und)\b)",
        message, re.IGNORECASE)
    if not match:
        match = re.search(r"\bnew\s+deck\s+(?:called\s+|named\s+)?[\"“']?([^\"”'\n,;:!?()]+?)[\"”']?\s*(?:$|[,;:!?.])", message, re.IGNORECASE)
    if not match:
        return None
    name = match.group(1).strip().strip(" '\"“”„")
    if not name or len(name) > 80 or any(name.casefold() == str(deck).strip().casefold() for deck in decks):
        return None
    return name


def detect_term_subject(message: str, subjects: list[str]) -> tuple[str, bool] | None:
    """Fach für „Begriffe aus der PDF …“: ein vorhandenes (Name im Satz) oder ein neues („im Fach Chemie“).

    Gibt (Name, ist_neu) zurück oder None, wenn es nicht um Begriffe geht.
    """
    if not re.search(r"(?:begriff|fremdw|fachw|glossar)", message, re.IGNORECASE) or re.search(r"vokabel|vocab", message, re.IGNORECASE):
        return None
    names = [re.sub(r"\s*\(\d+\)\s*$", "", str(subject)).strip() for subject in subjects]
    found = [name for name in names if name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", message, re.IGNORECASE)]
    if found:
        return max(found, key=len), False
    match = re.search(r"\b(?i:ordner|fach|bereich|thema)\s+[\"„“']?([A-ZÄÖÜ][\wÄÖÜäöüß\-]{1,40})", message)
    return (match.group(1), True) if match else None


def _subdeck_names(action: dict[str, Any]) -> None:
    """Das Modell füllt bei create_subdeck mal subdeckName statt deckName, mal „Bio › Zelle“. Gemeint ist immer dasselbe."""
    parent, deck, sub = (str(action.get(field) or "").strip() for field in ("parentDeck", "deckName", "subdeckName"))
    if sub:
        parent, deck = parent or deck, sub
    parts = [part for part in re.split(r"\s*[›>/]\s*", deck) if part]
    if len(parts) > 1 and (not parent or parts[-2].casefold() == re.split(r"\s*[›>/]\s*", parent)[-1].casefold()):
        parent, deck = parent or parts[-2], parts[-1]
    action.pop("subdeckName", None)
    action["parentDeck"], action["deckName"] = parent, deck


MAX_ACTIONS = 12


def fill_missing_parents(plan: dict[str, Any], message: str, decks: list[str]) -> dict[str, Any]:
    """Nennt das Modell kein Oberdeck, die Nachricht aber genau ein vorhandenes, ist dieses gemeint. Vor `sanitize_agent_plan` aufrufen."""
    actions = plan.get("actions")
    for action in actions if isinstance(actions, list) else []:
        if not isinstance(action, dict) or action.get("type") != "create_subdeck":
            continue
        _subdeck_names(action)
        if not action["parentDeck"]:
            own = action["deckName"].casefold()
            named = [name for name in decks if name.strip().casefold() != own and re.search(r"(?<!\w)" + re.escape(name.strip()) + r"(?!\w)", message, re.IGNORECASE)]
            if len(named) == 1:
                action["parentDeck"] = named[0].strip()
    return plan


def sanitize_agent_plan(plan: dict[str, Any]) -> dict[str, Any]:
    actions = plan.get("actions", [])
    if not isinstance(actions, list):
        actions = []
    kept: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for action in actions:
        if not isinstance(action, dict):
            continue
        kind = action.get("type")
        if kind == "create_subdeck":
            _subdeck_names(action)
        if kind == "create_deck_tree" and (not str(action.get("deckName", "")).strip() or not str(action.get("subdeckName", "")).strip()):
            continue
        if kind == "create_subdeck" and (not str(action.get("deckName", "")).strip() or not str(action.get("parentDeck", "")).strip()):
            continue
        if kind == "create_deck" and not str(action.get("deckName", "")).strip():
            continue
        if kind == "create_cards" and (not str(action.get("deckName", "")).strip() or not action.get("cards")):
            continue
        if kind in ("create_vocabulary_folder", "add_vocabulary") and (not str(action.get("folderName", "")).strip() or not action.get("vocabularyEntries")):
            continue
        if kind == "create_calendar_entry" and not str(action.get("title", "")).strip():
            # Gemini sometimes writes the name into note ("Mathe-Klausur am 3. Dezember eingetragen.").
            fallback = re.split(r"\s+(?:am|für|fuer|on|at)\s+|[.,;:!]", str(action.get("note", "")).strip(), maxsplit=1)[0].strip()
            if fallback and len(fallback) <= 60:
                action["title"] = fallback
        if kind == "create_calendar_entry" and (not str(action.get("title", "")).strip() or not str(action.get("dateISO", "")).strip()):
            continue
        if kind == "update_calendar_entry" and (not str(action.get("title", "")).strip() or not (str(action.get("newDateISO", "")).strip() or str(action.get("newTitle", "")).strip())):
            continue
        if kind == "delete_calendar_entry" and not str(action.get("title", "")).strip():
            continue
        if kind == "rename_deck" and (not str(action.get("deckName", "")).strip() or not str(action.get("newName", "")).strip()):
            continue
        if kind == "start_test" and not str(action.get("deckName", "")).strip():
            continue
        if kind == "create_term_subject" and not str(action.get("subjectName", "")).strip():
            continue
        if kind == "add_terms" and (not str(action.get("subjectName", "")).strip() or not action.get("termEntries")):
            continue
        if kind in ("create_term_subject", "add_terms") and isinstance(action.get("termEntries"), list):
            action["termEntries"] = [entry for entry in action["termEntries"] if isinstance(entry, dict) and str(entry.get("term", "")).strip() and str(entry.get("definition", "")).strip()][:80]
        if kind in ("create_vocabulary_folder", "add_vocabulary"):
            # One response never carries more than a batch; larger lists arrive over several requests.
            action["vocabularyEntries"] = action["vocabularyEntries"][:VOCABULARY_PER_RESPONSE]
        signature = (str(kind), str(action.get("deckName", "")).casefold(), str(action.get("subdeckName", "")).casefold(), str(action.get("parentDeck", "")).casefold(), str(action.get("folderName", "")).casefold(), str(action.get("title", "")).casefold(), str(action.get("subjectName", "")).casefold())
        if signature in seen:
            continue
        seen.add(signature)
        kept.append(action)
        if len(kept) >= MAX_ACTIONS:
            break
    plan["actions"] = kept
    return plan


def drop_unknown_deck_actions(plan: dict[str, Any], decks: list[str]) -> dict[str, Any]:
    """Testing or renaming needs a deck that exists or is created in the same plan.

    "hab nächsten freitag bio test" otherwise also started a test for a "Biologie" deck nobody has.
    """
    known = {str(name).strip().casefold() for name in decks}
    known |= {str(action.get("deckName", "")).strip().casefold() for action in plan["actions"] if action.get("type") in ("create_deck", "create_deck_tree", "create_subdeck")}
    plan["actions"] = [
        action for action in plan["actions"]
        if action.get("type") not in ("start_test", "rename_deck") or str(action.get("deckName", "")).strip().casefold() in known
    ]
    return plan


def _folder_key(name: str) -> str:
    return re.sub(r"[^0-9a-zäöüß]+", "", str(name).casefold())


def canonical_folder_names(plan: dict[str, Any], folders: list[str]) -> dict[str, Any]:
    """Map folder names from the model onto the learner's existing folders.

    Gemini sometimes garbles the path separator ("ENGH01 ‰ Unit 1") or drops the parent ("Unit 1"),
    which would otherwise create a second, wrongly named folder.
    """
    known = [str(folder).strip() for folder in folders if str(folder).strip()]
    by_key = {_folder_key(folder): folder for folder in known}
    for action in plan["actions"]:
        if action.get("type") not in ("create_vocabulary_folder", "add_vocabulary") or not action.get("folderName"):
            continue
        name = str(action["folderName"]).strip()
        match = by_key.get(_folder_key(name))
        if not match:
            # Only the subfolder named: accept it when exactly one existing path ends with it.
            endings = [folder for folder in known if "›" in folder and _folder_key(folder.split("›")[-1]) == _folder_key(name)]
            match = endings[0] if len(endings) == 1 else None
        if match:
            action["folderName"] = match
            action["type"] = "add_vocabulary"
        else:
            # Ergänzen geht nur in einen vorhandenen Ordner; die App hat den Vorschlag sonst stumm übersprungen.
            action["type"] = "create_vocabulary_folder"
    return plan


_NAMED_SUBDECKS = re.compile(
    r"\b(?:unterdecks|unterstapel|subdecks)\b\s*:?\s*(?:namens\s+|named\s+|called\s+)?(.+?)"
    r"(?=\s+(?:an|anlegen|erstellen|hinzu|mit|with|je|jeweils|each|und\s+(?:je|jeweils|trag\w*|dazu)|and\s+(?:add|put))\b|\s*[,;]\s*(?:je|jeweils|mit|with|each|dazu)\b|[.!?;]|$)", re.IGNORECASE)


def named_subdecks(message: str) -> list[str]:
    """„mit den Unterdecks Flüsse, Seen und Berge“ → die drei Namen. Im Zweifel leer."""
    match = _NAMED_SUBDECKS.search(message)
    names = [name.strip(" \"'„“”»«") for name in re.split(r"\s*,\s*(?:und\s+|and\s+)?|\s+(?:und|and)\s+", match.group(1))] if match else []
    usable = all(name and len(name.split()) <= 3 and not re.search(r"\d", name) and name[0].isupper() for name in names)
    return names if len(names) > 1 and usable else []


def add_missing_subdecks(plan: dict[str, Any], message: str, decks: list[str]) -> dict[str, Any]:
    """Nennt der Lernende mehrere Unterdecks und das Modell liefert nicht alle, kommt das fehlende leer dazu; die Karten werden danach nachgefragt."""
    names = named_subdecks(message)
    made = [action for action in plan["actions"] if action.get("type") in ("create_deck_tree", "create_subdeck")]
    present = {str(action.get("subdeckName") if action["type"] == "create_deck_tree" else action.get("deckName", "")).strip().casefold() for action in made}
    # Nur ergänzen, wenn mindestens ein genannter Name wiedererkannt wurde: Sonst wurde der Satz falsch gelesen.
    if not present & {name.casefold() for name in names}:
        return plan
    known = {re.split(r"\s*[›>/]\s*", str(deck).strip())[-1].casefold() for deck in decks}
    present |= known | {str(action.get("deckName", "")).strip().casefold() for action in plan["actions"]}
    sample = made[-1]
    for name in names:
        if name.casefold() not in present:
            print(f"[TutorAgent][plan] subdeck {name[:40]!r} was left out, adding it", flush=True)
            target = {"type": "create_deck_tree", "deckName": sample["deckName"], "subdeckName": name} if sample["type"] == "create_deck_tree" else {"type": "create_subdeck", "parentDeck": sample.get("parentDeck", ""), "deckName": name}
            plan["actions"].insert(plan["actions"].index(sample) + 1, {**target, "cards": []})
            sample = plan["actions"][plan["actions"].index(sample) + 1]
            present.add(name.casefold())
    return plan


def ensure_targets_exist(plan: dict[str, Any], decks: list[str], subjects: list[str]) -> dict[str, Any]:
    """Karten für ein Deck, das es noch nicht gibt, bekommen dieses Deck dazu; bei Fächern stimmt danach „neu“ oder „vorhanden“."""
    known = {str(name).strip().casefold() for name in decks}
    known |= {str(action.get("deckName", "")).strip().casefold() for action in plan["actions"] if action.get("type") in ("create_deck", "create_subdeck")}
    known |= {str(action.get("subdeckName", "")).strip().casefold() for action in plan["actions"] if action.get("type") == "create_deck_tree"}
    known |= {str(action.get("deckName", "")).strip().casefold() for action in plan["actions"] if action.get("type") == "create_deck_tree"}
    names = {re.sub(r"\s*\(\d+\)\s*$", "", str(subject)).strip().casefold(): re.sub(r"\s*\(\d+\)\s*$", "", str(subject)).strip() for subject in subjects}
    actions: list[dict[str, Any]] = []
    for action in plan["actions"]:
        if action.get("type") == "create_cards":
            # „Mathe › Dreiecke“ oder „Mathe/Dreiecke“: Die App sucht nach dem letzten Namen.
            name = re.split(r"\s*[›>/]\s*", str(action.get("deckName", "")).strip())[-1].casefold()
            full = str(action.get("deckName", "")).strip().casefold()
            if name not in known and full not in known:
                path = [part for part in re.split(r"\s*[›>/]\s*", str(action.get("deckName", "")).strip()) if part]
                parent = str(action.get("parentDeck", "")).strip() or (path[-2] if len(path) > 1 else "")
                if parent and parent.casefold() in known:
                    action.update(type="create_subdeck", parentDeck=parent, deckName=path[-1])
                    known.add(name)
                else:
                    actions.append({"type": "create_deck", "deckName": str(action["deckName"]).strip()})
                    action.pop("parentDeck", None)
                known.add(full)
        elif action.get("type") in ("create_term_subject", "add_terms"):
            existing = names.get(str(action.get("subjectName", "")).strip().casefold())
            if existing:
                action["subjectName"] = existing
            action["type"] = "add_terms" if existing and action.get("termEntries") else "create_term_subject"
        actions.append(action)
    plan["actions"] = actions
    return plan
