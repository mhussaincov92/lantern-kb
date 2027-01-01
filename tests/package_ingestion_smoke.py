"""Exercise real PDF/DOCX ingestion through the frozen Windows executable.

The test runs a tiny local Ollama-compatible embedding stub, so CI never needs
an Ollama installation or network access.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import zlib
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from docx import Document
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+nmN8AAAAASUVORK5CYII="
)


class EmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/api/embeddings":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        if not request.get("prompt"):
            self.send_error(400, "prompt is required")
            return
        payload = json.dumps({"embedding": [1.0, 0.25, 0.125]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format, *_args):
        pass


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def create_searchable_pdf(path: Path, text: str) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=300)
    font = DictionaryObject()
    font.update({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    fonts = DictionaryObject()
    fonts[NameObject("/F1")] = writer._add_object(font)
    resources = DictionaryObject()
    resources[NameObject("/Font")] = fonts
    image = DecodedStreamObject()
    image.set_data(zlib.compress(b"\x00\x00\xff"))
    image.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(1),
        NameObject("/Height"): NumberObject(1),
        NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/Filter"): NameObject("/FlateDecode"),
    })
    xobjects = DictionaryObject()
    xobjects[NameObject("/Im0")] = writer._add_object(image)
    resources[NameObject("/XObject")] = xobjects
    page[NameObject("/Resources")] = resources

    commands = ["q 80 0 0 80 200 180 cm /Im0 Do Q"]
    for value, x, y, size in (
        (text, 30, 240, 12),
        ("Apples", 30, 190, 10), ("12", 240, 190, 10),
        ("Pears", 30, 170, 10), ("8", 240, 170, 10),
        ("Plums", 30, 150, 10), ("5", 240, 150, 10),
    ):
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 {size} Tf {x} {y} Td ({escaped}) Tj ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)

    # A second page exercises the default pdfplumber layout adapter in the
    # frozen executable, independently of the legacy aligned-row heuristic.
    table_page = writer.add_blank_page(width=612, height=792)
    table_font = DictionaryObject()
    table_font.update({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    table_fonts = DictionaryObject()
    table_fonts[NameObject("/F1")] = writer._add_object(table_font)
    table_resources = DictionaryObject()
    table_resources[NameObject("/Font")] = table_fonts
    table_page[NameObject("/Resources")] = table_resources

    table_commands = []

    def add_table_text(value: str, x: int, y: int) -> None:
        escaped = value.replace("\\\\", "\\\\\\\\").replace("(", "\\\\(").replace(")", "\\\\)")
        table_commands.append(f"BT /F1 10 Tf {x} {y} Td ({escaped}) Tj ET")

    add_table_text("Packaged PDF paragraph before the table.", 40, 750)
    add_table_text("We would like our children", 48, 684)
    add_table_text("to:", 48, 668)
    add_table_text("We would like our parents and", 224, 684)
    add_table_text("carers to:", 224, 668)
    add_table_text("We would like our governors and", 400, 684)
    add_table_text("teaching community to:", 400, 668)
    for y, row in zip(
        (620, 556, 492),
        (
            (
                "~ Develop a love of learning!",
                "~ Support a love of learning!",
                "~ Instil a love of learning!",
            ),
            (
                "~ Feel safe and secure",
                "~ Feel valued as partners",
                "~ Be committed to their profession",
            ),
            (
                "~ Become independent learners",
                "~ Support their child's learning",
                "~ Be approachable and positive",
            ),
        ),
    ):
        for x, value in zip((48, 224, 400), row):
            add_table_text(value, x, y)

    table_commands.append("q 0.7 w")
    for x in (40, 216, 392, 568):
        table_commands.append(f"{x} 340 m {x} 700 l S")
    for y in (700, 636, 572, 508, 444, 380, 340):
        table_commands.append(f"40 {y} m 568 {y} l S")
    table_commands.append("Q")
    add_table_text("Packaged PDF paragraph after the table.", 40, 300)

    table_stream = DecodedStreamObject()
    table_stream.set_data("\n".join(table_commands).encode("ascii"))
    table_page[NameObject("/Contents")] = writer._add_object(table_stream)

    # Pages 3 and 4 form one native ruled table across a page break. The
    # first segment touches the bottom band; the next starts in the top band.
    def add_continued_table_page(
        rows: tuple[tuple[str, str], ...],
        *,
        top_y: int,
        bottom_y: int,
    ) -> None:
        continued_page = writer.add_blank_page(width=612, height=792)
        continued_font = DictionaryObject()
        continued_font.update({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        continued_fonts = DictionaryObject()
        continued_fonts[NameObject("/F1")] = writer._add_object(continued_font)
        continued_resources = DictionaryObject()
        continued_resources[NameObject("/Font")] = continued_fonts
        continued_page[NameObject("/Resources")] = continued_resources

        x_edges = (40, 280, 568)
        row_height = (top_y - bottom_y) / len(rows)
        commands = []
        for row_index, row in enumerate(rows):
            y = top_y - (row_index + 0.5) * row_height
            for column_index, value in enumerate(row):
                escaped = (
                    value.replace("\\", "\\\\")
                    .replace("(", "\\(")
                    .replace(")", "\\)")
                )
                commands.append(
                    f"BT /F1 10 Tf {x_edges[column_index] + 8:g} {y:g} Td ({escaped}) Tj ET"
                )

        commands.append("q 0.7 w")
        for x in x_edges:
            commands.append(f"{x} {bottom_y} m {x} {top_y} l S")
        for row_index in range(len(rows) + 1):
            y = top_y - row_index * row_height
            commands.append(f"{x_edges[0]} {y} m {x_edges[-1]} {y} l S")
        commands.append("Q")

        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        continued_page[NameObject("/Contents")] = writer._add_object(stream)

    add_continued_table_page(
        (
            ("Ticket", "Status"),
            ("PB-001", "Open"),
            ("PB-002", "Hold"),
            ("PB-003", "Closed"),
        ),
        top_y=180,
        bottom_y=12,
    )
    add_continued_table_page(
        (
            ("Ticket", "Status"),
            ("PB-004", "Open"),
            ("PB-005", "Closed"),
            ("PB-006", "Hold"),
        ),
        top_y=780,
        bottom_y=612,
    )

    with path.open("wb") as handle:
        writer.write(handle)


def create_xlsx_fixture(path: Path, marker: str) -> None:
    """Write a tiny XLSX fixture without installing spreadsheet libraries."""
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    workbook = f"""<workbook xmlns="{main_ns}" xmlns:r="{rel_ns}">
      <sheets><sheet name="Packaged Inventory" sheetId="1" r:id="rId1"/></sheets>
    </workbook>"""
    relationships = f"""<Relationships xmlns="{package_rel_ns}">
      <Relationship Id="rId1"
        Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
        Target="worksheets/sheet1.xml"/>
    </Relationships>"""
    shared = f"""<sst xmlns="{main_ns}">
      <si><t>Item</t></si><si><t>Value</t></si><si><t>{marker}</t></si>
    </sst>"""
    worksheet = f"""<worksheet xmlns="{main_ns}">
      <sheetData>
        <row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>
        <row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><f>1+2</f><v>3</v></c></row>
      </sheetData>
    </worksheet>"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", relationships)
        archive.writestr("xl/sharedStrings.xml", shared)
        archive.writestr("xl/worksheets/sheet1.xml", worksheet)


