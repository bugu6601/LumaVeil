"""Exercise handoff packaging with tiny, isolated ZIPs, never the real releases."""
import json
import zipfile

import pytest

from scripts.pack_developer import archive, digest


def test_reuses_renamed_content_only_and_rebuilds_zip64_headers(tmp_path, monkeypatch, capsys):
    # Exercise both large-file and large-offset extensions without writing 2 GiB.
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 200)
    old, new = tmp_path / "N.zip", tmp_path / "O.zip"
    model, script, wheel = (tmp_path / name for name in ("model.bin", "main.py", "pkg.whl"))
    model.write_bytes(bytes(range(256)) * 40)
    script.write_bytes(b"before")
    wheel.write_bytes(model.read_bytes())
    archive(old, {"old/model": model, "main.py": script, "deleted": b"old only"}, "offline", "N")
    previous = digest(old)
    script.write_bytes(b"after!")
    written = []
    write = zipfile.ZipFile.write

    def record_write(self, path, *args, **kwargs):
        written.append(path)
        return write(self, path, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "write", record_write)
    files = {"pkg.whl": wheel, "新路径/model.bin": model, "main.py": script, "copy": model}
    expected = archive(new, files, "offline", "O", reuse_zip=old)
    assert written == [wheel, script]
    assert "Reused 2" in capsys.readouterr().out
    assert digest(old) == previous and digest(new) == expected
    with zipfile.ZipFile(new) as z:
        assert z.testzip() is None
        assert z.getinfo("Yimu/pkg.whl").compress_type == zipfile.ZIP_STORED
        assert z.getinfo("Yimu/新路径/model.bin").header_offset > zipfile.ZIP64_LIMIT
        assert set(z.namelist()) == {"Yimu/" + k for k in files} | {"Yimu/HANDOFF.json"}
        assert json.loads(z.read("Yimu/HANDOFF.json")) == {
            "edition": "offline", "release": "O", "files": {k: digest(v) for k, v in files.items()}}
        for key, path in files.items():
            assert z.read("Yimu/" + key) == path.read_bytes()


@pytest.mark.parametrize("failure", ["missing", "invalid", "reading", "checksum", "corrupt"])
def test_bad_cache_falls_back_to_verified_new_files(tmp_path, failure, capsys):
    old, new = tmp_path / "old.zip", tmp_path / "new.zip"
    source = tmp_path / "current.py"
    source.write_bytes(b"good" * 100)
    if failure == "invalid":
        old.write_bytes(b"not a ZIP file")
    elif failure != "missing":
        index = {"edition": "reading" if failure == "reading" else "offline",
                 "files": {"code.py": digest(source)}}
        with zipfile.ZipFile(old, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("Yimu/code.py", b"fake" * 100 if failure == "checksum" else source.read_bytes())
            z.writestr("Yimu/HANDOFF.json", json.dumps(index))
        if failure == "corrupt":
            data = bytearray(old.read_bytes())
            # Flip the first compressed byte in this fixture's plain local header.
            data[30 + len("Yimu/code.py")] ^= 0xff
            old.write_bytes(data)
    archive(new, {"current.py": source}, "offline", "O", reuse_zip=old)
    assert "Rebuilding normally" in capsys.readouterr().out
    with zipfile.ZipFile(new) as z:
        assert z.testzip() is None
        assert z.read("Yimu/current.py") == source.read_bytes()


def test_unsafe_old_key_never_selected(tmp_path, capsys):
    old, new = tmp_path / "old.zip", tmp_path / "new.zip"
    source = tmp_path / "fresh"
    source.write_bytes(b"unchanged")
    index = {"edition": "offline", "files": {"../stale": digest(source)}}
    with zipfile.ZipFile(old, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Yimu/../stale", source.read_bytes())
        z.writestr("Yimu/HANDOFF.json", json.dumps(index))
    archive(new, {"fresh": source}, "offline", "O", reuse_zip=old)
    assert "Reused 0" in capsys.readouterr().out
    with zipfile.ZipFile(new) as z:
        assert z.namelist() == ["Yimu/fresh", "Yimu/HANDOFF.json"]


@pytest.mark.parametrize("unsafe", ["../stale", "a\\b", "x:y", "/absolute", "a/./b", "a\0b", "HANDOFF.json"])
def test_no_publication_for_unsafe_name(tmp_path, unsafe):
    dest = tmp_path / "new.zip"
    with pytest.raises(ValueError):
        archive(dest, {unsafe: b"bad"}, "offline", "O")
    assert not dest.exists()
