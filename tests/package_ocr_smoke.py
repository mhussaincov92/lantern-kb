"""Exercise real local OCR inside the frozen Windows LanternKB executable.

The test creates disposable image-only and mixed-page PDFs, runs the EXE
against a local embedding stub, and verifies recovered text/provenance in
SQLite. It does not use cloud OCR, a live Ollama instance, or user data.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import tempfile
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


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


def process_tree_memory_metrics(root_pid: int) -> dict[str, int | list[int]]:
    """Measure the frozen one-file app and its worker child processes."""
    if os.name != "nt":
        raise RuntimeError("The packaged OCR memory probe requires Windows.")
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    invalid_handle = wintypes.HANDLE(-1).value
    if snapshot == invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        parent_by_pid: dict[int, int] = {}
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parent_by_pid[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)

    process_ids = {int(root_pid)}
    changed = True
    while changed:
        changed = False
        for process_id, parent_id in parent_by_pid.items():
            if parent_id in process_ids and process_id not in process_ids:
                process_ids.add(process_id)
                changed = True

    current_working_set = 0
    summed_peak_working_set = 0
    private_usage = 0
    measured_ids: list[int] = []
    for process_id in sorted(process_ids):
        handle = kernel32.OpenProcess(0x0400, False, process_id)  # PROCESS_QUERY_INFORMATION
        if not handle:
            if process_id == root_pid:
                raise ctypes.WinError(ctypes.get_last_error())
            continue
        try:
            counters = PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(counters)
            if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                if process_id == root_pid:
                    raise ctypes.WinError(ctypes.get_last_error())
                continue
            measured_ids.append(process_id)
            current_working_set += int(counters.WorkingSetSize)
            summed_peak_working_set += int(counters.PeakWorkingSetSize)
            private_usage += int(counters.PrivateUsage)
        finally:
            kernel32.CloseHandle(handle)

    if not measured_ids:
        raise RuntimeError("Could not measure the frozen application's process tree.")
    return {
        "process_count": len(measured_ids),
        "process_ids": measured_ids,
        "working_set_bytes": current_working_set,
        "sum_process_peak_working_set_bytes": summed_peak_working_set,
        "private_usage_bytes": private_usage,
    }


def directory_size_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


_OCR_TIMING = re.compile(
    r"PDF OCR page completed: page=(\d+) pixels=(\d+) "
    r"render_ms=([0-9.]+) recognition_ms=([0-9.]+) "
    r"total_ms=([0-9.]+) mean_confidence=([^\s]+)"
)


def parse_ocr_timings(log_text: str) -> list[dict[str, float | int | str]]:
    return [
        {
            "page": int(match.group(1)),
            "pixels": int(match.group(2)),
            "render_ms": float(match.group(3)),
            "recognition_ms": float(match.group(4)),
            "total_ms": float(match.group(5)),
            "mean_confidence": match.group(6),
        }
        for match in _OCR_TIMING.finditer(log_text)
    ]


def create_scanned_pdf(path: Path, page_lines: tuple[tuple[str, ...], ...]) -> None:
    """Create a real image-only, multi-page PDF using large, clear text."""
    font_path = Path("C:/Windows/Fonts/arial.ttf")
    if not font_path.is_file():
        raise RuntimeError("The Windows OCR smoke test requires the Arial font.")
    font = ImageFont.truetype(str(font_path), 72)
    pages = []
    for lines in page_lines:
        # Size each synthetic scan to its longest line. A fixed-width image
        # clipped the final word of long acceptance phrases at the right edge,
        # which made the OCR test fail for pixels that were never in the PDF.
        probe = Image.new("RGB", (1, 1), "white")
        probe_draw = ImageDraw.Draw(probe)
        widest_line = max(
            (probe_draw.textbbox((0, 0), line, font=font)[2] for line in lines),
            default=0,
        )
        probe.close()
        image_width = max(1800, 100 + widest_line + 200)
        image = Image.new("RGB", (image_width, 1200), "white")
        draw = ImageDraw.Draw(image)
        y = 220
        for line in lines:
            draw.text((100, y), line, fill="black", font=font)
            y += 180
        pages.append(image)

    try:
        with path.open("wb") as handle:
            pages[0].save(
                handle,
                format="PDF",
                resolution=220.0,
                save_all=True,
                append_images=pages[1:],
            )
    finally:
        for image in pages:
            image.close()


def create_rotated_region_pdf(path: Path) -> None:
    """Create a page with a genuinely sideways table embedded in normal prose."""
    font_path = Path("C:/Windows/Fonts/arial.ttf")
    if not font_path.is_file():
        raise RuntimeError("The Windows OCR smoke test requires the Arial font.")

    page_image = Image.new("RGB", (2200, 2400), "white")
    page_draw = ImageDraw.Draw(page_image)
    page_title = ImageFont.truetype(str(font_path), 58)
    body_font = ImageFont.truetype(str(font_path), 38)
    table_font = ImageFont.truetype(str(font_path), 42)
    page_draw.text(
        (70, 150), "ROTATED REGION OCR RECOVERY TEST",
        fill="black", font=page_title,
    )
    page_draw.text(
        (70, 270),
        "The following register was scanned sideways inside an upright page.",
        fill="black", font=body_font,
    )
    page_draw.text(
        (70, 345),
        "LanternKB must recover the table without losing this heading.",
        fill="black", font=body_font,
    )

    rows = (
        "ZONE | ASSET | VALUE | TIME | ACTION",
        "A-1 | PMP-1O | 0.84 bar | 06:15 | RECHECK",
        "A-2 | PMP-10 | 0.48 bar | 06:45 | RELEASE",
        "B-4 | VAL-08 | 1204.50 L | 07:10 | HOLD",
        "C-2 | VAL-O8 | 1204.05 L | 07:25 | REVIEW",
        "REFERENCE | ROTATED-REGION-ACCEPTANCE-27 | KEEP DISTINCT",
    )
    probe = Image.new("RGB", (1, 1), "white")
    try:
        probe_draw = ImageDraw.Draw(probe)
        widest_line = max(
            probe_draw.textbbox((0, 0), line, font=table_font)[2]
            for line in rows
        )
    finally:
        probe.close()

    table_width = max(1300, 70 + widest_line + 100)
    table_height = 650
    table = Image.new("RGB", (table_width, table_height), "white")
    table_draw = ImageDraw.Draw(table)
    y = 42
    try:
        for row_number, line in enumerate(rows):
            table_draw.text((35, y), line, fill="black", font=table_font)
            y += 96
            if row_number < len(rows) - 1:
                table_draw.line(
                    (25, y - 12, table_width - 25, y - 12),
                    fill="#777777",
                    width=2,
                )
        rotated_table = table.rotate(90, expand=True)
        try:
            page_image.paste(rotated_table, (65, 500))
        finally:
            rotated_table.close()
    finally:
        table.close()

    try:
        with path.open("wb") as handle:
            page_image.save(handle, format="PDF", resolution=220.0)
    finally:
        page_image.close()


def create_native_pdf(path: Path, text: str) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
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
    page[NameObject("/Resources")] = resources
    stream = DecodedStreamObject()
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream.set_data(f"BT /F1 14 Tf 60 700 Td ({escaped}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)


def create_mixed_pdf(path: Path, native_pdf: Path, scanned_pdf: Path) -> None:
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(str(native_pdf)))
    scanned_reader = PdfReader(str(scanned_pdf))
    writer.add_page(scanned_reader.pages[0])
    with path.open("wb") as handle:
        writer.write(handle)


def request_json(
    url: str,
    method: str = "GET",
    timeout: float = 10,
) -> dict:
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def wait_for_health(process: subprocess.Popen, port: int, log_path: Path) -> dict:
    deadline = time.monotonic() + 90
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
        process.wait(timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def normalise(value: str) -> str:
    return "".join(character for character in value.upper() if character.isalnum())


def assert_no_extracted_onnx_models(
    runtime_roots_before: set[Path],
) -> tuple[Path, ...]:
    """Prove the running one-file app did not unpack model files to disk."""
    runtime_roots = (
        set(Path(tempfile.gettempdir()).glob("_MEI*")) - runtime_roots_before
    )
    if not runtime_roots:
        raise AssertionError(
            "Could not locate the new PyInstaller one-file runtime directory."
        )

    expected_models = {
        "PP-OCRv6_det_small.onnx",
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "PP-OCRv6_rec_small.onnx",
    }
    extracted = []
    for runtime_root in runtime_roots:
        for model_name in expected_models:
            extracted.extend(runtime_root.rglob(model_name))
    if extracted:
        sample = ", ".join(str(path) for path in extracted)
        raise AssertionError(
            "Bundled OCR model files were extracted to disk instead of loaded "
            f"from the embedded in-memory bundle: {sample}"
        )
    return tuple(sorted(runtime_roots))


def main() -> int:
    if len(os.sys.argv) != 2:
        raise SystemExit("Usage: package_ocr_smoke.py PATH_TO_LANTERNKB_EXE")

    executable = Path(os.sys.argv[1]).resolve()
    if not executable.is_file():
        raise SystemExit(f"Executable not found: {executable}")

    root = Path(os.environ.get("RUNNER_TEMP", Path.cwd())) / "lanternkb-ocr-smoke"
    if root.exists():
        import shutil
        shutil.rmtree(root)
    stage = root / "LanternKB Application Ω with spaces"
    docs = root / "Scanned documents"
    data = root / "User data"
    stage.mkdir(parents=True)
    docs.mkdir(parents=True)
    data.mkdir(parents=True)

    import shutil
    staged_executable = stage / executable.name
    shutil.copy2(executable, staged_executable)

    scanned_pdf = docs / "packaged-scanned-only.pdf"
    mixed_pdf = docs / "packaged-mixed.pdf"
    rotated_pdf = docs / "packaged-rotated-region.pdf"
    native_pdf = root / "native-page.pdf"
    scanned_page_pdf = root / "mixed-scanned-page.pdf"

    create_scanned_pdf(
        scanned_pdf,
        (
            ("LANTERN OCR SCANNED PAGE ONE", "THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG"),
            ("LANTERN OCR SCANNED PAGE TWO", "SECOND PAGE TEXT MUST ALSO BE RECOVERED"),
        ),
    )
    create_native_pdf(
        native_pdf,
        "This selectable native PDF page must remain intact when the next page is scanned.",
    )
    create_scanned_pdf(
        scanned_page_pdf,
        (("MIXED PDF SCANNED PAGE", "NATIVE AND SCANNED TEXT BELONG TO ONE DOCUMENT"),),
    )
    create_mixed_pdf(mixed_pdf, native_pdf, scanned_page_pdf)
    create_rotated_region_pdf(rotated_pdf)

    # A separate raster image exercises the same bundled local OCR engine
    # without a PDF renderer or a cloud service.
    standalone_image = docs / "packaged-standalone-scan.png"
    image_font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 72)
    image = Image.new("RGB", (1800, 700), "white")
    try:
        draw = ImageDraw.Draw(image)
        draw.text((80, 180), "LANTERN STANDALONE IMAGE OCR", fill="black", font=image_font)
        draw.text((80, 330), "THE ORIGINAL IMAGE MUST REMAIN IN SQLITE", fill="black", font=image_font)
        image.save(standalone_image, format="PNG")
    finally:
        image.close()

    embedding_server = ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
    embedding_thread = threading.Thread(
        target=embedding_server.serve_forever, daemon=True
    )
    embedding_thread.start()

    app_port = free_port()
    database_path = data / "ocr-smoke.sqlite3"
    config = {
        "paths": {
            "documents_directory": str(docs),
            "database_file": str(database_path),
        },
        "server": {"host": "127.0.0.1", "port": app_port},
        "ingestion": {
            "pdf_layout_adapter": "pdfplumber",
            "pdf_ocr": {
                "enabled": True,
                "adapter": "rapidocr",
                "language": "en",
                "dpi": 220,
                "max_page_pixels": 12_000_000,
                "max_pages": 20,
            },
            "image_ocr": {
                "enabled": True,
                "adapter": "rapidocr",
                "language": "en",
                "max_image_pixels": 12_000_000,
                "max_frames": 10,
            },
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            },
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{embedding_server.server_port}",
            "embedding_model": "ci-test-embedding",
            "default_model": "ci-test-chat-model",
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
            "document_embedding_read_seconds": 10,
            "query_embedding_seconds": 5,
        },
        "logging": {"level": "INFO"},
    }
    (stage / "lantern_kb.json").write_text(
        json.dumps(config, indent=2), encoding="utf-8"
    )

    runtime_roots_before = set(Path(tempfile.gettempdir()).glob("_MEI*"))
    process = None
    log_handle = None
    try:
        log_path = root / "lanternkb-ocr.log"
        log_handle = log_path.open("w", encoding="utf-8")
        process_started = time.perf_counter()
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
        startup_seconds = time.perf_counter() - process_started
        if health.get("status") != "ok":
            raise AssertionError(f"Unexpected health response: {health}")

        # This is the test client's HTTP wait for the complete /reindex batch,
        # not an OCR engine timeout. Two rendered PDFs can take longer than
        # the short default used by health checks on slower Windows runners.
        reindex_started = time.perf_counter()
        result = request_json(
            f"http://127.0.0.1:{app_port}/reindex",
            method="POST",
            timeout=300,
        )
        reindex_seconds = time.perf_counter() - reindex_started
        if result.get("status") != "imported" or result.get("new_documents") != 4:
            app_log = log_path.read_text(encoding="utf-8", errors="replace")
            raise AssertionError(
                f"OCR smoke reindex did not import three PDFs and the standalone image: {result}\n"
                f"Frozen executable application log:\n{app_log[-20000:]}"
            )
        if result.get("failed_sources", 0) or result.get("indexing_failures", 0):
            raise AssertionError(f"OCR smoke import reported failures: {result}")

        with sqlite3.connect(database_path) as db:
            rows = db.execute(
                "SELECT filename, extracted_text FROM documents ORDER BY filename"
            ).fetchall()
            block_rows = db.execute(
                """
                SELECT sf.path, sb.page_number, sb.block_json
                FROM source_blocks AS sb
                JOIN source_files AS sf ON sf.path = sb.source_path
                ORDER BY sf.path, sb.block_index
                """
            ).fetchall()

        stored = {filename: text for filename, text in rows}
        scanned_text = stored.get(scanned_pdf.name, "")
        mixed_text = stored.get(mixed_pdf.name, "")
        standalone_image_text = stored.get(standalone_image.name, "")
        rotated_text = stored.get(rotated_pdf.name, "")
        scanned_normalised = normalise(scanned_text)
        mixed_normalised = normalise(mixed_text)
        standalone_image_normalised = normalise(standalone_image_text)
        rotated_normalised = normalise(rotated_text)

        required_scanned_phrases = (
            "LANTERN OCR SCANNED PAGE ONE",
            "THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG",
            "LANTERN OCR SCANNED PAGE TWO",
            "SECOND PAGE TEXT MUST ALSO BE RECOVERED",
        )
        for phrase in required_scanned_phrases:
            if normalise(phrase) not in scanned_normalised:
                raise AssertionError(
                    f"Image-only PDF OCR did not recover {phrase!r}. "
                    f"Stored text: {scanned_text!r}"
                )

        native_phrase = "This selectable native PDF page must remain intact when the next page is scanned."
        scanned_mixed_phrase = "NATIVE AND SCANNED TEXT BELONG TO ONE DOCUMENT"
        if native_phrase not in mixed_text:
            raise AssertionError(
                f"Mixed PDF lost its native text. Stored text: {mixed_text!r}"
            )
        if normalise(scanned_mixed_phrase) not in mixed_normalised:
            raise AssertionError(
                f"Mixed PDF did not OCR its scanned page. Stored text: {mixed_text!r}"
            )
        if "ROTATEDREGIONACCEPTANCE27" not in rotated_normalised:
            raise AssertionError(
                "The embedded sideways table was not recovered. "
                f"Stored text: {rotated_text!r}"
            )
        if "ROTATED REGION OCR RECOVERY TEST" not in rotated_text:
            raise AssertionError(
                "The upright page heading was lost during rotated-region OCR. "
                f"Stored text: {rotated_text!r}"
            )
        for phrase in (
            "LANTERN STANDALONE IMAGE OCR",
            "THE ORIGINAL IMAGE MUST REMAIN IN SQLITE",
        ):
            if normalise(phrase) not in standalone_image_normalised:
                raise AssertionError(
                    f"Standalone-image OCR did not recover {phrase!r}. "
                    f"Stored text: {standalone_image_text!r}"
                )

        scanned_blocks = [
            (page_number, json.loads(block_json))
            for source_path, page_number, block_json in block_rows
            if Path(source_path).name == scanned_pdf.name
        ]
        mixed_blocks = [
            (page_number, json.loads(block_json))
            for source_path, page_number, block_json in block_rows
            if Path(source_path).name == mixed_pdf.name
        ]
        scanned_ocr_pages = {
            page_number for page_number, block in scanned_blocks
            if block.get("kind") == "ocr"
        }
        mixed_ocr_pages = {
            page_number for page_number, block in mixed_blocks
            if block.get("kind") == "ocr"
        }
        rotated_blocks = [
            json.loads(block_json)
            for source_path, _page_number, block_json in block_rows
            if Path(source_path).name == rotated_pdf.name
        ]
        rotated_ocr_blocks = [
            block for block in rotated_blocks
            if block.get("kind") == "ocr"
        ]
        if not any(
            "vertical_region_rotation_" in block.get("location", "")
            for block in rotated_ocr_blocks
        ):
            raise AssertionError(
                "Sideways-region recovery was not recorded in SQLite provenance: "
                f"{rotated_ocr_blocks!r}"
            )

        standalone_image_blocks = [
            json.loads(block_json)
            for source_path, _page_number, block_json in block_rows
            if Path(source_path).name == standalone_image.name
        ]
        standalone_ocr_blocks = [
            block for block in standalone_image_blocks
            if block.get("ocr_text")
        ]
        if len(standalone_ocr_blocks) != 1:
            raise AssertionError(
                "Standalone-image OCR provenance was not persisted in SQLite."
            )
        standalone_ocr = standalone_ocr_blocks[0]
        if standalone_ocr.get("ocr_engine") != "RapidOCR":
            raise AssertionError(
                f"Unexpected standalone image OCR engine metadata: {standalone_ocr!r}"
            )
        if "OCR language en" not in standalone_ocr.get("location", ""):
            raise AssertionError(
                f"Standalone image OCR language provenance is missing: {standalone_ocr!r}"
            )
        if not standalone_ocr.get("asset_id"):
            raise AssertionError(
                "Standalone-image OCR did not retain its original image asset."
            )
        if not {1, 2}.issubset(scanned_ocr_pages):
            raise AssertionError(
                f"Scanned PDF OCR page provenance is incomplete: {scanned_ocr_pages}"
            )
        if 2 not in mixed_ocr_pages:
            raise AssertionError(
                f"Mixed PDF OCR page provenance is missing page 2: {mixed_ocr_pages}"
            )
        if 1 in mixed_ocr_pages:
            raise AssertionError(
                "The selectable native page was unnecessarily OCR-processed."
            )

        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        page_timings = parse_ocr_timings(log_text)
        if len(page_timings) < 4:
            raise AssertionError(
                "Expected per-page timing for four scanned pages; "
                f"found {page_timings}."
            )
        memory = process_tree_memory_metrics(process.pid)
        runtime_roots = assert_no_extracted_onnx_models(runtime_roots_before)
        temporary_bytes = sum(directory_size_bytes(path) for path in runtime_roots)
        executable_bytes = staged_executable.stat().st_size
        if not executable_bytes or not memory["sum_process_peak_working_set_bytes"] or not temporary_bytes:
            raise AssertionError("Package, memory or temporary-footprint measurements were empty.")
        metrics = {
            "executable_bytes": executable_bytes,
            "cold_start_seconds": round(startup_seconds, 3),
            "two_pdf_reindex_seconds": round(reindex_seconds, 3),
            "ocr_page_count": len(page_timings),
            "ocr_page_total_ms": [round(item["total_ms"], 2) for item in page_timings],
            "ocr_page_render_ms": [round(item["render_ms"], 2) for item in page_timings],
            "ocr_page_recognition_ms": [round(item["recognition_ms"], 2) for item in page_timings],
            "process_count": memory["process_count"],
            "process_ids": memory["process_ids"],
            "sum_process_peak_working_set_bytes": memory["sum_process_peak_working_set_bytes"],
            "process_tree_working_set_bytes": memory["working_set_bytes"],
            "process_tree_private_usage_bytes": memory["private_usage_bytes"],
            "pyinstaller_temporary_bytes": temporary_bytes,
        }
        print("OCR PACKAGE METRICS " + json.dumps(metrics, sort_keys=True))
        print(
            "PASS: frozen Windows executable recovered image-only PDF pages, "
            "a sideways embedded text region, and a standalone raster image; "
            "retained native text in a mixed PDF; persisted correction provenance "
            "and the original image asset; "
            "logged PDF page timings, measured memory/package footprint, ran from "
            "a spaced Unicode path, and did not extract ONNX model files to disk."
        )
    finally:
        if process is not None:
            stop_process(process)
        if log_handle is not None:
            log_handle.close()
        embedding_server.shutdown()
        embedding_server.server_close()
        embedding_thread.join(timeout=5)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
