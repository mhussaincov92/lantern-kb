"""PyInstaller collection rules for RapidOCR without its disk-based models.

RapidOCR's Python modules and configuration YAML are required. Its ONNX files
are intentionally excluded: tools/embed_ocr_models.py embeds verified model
bytes into lantern_kb_ocr_models.py, which PyInstaller packages in its PYZ
code archive and ONNX Runtime opens directly from memory.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules, get_package_paths


hiddenimports = collect_submodules("rapidocr")

_package_base, package_path = get_package_paths("rapidocr")
_package_path = Path(package_path)

datas = []
for _filename in ("config.yaml", "default_models.yaml"):
    _source = _package_path / _filename
    if not _source.is_file():
        raise FileNotFoundError(f"Required RapidOCR configuration file is missing: {_source}")
    datas.append((str(_source), "rapidocr"))
