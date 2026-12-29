"""Runtime safety and lazy-import tests for the optional local OCR stage."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest

import pdf_ocr
from pdf_adapters.rapidocr_adapter import RapidOcrAdapter


class PdfOcrRuntimeSafetyTests(unittest.TestCase):
    def test_ocr_imports_do_not_load_native_runtime_packages(self):
        source_root = Path(__file__).resolve().parents[1]
        code = (
            "import sys; "
            "import pdf_adapters; "
            "import pdf_ocr; "
            "forbidden = ('rapidocr', 'onnxruntime', 'pypdfium2', 'cv2', 'PIL'); "
            "loaded = [name for name in forbidden if name in sys.modules]; "
            "assert not loaded, f'Optional OCR imports were eager: {loaded}'"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=source_root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f"Lazy-import subprocess failed.\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
        )

    def test_invalid_dpi_is_rejected_before_pdf_renderer_load(self):
        with self.assertRaisesRegex(ValueError, "DPI"):
            pdf_ocr.PdfOcrSession(Path("does-not-need-to-exist.pdf"), dpi=72)

    def test_invalid_pixel_budget_is_rejected_before_pdf_renderer_load(self):
        with self.assertRaisesRegex(ValueError, "max_page_pixels"):
            pdf_ocr.PdfOcrSession(
                Path("does-not-need-to-exist.pdf"),
                max_page_pixels=999_999,
            )

    def test_adapter_version_fingerprint_includes_all_native_runtime_packages(self):
        fingerprint = RapidOcrAdapter.adapter_version
        for distribution in (
            "rapidocr=",
            "onnxruntime=",
            "pypdfium2=",
            "opencv-python-headless=",
        ):
            with self.subTest(distribution=distribution):
                self.assertIn(distribution, fingerprint)

    def test_model_bundle_rejects_missing_component(self):
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            pdf_ocr._verify_model_bundle({})


if __name__ == "__main__":
    unittest.main()
