"""Локальный поиск по справкам с публичного сайта МОТИВ."""

import json
import re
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


def words(text):
    terms = re.findall(r"[a-zа-я0-9]+", text.casefold().replace("ё", "е"))
    return frozenset(term[:5] if term.isalpha() else term
                     for term in terms if len(term) >= 3 and term not in STOP)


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
        self.articles = []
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
            self.articles.append(Article(row["id"], row["title"], row["section"], text, url,
                                         words(row["title"]), words(text)))

    def search(self, query, region, *, precise=False, upstream=()):
        if region != SVERDLOVSK:
            return None
        terms = words(query)
        if not terms:
            return None
        product_codes = {term for term in terms if not term.isalpha() and not term.isdecimal()}
        upstream_titles = {words(item["title"]) for item in upstream if isinstance(item.get("title"), str)}
        upstream_text = {" ".join(item["text"].split()).casefold() for item in upstream
                         if isinstance(item.get("text"), str)}
        choices = []
        for article in self.articles:
            matched = terms & article.title_words
            if not matched or not product_codes.issubset(matched):
                continue
            if precise and (len(matched) < 2 or len(matched) * 2 < len(terms)):
                continue
            if article.title_words in upstream_titles or " ".join(article.text.split()).casefold() in upstream_text:
                continue
            coverage = len(matched) / len(terms)
            if len(terms) > 1 and coverage < 0.5:
                continue
            score = 4 * len(matched) + coverage + len(terms & article.body_words) / len(terms)
            choices.append((score, article))
        if not choices:
            return None
        score, article = max(choices, key=lambda match: match[0])
        return article.result(score)
