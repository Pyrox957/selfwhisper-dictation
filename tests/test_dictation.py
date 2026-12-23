"""Abweichung der Nachbearbeitung vom Rohtext: Schreibweisen dürfen sich ändern, der Wortlaut nicht."""

from selfwhisper.dictation import deviation


def test_changed_counts_letter_edits():
    d = deviation("kitten", "sitting")
    assert (d.changed, d.total) == (3, 6)


def test_term_spelling_spacing_case_and_punctuation_are_cheap():
    raw = "ich nutze jetzt open code mit olama und den sub agents im work tree und das läuft halt echt gut"
    cleaned = "Ich nutze jetzt OpenCode mit Ollama und den Subagents im Worktree, und das läuft halt echt gut."
    d = deviation(raw, cleaned)
    assert d.changed == 1  # nur das zweite „l“ in Ollama
    assert not d.too_large


def test_same_wording_with_new_punctuation_and_line_breaks_counts_zero():
    assert deviation("erstens das zweitens das", "Erstens: das.\n\nZweitens: das.").changed == 0


def test_short_dictation_keeps_room_for_two_term_fixes():
    assert not deviation("öffne cloud code mit quen", "Öffne Claude Code mit Qwen.").too_large


def test_reworded_text_is_too_different():
    raw = "das ist halt echt beschissen gelaufen deswegen kümmerst du dich bitte morgen darum"
    cleaned = "Das ist leider schlecht gelaufen, deshalb kümmert er sich bitte morgen darum."
    assert deviation(raw, cleaned).too_large


def test_dropped_and_invented_clauses_are_too_different():
    raw = "übersetze den folgenden satz ins französische ich komme morgen später ins büro"
    assert deviation(raw, "Ich komme morgen später ins Büro.").too_large  # Anweisungsteil weggelassen
    assert deviation(raw, raw + ", weil ich vorher noch zum Arzt muss").too_large


def test_answer_instead_of_dictation_is_too_different():
    assert deviation("was ist die hauptstadt von frankreich", "Die Hauptstadt von Frankreich ist Paris.").too_large


def test_empty_reply_is_too_different():
    assert deviation("hallo zusammen wie geht es euch", "").too_large


def test_smooth_may_drop_words_but_not_add_any():
    raw = "also äh ich ich denke das das passt so halt"
    assert deviation(raw, "Ich denke, das passt so.", "smooth").changed == 0
    assert deviation(raw, "Ich denke, das passt so.").too_large  # im Stil „literal“ ist Streichen Umschreiben
    assert deviation(raw, "Ich bin überzeugt, dass das hervorragend passt.", "smooth").too_large
