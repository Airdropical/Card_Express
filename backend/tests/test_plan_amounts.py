"""Mengen, Wiederholungen und fehlende Teile in Eulios Vorschlägen."""
import json

import pytest

import plan_amounts
import server
from agent_plan import add_missing_subdecks, named_subdecks
from schemas import AgentPlanRequest


@pytest.mark.parametrize("message, expected", [
    ("Erstelle 1 Karte zur Osmose", {"cards": 1}),
    ("Mach mir eine Karteikarte zu Viren", {"cards": 1}),
    ("Erstelle fünf kurze Karten zu Viren", {"cards": 5}),
    ("Ich brauche 45 Lernkarten zur Evolution", {"cards": 45}),
    ("make 12 short flashcards about cells", {"cards": 12}),
    ("70 Begriffe zur Chemie", {"terms": 70}),
    ("begriffe wirtschaft 5 stück", {"terms": 5}),
    ("Gib mir 60 Wörter zum Thema Schule", {"vocabulary": 60}),
    ("10 neue englische Vokabeln", {"vocabulary": 10}),
    ("5 Karten zu Basen und 6 Vokabeln und 7 Begriffe zu Salzen", {"cards": 5, "vocabulary": 6, "terms": 7}),
    ("mach mal vokabeln und karten zu tieren je 4", {"cards": 4, "vocabulary": 4}),
    ("20 Karten, davon 5 Karten mit Rechnungen", {"cards": 20}),
    ("8 Karten zu Säuren und 4 Karten zu Basen", {"cards": 12}),
    # Keine bestellten Mengen:
    ("Mach mir ein paar Karten zu Bakterien", {}),
    ("Karten zum 2. Weltkrieg", {}),
    ("Vokabeln aus Unit 3 Vokabeln bitte", {}),
    ("Klausur in 2 Wochen Karten zu Bio", {}),
    ("Erstelle Karten, Antwort höchstens 15 Wörter", {}),
    ("Mach die ersten 3 Karten kürzer", {}),
    ("Erstelle Karten zu 1789", {}),
])
def test_requested_amounts(message, expected):
    amounts = plan_amounts.requested_amounts(message)
    assert amounts.totals == expected
    assert amounts.bare is None


@pytest.mark.parametrize("message, bare", [
    ("Mach noch 5 weitere", 5), ("und noch mal 5", 5), ("noch 10", 10), ("ne doch 6, und bitte mit Jahreszahlen", 6),
    ("noch zwei dazu", 2), ("5 more please", 5), ("lösche 2 davon", None), ("noch 5 Minuten", None), ("ersetze die zweite durch Wal", None),
])
def test_bare_numbers(message, bare):
    assert plan_amounts.requested_amounts(message).bare == bare


def test_each_counts_per_target():
    assert plan_amounts.requested_amounts("Drei Unterdecks mit je 5 Karten").each == {"cards"}


def test_known_cards_are_recognised_even_when_rephrased_but_numbers_matter():
    known = plan_amounts.Known("cards", ["Was ist die Hauptaufgabe der Mitochondrien?", "Was ist 3 mal 4?"])
    assert "Was ist die Hauptaufgabe der Mitochondrien" in known
    assert "Was ist 3 mal 5?" not in known
    assert "Haus" in plan_amounts.Known("vocabulary", ["Haus → house"])


def run(monkeypatch, message, answers, **fields):
    """Den Planer mit vorgegebenen Antworten des Modells ausführen. Gibt (Vorschlag, Prompts) zurück."""
    prompts = []

    def fake_ai(request, db, account, parts, schema, **_):
        prompts.append(parts[0]["text"])
        return json.loads(json.dumps(answers[min(len(prompts), len(answers)) - 1]))

    monkeypatch.setattr(server, "execute_ai", fake_ai)
    return server.tutor_agent_plan(AgentPlanRequest(message=message, **fields), None, None, None), prompts


def cards(*numbers):
    return [{"question": f"Was bedeutet Wort{n}?", "answer": f"Sinn {n}"} for n in numbers]


def count(plan, field="cards"):
    return [len(a.get(field) or []) for a in plan["actions"]]


def test_large_amounts_are_filled_up_in_rounds(monkeypatch):
    plan, prompts = run(monkeypatch, "Erstelle 45 Karten im Deck Bio", [{"cards": cards(*range(40))}, {"cards": cards(*range(38, 45))}], decks=["Bio"])
    assert count(plan) == [45] and len(prompts) == 2
    assert "45 Karten" in plan["reply"]


def test_known_cards_are_replaced(monkeypatch):
    plan, prompts = run(monkeypatch, "Erstelle 3 Karten im Deck Bio", [{"cards": cards(1, 2, 3)}, {"cards": cards(1, 4)}], decks=["Bio"], knownCards=["Was bedeutet Wort1?"])
    assert [c["answer"] for c in plan["actions"][0]["cards"]] == ["Sinn 2", "Sinn 3", "Sinn 4"]
    assert "Was bedeutet Wort1?" in prompts[0]


