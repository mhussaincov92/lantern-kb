# LanternKB local OCR model notices

LanternKB bundles the three unchanged ONNX model artifacts supplied with
RapidOCR 3.10.1. The build helper verifies each model's SHA-256 value before
embedding it.

| Model file | Upstream SHA-256 |
|---|---|
| `PP-OCRv6_det_small.onnx` | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
| `PP-OCRv6_rec_small.onnx` | `6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884` |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c` |

## How the models are packaged

The Windows one-file build runs `tools/embed_ocr_models.py`. It reads the
three verified files from the pinned RapidOCR wheel, compresses them, and
generates `lantern_kb_ocr_models.py`. PyInstaller stores that generated module
in its Python code archive. At runtime LanternKB decodes the model bytes in
memory and gives them directly to ONNX Runtime's `InferenceSession`.

The PyInstaller hook deliberately collects RapidOCR's Python modules and its
two YAML configuration files, but not the ONNX model files. This avoids
extracting standalone `.onnx` files into PyInstaller's temporary application
directory or writing them into the user's LanternKB data folder. The model
weights are decompressed in RAM for ONNX Runtime; normal PyInstaller native
runtime components still use PyInstaller's standard one-file startup process.

A regular editable Python installation can use the model files already
supplied by the RapidOCR wheel. The frozen Windows EXE uses the embedded
in-memory bundle. Neither mode downloads OCR models while the application is
running.

## Language coverage

The bundled PP-OCRv6 small detection and recognition route is multilingual.
RapidOCR 3.10.1 lists support for Chinese (simplified and traditional),
English, Japanese, Afrikaans, Azerbaijani, Bosnian, Catalan, Czech, Welsh,
Danish, German, Spanish, Estonian, Basque, Finnish, French, Irish, Galician,
Croatian, Hungarian, Indonesian, Icelandic, Kurdish, Latin, Luxembourgish,
Lithuanian, Latvian, Maori, Malay, Maltese, Dutch, Norwegian, Occitan, Polish,
Portuguese, Quechua, Romansh, Romanian, Serbian Latin, Slovak, Slovenian,
Albanian, Swedish, Swahili, Tagalog, Turkish, Uzbek and Vietnamese. Language
LanternKB defaults to the supported `en` language code. RapidOCR's
model registry maps this and the other supported PP-OCRv6 language codes to
the same shared multilingual detection and recognition weights. The internal
model route is named `multi`; applications should configure a supported
language code such as `en`, `fr` or `de`, rather than using `multi`
as a language code.

This is broad multilingual coverage, not a claim that every language or
writing system is supported. RapidOCR lists separate recognition routes for
additional scripts such as Korean, Thai, Greek, Arabic, Cyrillic, Devanagari,
Tamil and Telugu; those additional model files are not part of this compact
three-model bundle. Arabic also needs RapidOCR's RTL extra dependencies.
OCR quality depends on scan quality, page rotation, layout, font size and
handwriting.

## Model licensing and attribution

The upstream RapidOCR model notice states that all models registered in
`rapidocr/default_models.yaml` are licensed under Apache License 2.0
(`Apache-2.0`). The upstream model weights are copyrighted by Baidu and/or
the applicable PaddleOCR rights holders; RapidOCR does not claim ownership of
those weights. The ONNX files are embedded unchanged.

The exact upstream RapidOCR Apache License 2.0 text is included alongside the
packaged executable as `RapidOCR-APACHE-2.0.txt`.

Sources:
- RapidOCR model licence and attribution notice:
  https://github.com/RapidAI/RapidOCR/blob/v3.10.1/python/MODEL_LICENSES.md
- RapidOCR model registry and SHA-256 records:
  https://github.com/RapidAI/RapidOCR/blob/v3.10.1/python/rapidocr/default_models.yaml
- RapidOCR installation guide and model-package contents:
  https://github.com/RapidAI/RapidOCR/blob/main/docs/install_usage/rapidocr/install.en.md
- RapidOCR supported-language routes:
  https://rapidai.github.io/RapidOCRDocs/main/en/model_list/
- Apache License 2.0:
  https://www.apache.org/licenses/LICENSE-2.0

RapidOCR source code is also distributed under Apache License 2.0. The
ONNX Runtime, PDFium, Pillow and OpenCV components retain their own upstream
licences and package metadata in the frozen application.

LanternKB performs OCR locally. It does not submit PDF pages to a cloud OCR
service. If the embedded bundle is missing or fails its integrity check,
OCR reports a controlled error rather than attempting a model download.
