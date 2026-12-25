"""Prompt for multiple-choice quizzes built from the learner's own cards, vocabulary or terms."""

from .facts import brief_facts
from .guard import MATERIAL_IS_DATA
from .notation import FORMULA_RULES


def quiz(source: str, focus: str, title: str, count: int, material: str, language: str, source_language: str, target_language: str, distractors: str = "") -> str:
    if source == "vocabulary":
        gap_language = (
            f"Language rule for every gap question: the sentence AND all four options are in {target_language}, because each option must fit into "
            f"the sentence as it stands. Never offer {source_language} words as options of a gap question; {source_language} belongs only into 'context'."
        )
        if focus == "grammar":
            kind = (
                f"Every question tests grammar or correct usage in {target_language}, using the words below: a sentence in {target_language} "
                "with one gap (written as ___) and four forms that could fill it (tense, person, article, preposition, word order, plural, "
                "comparative …). Exactly one option is grammatically correct in that sentence. Put the meaning of the whole sentence in "
                f"{source_language} into 'context', so the learner knows what is meant; that meaning must make exactly one option correct. "
                "Write new sentences instead of copying the example sentences. " + gap_language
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
                f"with the meaning of the sentence in {source_language} in 'context'. " + gap_language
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
        "Each question is shown as a card, so split it into parts: "
        "'kind' is meaning (what a word means), gap (a sentence with one gap), term (term ↔ definition), fact (knowledge about the content), "
        "apply (a short scenario where the learner applies something) or calculate (a calculation). "
        "'instruction' is one short, unambiguous task line of at most twelve words that says exactly what to choose and, for words, in which "
        "direction (e.g. 'Was bedeutet das englische Wort?', 'Welche Form passt in die Lücke?', 'Welcher Begriff passt zur Beschreibung?'). "
        "Ask positively: never 'Which is NOT …', no double negatives, no trick questions. "
        "'focus' is only the item in the spotlight: the single word or term, the definition, the sentence with exactly one ___ for gap questions, "
        "a scenario of at most two short sentences, or a formula. Leave 'focus' empty for plain knowledge questions where the instruction already says everything; then the instruction must name the exact subject. "
        "Never leave 'focus' empty after a generic instruction such as 'Welche Aussage ist korrekt?', 'Welche Signalwörter passen?' or 'Wie lautet die Verneinung?': "
        "write 'Welche Signalwörter stehen im Simple Past?' instead. "
        "Never put the answer or a hint to it into instruction, focus or context. "
        "'context' is an optional short help line (for gap questions the meaning of the sentence); otherwise leave it empty. "
        "'question' is the whole question as one natural sentence (instruction and focus together), used when the parts cannot be shown. "
        "If a formula or definition is the answer, never show it in the focus: name what it is about instead. "
        "Wrong options are real, correctly spelled words of the quiz language that exist in the subject; never invent words or mix in words of another language. "
        "Rules for options: exactly four short options (at most about eight words) without letters or numbering in front; exactly one is correct, "
        "the three others are clearly wrong for someone who knows the material but would tempt someone who does not. All four options have a similar "
        "length, grammar and style, so the correct one does not stand out. For gap questions the options are only the words that fill the gap, in the same language as the sentence. "
        "Never use 'all of the above' or 'none of the above'. Every question must be answerable from the material alone. "
        "Every question stands on its own: name its subject explicitly (write 'Wo findet der Citratzyklus statt?', never 'der Prozess', 'er', 'sie' or 'dieser Stoff' "
        "without saying which), because the learner sees no card and no previous question. "
        "Exactly one option may be defensible: if a second option could also be argued as correct (for example a broader or overlapping place or term), "
        "replace it with a clearly wrong one. "
        "Do not give the answer away by wording: absolute words such as 'ausschließlich', 'nur', 'immer', 'nie', 'always', 'only', 'never' must not appear "
        "only in the wrong options; use them in no option or in the correct one as well. "
        "The explanation must agree with the material and with established facts; never state something stronger than the material (no 'ausschließlich' "
        "where the material says 'vor allem'). Write German with ß and umlauts, never 'ss' for ß. "
        + ("Write exactly one question for each numbered item below, in any order, and use every item exactly once. "
           if count >= _count_lines(material) else "Use each item at most once and cover as many different items as possible. ")
        + "In 'correct' give the index (0–3) of the right option. "
        "In 'explanation' say in one or two short sentences why the right option is right and, if helpful, why the most tempting wrong option is wrong; "
        "write it so it still makes sense after the options were shuffled (name the option, never 'A' or 'the second'). "
        "In 'source' give the number of the item the question is based on. "
        + (brief_facts() if source != "vocabulary" else "") + FORMULA_RULES + MATERIAL_IS_DATA +
        f"Write instructions, questions, options and explanations in {language}, except words and sentences that are being practised in another language (gap sentences and their options always stay in the practised language). "
        "Return only the required JSON.\nMaterial:\n" + material
        + ("\nMore entries from the same set, ONLY as material for plausible wrong options (never ask about them):\n" + distractors if distractors else "")
    )


def _count_lines(material: str) -> int:
    return sum(1 for line in material.splitlines() if line.strip())