def test_too_few_is_said_honestly_instead_of_failing(monkeypatch):
    plan, _ = run(monkeypatch, "Erstelle 5 Karten im Deck Bio", [{"cards": cards(1, 2)}, {"cards": []}], decks=["Bio"])
    assert count(plan) == [2]
    assert "2 Karten" in plan["reply"] and "nicht gefunden" in plan["reply"]


def test_more_than_the_maximum_is_capped_and_explained(monkeypatch):
    plan, _ = run(monkeypatch, "Erstelle 300 Karten im Deck Bio", [{"cards": cards(*range(0, 40))}, {"cards": cards(*range(40, 80))}, {"cards": cards(*range(80, 120))}], decks=["Bio"])
    assert count(plan) == [100] and "100" in plan["reply"]


def test_mixed_request_is_not_swallowed_by_the_card_shortcut(monkeypatch):
    whole = {"reply": "ok", "actions": [
        {"type": "create_cards", "deckName": "Chemie", "cards": cards(1, 2)},
        {"type": "add_vocabulary", "folderName": "Chemie", "vocabularyEntries": [{"term": "Säure", "translation": "acid"}, {"term": "Base", "translation": "base"}]}]}
    plan, prompts = run(monkeypatch, "Erstelle im Deck Chemie 2 Karten zu Basen und 2 Vokabeln", [{"reply": "ok", "actions": whole["actions"][:1]}, whole], decks=["Chemie"])
    assert "REMINDER" in prompts[1]
    # Ein Ordner, den es noch nicht gibt, wird angelegt statt übersprungen.
    assert [a["type"] for a in plan["actions"]] == ["create_cards", "create_vocabulary_folder"]


def test_placeholders_are_replaced_and_without_a_topic_eulio_asks(monkeypatch):
    empty = {"reply": "ok", "actions": [{"type": "create_deck", "deckName": "Neu"}, {"type": "create_cards", "deckName": "Neu", "cards": [{"question": "Frage 1", "answer": "Antwort 1"}]}]}
    plan, _ = run(monkeypatch, "erstelle 1 karte", [empty, {"cards": []}])
    assert plan["actions"] == [] and "Thema" in plan["reply"]
    plan, _ = run(monkeypatch, "erstelle 1 karte zu Kreisen", [empty, {"cards": cards(7)}])
    assert count(plan) == [0, 1]


def test_words_the_learner_lists_stay_even_if_known(monkeypatch):
    listed = {"reply": "ok", "actions": [{"type": "add_vocabulary", "folderName": "Tiere", "vocabularyEntries": [{"term": "Hund", "translation": "dog"}, {"term": "Katze", "translation": "cat"}]}]}
    plan, _ = run(monkeypatch, "Füge diese 2 Vokabeln hinzu: Hund, Katze", [listed, {"vocabularyEntries": []}], vocabularyFolders=["Tiere"], knownVocabulary=["Hund → dog"])
    assert {e["term"] for e in plan["actions"][0]["vocabularyEntries"]} == {"Hund", "Katze"}


def test_cards_for_a_missing_deck_bring_the_deck_along(monkeypatch):
    plan, _ = run(monkeypatch, "Karten zu Rom", [{"reply": "ok", "actions": [{"type": "create_cards", "deckName": "Rom", "cards": cards(1)}]}])
    assert [a["type"] for a in plan["actions"]] == ["create_deck", "create_cards"]


def test_each_deck_gets_its_amount(monkeypatch):
    actions = [{"type": "create_deck_tree", "deckName": "Bio", "subdeckName": name, "cards": cards(start, start + 1)} for name, start in (("A", 0), ("B", 10))]
    plan, _ = run(monkeypatch, "Lege Bio mit zwei Unterdecks an, je 2 Karten", [{"reply": "ok", "actions": actions}])
    assert count(plan) == [2, 2]


def test_revision_adds_to_the_open_proposal(monkeypatch):
    old = {"reply": "", "actions": [{"type": "create_cards", "deckName": "Bio", "cards": cards(1, 2, 3)}]}
    plan, _ = run(monkeypatch, "noch 2 dazu", [{"cards": cards(4, 5)}], decks=["Bio"], revisePlan=json.dumps(old))
    assert count(plan) == [5] and plan["actions"][0]["cards"][:3] == cards(1, 2, 3)
    assert "2 Karten" in plan["reply"] and "5 Karten" in plan["reply"]
    plan, _ = run(monkeypatch, "nur 2 davon", [old], decks=["Bio"], revisePlan=json.dumps(old))
    assert count(plan) == [2]
    plan, prompts = run(monkeypatch, "lösche 2 Karten", [{"reply": "ok", "actions": [{"type": "create_cards", "deckName": "Bio", "cards": cards(1)}]}], decks=["Bio"], revisePlan=json.dumps(old))
    assert count(plan) == [1] and len(prompts) == 1


