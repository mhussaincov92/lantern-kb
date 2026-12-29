# Third-party notices

The native PDF table adapter adds the following Python dependencies:

| Component | Purpose | Licence |
|---|---|---|
| pdfplumber 0.11.11 | Native PDF character/line geometry and ruled-table detection | MIT; see [licenses/PDFPLUMBER-MIT.txt](licenses/PDFPLUMBER-MIT.txt) |
| pdfminer.six (required by pdfplumber) | PDF text/layout parsing | MIT; see [licenses/PDFMINER-SIX-MIT.txt](licenses/PDFMINER-SIX-MIT.txt) |
| Pillow (required by pdfplumber) | Image support used by pdfplumber's optional rendering features | MIT-CMU; see [licenses/PILLOW-MIT-CMU.txt](licenses/PILLOW-MIT-CMU.txt) |
| pypdfium2 (required by pdfplumber) | Optional PDFium-backed rendering support | Apache-2.0 / BSD-3-Clause; the upstream package supplies its licence files and build-specific PDFium notices |

The native table adapter uses pdfplumber's text/line/table APIs; it does not
call pdfplumber's optional page-rendering API or perform OCR. pypdfium2 is not
selected as the table engine. When distributing a build that bundles pypdfium2
or its PDFium binaries, retain the corresponding upstream `LICENSES/` and
`BUILD_LICENSES/` files because PDFium bundles additional third-party
components.

Upstream project licence information:

- [pdfplumber](https://github.com/jsvine/pdfplumber)
- [pdfminer.six](https://github.com/pdfminer/pdfminer.six)
- [Pillow](https://github.com/python-pillow/Pillow)
- [pypdfium2 licensing and build notices](https://github.com/pypdfium2-team/pypdfium2#licensing)

The dependency versions and supported platform wheels must be rechecked when
updating the pinned pdfplumber version. In particular, verify the exact
PyInstaller contents and ARM64 wheels before release certification.


## Optional local PDF OCR

The OCR runtime is installed only through the optional `ocr` dependency
extra and is not activated by default. The OCR-enabled Windows build bundles
the verified RapidOCR model bytes in the executable and includes
`OCR_MODEL_NOTICES.md` plus the exact RapidOCR Apache 2.0 text.

| Component | Purpose | Licence / distribution note |
|---|---|---|
| RapidOCR 3.10.1 | Local OCR inference pipeline | Apache-2.0; exact licence included as `licenses/RapidOCR-APACHE-2.0.txt` |
| PP-OCRv6 small detector and recogniser; PP-OCRv4 mobile classifier | Three unchanged ONNX model assets supplied in the RapidOCR wheel | Upstream RapidOCR model notice declares its registered models Apache-2.0; attribution and hashes are recorded in `OCR_MODEL_NOTICES.md` |
| ONNX Runtime 1.31.1 | CPU inference from in-memory ONNX bytes | MIT; retain upstream package licence metadata |
| OpenCV headless 5.1.0.95 | Image operations required by RapidOCR | Apache-2.0; retain upstream package licence metadata |
| pypdfium2 5.16.1 / PDFium | Local PDF page rendering | Apache-2.0 / BSD-3-Clause and bundled PDFium notices; retain upstream `LICENSES/` and `BUILD_LICENSES/` resources |
| Pillow | Image conversion in the OCR rendering path | MIT-CMU; retain upstream package licence metadata |

The model files are not modified. The build helper verifies their SHA-256
hashes before embedding. The OCR runtime does not invoke a model downloader.
The PyInstaller build collects required native libraries and package
metadata; the packaged executable is separately tested against image-only
and mixed-page PDFs.
