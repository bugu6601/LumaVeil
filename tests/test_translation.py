from pathlib import Path
import io
import json
import re
import zipfile

import pytest

from linguaglass.translation import LocalTranslator, ModelUnavailableError, default_model_dir
from scripts.download_models import safe_members


def test_missing_model_is_actionable(tmp_path):
    with pytest.raises(ModelUnavailableError, match="download_models"):
        LocalTranslator(tmp_path)


def test_wrong_language_model_rejected_before_native_load(tmp_path):
    (tmp_path / "model").mkdir()
    (tmp_path / "model/model.bin").touch()
    (tmp_path / "sentencepiece.model").touch()
    (tmp_path / "metadata.json").write_text(json.dumps({"from_code": "zh", "to_code": "en"}))
    with pytest.raises(ModelUnavailableError, match="语言不匹配"):
        LocalTranslator(tmp_path)


@pytest.mark.parametrize("name", ["../outside.txt", "/absolute.txt", "C:/outside.txt", "good/../../outside.txt", "..\\outside.txt"])
def test_model_archive_rejects_unsafe_paths(name):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(name, "payload")
    stream.seek(0)
    with zipfile.ZipFile(stream) as archive, pytest.raises(ValueError):
        safe_members(archive)


@pytest.mark.skipif(not (default_model_dir() / "model/model.bin").is_file(), reason="offline model not installed")
def test_real_model_translation_and_cache():
    translator = LocalTranslator(cache_size=2)
    assert translator.ready
    sources = ["Open the door.", "Press any key to continue."]
    first = translator.translate(sources)
    assert len(first) == len(sources)
    assert all(re.search(r"[\u4e00-\u9fff]", text) for text in first)
    assert all("▁" not in text and text == text.strip() for text in first)
    assert any("门" in text for text in first)
    assert translator.translate(sources) == first
    assert translator.cache_hits == 2
    assert translator.translated_lines == 2
    assert translator.translate(["", "   "]) == ["", ""]
    translator.translate(["New game."])
    assert len(translator._cache) <= 2


@pytest.mark.skipif(not (default_model_dir() / "model/model.bin").is_file(), reason="offline model not installed")
def test_batch_deduplication_and_order():
    translator = LocalTranslator()
    values = translator.translate(["Hello!", "Save game.", "Hello!", ""])
    assert values[0] == values[2]
    assert values[3] == ""
    assert translator.translated_lines == 2
