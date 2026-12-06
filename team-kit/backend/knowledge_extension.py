"""Локальный GraphRAG по справке с публичного сайта МОТИВ."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .chat_diagnostics import record
from .security import contains_secret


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

KB_TOPICS = {
    "tethering": ("режим модема", "Как я могу настроить телефон в качестве модема?"),
    "rollover": ("перенос остатков", "Услуга « Перенос остатков »"),
    "international_call": ("доступ к международной связи", "Услуга « Доступ к международной связи »"),
    "roaming_call": ("что такое роуминг", "Что такое Роуминг?"),
}
_PHONE = r"(?:телефон\w*|смартфон\w*|мобильник\w*|мобил(?:а|ы|е|у|ой)|айфон\w*|iphone)"
_CLIENT = r"(?:ноут\w*|лэптоп\w*|компьютер\w*|комп(?:а|е|у|ом|ы)?|планшет\w*|пк)"
_PHONE_SOURCE = re.compile(rf"\b(?:с|со|от|через)\s+(?:(?:сво\w*|мо\w*)\s+)?{_PHONE}\b")
_REVERSE_TETHER = re.compile(rf"\b(?:с|со|от|через)\s+{_CLIENT}\b[^.!?]{{0,55}}\b(?:на|для)\s+{_PHONE}\b")
_NETWORK = re.compile(r"\b(?:интернет\w*|инет\w*|сет[ьи]|вай[ -]?фа[йяюе]|wi[ -]?fi|точк\w* доступа)\b")
_WEB_ACCESS = re.compile(r"\b(?:открыва\w*|открыть|заход\w*|зайти|груз\w*)\b[^.!?]{0,20}\bсайт\w*\b")
_FILE_TRANSFER = re.compile(r"\b(?:фото\w*|файл\w*|видео\w*|снимк\w*)\b")
_PACK = re.compile(r"(?<!\w)(?:гиг\w*|гб|gb|трафик\w*|минут\w*|смс|sms)\b")
_UNUSED = re.compile(r"\b(?:остат\w*|остал\w*|оставш\w*|неиспольз\w*|не\s+(?:потрат|израсход|использ)\w*)\b")
_CYCLE = re.compile(r"\b(?:следующ\w*|нов\w*|конц\w*)\s+(?:(?:расчетн\w*|оплатн\w*)\s+)?(?:месяц\w*|период\w*)\b")
_CARRY = re.compile(r"\b(?:перен[ео]\w*|перейд\w*|переки\w*|сгор\w*|пропад\w*|сохран\w*|обнул\w*)\b")
_ROLLOVER_TITLE = re.compile(r"\bперенос\w*\s+остат\w*\b")
_OTHER_TRANSFER = re.compile(
    r"\b(?:подел(?:ить|юсь|иться)\w*|подар\w*|другу|другому|между\s+номерами)\b"
    r"|\bна\s+(?:(?:свой|свою)\s+)?(?:друг\w*|втор\w*|еще\s+один)\s+(?:номер\w*|сим\w*|sim)\b"
    r"|\b(?:смен\w*|меня\w*|поменя\w*|перехо\w*|перей(?:ти|ду|дем))[^.!?]{0,20}\bтариф\w*\b"
)
_CALL = re.compile(r"\b(?:звон\w*|позвон\w*|поговор\w*|вызов\w*|набира\w*)\b")
_AT_HOME = re.compile(r"\b(?:из\s+россии|в\s+россии|из\s+рф|в\s+рф)\b")
_FROM_RUSSIA = re.compile(
    r"\b(?:из\s+(?:россии|рф)|(?:я|мы|нахожусь|находимся)\s+(?:сейчас\s+)?в\s+(?:россии|рф))\b"
)
_FOREIGN_DESTINATION = re.compile(r"\b(?:за\s+(?:границ\w*|рубеж\w*)|в\s+другую\s+страну|иностранн\w*\s+номер\w*)\b")
_DOMESTIC_NUMBER = re.compile(
    r"\b(?:на|по)\s+(?:(?:его|ее|их|свой)\s+)?"
    r"(?:российск\w*\s+номер\w*|номер\w*\s+(?:мотив|российск\w*\s+оператор\w*))\b"
)
_ABROAD = re.compile(
    r"\b(?:из-за\s+границы|из\s+другой\s+страны|в\s+международн\w*\s+роуминг\w*"
    r"|(?:в|во\s+время)\s+поездк\w*\s+за\s+границ\w*)\b"
    r"|\b(?:я|мы|нахож\w*|буду|будем)\s+(?:сейчас\s+)?(?:за\s+границей|за\s+рубежом|в\s+другой\s+стране"
    r"|в\s+зарубежн\w*\s+поездк\w*)\b"
)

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
_TOPIC_GUIDES = {
    "rollover": (
        "По справке МОТИВ в Свердловской области неиспользованные минуты, интернет и SMS могут перейти "
        "на следующий расчётный период при своевременном списании абонплаты. Это зависит от тарифа и опций. "
        "На совместимых тарифах отдельной платы за перенос нет. "
        "Переносится не больше объёма основного пакета. Уже перенесённые остатки при очередном списании сгорают. "
        "Например, для «Своего тарифа» с опцией безлимитного интернета остаток интернет-пакета не переносится. "
        "По статье нельзя подтвердить перенос именно на вашем номере."
    ),
    "international_call": (
        "Звонок из России на зарубежный номер относится к международной связи. "
        "Стоимость этого звонка по найденной статье подтвердить нельзя. "
        "Для проверки понадобятся страна назначения и ваш тариф."
    ),
    "roaming_call": (
        "Если вы звоните из-за границы с SIM-карты МОТИВ, действуют условия роуминга. "
        "Стоимость этого звонка по найденной статье подтвердить нельзя. "
        "Для проверки понадобятся страна пребывания, направление звонка и ваш тариф."
    ),
}


def entities(text):
    normalized = text.casefold().replace("ё", "е")
    return frozenset(name for name, pattern in ENTITY_PATTERNS.items() if pattern.search(normalized))


def words(text):
    terms = re.findall(r"[a-zа-я0-9]+", text.casefold().replace("ё", "е"))
    return frozenset(term[:5] if term.isalpha() else term
                     for term in terms if (len(term) >= 3 or term in {"2g", "3g", "4g", "5g"})
                     and term not in STOP)


def kb_title(text):
    return tuple(re.findall(r"[a-zа-я0-9]+", text.casefold().replace("ё", "е")))


def different_transfer_requested(query):
    text = query.casefold().replace("ё", "е")
    has_leftovers = _ROLLOVER_TITLE.search(text) or (
        _PACK.search(text) and (_UNUSED.search(text) or _CARRY.search(text))
    )
    return bool(_OTHER_TRANSFER.search(text) and has_leftovers)


def kb_topic(query):
    """Find a specific topic using the meaning of the whole request."""
    text = query.casefold().replace("ё", "е")
    if _CALL.search(text):
        if _FROM_RUSSIA.search(text) and _DOMESTIC_NUMBER.search(text):
            return None
        if _ABROAD.search(text) and not _FROM_RUSSIA.search(text):
            return "roaming_call"
        if _AT_HOME.search(text) and _FOREIGN_DESTINATION.search(text) and not _DOMESTIC_NUMBER.search(text):
            return "international_call"
    if not _REVERSE_TETHER.search(text) and (
        "tethering" in entities(text)
        or (
            (_NETWORK.search(text) or _WEB_ACCESS.search(text))
            and _PHONE_SOURCE.search(text) and re.search(rf"\b{_CLIENT}\b", text)
            and not _FILE_TRANSFER.search(text)
        )
    ):
        return "tethering"
    if not different_transfer_requested(text) and (
        _ROLLOVER_TITLE.search(text)
        or (_PACK.search(text) and (
            (_UNUSED.search(text) and (_CYCLE.search(text) or _CARRY.search(text)))
            or (_CYCLE.search(text) and _CARRY.search(text))
        ))
    ):
        return "rollover"
    return None


def reverse_tethering_requested(query):
    return bool(_REVERSE_TETHER.search(query.casefold().replace("ё", "е")))


def tethering_answer(query):
    if re.search(r"\b(?:сколько|цен\w*|стоим\w*|стоит|платн\w*|доступн\w*|огранич\w*)\b", query.casefold()):
        return TETHERING_GUIDE + "\n\nПо этой справке нельзя подтвердить стоимость или доступность раздачи на вашем тарифе."
    return TETHERING_GUIDE


def verified_topic_answer(topic, article):
    guide = _TOPIC_GUIDES.get(topic)
    if guide:
        return guide + source_link(article)
    return None


def source_link(article):
    return f"\n\n[Источник: сайт МОТИВ]({article['url']})"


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

    def result(self, score, terms=()):
        # Цены, учётные данные и команды остаются на странице источника.
        excerpt = self.text.strip()
        if SENSITIVE_EXCERPT.search(excerpt) or contains_secret(excerpt):
            excerpt = ""
        elif len(excerpt) > 800:
            sentences = re.split(r"(?<=[.!?])\s+|\n+", excerpt)
            fragments = []
            paragraph = ""
            for sentence in sentences:
                if len(paragraph) + len(sentence) + 1 <= 800:
                    paragraph = f"{paragraph} {sentence}".strip()
                    continue
                if paragraph:
                    fragments.append(paragraph)
                paragraph = sentence if len(sentence) <= 800 else ""
            if paragraph:
                fragments.append(paragraph)
            excerpt = max(fragments, key=lambda fragment: len(words(fragment).intersection(terms)), default="")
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
        self.body_articles = defaultdict(set)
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
            for term in article.body_words:
                self.body_articles[term].add(article.id)

    def search(self, query, region, *, precise=False, upstream=()):
        return next(iter(self.search_top(query, region, limit=1, precise=precise, upstream=upstream)), None)

    def search_top(self, query, region, *, limit=3, precise=False, upstream=(), rewrite=True):
        if limit < 1:
            return []
        if region != SVERDLOVSK:
            record("local_kb_result", precise=precise, result="unsupported_region")
            return []
        if rewrite and different_transfer_requested(query):
            record("local_kb_result", precise=precise, result="different_transfer")
            return []
        terms = words(query)
        if not terms:
            record("local_kb_result", precise=precise, result="no_search_terms")
            return []
        product_codes = {term for term in terms if not term.isalpha() and not term.isdecimal() and term != "4g"}
        topic = kb_topic(query) if rewrite and not product_codes - {"2g", "3g", "5g"} else None
        anchors = entities(query)
        target_title = None
        excluded_titles = set()
        if topic:
            short_query, title = KB_TOPICS[topic]
            terms = words(short_query)
            anchors |= entities(short_query)
            product_codes = set()
            target_title = kb_title(title)
        if rewrite:
            normalized = query.casefold().replace("ё", "е")
            if _REVERSE_TETHER.search(normalized):
                excluded_titles.add(kb_title(KB_TOPICS["tethering"][1]))
        upstream_titles = {words(item["title"]) for item in upstream if isinstance(item.get("title"), str)}
        upstream_full_titles = {kb_title(item["title"]) for item in upstream if isinstance(item.get("title"), str)}
        upstream_text = {" ".join(item["text"].split()).casefold() for item in upstream
                         if isinstance(item.get("text"), str)}
        seeded_ids = set().union(*(self.entity_articles.get(entity, ()) for entity in anchors))
        lexical_ids = set().union(*(self.term_articles.get(term, ()) for term in terms))
        body_ids = set().union(*(self.body_articles.get(term, ()) for term in terms))
        candidate_ids = seeded_ids | lexical_ids | body_ids
        choices = []
        for article_id in candidate_ids:
            article = self.articles[article_id]
            full_title = kb_title(article.title)
            if full_title in excluded_titles or (target_title and full_title != target_title):
                continue
            matched = terms & article.title_words
            matched_entities = anchors & self.article_entities[article_id]
            if not product_codes.issubset(matched):
                continue
            title_in_upstream = full_title in upstream_full_titles if target_title else article.title_words in upstream_titles
            if title_in_upstream or " ".join(article.text.split()).casefold() in upstream_text:
                continue
            coverage = len(matched) / len(terms)
            lexical = bool(matched) and coverage >= 0.5 and (not precise or len(matched) >= 2)
            semantic = bool(matched_entities & SPECIFIC) or len(matched_entities) >= 2
            body_matches = terms & article.body_words
            body_match = len(body_matches) >= 3 and len(body_matches) / len(terms) >= 0.75
            if not (lexical or semantic or target_title or body_match):
                continue
            score = (4 * len(matched) + coverage + len(body_matches) / len(terms)
                     + 3 * len(matched_entities) + 6 * len(matched_entities & SPECIFIC))
            choices.append((score, article))
        if not choices:
            record("local_kb_result", precise=precise, result="no_match", concepts=sorted(anchors),
                   candidates=len(candidate_ids), eligible=0, topic=topic)
            return []
        ranked = sorted(choices, key=lambda match: (match[0], match[1].id), reverse=True)
        related_anchors = anchors - {"mobile_internet"} if topic == "tethering" else anchors
        results = []
        seen = set()
        for score, article in ranked:
            key = (article.url, kb_title(article.title))
            if key in seen:
                continue
            seen.add(key)
            result = article.result(score, terms)
            if not product_codes:
                related = self.related_sources(article, related_anchors, upstream_titles, upstream_text)
                if related:
                    result["related"] = related
            results.append(result)
            if len(results) >= limit:
                break
        record("local_kb_result", precise=precise, result="match", concepts=sorted(anchors),
               candidates=len(candidate_ids), eligible=len(choices), topic=topic, article_id=results[0]["article_id"])
        return results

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
