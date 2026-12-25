"""Loaders return pages. They do not chunk, embed, or write the index."""

import io
import time
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from contextly.ingestion.loaders import UnsupportedFileType, load_bytes, load_document
from contextly.ingestion.strategies import SectionAwareChunker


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


def test_docx_tables_are_read_where_they_stand():
    document = Document()
    document.add_paragraph("Prices for this year.")
    table = document.add_table(rows=3, cols=3)
    for row, values in zip(table.rows, [("PLAN", "PRICE", ""), ("1 GOLD", "USD 45", "per\nmonth"), ("Wide", "", "x")], strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    table.cell(2, 0).merge(table.cell(2, 1))
    table.cell(1, 0).add_table(rows=1, cols=1).cell(0, 0).text = "nested"
    document.add_paragraph("Prices exclude tax.")
    content = io.BytesIO()
    document.save(content)
    assert load_bytes("prices.docx", content.getvalue()).text.splitlines() == [
        "Prices for this year.",
        "| PLAN | PRICE |  |",
        "| 1 GOLD | nested | | USD 45 | per month |",
        "| Wide | x |",
        "Prices exclude tax.",
    ]


def _docx(body: str) -> bytes:
    document = Document()
    for element in parse_xml(f"<w:body {nsdecls('w')}>{body}</w:body>"):
        document.element.body.insert(len(document.element.body) - 1, element)
    content = io.BytesIO()
    document.save(content)
    return content.getvalue()


def _p(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def _tc(content: str, properties: str = "") -> str:
    return f"<w:tc><w:tcPr>{properties}</w:tcPr>{content}</w:tc>"


START, CONTINUE = '<w:vMerge w:val="restart"/>', "<w:vMerge/>"


def test_a_tall_merged_cell_is_read_quickly_and_repeated_on_each_row():
    rows = "".join(f"<w:tr>{_tc(_p(''), CONTINUE)}{_tc(_p(f'v{n}'))}</w:tr>" for n in range(1500))
    content = _docx(f"<w:tbl><w:tr>{_tc(_p('North'), START)}{_tc(_p('v'))}</w:tr>{rows}</w:tbl>")
    started = time.perf_counter()
    lines = load_bytes("a.docx", content).text.splitlines()
    assert time.perf_counter() - started < 5  # python-docx needs minutes, then raises RecursionError
    assert (len(lines), lines[-1]) == (1501, "| North | v1499 |")


def test_nested_merged_cells_cannot_multiply_their_text():
    inner = _p("word " * 20)
    for _ in range(5):
        rows = f"<w:tr>{_tc(_p(''), CONTINUE)}</w:tr>" * 20
        inner = f"<w:tbl><w:tr>{_tc(inner, START)}</w:tr>{rows}</w:tbl>{_p('')}"
    assert len(load_bytes("a.docx", _docx(inner)).text) < 20_000


def test_a_merged_cell_with_nothing_above_it_is_an_ordinary_cell():
    first_row = f"<w:tbl><w:tr>{_tc(_p('orphan'), CONTINUE)}</w:tr></w:tbl>"
    wide = '<w:gridSpan w:val="2"/>'
    misaligned = f"<w:tbl><w:tr>{_tc(_p('w'), wide)}</w:tr><w:tr>{_tc(_p('a'))}{_tc(_p('b'), CONTINUE)}</w:tr></w:tbl>"
    assert load_bytes("a.docx", _docx(first_row + misaligned)).text == "| orphan |\n| w |\n| a | b |"


def test_docx_text_inside_wrappers_is_read_and_deleted_text_is_not():
    def control(content: str) -> str:
        return f"<w:sdt><w:sdtPr/><w:sdtContent>{content}</w:sdtContent></w:sdt>"

    run = "<w:r><w:t>{}</w:t></w:r>".format
    content = _docx(
        control(_p("paragraph"))
        + control(f"<w:tbl>{control(f'<w:tr>{control(_tc(_p("cell")))}</w:tr>')}</w:tbl>")
        + f"<w:p>{run('price ')}<w:del><w:r><w:delText>30</w:delText></w:r></w:del><w:ins>{run('45')}</w:ins>{control(run('!'))}</w:p>"
    )
    assert load_bytes("a.docx", content).text == "paragraph\n| cell |\nprice 45!"


def test_a_table_of_contents_and_unfilled_form_fields_are_not_text():
    contents = '<w:docPartObj><w:docPartGallery w:val="Table of Contents"/></w:docPartObj>'
    content = _docx(
        f"<w:sdt><w:sdtPr>{contents}</w:sdtPr><w:sdtContent>{_p('1 Refunds 2')}{_p('')}</w:sdtContent></w:sdt>"
        + f"<w:sdt><w:sdtPr><w:showingPlcHdr/></w:sdtPr><w:sdtContent>{_p('Click here to enter text.')}</w:sdtContent></w:sdt>"
        + _p("Refunds take 30 days.")
    )
    document = load_bytes("a.docx", content)
    assert document.text == "Refunds take 30 days."
    assert SectionAwareChunker(800, 0).chunk(document)[0].metadata["section_path"] == "Document"


def test_malformed_numbers_in_a_table_do_not_refuse_the_document():
    rows = "".join(f"<w:tr>{_tc(_p('a'), f'<w:gridSpan {value}/>')}{_tc(_p('b'))}</w:tr>" for value in ('w:val="2.0"', 'w:val=""', ""))
    late = f'<w:tr><w:trPr><w:gridBefore w:val="x"/></w:trPr>{_tc(_p("c"))}</w:tr>'
    assert load_bytes("a.docx", _docx(f"<w:tbl>{rows}{late}</w:tbl>")).text == "| a | b |\n" * 3 + "| c |"


def test_deep_nesting_does_not_multiply_the_time():
    inner = _p("word " * 200_000)
    for _ in range(70):
        inner = f"<w:tbl><w:tr>{_tc(inner)}</w:tr></w:tbl>"
    started = time.perf_counter()
    assert load_bytes("a.docx", _docx(inner)).text.count("word") == 200_000
    assert time.perf_counter() - started < 2


def test_a_byte_order_mark_is_not_part_of_the_text():
    assert load_bytes("a.md", b"\xef\xbb\xbf# Refunds").text == "# Refunds"


def test_no_table_row_is_taken_for_a_heading():
    document = Document()
    table = document.add_table(rows=4, cols=1)
    values = ["ALL CAPS ROW", "1 Numbered", "# Marked", "TOTAL AMOUNT"]
    for row, value in zip(table.rows, values, strict=True):
        row.cells[0].text = value
    document.add_paragraph("-----")
    document.add_heading("NEXT PART")
    document.add_paragraph("text")
    content = io.BytesIO()
    document.save(content)
    chunks = SectionAwareChunker(800, 0).chunk(load_bytes("t.docx", content.getvalue()))
    assert all(value in chunks[0].body for value in values)


def test_unknown_suffix_is_rejected():
    with pytest.raises(UnsupportedFileType):
        load_bytes("notes.csv", b"a,b")
