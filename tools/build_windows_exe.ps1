# Build a self-contained Windows LanternKB executable with embedded local OCR.
# Run after: uv sync --extra build --extra ocr
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
$generatedModels = Join-Path $repoRoot "lantern_kb_ocr_models.py"
$executable = Join-Path $repoRoot "dist/LanternKB.exe"

try {
    $machine = (& uv run python -c "import platform; print(platform.machine())").Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Could not determine the active Python architecture."
    }

    Write-Host "Building LanternKB for Windows architecture: $machine"
    Write-Host "Verifying and embedding the three pinned RapidOCR model files..."
    & uv run python tools/embed_ocr_models.py
    if ($LASTEXITCODE -ne 0) {
        throw "OCR model verification/embedding failed. No executable was built."
    }

    Write-Host "Building the one-file executable with local OCR dependencies..."
    & uv run pyinstaller --noconfirm --clean --onefile --name LanternKB --additional-hooks-dir hooks --hidden-import pdf_ocr --hidden-import lantern_kb_ocr_models --collect-all onnxruntime --collect-all pypdfium2 --collect-all cv2 --copy-metadata rapidocr --copy-metadata onnxruntime --copy-metadata pypdfium2 --copy-metadata pillow --copy-metadata opencv-python-headless lantern_kb.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed to build LanternKB.exe."
    }
    if (-not (Test-Path $executable)) {
        throw "PyInstaller completed without producing dist/LanternKB.exe."
    }

    Copy-Item "OCR_MODEL_NOTICES.md" "dist/OCR_MODEL_NOTICES.md" -Force
    Copy-Item "licenses/RapidOCR-APACHE-2.0.txt" "dist/RapidOCR-APACHE-2.0.txt" -Force
    Copy-Item "licenses" "dist/licenses" -Recurse -Force
    $requiredLicenseFiles = @(
        "PDFMINER-SIX-MIT.txt",
        "PDFPLUMBER-MIT.txt",
        "PILLOW-MIT-CMU.txt",
        "RapidOCR-APACHE-2.0.txt"
    )
    foreach ($licenseName in $requiredLicenseFiles) {
        $licensePath = Join-Path "dist/licenses" $licenseName
        if (-not (Test-Path -LiteralPath $licensePath -PathType Leaf)) {
            throw "Required third-party licence file is missing from the distribution: $licensePath"
        }
    }
    Copy-Item "THIRD_PARTY_NOTICES.md" "dist/THIRD_PARTY_NOTICES.md" -Force
    Copy-Item "LICENSE" "dist/LICENSE" -Force
    Copy-Item "README.md" "dist/README.md" -Force
    Copy-Item "RELEASE_NOTES.md" "dist/RELEASE_NOTES.md" -Force
    Copy-Item "WINDOWS_PORTABLE_QUICK_START.md" "dist/WINDOWS_PORTABLE_QUICK_START.md" -Force
    Copy-Item "BACKUP_AND_RESTORE.md" "dist/BACKUP_AND_RESTORE.md" -Force
    $item = Get-Item $executable
    Write-Host "Build complete: $($item.FullName)"
    Write-Host "Executable size: $([math]::Round($item.Length / 1MB, 2)) MiB"
    Write-Host "Target architecture: $machine"
    Write-Host "OCR model files are embedded in the executable; no standalone ONNX files are deployed."
}
finally {
    if (Test-Path $generatedModels) {
        Remove-Item $generatedModels -Force
    }
    Pop-Location
}
