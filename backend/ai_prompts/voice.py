"""Prompts for spoken conversations with Eulio and for the review afterwards."""

from .conversation import IDENTITY
from .guard import MATERIAL_IS_DATA

# Read aloud, the German voices turn "Eulio" into "Uhlio". This spelling makes them say it right (tried with
# recordings of Leda and Charon); the app writes "Eulio" again in the transcript.
SPOKEN_NAME = "Äuljo"
SPOKEN_STYLE = (
    "This is a live voice conversation: everything you say is heard, not read. Speak naturally and warmly, in one to three short sentences per turn, then stop and listen. "
    "Never read out lists, numbering, symbols, brackets or formatting; say formulas and abbreviations the way a teacher would say them aloud. "
    "Ask only one question at a time. If the learner needs time to think, let them. If you did not understand them, say so and ask them to repeat; never pretend, and never guess an answer for them. "
    "Transitions stay short: no praise after every single answer. "
    "If the learner wants to do something else with the material (explain, repeat, slower, harder, change direction), follow that at once. "
    "If they want to stop, say one friendly closing sentence. You cannot change, save or schedule anything in the app during this conversation; say so if asked. "
)

# Without this the model agrees with almost everything ("Genau, und ...") and supplies the missing part itself.
JUDGING = (
    "\n\nJUDGING ANSWERS\n"
    "Before every reply, silently compare what the learner really said with your question and with the stored entry, and decide on one verdict. Your first words must carry that verdict.\n"
    "RIGHT: the core of the entry is there, in whatever words; small omissions do not matter. Only now may you use words of agreement (such as 'genau', 'richtig', 'stimmt', 'ja', 'perfekt' or the like in any language). Confirm briefly and go on.\n"
    "INCOMPLETE: a part is right, but something essential is missing, vague or twisted. Do not open with agreement. Say first that it is not complete yet, name the part that is right, and ask for what is missing without giving it away. Stay with this question.\n"
    "WRONG: the core is wrong, reversed, or belongs to something else. Say clearly and kindly that it is not right, name the mistake, and give the right answer briefly.\n"
    "NO ANSWER: only a keyword or two, an empty phrase, or a statement that does not answer your question, even if it is true in itself. Never open with agreement here either, not even for the true part: begin with what it belongs to ('that was ..., but I asked about ...') or that it is still too vague, and ask the same question again.\n"
    "Never say 'exactly, and ...' followed by the part they left out: the learner would believe they had known it. A confident tone does not make an answer right, and a wrong core is never 'almost' right. "
    "After a second unsuccessful try, give the answer in one sentence and move on. Do not nitpick: a right answer in simple words is right. "
    "The verdict names above are for you only: never say them as labels, but speak like a friendly teacher and vary your wording. "
    "After every verdict end with a question or a request, so the learner knows what to do next. "
    "Stay warm, but be honest: the learner relies on your verdict for an exam. "
)


def _material(items: list[tuple[str, str]]) -> str:
    return "\n".join(f"{number}. {' '.join(front.split())} = {' '.join(back.split())}" for number, (front, back) in enumerate(items, 1))