def create_ods_fixture(path: Path, marker: str) -> None:
    """Write a tiny ODS fixture without installing spreadsheet libraries."""
    office_ns = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    table_ns = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
    text_ns = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    content = f"""<office:document-content
      xmlns:office="{office_ns}" xmlns:table="{table_ns}" xmlns:text="{text_ns}">
      <office:body><office:spreadsheet>
        <table:table table:name="Packaged ODS">
          <table:table-row>
            <table:table-cell office:value-type="string"><text:p>{marker}</text:p></table:table-cell>
            <table:table-cell table:formula="of:=1+4"
              office:value-type="float" office:value="5"/>
          </table:table-row>
        </table:table>
      </office:spreadsheet></office:body>
    </office:document-content>"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "mimetype",
            "application/vnd.oasis.opendocument.spreadsheet",
            compress_type=zipfile.ZIP_STORED,
        )
        archive.writestr("content.xml", content)


def request_json(url: str, method: str = "GET") -> dict:
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def wait_for_health(process: subprocess.Popen, port: int, log_path: Path) -> dict:
    deadline = time.monotonic() + 45
    last_error = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"LanternKB exited with code {process.returncode}. "
                f"Log: {log_path.read_text(encoding='utf-8', errors='replace')}"
            )
        try:
            return request_json(f"http://127.0.0.1:{port}/health")
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(
        f"LanternKB did not become healthy: {last_error}. "
        f"Log: {log_path.read_text(encoding='utf-8', errors='replace')}"
    )


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        process.wait(timeout=12)
    except (OSError, subprocess.TimeoutExpired):
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: package_ingestion_smoke.py PATH_TO_LANTERNKB_EXE")

    executable = Path(sys.argv[1]).resolve()
    if not executable.is_file():
        raise SystemExit(f"Executable not found: {executable}")

    root = Path(os.environ.get("RUNNER_TEMP", Path.cwd())) / "lanternkb-ingestion-smoke"
    if root.exists():
        import shutil
        shutil.rmtree(root)
    stage = root / "application"
    docs = root / "documents"
    data = root / "data"
    stage.mkdir(parents=True)
    docs.mkdir(parents=True)
    data.mkdir(parents=True)
    import shutil
    staged_executable = stage / executable.name
    shutil.copy2(executable, staged_executable)

    pdf_text = "Frozen executable PDF ingestion retained this sentence."
    pdf_table_text = '"Column 1"="Apples" | "Column 2"="12"'
    pdf_three_column_heading = "We would like our parents and carers to:"
    pdf_three_column_before = "Packaged PDF paragraph before the table."
    pdf_three_column_after = "Packaged PDF paragraph after the table."
    docx_text = "Frozen executable DOCX ingestion retained this sentence."
    html_text = "Frozen executable HTML ingestion retained this sentence."
    csv_table_text = '"Column 1"="Apples" | "Column 2"="12"'
    markdown_table_text = '"Product"="Apples" | "Quantity"="12"'
    epub_text = "Frozen executable EPUB ingestion retained this sentence."
    xlsx_text = "Frozen executable XLSX ingestion retained this cell."
    ods_text = "Frozen executable ODS ingestion retained this cell."
    create_searchable_pdf(docs / "packaged-reference.pdf", pdf_text)
    create_xlsx_fixture(docs / "packaged-reference.xlsx", xlsx_text)
    create_ods_fixture(docs / "packaged-reference.ods", ods_text)
    docx = Document()
    docx.add_heading("Packaged DOCX illustration", level=1)
    docx.add_paragraph(docx_text)
    picture_paragraph = docx.add_paragraph()
    picture = picture_paragraph.add_run().add_picture(io.BytesIO(PNG_BYTES))
    picture._inline.docPr.set("descr", "Packaged document illustration")
    docx.add_paragraph("Packaged figure caption.", style="Caption")
    table = docx.add_table(rows=25, cols=3)
    table.rows[0].cells[0].text = "Part"
    table.rows[0].cells[1].text = "Reading"
    table.rows[0].cells[2].text = "Notes"
    from docx.oxml import OxmlElement
    header_marker = OxmlElement("w:tblHeader")
    header_marker.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "true")
    table.rows[0]._tr.get_or_add_trPr().append(header_marker)
    for row_number in range(1, 25):
        row = table.rows[row_number]
        row.cells[0].text = f"PACKAGED-ROW-{row_number:03d}"
        row.cells[1].text = f"{row_number * 127:06d}"
        row.cells[2].text = f"service-note-{row_number}" if row_number % 2 else ""
    docx.save(docs / "packaged-reference.docx")
    (docs / "packaged-reference.html").write_text(
        f"<html><head><title>Packaged HTML</title></head><body>"
        f"<main><h1>HTML reference</h1><p>{html_text}</p>"
        "<table><thead><tr><th>Product</th><th>Quantity</th></tr></thead>"
        "<tbody><tr><td>Apples</td><td>12</td></tr></tbody></table>"
        "</main></body></html>",
        encoding="utf-8",
    )
    (docs / "packaged-reference.csv").write_text(
        "Product,Quantity\nApples,12\n", encoding="utf-8", newline=""
    )
    (docs / "packaged-reference.md").write_text(
        "# Inventory\n\n| Product | Quantity |\n| --- | ---: |\n| Apples | 12 |\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(docs / "packaged-reference.epub", "w", zipfile.ZIP_DEFLATED) as book:
        book.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>',
        )
        book.writestr(
            "OPS/package.opf",
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>Packaged EPUB</dc:title><dc:creator>CI Author</dc:creator>'
            '</metadata><manifest><item id="c1" href="text/chapter.xhtml" '
            'media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        book.writestr(
            "OPS/text/chapter.xhtml",
            f'<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            f'<h1>EPUB illustration chapter</h1><p>{epub_text}</p>'
            f'<figure><img src="../images/heart.png" alt="EPUB heart diagram"/>'
            f'<figcaption>Packaged EPUB heart illustration.</figcaption></figure>'
            f'</body></html>',
        )
        book.writestr("OPS/images/heart.png", PNG_BYTES)
    (docs / "packaged-standalone.png").write_bytes(PNG_BYTES)

    embedding_server = ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
    embedding_thread = threading.Thread(
        target=embedding_server.serve_forever, daemon=True
    )
    embedding_thread.start()

    app_port = free_port()
    database_path = data / "packaged-knowledge.sqlite3"
    config = {
        "paths": {
            "documents_directory": str(docs),
            "database_file": str(database_path),
        },
        "server": {"host": "127.0.0.1", "port": app_port},
        # This smoke test exercises explicit manual reindex and restart
        # persistence. Keep it deterministic by disabling scheduled scans.
        "ingestion": {
            "csv_header_mode": "none",
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            }
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{embedding_server.server_port}",
            "embedding_model": "ci-test-embedding",
            "default_model": "ci-test-chat-model",
            "fallback_models": ["ci-test-chat-model"],
        },
        "retrieval": {
            "chunk_size": 420,
            "chunk_step": 350,
            "embedding_retries": 1,
            "retry_backoff_seconds": 0,
            "embedding_commit_batch_size": 1,
        },
        "timeouts": {
            "connect_seconds": 2,
            "chat_read_seconds": 5,
            "document_embedding_read_seconds": 5,
            "query_embedding_seconds": 5,
        },
        "logging": {"level": "INFO"},
    }
    (stage / "lantern_kb.json").write_text(
        json.dumps(config, indent=2), encoding="utf-8"
    )

    process = None
    log_handle = None
    structural_snapshot: list[tuple[str, str, str, int]] | None = None
    try:
        for launch_number in (1, 2):
            log_path = root / f"lanternkb-{launch_number}.log"
            log_handle = log_path.open("w", encoding="utf-8")
            process = subprocess.Popen(
                [str(staged_executable)],
                cwd=stage,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
                ),
            )
            health = wait_for_health(process, app_port, log_path)
            if health.get("status") != "ok":
                raise AssertionError(f"Unexpected health response: {health}")

            if launch_number == 1:
                if health.get("documents") != 0 or health.get("chunks") != 0:
                    raise AssertionError(f"Expected an empty initial database: {health}")

                result = request_json(
                    f"http://127.0.0.1:{app_port}/reindex", method="POST"
                )
                if result.get("status") != "imported":
                    app_log = log_path.read_text(encoding="utf-8", errors="replace")
                    raise AssertionError(
                        f"Reindex did not import documents: {result}\\n"
                        f"Frozen executable application log:\\n{app_log[-16000:]}"
                    )
                if result.get("new_documents") != 9:
                    raise AssertionError(f"Expected nine PDF/DOCX/HTML/CSV/Markdown/EPUB/XLSX/ODS/PNG imports: {result}")
                if result.get("new_image_assets") != 2:
                    raise AssertionError(
                        f"Expected one PDF asset plus one globally deduplicated PNG asset: {result}"
                    )
                if result.get("new_image_occurrences", 0) != 4:
                    raise AssertionError(f"Expected four source-linked image occurrences: {result}")
                if result.get("searchable_chunks", 0) < 2:
                    raise AssertionError(f"Expected searchable chunks: {result}")
                if not result.get("cache_ready"):
                    raise AssertionError(f"Cache was not published: {result}")

                with sqlite3.connect(database_path) as db:
                    rows = db.execute(
                        "SELECT filename, extracted_text FROM documents ORDER BY filename"
                    ).fetchall()
                stored = {filename: text for filename, text in rows}
                pdf_stored = stored.get("packaged-reference.pdf", "")
                if pdf_text not in pdf_stored:
                    raise AssertionError("PDF text was not stored in SQLite")
                if pdf_table_text not in pdf_stored:
                    raise AssertionError(f"Legacy native PDF table rows were not extracted: {pdf_stored}")
                if "PDF pages 3–4, continued table" not in pdf_stored or "PB-005" not in pdf_stored:
                    raise AssertionError(
                        "Packaged native PDF continuation was not combined across pages 3 and 4: "
                        f"{pdf_stored}"
                    )
                for expected_pdf_fragment in (
                    pdf_three_column_heading,
                    pdf_three_column_before,
                    pdf_three_column_after,
                    "~ Support a love of learning!",
                ):
                    if expected_pdf_fragment not in pdf_stored:
                        raise AssertionError(
                            "Packaged native PDF table layout lost a wrapped cell or "
                            f"surrounding paragraph: {expected_pdf_fragment!r}; "
                            f"extracted_text={pdf_stored}"
                        )
                docx_stored = stored.get("packaged-reference.docx", "")
                expected_docx_fragments = (
                    docx_text,
                    "Headers (source-confirmed: source-marked):",
                    'Header row 1: "Part" | "Reading" | "Notes"',
                    'Row 1: "Part"="PACKAGED-ROW-001" | "Reading"="000127" | "Notes"="service-note-1"',
                    'Row 24: "Part"="PACKAGED-ROW-024" | "Reading"="003048" | "Notes"=""',
                )
                missing_docx_fragments = [
                    fragment
                    for fragment in expected_docx_fragments
                    if fragment not in docx_stored
                ]
                if missing_docx_fragments:
                    raise AssertionError(
                        "DOCX paragraph/source-marked header/table rows were not stored in SQLite; "
                        f"missing={missing_docx_fragments}; extracted_text={docx_stored}"
                    )
                html_stored = stored.get("packaged-reference.html", "")
                if html_text not in html_stored or "Packaged HTML" not in html_stored:
                    raise AssertionError("HTML content/title was not stored in SQLite")
                if '"Product"="Apples" | "Quantity"="12"' not in html_stored:
                    raise AssertionError(f"HTML table headers/values were not retained: {html_stored}")
                csv_stored = stored.get("packaged-reference.csv", "")
                if csv_table_text not in csv_stored or "No source-confirmed header row" not in csv_stored:
                    raise AssertionError(f"CSV positional table was not retained: {csv_stored}")
                markdown_stored = stored.get("packaged-reference.md", "")
                if markdown_table_text not in markdown_stored:
                    raise AssertionError(f"Markdown table was not retained: {markdown_stored}")
                epub_stored = stored.get("packaged-reference.epub", "")
                if epub_text not in epub_stored or "Title: Packaged EPUB" not in epub_stored:
                    raise AssertionError("EPUB chapter/metadata was not stored in SQLite")
                xlsx_stored = stored.get("packaged-reference.xlsx", "")
                if xlsx_text not in xlsx_stored or "=1+2 [cached value: 3]" not in xlsx_stored:
                    raise AssertionError(f"XLSX worksheet/formula/cache was not stored in SQLite: {xlsx_stored}")
                if "Worksheet: Packaged Inventory" not in xlsx_stored:
                    raise AssertionError(f"XLSX worksheet provenance was not stored: {xlsx_stored}")
                ods_stored = stored.get("packaged-reference.ods", "")
                if ods_text not in ods_stored or "=1+4 [cached value: 5]" not in ods_stored:
                    raise AssertionError(f"ODS worksheet/formula/cache was not stored in SQLite: {ods_stored}")
                if "Worksheet: Packaged ODS" not in ods_stored:
                    raise AssertionError(f"ODS worksheet provenance was not stored: {ods_stored}")

                with sqlite3.connect(database_path) as db:
                    # Later assertions access chunk fields by column name.
                    # sqlite3 returns tuples by default, so opt into named rows
                    # before executing any queries on this connection.
                    db.row_factory = sqlite3.Row
                    image_assets = db.execute(
                        "SELECT content_hash, media_type, byte_size, data FROM image_assets ORDER BY content_hash"
                    ).fetchall()
                    image_occurrences = db.execute(
                        """
                        SELECT io.location, io.section, io.alt_text, io.caption,
                               io.context_text, ia.content_hash
                        FROM image_occurrences AS io
                        JOIN image_assets AS ia ON ia.id = io.asset_id
                        ORDER BY io.id
                        """
                    ).fetchall()
                    source_extractions = db.execute(
                        """
                        SELECT source_path, source_sha256, extraction_profile,
                               block_schema_version, serializer_version, document_id
                        FROM source_extractions ORDER BY source_path
                        """
                    ).fetchall()
                    source_block_counts = db.execute(
                        """
                        SELECT source_path, COUNT(*) FROM source_blocks
                        GROUP BY source_path ORDER BY source_path
                        """
                    ).fetchall()
                    source_block_rows = db.execute(
                        """
                        SELECT sb.source_path, sb.block_index, sb.block_type,
                               sb.start_offset, sb.end_offset, d.extracted_text
                        FROM source_blocks AS sb
                        JOIN source_files AS sf ON sf.path = sb.source_path
                        JOIN documents AS d ON d.id = sf.document_id
                        ORDER BY sb.source_path, sb.block_index
                        """
                    ).fetchall()
                    pdf_continuation_blocks = db.execute(
                        """
                        SELECT sb.page_number, sb.location, sb.block_json
                        FROM source_blocks AS sb
                        JOIN source_files AS sf ON sf.path = sb.source_path
                        WHERE sf.path LIKE ?
                          AND sb.block_type = 'table'
                          AND sb.location = ?
                        """,
                        ("%packaged-reference.pdf", "PDF pages 3–4, continued table"),
                    ).fetchall()
                    docx_chunks = db.execute(
                        """
                        SELECT c.chunk_number, c.start_offset, c.end_offset,
                               c.chunk_context, c.chunk_layout_version,
                               substr(d.extracted_text, c.start_offset + 1,
                                      c.end_offset - c.start_offset) AS excerpt
                        FROM chunks AS c
                        JOIN documents AS d ON d.id = c.document_id
                        WHERE d.filename = 'packaged-reference.docx'
                          AND c.embedding_model = (
                              SELECT embedding_model FROM chunks
                              WHERE document_id = d.id LIMIT 1
                          )
                        ORDER BY c.chunk_number
                        """
                    ).fetchall()
                if len(source_extractions) != 9 or len(source_block_counts) != 9:
                    raise AssertionError(
                        "Expected nine source-specific extraction records and block collections: "
                        f"records={len(source_extractions)}, block_collections={len(source_block_counts)}"
                    )
                if not source_block_rows:
                    raise AssertionError("No general document structure was persisted for the packaged import.")
                if len(pdf_continuation_blocks) != 1:
                    raise AssertionError(
                        "Expected exactly one durable cross-page PDF table block; "
                        f"found {len(pdf_continuation_blocks)}."
                    )
                continuation = json.loads(pdf_continuation_blocks[0]["block_json"])
                if pdf_continuation_blocks[0]["page_number"] != 3:
                    raise AssertionError("Continued PDF table must retain its first source page as page_number.")
                if continuation.get("source_pages") != [3, 4]:
                    raise AssertionError(
                        f"PDF continuation source_pages were not persisted: {continuation.get('source_pages')}"
                    )
                if continuation.get("row_page_numbers") != [3, 3, 3, 3, 4, 4, 4, 4]:
                    raise AssertionError(
                        "PDF continuation row/page provenance was not persisted: "
                        f"{continuation.get('row_page_numbers')}"
                    )
                expected_continued_rows = [
                    ["Ticket", "Status"],
                    ["PB-001", "Open"],
                    ["PB-002", "Hold"],
                    ["PB-003", "Closed"],
                    ["Ticket", "Status"],
                    ["PB-004", "Open"],
                    ["PB-005", "Closed"],
                    ["PB-006", "Hold"],
                ]
                if continuation.get("rows") != expected_continued_rows:
                    raise AssertionError(
                        f"Packaged PDF continuation rows were lost or reordered: {continuation.get('rows')}"
                    )
                if not docx_chunks:
                    raise AssertionError("No packaged DOCX chunks were saved.")
                row_aware_chunks = [row for row in docx_chunks if int(row["chunk_layout_version"]) == 2]
                if len(row_aware_chunks) < 2:
                    raise AssertionError(
                        "The packaged DOCX table was not divided into multiple row-aware chunks."
                    )
                seen_rows = []
                for chunk in row_aware_chunks:
                    excerpt = str(chunk["excerpt"] or "")
                    context = str(chunk["chunk_context"] or "")
                    if not excerpt.startswith("Row "):
                        raise AssertionError(f"Row-aware chunk does not start at a complete table row: {excerpt[:80]!r}")
                    if "Headers (source-confirmed: source-marked):" not in context:
                        raise AssertionError("A row-aware DOCX chunk lost its genuine source header.")
                    if "Document section: Packaged DOCX illustration" not in context:
                        raise AssertionError("A row-aware DOCX chunk lost its section heading.")
                    seen_rows.extend(
                        line.split('"', 4)[3]
                        for line in excerpt.splitlines()
                        if line.startswith("Row ")
                    )
                if seen_rows != [f"PACKAGED-ROW-{number:03d}" for number in range(1, 25)]:
                    raise AssertionError(f"Packaged table rows were split, lost or reordered: {seen_rows}")
                docx_chunk_snapshot = [
                    (
                        int(row["chunk_number"]), int(row["start_offset"]),
                        int(row["end_offset"]), str(row["chunk_context"]),
                        int(row["chunk_layout_version"]), str(row["excerpt"]),
                    )
                    for row in docx_chunks
                ]
                for source_path, source_hash, profile, block_version, serializer_version, _document_id in source_extractions:
                    if len(source_hash) != 64 or len(profile) != 64:
                        raise AssertionError(f"Missing source or profile SHA-256 for {source_path}")
                    if block_version < 1 or serializer_version < 1:
                        raise AssertionError(f"Invalid extraction contract versions for {source_path}")
                for source_path, block_index, block_type, start_offset, end_offset, extracted_text in source_block_rows:
                    if block_index < 0 or start_offset < 0 or end_offset <= start_offset:
                        raise AssertionError(f"Invalid block ordering/offsets for {source_path}")
                    if end_offset > len(extracted_text) or block_type not in {"text", "table", "image"}:
                        raise AssertionError(f"Block span/type is invalid for {source_path}")
                structural_snapshot = [
                    (row[0], row[1], row[2], int(count[1]))
                    for row, count in zip(source_extractions, source_block_counts)
                ]
                if len(image_assets) != 2 or len(image_occurrences) != 4:
                    raise AssertionError(
                        f"Expected durable shared and PDF image records: "
                        f"assets={len(image_assets)}, occurrences={len(image_occurrences)}"
                    )
                for content_hash, media_type, byte_size, data in image_assets:
                    if len(data) != byte_size or hashlib.sha256(data).hexdigest() != content_hash:
                        raise AssertionError(f"Image asset failed its content hash: {content_hash}")
                    if not media_type.startswith("image/"):
                        raise AssertionError(f"Invalid image media type: {media_type}")
                docx_images = [row for row in image_occurrences if row[0].startswith("paragraph")]
                epub_images = [row for row in image_occurrences if row[0].startswith("EPUB chapter")]
                pdf_images = [row for row in image_occurrences if row[0].startswith("PDF page")]
                standalone_images = [row for row in image_occurrences if row[0].startswith("standalone image")]
                if not (docx_images and epub_images and pdf_images and standalone_images):
                    raise AssertionError(f"Missing format-specific image provenance: {image_occurrences}")
                shared_hashes = {
                    row[5] for row in [*docx_images, *epub_images, *standalone_images]
                }
                if len(shared_hashes) != 1:
                    raise AssertionError(
                        f"Identical DOCX/EPUB/standalone image bytes were not deduplicated: {shared_hashes}"
                    )
                pdf_hashes = {row[5] for row in pdf_images}
                if not pdf_hashes or shared_hashes.intersection(pdf_hashes):
                    raise AssertionError(f"PDF image asset did not remain independently identified: {pdf_hashes}")
                if not any("Packaged DOCX illustration" in row[1] or row[1] == "Packaged DOCX illustration" for row in docx_images):
                    # DOCX image section is recorded as its nearest heading.
                    raise AssertionError(f"DOCX image section was not preserved: {docx_images}")
                if not any(row[1] == "EPUB illustration chapter" and row[3] == "Packaged EPUB heart illustration." for row in epub_images):
                    raise AssertionError(f"EPUB chapter/caption association was not preserved: {epub_images}")

                # Deliberately remove every original source before restarting.
                for source in docs.iterdir():
                    source.unlink()
                stop_process(process)
                process = None
                log_handle.close()
                log_handle = None
                print(
                    "Packaged /reindex imported PDF, DOCX, HTML, CSV, Markdown, EPUB, XLSX and ODS; "
                    "verified spreadsheet formulas/cached values and table content in SQLite."
                )
            else:
                if health.get("documents") != 9:
                    raise AssertionError(f"Documents did not survive restart: {health}")
                if health.get("chunks", 0) < 2 or health.get("cached_rows", 0) < 2:
                    raise AssertionError(f"Stored embeddings/cache did not survive restart: {health}")
                if health.get("readiness") != "ready" or not health.get("cache_ready"):
                    raise AssertionError(f"Cache was not rebuilt from SQLite: {health}")
                with sqlite3.connect(database_path) as db:
                    count = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
                    image_assets = db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0]
                    image_occurrences = db.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0]
                    source_extraction_count = db.execute("SELECT COUNT(*) FROM source_extractions").fetchone()[0]
                    source_block_counts = db.execute(
                        "SELECT source_path, COUNT(*) FROM source_blocks GROUP BY source_path ORDER BY source_path"
                    ).fetchall()
                    source_hash_rows = db.execute(
                        """
                        SELECT source_path, source_sha256, extraction_profile,
                               (SELECT COUNT(*) FROM source_blocks AS sb
                                WHERE sb.source_path = source_extractions.source_path)
                        FROM source_extractions ORDER BY source_path
                        """
                    ).fetchall()
                    hash_rows = db.execute(
                        "SELECT content_hash, byte_size, data FROM image_assets"
                    ).fetchall()
                    restarted_docx_chunks = db.execute(
                        """
                        SELECT c.chunk_number, c.start_offset, c.end_offset,
                               c.chunk_context, c.chunk_layout_version,
                               substr(d.extracted_text, c.start_offset + 1,
                                      c.end_offset - c.start_offset) AS excerpt
                        FROM chunks AS c
                        JOIN documents AS d ON d.id = c.document_id
                        WHERE d.filename = 'packaged-reference.docx'
                        ORDER BY c.chunk_number
                        """
                    ).fetchall()
                if count != 9 or image_assets != 2 or image_occurrences != 4:
                    raise AssertionError(
                        f"Expected nine documents, durable image assets and four occurrences; "
                        f"found documents={count}, assets={image_assets}, occurrences={image_occurrences}"
                    )
                if source_extraction_count != 9 or len(source_block_counts) != 9:
                    raise AssertionError(
                        "Source-specific structure did not survive packaged restart: "
                        f"extractions={source_extraction_count}, block_collections={len(source_block_counts)}"
                    )
                restarted_snapshot = [
                    (row[0], row[1], row[2], int(row[3]))
                    for row in source_hash_rows
                ]
                if restarted_snapshot != structural_snapshot:
                    raise AssertionError("Source hashes, extraction profiles or block counts changed across restart.")
                restarted_docx_snapshot = [
                    (
                        int(row[0]), int(row[1]), int(row[2]),
                        str(row[3]), int(row[4]), str(row[5]),
                    )
                    for row in restarted_docx_chunks
                ]
                if restarted_docx_snapshot != docx_chunk_snapshot:
                    raise AssertionError("Row-aware DOCX chunks/context did not survive restart and source deletion.")
                for content_hash, byte_size, data in hash_rows:
                    if len(data) != byte_size or hashlib.sha256(data).hexdigest() != content_hash:
                        raise AssertionError(f"Image BLOB did not survive restart intact: {content_hash}")
                print(
                    "Restart loaded all nine documents and their searchable vectors "
                    "from SQLite after the original PDF/DOCX/HTML/CSV/Markdown/EPUB/XLSX/ODS files were deleted."
                )
                stop_process(process)
                process = None
                log_handle.close()
                log_handle = None
    finally:
        if process is not None:
            stop_process(process)
        if log_handle is not None:
            log_handle.close()
        embedding_server.shutdown()
        embedding_server.server_close()
        embedding_thread.join(timeout=5)

    print("Packaged executable ingestion and restart-persistence smoke test passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
