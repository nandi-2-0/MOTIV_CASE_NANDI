"""Local detection of explicitly supplied identity and address fields."""

import re

from .security import security_text


_NAME = re.compile(
    r"\b(?:ф\.?\s*и\.?\s*о\.?|(?:мо[её]\s+)?(?:полное\s+имя|имя|отчество)|(?:моя\s+)?фамилия)"
    r"(?:\s+(?:абонента|клиента))?\s*[-:=–—]\s*[а-яёa-z][а-яёa-z'-]+"
    r"|\bменя\s+зовут\s+(?:(?-i:[А-ЯЁA-Z])[а-яёa-z'-]+|"
    r"[а-яёa-z][а-яёa-z'-]{2,}[ \t]+[а-яёa-z][а-яёa-z'-]{2,})",
    re.IGNORECASE,
)
_ADDRESS = re.compile(
    r"(?:(?:^|\n)[ \t]*(?:домашний\s+)?адрес"
    r"|\b(?:мой\s+(?:домашний\s+)?адрес|адрес\s+(?:проживания|регистрации|прописки)))"
    r"\s*[-:=–—]\s*[а-яёa-z0-9]"
    r"|\b(?:живу|проживаю|прописан[а]?)\s+(?:по\s+адресу|на\s+улице)\s*[-:=–—]?\s*[а-яёa-z0-9]",
    re.IGNORECASE,
)


def explicit_personal_data(text: str) -> bool:
    """Detect common labeled disclosures without treating free prose as identified data."""
    normalized = security_text(text)
    return bool(_NAME.search(normalized) or _ADDRESS.search(normalized))
