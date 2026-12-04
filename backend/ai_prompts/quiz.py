"""Prompt for multiple-choice quizzes built from the learner's own cards, vocabulary or terms."""


def quiz(source: str, focus: str, title: str, count: int, material: str, language: str, source_language: str, target_language: str, distractors: str = "") -> str:
    if source == "vocabulary":
        if focus == "grammar":
            kind = (
                f"Every question tests grammar or correct usage in {target_language}, using the words below: a sentence in {target_language} "
                "with one gap (written as ___) and four forms that could fill it (tense, person, article, preposition, word order, plural, "
                "comparative …). Exactly one option is grammatically correct in that sentence. Give the meaning of the sentence in "
                f"{source_language} in brackets after it, so the learner knows what is meant; that meaning must make exactly one option correct. "
                "Write new sentences instead of copying the example sentences."
            )
        elif focus == "meaning":
            kind = (
                f"Every question asks for the meaning of one word: either '{source_language} → {target_language}' or the reverse, mixed. "
                "Wrong options are other real words, ideally from the same list or the same word family, so the choice is not obvious."
            )
        else:
            kind = (
                "Mix both kinds: about half the questions ask for the meaning of a word (wrong options are other real words, ideally from the list), "
                f"the other half test grammar in {target_language}: a sentence with one gap (___) and four forms that could fill it, "
                f"with the meaning in {source_language} in brackets."
            )
        subject = f'the vocabulary folder "{title}" ({source_language} → {target_language})'
    elif source == "terms":
        kind = (
            "Ask what a term means, which term fits a description, or apply a term to a short example. "
            "Wrong options are other terms or definitions from the list, or common misconceptions about them."
        )
        subject = f'the glossary subject "{title}"'
    else:
        kind = (
            "Ask about the content of the cards: facts, cause and effect, applications, or which statement is correct. "
            "Wrong options are plausible: common mistakes, mixed-up neighbouring facts, or answers that belong to another card."
        )
        subject = f'the flashcard deck "{title}"'
    return (
        f"Write a multiple-choice quiz with exactly {count} questions from {subject}. {kind} "
        "Rules: every question has exactly four short options; exactly one is correct, the three others are clearly wrong for someone "
        "who knows the material but would tempt someone who does not. All four options have a similar length and style, so the correct one "
        "does not stand out. Never use 'all of the above' or 'none of the above'. Every question must be answerable from the material alone. "
        + ("Write exactly one question for each numbered item below, in any order, and use every item exactly once. "
           if count >= _count_lines(material) else "Use each item at most once and cover as many different items as possible. ")
        + "In 'correct' give the index (0–3) of the right option. "
        "In 'explanation' explain in one or two short sentences why it is right (and, if helpful, why the most tempting wrong option is wrong). "
        "In 'source' give the number of the item the question is based on. "
        f"Write questions, options and explanations in {language}, except words and sentences that are being practised in another language. "
        "Return only the required JSON.\nMaterial:\n" + material
        + ("\nMore entries from the same set, ONLY as material for plausible wrong options (never ask about them):\n" + distractors if distractors else "")
    )


def _count_lines(material: str) -> int:
    return sum(1 for line in material.splitlines() if line.strip())
