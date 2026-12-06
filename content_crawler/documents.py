"""Text extraction for downloadable documents (PDF, DOCX, XLSX, PPTX).

Libraries are imported lazily so HTML-only crawls do not need them installed.
Legacy binary formats (.doc/.xls/.ppt) are reported as unsupported instead of guessed.
"""
from __future__ import annotations

import importlib.util
import io
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .extract import ContentProblem, Extraction

MIME_KIND = {
    'application/pdf': 'pdf',
    'application/x-pdf': 'pdf',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation': 'pptx',
    'application/msword': 'doc',
    'application/vnd.ms-excel': 'xls',
    'application/vnd.ms-powerpoint': 'ppt',
}
EXT_KIND = {'pdf': 'pdf', 'docx': 'docx', 'xlsx': 'xlsx', 'pptx': 'pptx', 'doc': 'doc', 'xls': 'xls', 'ppt': 'ppt'}
GENERIC_MIMES = {'', 'application/octet-stream', 'binary/octet-stream', 'application/download',
                 'application/force-download', 'application/x-download', 'application/zip'}
LEGACY = {'doc', 'xls', 'ppt'}
DEPENDENCY = {'pdf': 'pymupdf', 'docx': 'docx', 'xlsx': 'openpyxl', 'pptx': 'pptx'}
MAX_PDF_PAGES = 200
MAX_SHEET_ROWS = 5000
MAX_CHARS = 500_000


def document_kind(mime: str, url: str, body: bytes = b'') -> str | None:
    """Return pdf/docx/xlsx/pptx/doc/xls/ppt, or None for non-documents (e.g. HTML)."""
    if mime in MIME_KIND:
        return MIME_KIND[mime]
    if mime not in GENERIC_MIMES:
        return None
    ext = unquote(urlsplit(url).path).rsplit('.', 1)[-1].lower()
    if ext in EXT_KIND:
        return EXT_KIND[ext]
    if body.startswith(b'%PDF-'):
        return 'pdf'
    return None


def title_from_url(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit('/', 1)[-1])
    return re.sub(r'[-_+\s]+', ' ', name.rsplit('.', 1)[0]).strip()


# Vietnamese metadata written in a legacy code page and decoded as Latin-1 ("LÊCH THI HÌC Kò",
# "Ëa iÃm"): these symbols never appear in real Vietnamese titles.
MOJIBAKE = re.compile('[°¡¯¨ËÏÎÄÅÆÇÐÑÖØÞßæçëîïðñöøþÿ¤¦§«¬®±²³µ¶¸¹º»¼½¾¿]')  # not À-Ý letters used in Vietnamese


def bad_title(title: str) -> bool:
    return not title or bool(GENERIC_TITLE.match(title)) or bool(MOJIBAKE.search(title))


GENERIC_TITLE = re.compile(r'^(microsoft\s+(word|excel|powerpoint)|powerpoint presentation|slide \d+|untitled|document|title|book\d*)\b', re.I)


def _pdf(body):
    import pymupdf as fitz
    try:
        doc = fitz.open(stream=body, filetype='pdf')
    except Exception as exc:  # fitz raises its own exception types
        raise ContentProblem('invalid_document', f'Unreadable PDF: {exc}') from exc
    with doc:
        if doc.needs_pass:
            raise ContentProblem('access_denied', 'Password-protected PDF')
        pages = [page.get_text('text') for page in doc.pages(0, min(doc.page_count, MAX_PDF_PAGES))]
        meta = doc.metadata or {}
        info = {'pages': doc.page_count, 'pages_read': len(pages)}
        if meta.get('creationDate'):
            info['created'] = meta['creationDate']
        return '\n'.join(pages), (meta.get('title') or '').strip(), info


def _docx(body):
    import docx
    try:
        doc = docx.Document(io.BytesIO(body))
    except Exception as exc:
        raise ContentProblem('invalid_document', f'Unreadable DOCX: {exc}') from exc
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(' | '.join(cell.text.strip() for cell in row.cells))
    props = doc.core_properties
    info = {'paragraphs': len(doc.paragraphs), 'tables': len(doc.tables)}
    if props.created:
        info['created'] = props.created.isoformat()
    return '\n'.join(parts), (props.title or '').strip(), info


def _xlsx(body):
    import openpyxl
    try:
        book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    except Exception as exc:
        raise ContentProblem('invalid_document', f'Unreadable XLSX: {exc}') from exc
    parts = []
    try:
        for sheet in book.worksheets:
            parts.append(f'# {sheet.title}')
            for i, row in enumerate(sheet.iter_rows(values_only=True)):
                if i >= MAX_SHEET_ROWS:
                    break
                cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if cells:
                    parts.append(' | '.join(cells))
        title = (book.properties.title or '').strip()
        info = {'sheets': len(book.worksheets)}
    finally:
        book.close()
    return '\n'.join(parts), title, info


def _pptx(body):
    import pptx
    try:
        deck = pptx.Presentation(io.BytesIO(body))
    except Exception as exc:
        raise ContentProblem('invalid_document', f'Unreadable PPTX: {exc}') from exc
    parts = []
    for slide in deck.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
    return '\n'.join(parts), (deck.core_properties.title or '').strip(), {'slides': len(deck.slides)}


READERS = {'pdf': _pdf, 'docx': _docx, 'xlsx': _xlsx, 'pptx': _pptx}


def extract_document(body: bytes, kind: str, url: str, *, min_chars: int = 80) -> Extraction:
    if kind in LEGACY:
        raise ContentProblem('unsupported', f'Legacy .{kind} format is not extracted')
    if not importlib.util.find_spec(DEPENDENCY[kind]):
        raise ContentProblem('dependency', f'Install requirements-content.txt to extract .{kind}')
    raw, title, info = READERS[kind](body)
    lines = [re.sub(r'[^\S\n]+', ' ', s).strip() for s in unicodedata.normalize('NFC', raw).splitlines()]
    text = '\n'.join(s for s in lines if s)[:MAX_CHARS]
    if len(text) < min_chars or sum(c.isalpha() for c in text) < min_chars // 3:
        # Usually a scanned PDF (images only); OCR is out of scope here.
        raise ContentProblem('no_text', f'Insufficient document text: {len(text)} characters (scanned?)')
    if bad_title(title):  # empty, template ("Microsoft Word - ...") or mis-decoded metadata
        title = title_from_url(url)
    title = unicodedata.normalize('NFC', title)
    info.update(characters=len(text), doc_type=kind)
    return Extraction(text, title, f'document:{kind}', info)