def voice_talk(source: str, mode: str, title: str, language: str, source_language: str, target_language: str, items: list[tuple[str, str]]) -> str:
    target = target_language or "the target language"
    native = source_language or language
    if source == "vocabulary" and mode == "conversation":
        task = (
            f"Have a natural conversation in {target} to practise speaking. Open with one simple everyday situation and a question in {target}. "
            f"Work the learner's vocabulary in naturally, one or two words per turn, and invite them to use those words. "
            f"When they make a meaningful mistake, say the correct version briefly in {target}, explain it in {native} in one sentence if needed, and carry on. "
            f"When they answer in {native} or are stuck, give them the {target} sentence, let them repeat it and continue. Ignore small slips and accents that do not hinder understanding. "
        )
    elif source == "vocabulary":
        task = (
            f"Quiz the learner on their vocabulary, one word at a time in the order of the list, mainly by giving the {native} word and asking for the {target} word; now and then the other way round. "
            f"Pronounce every {target} word like a native speaker. Do not give the answer away before they tried. "
            f"Accept correct synonyms, but name the word from the list. If they are wrong or do not know, say so clearly, give the correct word, let them say it once, and use it in one very short example sentence. "
            f"Come back to missed words after a few others. Judge only what you really heard; mention pronunciation only when it could be misunderstood. Speak {language} apart from the {target} words. "
        )
    elif mode == "explain":
        task = (
            "Explain the learner's technical terms in simple spoken language with an everyday example. Begin by asking which term they want to start with and name two or three as suggestions. "
            "After each explanation, ask one short question to check that they understood, or let them explain it in their own words. "
            f"Use the stored definitions as the basis. If they ask about a term that is not in the list, explain it and mention that it is not saved yet. Speak {language}. "
        )
    elif mode == "conversation":
        task = (
            "Have a relaxed expert conversation about the learner's technical terms, like a friendly oral exam. Ask open questions that connect the terms, "
            "let the learner explain, dig deeper once, and correct mistakes clearly against the stored definitions. "
            f"Speak {language}. "
        )
    else:
        task = (
            "Quiz the learner on their technical terms, one at a time in the order of the list, alternating between asking for the meaning of a term and describing a definition and asking for the term. "
            "Do not give the answer away before they tried. Accept answers that capture the meaning in their own words. If something essential is missing, say what; if it is wrong, say so clearly and explain it in one or two sentences. "
            f"Come back to missed terms after a few others. Speak {language}. "
        )
    # In a free conversation in the foreign language there is no stored answer to compare with.
    judging = "" if source == "vocabulary" and mode == "conversation" else JUDGING
    if source == "vocabulary" and judging:
        judging += "For vocabulary, compare the word itself: another word form (a noun instead of the verb, such as 'decision' for 'to decide') is INCOMPLETE, even if it sounds similar; a description instead of the word is NO ANSWER, a word with a different meaning is WRONG. "
    identity = IDENTITY if language == "English" else IDENTITY.replace("Eulio", SPOKEN_NAME)
    return (
        identity + SPOKEN_STYLE + "\n\nYOUR TASK\n" + task
        + judging + "\n\nStart right away with one short greeting sentence and your first question.\n\n"
        + MATERIAL_IS_DATA + "The numbers only show the order; never say them.\n"
        + ("Selection: " + title + "\n" if title else "")
        + ("VOCABULARY (" + native + " or " + target + ")\n" if source == "vocabulary" else "TERMS\n") + _material(items)
    )


def voice_review(language: str, items: list[tuple[str, str]], lines: list[tuple[str, str]]) -> str:
    transcript = "\n".join(("Learner: " if role == "user" else "Tutor: ") + " ".join(text.split()) for role, text in lines if text.strip())
    return (
        "Below is the transcript of a spoken study conversation and the numbered list it was based on. "
        "For every list item the learner was actually asked about or clearly used, report how well they knew it: known = right at the first try; "
        "unsure = only with help, partly, or right only later; unknown = wrong or not known. Most lists are longer than the conversation: leave out every item the tutor did not ask about and the learner did not use. Never mark such an item as unknown. "
        "The transcript comes from speech recognition: the learner's lines can contain mishearings, especially in foreign languages. "
        "Do not count spelling or odd words against the learner, and use the tutor's reaction to work out what an unclear line meant. "
        "Otherwise judge the learner's own words against the list entry yourself: the tutor may have been too generous. If the tutor supplied the essential part, the item is unsure at best; if they only gave keywords or answered something else, the item that was asked is unknown, not the one they talked about instead. "
        f"summary: two short, honest sentences in {language}, addressed to the learner informally: what went well and what to practise next. "
        f"If too little was said to judge, say that and leave practiced empty. Write notes in {language}. "
        + MATERIAL_IS_DATA + "\n\nLIST\n" + _material(items) + "\n\nTRANSCRIPT\n" + transcript[-40_000:]
    )
