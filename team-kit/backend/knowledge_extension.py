"""Локальный GraphRAG по справке с публичного сайта МОТИВ."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


SITE_DATA = Path(__file__).with_name("data") / "motiv_site_kb.jsonl"
SVERDLOVSK = "свердловская область"
STOP = frozenset(
    "как какой какая какие что где почему сколько когда для если это мне мой у на в по и или "
    "за с из не может можно нужно хочу помогите узнайте мотив услуга услуги телефон".split()
)
SENSITIVE_EXCERPT = re.compile(
    r"₽|\bруб\w*\b|\bцен[ауы]\b|стоимост|абонентск\w*\s+плат|\bтариф\w*\b|"
    r"\bоплат\w*\b|(?:\*|#)\d[\d*#]+|\bussd\b|\bсмс[- ]?код\w*|\bпарол\w*",
    re.I,
)

# Названия сущностей и их варианты в речи абонентов.
ENTITY_PATTERNS = {
    "roaming": r"\bроуминг\w*",
    "mobile_internet": r"\b(?:интернет\w*|apn)\b",
    "tethering": (
        r"режим\w* модем\w*|в качестве модем\w*|"
        r"разда\w*\s+(?:(?:мобильн\w*|сотов\w*)\s+)?(?:интернет\w*|вай[ -]?фай|wi[ -]?fi)"
        r"|точк\w* доступа\s+(?:wi[ -]?fi|для\s+(?:друг\w*|ноутбук\w*|планшет\w*))"
    ),
    "lte": r"\b(?:lte|4g)\b",
    "modem": r"\b(?:модем\w*|роутер\w*)",
    "sim": r"\b(?:sim|сим)[ -]?(?:карт\w*)?\b",
    "account": r"личн\w+ кабинет\w*|\bлисса\b",
    "registration": r"\b(?:зарегистр\w*|регистраци\w*|созда\w*\s+(?:аккаунт\w*|учетн\w+\s+запис\w*))",
    "sign_in": r"\b(?:войти|вход\w*|авторизаци\w*)",
    "porting": r"перенос\w* номер\w*|со своим номером|\b(?:mnp|мпр)\b",
    "allowlist": r"бел\w+ спис\w*",
}

# Соседство по предметной области. Соседи расширяют контекст только
# при наличии второй сущности в запросе.
RELATIONS = (
    ("tethering", "mobile_internet"),
    ("roaming", "mobile_internet"),
    ("roaming", "sim"),
    ("lte", "mobile_internet"),
    ("modem", "mobile_internet"),
    ("account", "registration"),
    ("account", "sign_in"),
    ("porting", "sim"),
    ("allowlist", "mobile_internet"),
)
ENTITY_PATTERNS = {name: re.compile(pattern) for name, pattern in ENTITY_PATTERNS.items()}
SPECIFIC = frozenset({"tethering", "allowlist", "porting"})

# Справка производителей описывает настройки устройства. Условия тарифа
# и доступность раздачи на конкретном номере проверяются отдельно.
TETHERING_GUIDE = (
    "Для раздачи мобильного интернета включите мобильные данные на телефоне.\n\n"
    "На Android откройте быстрые настройки, включите точку доступа Wi-Fi и проверьте "
    "имя сети и пароль. [Справка Android](https://support.google.com/android/answer/9059108?hl=ru-RU)\n\n"
    "На iPhone откройте «Настройки» → «Режим модема» и разрешите подключение другим устройствам. "
    "[Справка Apple](https://support.apple.com/ru-ru/111785)\n\n"
    "На втором устройстве выберите сеть телефона в списке Wi-Fi и введите пароль точки доступа."
)


def entities(text):
    normalized = text.casefold().replace("ё", "е")
    return frozenset(name for name, pattern in ENTITY_PATTERNS.items() if pattern.search(normalized))


def words(text):
    terms = re.findall(r"[a-zа-я0-9]+", text.casefold().replace("ё", "е"))
    return frozenset(term[:5] if term.isalpha() else term
                     for term in terms if (len(term) >= 3 or term in {"2g", "3g", "4g", "5g"})
                     and term not in STOP)


def trusted_url(value):
    url = urlsplit(value)
    return (url.scheme == "https" and url.netloc == "motivtelecom.ru"
            and url.path.startswith("/sverdlovsk_oblast/") and not url.query
            and not any(ch in value for ch in "()\t\r\n <>"))


@dataclass(frozen=True)
class Article:
    id: str
    title: str
    section: str
    text: str
    url: str
    title_words: frozenset[str]
    body_words: frozenset[str]

    def result(self, score):
        # Цены, учётные данные и команды остаются на странице источника.
        excerpt = self.text.strip()
        if SENSITIVE_EXCERPT.search(excerpt) or len(excerpt) > 800:
            excerpt = ""
        return {
            "article_id": self.id, "title": self.title, "section": self.section,
            "text": excerpt, "url": self.url, "score": score,
            "source": "website", "review_required": True,
        }


class KnowledgeExtension:
    def __init__(self, path=SITE_DATA):
        raw = Path(path).read_text(encoding="utf-8").splitlines()
        self.articles = {}
        self.article_entities = {}
        self.entity_articles = defaultdict(set)
        self.term_articles = defaultdict(set)
        self.neighbors = defaultdict(set)
        for left, right in RELATIONS:
            self.neighbors[left].add(right)
            self.neighbors[right].add(left)
        seen = set()
        for line in raw:
            row = json.loads(line)
            url, text = row["source_url"], row["text"]
            if row["region"] != "sverdlovsk_oblast" or not trusted_url(url) or not text.strip():
                continue
            key = (url, " ".join(text.split()).casefold())
            if key in seen:
                continue
            seen.add(key)
            article = Article(row["id"], row["title"], row["section"], text, url,
                              words(row["title"]), words(text))
            self.articles[article.id] = article
            anchors = entities(article.title)
            if article.section == "services":
                # Коммерческое название услуги не равно инструкции по настройке.
                anchors = anchors - {"tethering"}
            self.article_entities[article.id] = anchors
            for entity in anchors:
                self.entity_articles[entity].add(article.id)
            for term in article.title_words:
                self.term_articles[term].add(article.id)

    def search(self, query, region, *, precise=False, upstream=()):
        if region != SVERDLOVSK:
            return None
        terms = words(query)
        if not terms:
            return None
        anchors = entities(query)
        product_codes = {term for term in terms if not term.isalpha() and not term.isdecimal() and term != "4g"}
        upstream_titles = {words(item["title"]) for item in upstream if isinstance(item.get("title"), str)}
        upstream_text = {" ".join(item["text"].split()).casefold() for item in upstream
                         if isinstance(item.get("text"), str)}
        seeded_ids = set().union(*(self.entity_articles.get(entity, ()) for entity in anchors))
        lexical_ids = set().union(*(self.term_articles.get(term, ()) for term in terms))
        choices = []
        for article_id in seeded_ids | lexical_ids:
            article = self.articles[article_id]
            matched = terms & article.title_words
            matched_entities = anchors & self.article_entities[article_id]
            if not product_codes.issubset(matched):
                continue
            if article.title_words in upstream_titles or " ".join(article.text.split()).casefold() in upstream_text:
                continue
            coverage = len(matched) / len(terms)
            lexical = bool(matched) and coverage >= 0.5 and (not precise or len(matched) >= 2)
            semantic = bool(matched_entities & SPECIFIC) or len(matched_entities) >= 2
            if not (lexical or semantic):
                continue
            score = (4 * len(matched) + coverage + len(terms & article.body_words) / len(terms)
                     + 3 * len(matched_entities) + 6 * len(matched_entities & SPECIFIC))
            choices.append((score, article))
        if not choices:
            return None
        score, article = max(choices, key=lambda match: (match[0], match[1].id))
        result = article.result(score)
        if not product_codes:
            related = self.related_sources(article, anchors, upstream_titles, upstream_text)
            if related:
                result["related"] = related
        return result

    def related_sources(self, article, anchors, upstream_titles, upstream_text):
        primary = self.article_entities[article.id]
        uncovered = anchors - primary
        if not primary or not uncovered:
            return []
        neighbors = set().union(*(self.neighbors.get(entity, ()) for entity in primary))
        # Статья может связать два понятия из запроса через общую сущность.
        candidates = set().union(*(self.entity_articles.get(entity, ()) for entity in uncovered))
        related = []
        for article_id in candidates:
            concepts = self.article_entities[article_id]
            if not (concepts & neighbors or concepts & primary):
                continue
            candidate = self.articles[article_id]
            if candidate.title_words in upstream_titles or candidate.title_words == article.title_words:
                continue
            if " ".join(candidate.text.split()).casefold() in upstream_text:
                continue
            score = 2 * len(concepts & uncovered) + len(concepts & (neighbors | primary))
            related.append((score, candidate))
        if not related:
            return []
        score, candidate = max(related, key=lambda match: (match[0], match[1].id))
        return [candidate.result(score)]
