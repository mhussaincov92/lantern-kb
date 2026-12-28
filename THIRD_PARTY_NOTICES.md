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
