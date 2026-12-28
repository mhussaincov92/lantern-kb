# LanternKB local OCR model notices

LanternKB uses the RapidOCR Python package with the following unchanged ONNX
model artifacts supplied by the RapidOCR 3.10 model registry:

| Model file | Upstream SHA-256 |
|---|---|
| `PP-OCRv6_det_small.onnx` | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
| `PP-OCRv6_rec_small.onnx` | `6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884` |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c` |

The upstream RapidOCR model notice states that models registered in
`rapidocr/default_models.yaml` are licensed under Apache License 2.0. The
upstream model weights are copyrighted by Baidu and/or the applicable
PaddleOCR rights holders; RapidOCR does not claim ownership of those weights.
The model files are included unchanged from the RapidOCR distribution.

Sources:
- RapidOCR model licence and attribution notice:
  https://github.com/RapidAI/RapidOCR/blob/main/python/MODEL_LICENSES.md
- RapidOCR model registry and SHA-256 records:
  https://github.com/RapidAI/RapidOCR/blob/main/python/rapidocr/default_models.yaml
- Apache License 2.0:
  https://www.apache.org/licenses/LICENSE-2.0

RapidOCR source code is also distributed under Apache License 2.0. The
RapidOCR, ONNX Runtime, PDFium, Pillow and OpenCV package metadata/licenses
are collected into the packaged build where those distributions provide
license metadata.

LanternKB uses these models locally. It does not submit documents to a cloud
OCR service and does not download model files at application runtime. The
packaged executable must include the model files; if they are absent, OCR
reports a controlled failure rather than attempting a network download.