def test_a_number_limits_cards_from_a_document(monkeypatch):
    plan, _ = run(monkeypatch, "Mach 3 Karten aus der PDF ins Deck Bio", [{"cards": cards(*range(20))}], decks=["Bio"], documentText="Text")
    assert count(plan) == [3]


def test_without_examples_is_kept(monkeypatch):
    terms = [{"term": "Vertrag", "definition": "Einigung", "example": "Ein Kaufvertrag."}]
    plan, _ = run(monkeypatch, "Erstelle 1 Begriff im Fach Jura, ohne Beispiele", [{"reply": "ok", "actions": [{"type": "add_terms", "subjectName": "Jura", "termEntries": terms}]}])
    assert plan["actions"][0]["type"] == "create_term_subject"
    assert plan["actions"][0]["termEntries"][0]["example"] == ""


def test_a_revision_never_loses_parts_silently(monkeypatch):
    words = {"type": "create_vocabulary_folder", "folderName": "Bio", "vocabularyEntries": [{"term": "Zelle", "translation": "cell"}]}
    old = [{"type": "create_cards", "deckName": "Bio", "cards": cards(1, 2)}, words]
    # Das Modell lässt beim Umschreiben die Karten weg.
    plan, _ = run(monkeypatch, "mach die Beispiele einfacher", [{"reply": "ok", "actions": [words]}], decks=["Bio"], revisePlan=json.dumps(old))
    assert {a["type"] for a in plan["actions"]} == {"create_cards", "create_vocabulary_folder"}
    plan, _ = run(monkeypatch, "nur die Vokabeln", [{"reply": "ok", "actions": [words]}], decks=["Bio"], revisePlan=json.dumps(old))
    assert [a["type"] for a in plan["actions"]] == ["create_vocabulary_folder"]


def test_a_question_about_another_subject_is_not_a_repeat():
    known = plan_amounts.Known("cards", ["Wie lautet die Formel für den Flächeninhalt eines Dreiecks?"])
    assert "Wie lautet die Formel für den Flächeninhalt eines Kreises?" not in known
    assert "Wie lautet die Formel für den Flächeninhalt des Dreiecks?" in known


@pytest.mark.parametrize("message, names", [
    ("Lege ein Deck Geografie mit den Unterdecks Flüsse und Berge an, je 5 Karten", ["Flüsse", "Berge"]),
    ("Deck Bio mit Unterdecks: Zelle, Genetik und Evolution mit je 4 Karten", ["Zelle", "Genetik", "Evolution"]),
    ("Create a deck Math with the subdecks Algebra and Geometry, each with 3 cards", ["Algebra", "Geometry"]),
    ("Deck Chemie mit dem Unterdeck Säuren und 8 Karten", []),
    ("Leg im Deck Bio drei Unterdecks mit je 5 Karten an", []),
    ("Erstelle Unterdecks zu den wichtigsten Themen", []),
])
def test_named_subdecks(message, names):
    assert named_subdecks(message) == names


def test_a_forgotten_subdeck_is_added_and_filled(monkeypatch):
    first = {"type": "create_deck_tree", "deckName": "Geografie", "subdeckName": "Flüsse", "cards": cards(1, 2)}
    plan, prompts = run(monkeypatch, "Lege ein Deck Geografie mit den Unterdecks Flüsse und Berge an, je 2 Karten",
                        [{"reply": "ok", "actions": [first]}, {"cards": cards(3, 4)}])
    assert [(a["subdeckName"], len(a["cards"])) for a in plan["actions"]] == [("Flüsse", 2), ("Berge", 2)]
    assert len(prompts) == 2


def test_forgotten_subdeck_below_an_existing_deck_and_misread_sentences():
    plan = {"actions": [{"type": "create_subdeck", "parentDeck": "Bio", "deckName": "Zelle", "cards": []}]}
    add_missing_subdecks(plan, "Erstelle in Bio die Unterdecks Zelle und Genetik", ["Bio"])
    assert [(a["parentDeck"], a["deckName"]) for a in plan["actions"]] == [("Bio", "Zelle"), ("Bio", "Genetik")]
    plan = {"actions": [{"type": "create_subdeck", "parentDeck": "Bio", "deckName": "Zelle", "cards": []}]}
    add_missing_subdecks(plan, "Erstelle die Unterdecks Alpha und Beta", ["Bio"])
    assert len(plan["actions"]) == 1


