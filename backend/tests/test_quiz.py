import random

import quiz


def question(text, options, correct, source=0):
    return {"question": text, "options": options, "correct": correct, "explanation": "weil", "source": source}


def test_clean_keeps_only_well_formed_questions_and_moves_the_answer():
    raw = [
        question("She ___ to school.", ["goes", "go", "going", "gone"], 0),
        question("Too few options", ["a", "b", "c"], 0),
        question("Duplicate options", ["a", "A ", "b", "c"], 1),
        question("Bad index", ["a", "b", "c", "d"], 4),
        question("Escape hatch", ["a", "b", "c", "None of the above"], 0),
        question("she ___ to school", ["x", "y", "z", "w"], 1),  # same question again
        question("Unknown source", ["a", "b", "c", "d"], 2, source=99),
        "not an object",
    ]
    result = quiz.clean(raw, 10, item_count=5, rng=random.Random(1))
    assert [q["question"] for q in result] == ["She ___ to school.", "Unknown source"]
    first = result[0]
    assert first["options"][first["correct"]] == "goes" and sorted(first["options"]) == ["go", "goes", "going", "gone"]
    assert result[1]["source"] is None and result[1]["options"][result[1]["correct"]] == "c"


def test_the_right_answer_lands_in_every_position():
    raw = [question(f"Q{i}", ["right", "w1", "w2", "w3"], 0) for i in range(40)]
    positions = {q["correct"] for q in quiz.clean(raw, 40, 1, rng=random.Random(3))}
    assert positions == {0, 1, 2, 3}


def test_large_sets_keep_the_weak_items_sent_first():
    items = [{"front": f"w{i}", "back": f"t{i}"} for i in range(300)]
    picked = quiz.pick_items(items, rng=random.Random(2))
    indices = [index for index, _ in picked]
    assert len(picked) == quiz.MAX_ITEMS_IN_PROMPT and indices[: quiz.MAX_ITEMS_IN_PROMPT // 2] == list(range(quiz.MAX_ITEMS_IN_PROMPT // 2))
    assert "0. w0 — t0" in quiz.material(picked)
