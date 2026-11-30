"""Course name normalisation and grouping keys."""

import pytest

from app.courses import course_key, fold, normalize_course, search_text


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [
        ("CENG383", "CENG 383"),
        ("ceng 383", "CENG 383"),
        ("Ceng-383", "CENG 383"),
        ("  CENG   383  ", "CENG 383"),
        ("fiz101", "FİZ 101"),
        ("EE 201L", "EE 201L"),
        ("CENG383 - Veri Yapıları", "CENG 383 Veri Yapıları"),
        ("CENG 383: Data Structures", "CENG 383 Data Structures"),
        ("Matematik", "Matematik"),
        ("Fizik 1", "Fizik 1"),
        ("Diferansiyel  Denklemler", "Diferansiyel Denklemler"),
        ("ABC12345", "ABC12345"),  # too many digits: not a code, left as typed
    ],
)
def test_normalize_course(typed, canonical):
    assert normalize_course(typed) == canonical


def test_same_course_same_key():
    variants = ["CENG 383", "CENG383", "ceng383", "Ceng - 383", "CENG 383 Veri Yapıları"]
    assert {course_key(v) for v in variants} == {"ceng383"}
    # Dotted and dotless I typed by people with and without a Turkish keyboard.
    assert course_key("FİZ101") == course_key("FIZ 101") == course_key("fiz101")
    assert course_key("CENG 384") != course_key("CENG 383")
    assert course_key("Veri Yapıları") == course_key("veri  yapilari")


def test_search_text_contains_compact_code():
    text = search_text("Ödev", "CENG 383", None)
    assert "ceng383" in text and "ceng 383" in text and fold("ÖDEV") in text