def test_a_repeating_model_is_asked_again_unless_the_learner_listed_the_words(monkeypatch):
    def term(*names):
        return [{"term": name, "definition": f"Erklärung {name}", "example": ""} for name in names]
    answers = [{"reply": "ok", "actions": [{"type": "add_terms", "subjectName": "Bio", "termEntries": term("Mutation", "Gen")}]},
               {"termEntries": term("Mutation")}, {"termEntries": term("Allel")}]
    plan, _ = run(monkeypatch, "Erstelle 2 Begriffe zur Genetik", answers, termSubjects=["Bio (1)"], knownTerms=["Mutation"])
    assert [e["term"] for e in plan["actions"][0]["termEntries"]] == ["Gen", "Allel"]
    plan, _ = run(monkeypatch, "Erstelle 2 Begriffe: Mutation und Gen", answers, termSubjects=["Bio (1)"], knownTerms=["Mutation"])
    assert {e["term"] for e in plan["actions"][0]["termEntries"]} == {"Mutation", "Gen"}


@pytest.mark.parametrize("message, shortcut", [
    ("Erstelle im Deck Bio die Unterdecks Zelle, Genetik und Evolution mit je 4 Karten", False),
    ("Erstelle im Deck Bio das Unterdeck Zelle mit 5 Karten", False),
    ("Erstelle 5 Karten zur Osmose im Deck Bio", True),
])
def test_new_subdecks_never_end_up_as_cards_of_the_parent(message, shortcut):
    body = AgentPlanRequest(message=message, decks=["Bio"])
    direct = server.only_cards_requested(message) and server.detect_existing_deck_cards_request(message, body.decks)
    assert bool(direct) is shortcut


@pytest.mark.parametrize("names", [
    {"parentDeck": "Bio", "deckName": "Zelle"}, {"deckName": "Bio", "subdeckName": "Zelle"},
    {"parentDeck": "Bio", "subdeckName": "Zelle"}, {"parentDeck": "Bio", "deckName": "Bio", "subdeckName": "Zelle"}, {"deckName": "Bio › Zelle"},
])
def test_subdeck_names_are_understood_in_every_field(monkeypatch, names):
    plan, _ = run(monkeypatch, "Erstelle im Deck Bio das Unterdeck Zelle mit 2 Karten",
                  [{"reply": "ok", "actions": [{"type": "create_subdeck", "cards": cards(1, 2), **names}]}], decks=["Bio"])
    assert [(a["type"], a["parentDeck"], a["deckName"], len(a["cards"])) for a in plan["actions"]] == [("create_subdeck", "Bio", "Zelle", 2)]


def test_cards_for_an_unknown_subdeck_path_create_it_below_its_parent(monkeypatch):
    plan, _ = run(monkeypatch, "noch 2 ins Unterdeck Zelle", [{"reply": "ok", "actions": [{"type": "create_cards", "deckName": "Bio › Zelle", "cards": cards(1, 2)}]}], decks=["Bio"])
    assert [(a["type"], a["parentDeck"], a["deckName"]) for a in plan["actions"]] == [("create_subdeck", "Bio", "Zelle")]


def test_replacing_with_something_already_there_leaves_it_once(monkeypatch):
    def words(*names):
        return [{"type": "create_vocabulary_folder", "folderName": "Tiere", "vocabularyEntries": [{"term": n, "translation": n} for n in names]}]
    plan, _ = run(monkeypatch, "ersetze die zweite durch Wal", [{"reply": "ok", "actions": words("Hund", "Wal", "Wal")}], revisePlan=json.dumps(words("Hund", "Katze", "Wal")))
    assert [e["term"] for e in plan["actions"][0]["vocabularyEntries"]] == ["Hund", "Wal"]


def test_a_missing_parent_comes_from_the_message(monkeypatch):
    lost = [{"type": "create_subdeck", "deckName": "Zelle", "cards": cards(1, 2)}]
    plan, prompts = run(monkeypatch, "Erstelle im Deck Bio das Unterdeck Zelle mit 2 Karten", [{"reply": "ok", "actions": lost}], decks=["Bio", "Mathe"])
    assert [(a["parentDeck"], a["deckName"]) for a in plan["actions"]] == [("Bio", "Zelle")] and len(prompts) == 1


def test_an_empty_plan_for_a_counted_request_is_asked_again(monkeypatch):
    good = [{"type": "create_deck", "deckName": "Rom"}, {"type": "create_cards", "deckName": "Rom", "cards": cards(1, 2)}]
    plan, prompts = run(monkeypatch, "Erstelle 2 Karten zu Rom", [{"reply": "Ich schlage vor …", "actions": []}, {"reply": "ok", "actions": good}])
    assert count(plan) == [0, 2] or count(plan)[-1] == 2
    assert len(prompts) == 2
