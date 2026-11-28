"""Download codes: generation and recognition. See MIMARI.md section 6."""

import re
import secrets

# Crockford Base32: digits and upper-case letters without I, L, O, U.
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_GROUP = 5

# No word boundaries on purpose: text extracted from a PDF may glue neighbours to a code.
CODE_PATTERN = re.compile(rf"DL-[{ALPHABET}]{{{_GROUP}}}-[{ALPHABET}]{{{_GROUP}}}")


def generate_code() -> str:
    """Return a new random code such as DL-7K3QX-9ZD2M (50 random bits).

    Uniqueness is enforced by the database; the caller retries on a collision.
    """
    chars = "".join(secrets.choice(ALPHABET) for _ in range(2 * _GROUP))
    return f"DL-{chars[:_GROUP]}-{chars[_GROUP:]}"


def is_valid_code(value: str) -> bool:
    return CODE_PATTERN.fullmatch(value) is not None


def find_codes(text: str) -> list[str]:
    """All distinct codes in `text`, in order of first appearance."""
    return list(dict.fromkeys(CODE_PATTERN.findall(text)))
