import io
import zipfile

import pymupdf
import pytest
from docx import Document

from app.services.parsing import ParseError, extract_text, sanitize_filename


def make_pdf(text: str | None) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


def make_docx() -> bytes:
    d = Document()
    d.add_paragraph("Refunds are paid within 21 working days.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Fee", "Amount"
    t.cell(1, 0).text, t.cell(1, 1).text = "Survey", "350000"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


async def test_text_and_markdown_are_read():
    assert await extract_text("a.txt", b"hello world") == "hello world"
    assert "# Title" in await extract_text("a.md", b"# Title\n\nbody")


async def test_pdf_roundtrip():
    assert "reservation fee" in await extract_text("a.pdf", make_pdf("The reservation fee is 500000"))


async def test_docx_roundtrip_includes_tables():
    text = await extract_text("a.docx", make_docx())
    assert "21 working days" in text and "Survey | 350000" in text


@pytest.mark.parametrize(
    "name,data,status",
    [
        ("a.exe", b"MZ...", 415),
        ("a.txt", b"abc\x00def", 415),
        ("a.pdf", b"not a pdf at all", 415),
        ("a.docx", b"not a zip", 415),
        ("a.txt", b"   \n  ", 422),
    ],
)
async def test_bad_files_are_rejected(name, data, status):
    with pytest.raises(ParseError) as exc:
        await extract_text(name, data)
    assert exc.value.status == status


async def test_pdf_without_text_is_rejected_with_a_clear_message():
    with pytest.raises(ParseError) as exc:
        await extract_text("scan.pdf", make_pdf(None))
    assert exc.value.status == 422 and "Scanned" in exc.value.message


async def test_zip_that_is_not_a_word_document_is_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(ParseError) as exc:
        await extract_text("a.docx", buf.getvalue())
    assert exc.value.status == 415


def test_filename_is_sanitised():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("C:\\Users\\me\\cv.pdf") == "cv.pdf"
    assert sanitize_filename(None) == "document"
    assert len(sanitize_filename("x" * 500 + ".txt")) == 120
