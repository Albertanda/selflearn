from pathlib import Path
import runpy

score = runpy.run_path(str(Path(__file__).with_name("score.py")))


def test_scientific_sign_case_and_scale_survive_normalization():
    check = score["exact_fact"]
    assert check("20 mL", "20mL")
    for wrong in ("-20mL", "−20mL", "120mL", "20ml"):
        assert not check("20 mL", wrong)
    assert not check("≤ 0.25", "≤0.255")
    assert not score["facts_supported"]("chemistry-2", ["central C = O"], "central c = o")[0]


def test_code_indent_and_case_are_required():
    read = score["facts_supported"]
    assert read("computing-1", [], "if attempts >= 3:\n    return WAIT") == [True, True]
    assert read("computing-1", [], "if attempts >= 3:\nreturn WAIT") == [True, False]
    assert read("computing-1", [], "if attempts >= 3:\n    return wait") == [True, False]
