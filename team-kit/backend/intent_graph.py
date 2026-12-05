"""Local concept graph for short, unambiguous subscriber requests.

Edges map spoken variants to concepts and concepts to an existing executor.
No subscriber facts or prepared billing answers are stored in the graph.
"""
import re
from difflib import get_close_matches


ALIASES = {
    "internet": ("интернет", "инет", "инэт", "инт"),
    "unavailable": ("работает", "работать", "робит", "роб", "работ", "ловит", "грузит", "грузится"),
    "negative": ("не", "нет", "перестал", "перестало"),
    "balance": ("баланс", "балансик"),
    "remaining": ("остаток", "остатки", "осталось", "сколько"),
    "money": ("деньги", "денег", "рубли", "рублей"),
    "data": ("гиги", "гигов", "гигабайты", "трафик", "гб"),
    "minutes": ("минуты", "минут", "минуток"),
}
ROUTES = (
    (frozenset({"internet", "negative", "unavailable"}), "diagnose"),
    (frozenset({"internet", "negative"}), "diagnose"),
    (frozenset({"balance"}), "balance"),
    (frozenset({"remaining", "money"}), "balance"),
    (frozenset({"remaining", "data"}), "packs"),
    (frozenset({"remaining", "minutes"}), "packs"),
)
FILLER = frozenset("у меня мой мне пожалуйста плиз подскажи скажи покажи проверь почему вообще совсем а еще и сейчас".split())
TOKEN_CONCEPT = {alias: concept for concept, aliases in ALIASES.items() for alias in aliases}


def retrieve_intent(message):
    tokens = re.findall(r"[а-яa-z]+", message.casefold().replace("ё", "е"))
    if not tokens or len(tokens) > 12:
        return None
    concepts = set()
    for token in tokens:
        if token in FILLER:
            continue
        concept = TOKEN_CONCEPT.get(token)
        if concept is None and len(token) >= 5:
            candidates = get_close_matches(token, TOKEN_CONCEPT, n=2, cutoff=0.86)
            resolved = {TOKEN_CONCEPT[candidate] for candidate in candidates}
            if len(resolved) == 1:
                concept = resolved.pop()
        if concept is None:
            return None
        concepts.add(concept)
    if "negative" in concepts and "internet" not in concepts:
        return None
    matches = {intent for required, intent in ROUTES if required <= concepts}
    if matches == {"diagnose"} and concepts <= {"internet", "negative", "unavailable"}:
        return "diagnose"
    if matches == {"balance"} and concepts <= {"balance", "remaining", "money"}:
        return "balance"
    if matches == {"packs"} and concepts <= {"remaining", "data", "minutes"}:
        return "packs"
    return None
