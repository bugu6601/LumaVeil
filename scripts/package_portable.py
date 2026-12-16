"""Create a verified, single-folder Windows x64 distribution after build.ps1."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

if __package__:
    from .restore_release import current_release
else:
    from restore_release import current_release

DIST = Path(__file__).resolve().parents[1] / "dist"
PACKAGE = current_release(DIST.parent)
TARGET = DIST / "译幕-Windows-x64.zip"
REQUIRED = (
    "译幕.exe", "README.md", "THIRD_PARTY_LICENSES/components.json",
    "_internal/models/translate-en_zh/model/model.bin",
    "_internal/models/translate-en_zh/sentencepiece.model",
    "_internal/lexicons/en.json", "_internal/lexicons/zh.json",
    "_internal/models/m2m100/model.bin",
    "_internal/models/m2m100/config.json",
    "_internal/models/m2m100/sentencepiece.bpe.model",
    "_internal/models/m2m100/shared_vocabulary.json",
    "_internal/models/m2m100/LICENSE",
    "_internal/models/ocr/korean_PP-OCRv5_rec_mobile.onnx",
    "_internal/models/ocr/eslav_PP-OCRv5_rec_mobile.onnx",
    "_internal/models/directml/encoder.onnx",
    "_internal/models/directml/decoder.onnx",
    "_internal/rapidocr/models/PP-OCRv6_det_small.onnx",
    "_internal/rapidocr/models/PP-OCRv6_rec_small.onnx",
    "_internal/onnxruntime/capi/DirectML.dll",
    "_internal/nvidia/cublas/bin/cublas64_12.dll",
    "_internal/nvidia/cublas/bin/cublasLt64_12.dll",
)


def main():
    for name in REQUIRED:
        path = PACKAGE / name
        if not path.is_file() or not path.stat().st_size:
            raise FileNotFoundError(path)
    temporary = TARGET.with_suffix(".zip.part")
    files = [p for p in sorted(PACKAGE.rglob("*")) if p.is_file()]
    with ZipFile(temporary, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
        for path in files:
            archive.write(path, "Yimu/" + path.relative_to(PACKAGE).as_posix())
    with ZipFile(temporary) as archive:
        bad = archive.testzip()
        if bad is not None:
            raise RuntimeError(f"ZIP integrity check failed for {bad}")
    temporary.replace(TARGET)
    print(f"{TARGET} · {len(files)} files · {TARGET.stat().st_size:,} bytes · CRC OK")


if __name__ == "__main__":
    main()
