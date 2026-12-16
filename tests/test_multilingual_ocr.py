"""OCR script filtering, local model choice and inference on generated text."""
from pathlib import Path
import re
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from linguaglass import ocr
from linguaglass.ocr_decode import decode_ocr_result, is_source_candidate


@pytest.mark.parametrize("source,text,other", [
    ("en", "HP 100", "欢迎"),
    ("zh", "门", "入口はこちら"),
    ("ja", "設定", "Open"),
    ("ja", "もどる", "문을 여세요"),
    ("ko", "문을 여세요", "もどる"),
    ("fr", "Où est le café ?", "Открыть"),
    ("ru", "Открыть", "Tür"),
    ("uk", "Відчинити", "門"),
    ("tr", "Kapıyı açın", "確認"),
])
def test_filter_selects_writing_system_without_moving_boxes(source, text, other):
    assert is_source_candidate(text, source)
    assert not is_source_candidate(other, source)
    result = SimpleNamespace(
        boxes=np.array([[[2, 3], [42, 3], [42, 13], [2, 13]]] * 4),
        txts=[text, other, "2026 !?", text],
        scores=[.95, .95, .95, .1],
    )
    line, = decode_ocr_result(result, scale=.5, source=source)
    assert line.text == text
    assert (line.box.x, line.box.y, line.box.w, line.box.h) == (4, 6, 80, 20)


def test_additional_recognizers_come_from_frozen_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert not ocr._recognizer_params("ja")
    with pytest.raises(ValueError, match="原文语言"):
        ocr._recognizer_params("unknown")
    with pytest.raises(RuntimeError, match="离线文字识别"):
        ocr._recognizer_params("ko")
    for source, model in (("ko", "korean"), ("ru", "eslav")):
        path = tmp_path / "models" / "ocr" / f"{model}_PP-OCRv5_rec_mobile.onnx"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        params = ocr._recognizer_params(source)
        assert Path(params["Rec.model_path"]) == path
        assert params["Rec.lang_type"].value == model


@pytest.mark.parametrize("source,font,phrase", [
    ("zh", "msyh.ttc", "打开门继续前进。"),
    ("ja", "YuGothM.ttc", "ドアを開けてください。"),
    ("ko", "malgun.ttf", "계속하려면 문을 여세요."),
    ("fr", "arial.ttf", "Où est le café français ?"),
    ("de", "arial.ttf", "Öffne die Tür, um fortzufahren."),
    ("ru", "arial.ttf", "Откройте дверь, чтобы продолжить."),
    ("pl", "arial.ttf", "Otwórz drzwi, aby kontynuować."),
])
def test_cpu_recognizes_localized_subtitle_offline(source, font, phrase, monkeypatch):
    from rapidocr.utils.download_file import DownloadFile
    try:
        face = ImageFont.truetype(font, 36)
    except OSError:
        pytest.skip(f"Optional Windows font {font} is not installed")
    monkeypatch.setattr(DownloadFile, "run", lambda *_: pytest.fail("Unexpected OCR download"))
    picture = Image.new("RGB", (900, 140), (22, 24, 36))
    ImageDraw.Draw(picture).text((48, 33), phrase, font=face, fill="white")
    service = ocr.OCRService(source=source)
    found = " ".join(line.text for line in service(np.array(picture)[:, :, ::-1].copy()))
    assert re.sub(r"\W", "", found) == re.sub(r"\W", "", phrase)
