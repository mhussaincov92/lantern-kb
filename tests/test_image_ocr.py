"""Deterministic tests for bounded local OCR of standalone raster images."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

import image_ocr


class FakeRapidOcr:
    def __init__(self, texts):
        self.texts = iter(texts)
        self.frame_sizes = []

    def __call__(self, image):
        self.frame_sizes.append(image.size)
        return SimpleNamespace(
            txts=[next(self.texts)],
            scores=[0.91],
            boxes=[],
        )


class StandaloneImageOcrTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def _png(self, name="scan.png", *, size=(320, 100), colour="white"):
        path = self.root / name
        image = Image.new("RGB", size, colour)
        try:
            image.save(path, format="PNG")
        finally:
            image.close()
        return path

    def test_png_text_and_confidence_are_returned_with_engine_identity(self):
        path = self._png()
        engine = FakeRapidOcr(["Local scan says keep the gate clear."])

        with patch("pdf_ocr._load_rapid_ocr", return_value=engine) as loader:
            result = image_ocr.recognize_image_file(path, language="en")

        loader.assert_called_once_with("en")
        self.assertEqual(engine.frame_sizes, [(320, 100)])
        self.assertEqual(result.text, "Local scan says keep the gate clear.")
        self.assertEqual(result.engine, "RapidOCR")
        self.assertAlmostEqual(result.mean_confidence, 0.91)
        self.assertEqual((result.frames_processed, result.frames_total), (1, 1))

    def test_animated_gif_frames_are_processed_sequentially(self):
        path = self.root / "two-frame.gif"
        frames = [Image.new("RGB", (120, 50), colour) for colour in ("white", "black")]
        try:
            frames[0].save(
                path,
                format="GIF",
                save_all=True,
                append_images=frames[1:],
                duration=100,
                loop=0,
            )
        finally:
            for frame in frames:
                frame.close()

        engine = FakeRapidOcr(["First frame text.", "Second frame text."])
        with patch("pdf_ocr._load_rapid_ocr", return_value=engine):
            result = image_ocr.recognize_image_file(path, max_frames=2)

        self.assertEqual(len(engine.frame_sizes), 2)
        self.assertEqual(
            result.text,
            "Frame 1:\nFirst frame text.\n\nFrame 2:\nSecond frame text.",
        )
        self.assertEqual((result.frames_processed, result.frames_total), (2, 2))
        self.assertAlmostEqual(result.mean_confidence, 0.91)

    def test_frame_limit_is_reported_in_the_result(self):
        path = self.root / "three-frame.gif"
        frames = [Image.new("RGB", (100, 50), colour) for colour in ("white", "black", "white")]
        try:
            frames[0].save(
                path,
                format="GIF",
                save_all=True,
                append_images=frames[1:],
                duration=100,
                loop=0,
            )
        finally:
            for frame in frames:
                frame.close()

        engine = FakeRapidOcr(["First frame text."])
        with patch("pdf_ocr._load_rapid_ocr", return_value=engine):
            result = image_ocr.recognize_image_file(path, max_frames=1)

        self.assertEqual(result.frames_processed, 1)
        self.assertEqual(result.frames_total, 3)
        self.assertEqual(len(engine.frame_sizes), 1)

    def test_svg_is_rejected_before_loading_ocr_runtime(self):
        path = self.root / "diagram.svg"
        path.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")

        with patch("pdf_ocr._load_rapid_ocr") as loader:
            with self.assertRaisesRegex(ValueError, "vector and unapproved formats"):
                image_ocr.recognize_image_file(path)
        loader.assert_not_called()

    def test_extension_and_actual_image_signature_must_match(self):
        path = self._png("not-a-jpeg.jpg")

        with patch("pdf_ocr._load_rapid_ocr") as loader:
            with self.assertRaisesRegex(ValueError, "does not match"):
                image_ocr.recognize_image_file(path)
        loader.assert_not_called()

    def test_pixel_limit_is_checked_before_loading_the_engine(self):
        path = self._png(size=(1200, 1000))

        with patch("pdf_ocr._load_rapid_ocr") as loader:
            with self.assertRaisesRegex(ValueError, "pixel safety limit"):
                image_ocr.recognize_image_file(path, max_image_pixels=1_000_000)
        loader.assert_not_called()

    def test_source_byte_limit_is_checked_before_loading_the_engine(self):
        path = self._png()
        with patch("pdf_ocr._load_rapid_ocr") as loader:
            with self.assertRaisesRegex(ValueError, "source exceeds"):
                image_ocr.recognize_image_file(path, max_source_bytes=8)
        loader.assert_not_called()

    def test_invalid_runtime_limits_are_rejected(self):
        path = self._png()
        for kwargs in (
            {"max_image_pixels": True},
            {"max_image_pixels": 999_999},
            {"max_frames": 0},
            {"max_frames": 21},
            {"language": ""},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    image_ocr.recognize_image_file(path, **kwargs)

    def test_corrupt_image_fails_cleanly_without_mutating_source(self):
        path = self.root / "corrupt.png"
        original = b"not a real PNG"
        path.write_bytes(original)

        with patch("pdf_ocr._load_rapid_ocr") as loader:
            with self.assertRaises(RuntimeError):
                image_ocr.recognize_image_file(path)
        loader.assert_not_called()
        self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
