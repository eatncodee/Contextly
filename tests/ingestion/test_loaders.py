"""Loaders return pages. They do not chunk, embed, or write the index."""

from pathlib import Path

import pytest
from docx import Document

from contextly.ingestion.loaders import UnsupportedFileType, load_bytes, load_document


def _simple_pdf(lines: list[str]) -> bytes:
    commands = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
    for index, line in enumerate(lines):
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if index:
            commands.append("T*")
        commands.append(f"({safe}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode())
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        (
            f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n"
        ).encode()
    )
    return bytes(output)


def test_pdf_loader_keeps_page_text():
    content = _simple_pdf(["Refund Policy", "Refunds within 30 days."])
    document = load_bytes("policy.pdf", content)
    assert document.file_type == "pdf"
    assert document.pages[0].number == 1
    assert "30 days" in document.pages[0].text


def test_docx_loader_keeps_paragraph_text(tmp_path: Path):
    path = tmp_path / "notes.docx"
    document = Document()
    document.add_heading("Refund Policy", level=1)
    document.add_paragraph("Customers may request a refund within 30 days.")
    document.save(path)
    loaded = load_document(path)
    assert loaded.file_type == "docx"
    assert loaded.pages[0].number == 1
    assert "30 days" in loaded.text


def test_unknown_suffix_is_rejected():
    with pytest.raises(UnsupportedFileType):
        load_bytes("notes.csv", b"a,b")
