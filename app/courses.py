"""Course names: one canonical spelling and one grouping key.

People type the same course in many ways: "CENG383", "ceng 383", "Ceng-383",
"CENG 383 Veri Yapıları". All of them belong to one course, so the list groups
documents by `course_key`, and new uploads are saved in the canonical form
returned by `normalize_course` ("CENG 383").
"""

import re

# A course code: 2-6 letters, optional separator, 2-4 digits and an optional letter
# ("MAT101", "FİZ 102", "CENG-383", "EE 201L"). Anything after it is the course name.
_CODE_RE = re.compile(
    r"^(?P<prefix>[^\W\d_]{2,6})[\s\-_./]*(?P<number>\d{2,4}[^\W\d_]?)(?![^\W_])(?P<rest>.*)$"
)
# Separators between the code and a name: "CENG 383 - Veri Yapıları".
_LEADING_SEPARATORS = " -–—:|/"


def fold(text: str) -> str:
    """Case-insensitive key that treats I, İ, ı and i alike (SQLite cannot)."""
    return text.replace("İ", "i").casefold().replace("ı", "i")


def _turkish_upper(text: str) -> str:
    return text.replace("i", "İ").replace("ı", "I").upper()


def _split(text: str) -> tuple[str, str, str] | None:
    match = _CODE_RE.match(text)
    if match is None:
        return None
    rest = match["rest"].strip().lstrip(_LEADING_SEPARATORS).strip()
    return match["prefix"], match["number"], rest


def normalize_course(text: str) -> str:
    """Canonical spelling: single spaces, and a recognised code as "CENG 383"."""
    text = " ".join(text.split())
    parts = _split(text)
    if parts is None:
        return text
    prefix, number, rest = parts
    code = f"{_turkish_upper(prefix)} {_turkish_upper(number)}"
    return f"{code} {rest}" if rest else code


def course_key(text: str) -> str:
    """Grouping key. A course code alone decides it, so "CENG383" and
    "CENG 383 Veri Yapıları" are the same course; otherwise the whole folded name counts."""
    text = " ".join(text.split())
    parts = _split(text)
    source = parts[0] + parts[1] if parts else text
    return "".join(c for c in fold(source) if c.isalnum())[:100]


def search_text(title: str, course: str, description: str | None) -> str:
    """Folded text that the note search looks in (stored, so SQLite can filter it)."""
    return "\n".join(fold(part) for part in (title, course, course_key(course), description or ""))
