"""Turn an uploaded file into plain text, rejecting anything that isn't what it claims to be."""

import asyncio
import io
import re
import zipfile
from pathlib import Path

import pymupdf
from docx import Document

from app.config import settings

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}
_MAX_DOCX_UNCOMPRESSED = 60_000_000
_PARSE_TIMEOUT_SECONDS = 25
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ParseError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def sanitize_filename(name: str | None) -> str:
    base = Path((name or "").replace("\\", "/")).name
    base = _CONTROL.sub("", base).strip()
    return (base or "document")[:120]


def _clean(text: str) -> str:
    return _CONTROL.sub("", text).strip()


def _pdf(data: bytes) -> str:
    if not data.startswith(b"%PDF-"):
        raise ParseError(415, "This file is not a valid PDF.")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise ParseError(422, "The PDF could not be read.")
    with doc:
        if doc.needs_pass:
            raise ParseError(422, "Password-protected PDFs are not supported.")
        if doc.page_count > settings.MAX_PDF_PAGES:
            raise ParseError(413, f"The PDF has {doc.page_count} pages. The limit is {settings.MAX_PDF_PAGES}.")
        text = "\n\n".join(page.get_text() for page in doc)
    if not text.strip():
        raise ParseError(422, "No text found in this PDF. Scanned PDFs are not supported.")
    return text


def _docx(data: bytes) -> str:
    if not data.startswith(b"PK\x03\x04"):
        raise ParseError(415, "This file is not a valid Word document.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ParseError(415, "This file is not a valid Word document.")
            if sum(i.file_size for i in zf.infolist()) > _MAX_DOCX_UNCOMPRESSED:
                raise ParseError(413, "The document expands to too much data.")
        doc = Document(io.BytesIO(data))
    except ParseError:
        raise
    except Exception:
        raise ParseError(422, "The Word document could not be read.")
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            parts.append(" | ".join(cells))
    return "\n\n".join(p for p in parts if p.strip())


def _text(data: bytes) -> str:
    if b"\x00" in data[:4096]:
        raise ParseError(415, "This file looks like binary data, not text.")
    return data.decode("utf-8", errors="replace")


def _extract_sync(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ParseError(415, "Unsupported file type. Upload a PDF, Word (.docx), .txt or .md file.")
    text = {".pdf": _pdf, ".docx": _docx, ".txt": _text, ".md": _text}[ext](data)
    text = _clean(text)
    if not text:
        raise ParseError(422, "No readable text found in this file.")
    return text


async def extract_text(filename: str, data: bytes) -> str:
    try:
        return await asyncio.wait_for(asyncio.to_thread(_extract_sync, filename, data), _PARSE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise ParseError(422, "Reading this file took too long.")
