"""Tests for packaging and loading OCR model weights from memory."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
import zlib
from unittest.mock import patch

try:
    from omegaconf import OmegaConf
except ImportError:  # Optional OCR test dependency.
    OmegaConf = None

import pdf_ocr
from tools import embed_ocr_models


class FakeInferenceSession:
    def __init__(self, model_bytes: bytes, *, providers: list[str]):
        self.model_bytes = model_bytes
        self.providers = providers


class FakeOnnxRuntime:
    InferenceSession = FakeInferenceSession


class FakeRapidOcrEngine:
    def __init__(self, *, params):
        self.params = params
        if OmegaConf is None:
            raise RuntimeError("Install the optional OCR extra to exercise OmegaConf wiring.")
        self.cfg = OmegaConf.create({"Det": {}, "Cls": {}, "Rec": {}})


class InMemorySessionInjectionTests(unittest.TestCase):
    @unittest.skipUnless(OmegaConf is not None, "Install the optional OCR extra for OmegaConf injection coverage.")
    def test_rapidocr_receives_onnx_sessions_created_from_bytes(self):
        model_bytes = {
            "PP-OCRv6_det_small.onnx": b"detector-model-bytes",
            "ch_ppocr_mobile_v2.0_cls_mobile.onnx": b"classifier-model-bytes",
            "PP-OCRv6_rec_small.onnx": b"recogniser-model-bytes",
        }

        engine = pdf_ocr._create_in_memory_rapid_ocr(
            FakeRapidOcrEngine,
            FakeOnnxRuntime,
            "fr",
            model_bytes,
        )

        self.assertEqual(engine.params["Det.lang_type"], "fr")
        self.assertEqual(engine.params["Rec.lang_type"], "fr")
        self.assertEqual(
            set(engine.params),
            {"Det.lang_type", "Rec.lang_type", "Global.use_cls"},
            "Model type/version must come from RapidOCR's pinned defaults; keep its 0/180 classifier enabled.",
        )
        for component, filename in pdf_ocr._MODEL_COMPONENTS.items():
            session = getattr(engine.cfg, component).session
            self.assertIsInstance(session, FakeInferenceSession)
            self.assertEqual(session.model_bytes, model_bytes[filename])
            self.assertEqual(session.providers, ["CPUExecutionProvider"])



class ModelIntegrityTests(unittest.TestCase):
    def test_model_bytes_are_checked_against_pinned_release_hashes(self):
        model_bytes = {}
        original_hashes = pdf_ocr._MODEL_SHA256.copy()
        for filename in pdf_ocr._MODEL_COMPONENTS.values():
            payload = f"verified:{filename}".encode("utf-8")
            model_bytes[filename] = payload

        expected_hashes = {
            filename: hashlib.sha256(payload).hexdigest()
            for filename, payload in model_bytes.items()
        }
        with patch.object(pdf_ocr, "_MODEL_SHA256", expected_hashes):
            pdf_ocr._verify_model_bundle(model_bytes)

            corrupted = dict(model_bytes)
            corrupted[next(iter(corrupted))] += b"-tampered"
            with self.assertRaisesRegex(RuntimeError, "SHA-256 integrity check"):
                pdf_ocr._verify_model_bundle(corrupted)

        self.assertEqual(set(original_hashes), set(expected_hashes))


class EmbeddedModelModuleTests(unittest.TestCase):
    def test_generated_module_decodes_model_bytes_and_checks_hashes(self):
        model_bytes = {
            "detector.onnx": b"detector-test-payload",
            "classifier.onnx": b"classifier-test-payload",
            "recogniser.onnx": b"recogniser-test-payload",
        }
        hashes = {
            name: hashlib.sha256(payload).hexdigest()
            for name, payload in model_bytes.items()
        }

        with tempfile.TemporaryDirectory() as temporary:
            model_dir = Path(temporary)
            for name, payload in model_bytes.items():
                (model_dir / name).write_bytes(payload)

            with patch.object(embed_ocr_models, "MODEL_HASHES", hashes):
                generated, sizes = embed_ocr_models.build_module(model_dir)

        namespace = {}
        exec(compile(generated, "lantern_kb_ocr_models.py", "exec"), namespace)
        self.assertEqual(namespace["load_models"](), model_bytes)
        self.assertEqual(
            sum(raw for raw, _compressed in sizes.values()),
            sum(map(len, model_bytes.values())),
        )

    def test_generated_module_rejects_corrupted_embedded_model_bytes(self):
        model_bytes = {"detector.onnx": b"original-model-payload"}
        hashes = {
            name: hashlib.sha256(payload).hexdigest()
            for name, payload in model_bytes.items()
        }

        with tempfile.TemporaryDirectory() as temporary:
            model_dir = Path(temporary)
            for name, payload in model_bytes.items():
                (model_dir / name).write_bytes(payload)

            with patch.object(embed_ocr_models, "MODEL_HASHES", hashes):
                generated, _sizes = embed_ocr_models.build_module(model_dir)

        namespace = {}
        exec(compile(generated, "lantern_kb_ocr_models.py", "exec"), namespace)
        namespace["_MODEL_PAYLOADS"]["detector.onnx"] = base64.b85encode(
            zlib.compress(b"tampered-model-payload")
        ).decode("ascii")
        namespace["load_models"].cache_clear()

        with self.assertRaisesRegex(RuntimeError, "integrity check failed"):
            namespace["load_models"]()


if __name__ == "__main__":
    unittest.main()
