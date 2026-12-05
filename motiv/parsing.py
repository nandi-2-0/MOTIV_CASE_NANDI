"""Извлечение локальных вложений с указанием строки или страницы."""

import csv
import io
from pathlib import PurePath
from uuid import uuid4

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .application import Attachment, ExtractedPart


MAX_UPLOAD = 1024 * 1024
MAX_PARTS = 200
MAX_TEXT = 24000


class UnsupportedAttachment(Exception):
    pass


class ExtractionError(Exception):
    pass


def parse_attachment(filename: str, data: bytes) -> Attachment:
    extension = PurePath(filename).suffix.lower()
    if extension not in {".txt", ".csv", ".pdf"}:
        raise UnsupportedAttachment("Поддерживаются TXT, CSV и PDF с текстовым слоем")
    try:
        if extension == ".pdf":
            location = "page"
            parts = pdf_pages(data)
        else:
            location = "line"
            content = data.decode("utf-8-sig")
            if len(content) > MAX_TEXT or "\x00" in content:
                raise ExtractionError("Текст не проходит ограничения извлечения")
            parts = csv_rows(content) if extension == ".csv" else tuple(
                ExtractedPart(number, text=line.strip()) for number, line in enumerate(content.splitlines(), 1)
                if line.strip()
            )
    except (UnicodeError, csv.Error, PyPdfError, ValueError, OSError) as error:
        raise ExtractionError("Не удалось прочитать файл") from error
    if not parts or not any(part.text or part.fields for part in parts):
        raise ExtractionError("Файл не содержит извлекаемых данных")
    if len(parts) > MAX_PARTS:
        raise ExtractionError("Слишком много строк для демонстрационного режима")
    return Attachment(uuid4().hex, filename, extension[1:], location, parts)


def csv_rows(content: str) -> tuple[ExtractedPart, ...]:
    reader = csv.reader(io.StringIO(content, newline=""), strict=True)
    headers = [header.strip() for header in next(reader, [])]
    if not headers or any(not header for header in headers) or len(set(headers)) != len(headers):
        raise ExtractionError("CSV требует непустой заголовок с уникальными именами столбцов")
    parts = []
    for row in reader:
        if not row:
            continue
        if len(row) > len(headers):
            raise ExtractionError(f"Лишние значения в строке {reader.line_num}")
        values = [value.strip() or None for value in row]
        values.extend([None] * (len(headers) - len(values)))
        parts.append(ExtractedPart(reader.line_num, fields=dict(zip(headers, values))))
    return tuple(parts)


def pdf_pages(data: bytes) -> tuple[ExtractedPart, ...]:
    if not data.startswith(b"%PDF-"):
        raise ExtractionError("Файл не начинается с заголовка PDF")
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted or len(reader.pages) > 40:
        raise ExtractionError("PDF зашифрован или содержит больше 40 страниц")
    parts = []
    size = 0
    for number, page in enumerate(reader.pages, 1):
        contents = page.get_contents()
        if contents is not None and len(contents.get_data()) > 4 * MAX_UPLOAD:
            raise ExtractionError("Поток данных страницы PDF превышает лимит")
        value = page.extract_text().strip() or None
        size += len(value or "")
        if size > MAX_TEXT:
            raise ExtractionError("Из PDF извлечено слишком много текста")
        parts.append(ExtractedPart(number, text=value))
    return tuple(parts)
