import json
import sys
import types
from pathlib import Path

import pytest

from app import content


@pytest.fixture()
def library(tmp_path, monkeypatch):
    root = tmp_path / "content"
    monkeypatch.setattr(content, "CONTENT_DIR", root)
    content.ensure_layout()
    return root


def test_add_link_and_public_items(library):
    item = content.add_link("https://example.com/path", "Odkaz")
    assert item["type"] == "link"
    assert item["subtitle"] is None

    items = content.public_items()
    assert len(items) == 1
    assert items[0]["url"] == "https://example.com/path"
    assert items[0]["popup"] is None
    assert items[0]["thumb"] is None
    assert items[0]["mime"] is None

    with pytest.raises(content.ContentError):
        content.add_link("javascript:alert(1)")


def test_add_link_popup_image_defaults_thumbnail(library):
    item = content.add_link(
        "https://example.com/cat", "Mačka", popup="image"
    )
    assert item["popup"] == "image"
    assert item["thumb"] == "https://example.com/cat"

    public = content.public_items()[0]
    assert public["popup"] == "image"
    assert public["thumb"] == "https://example.com/cat"

    explicit = content.add_link(
        "https://example.com/video",
        "Video",
        popup="video",
        thumb="https://example.com/poster.jpg",
    )
    assert explicit["popup"] == "video"
    assert explicit["thumb"] == "https://example.com/poster.jpg"


def test_add_link_popup_rejects_invalid_values(library):
    with pytest.raises(content.ContentError):
        content.add_link("https://example.com", popup="bogus")
    with pytest.raises(content.ContentError):
        content.add_link(
            "https://example.com", popup="image", thumb="file:///tmp/x.jpg"
        )


def test_add_photo_does_not_require_metadata_copy(
    library, tmp_path, monkeypatch
):
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"photo")

    def fail_copy2(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(content.shutil, "copy2", fail_copy2)
    item = content.add_photo(source, "Fotka")
    assert (library / item["file"]).read_bytes() == b"photo"


def test_add_photo_copies_file_and_uses_it_as_thumb(library, tmp_path):
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"photo-bytes")

    item = content.add_photo(source, "Fotka", "Popis")
    stored = library / item["file"]
    assert stored.read_bytes() == b"photo-bytes"

    public = content.public_items()[0]
    assert public["title"] == "Fotka"
    assert public["subtitle"] == "Popis"
    assert public["thumb"] == public["url"]
    assert public["mime"] == "image/jpeg"

    with pytest.raises(content.ContentError):
        content.add_photo(tmp_path / "movie.mp4")

    unsupported = tmp_path / "photo.svg"
    unsupported.write_text("<svg/>", encoding="utf-8")
    with pytest.raises(content.ContentError):
        content.add_photo(unsupported)


def test_add_photo_bytes(library):
    item = content.add_photo_bytes(b"uploaded", ".png", "Fotka", "Popis")
    assert (library / item["file"]).read_bytes() == b"uploaded"

    public = content.public_items()[0]
    assert public["title"] == "Fotka"
    assert public["subtitle"] == "Popis"
    assert public["mime"] == "image/png"

    with pytest.raises(content.ContentError):
        content.add_photo_bytes(b"", ".png")
    with pytest.raises(content.ContentError):
        content.add_photo_bytes(b"data", ".svg")


def test_remove_item_deletes_media_file(library, tmp_path):
    source = tmp_path / "photo.png"
    source.write_bytes(b"photo")
    item = content.add_photo(source)
    stored = library / item["file"]
    assert stored.exists()

    removed = content.remove_item(item["id"])
    assert removed["id"] == item["id"]
    assert not stored.exists()
    assert content.load_items() == []

    with pytest.raises(content.ContentError):
        content.remove_item(item["id"])


def test_public_items_skip_missing_files(library):
    payload = {
        "items": [
            {
                "id": "abcdef123456",
                "type": "music",
                "title": "Chybí",
                "file": "music/abcdef123456.m4a",
                "added_at": 0,
            }
        ]
    }
    (library / "index.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    assert content.public_items() == []


def test_load_items_skips_invalid_entries(library):
    payload = {
        "items": [
            {"id": "short", "type": "link", "title": "Bad id"},
            {
                "id": "abcdef123456",
                "type": "link",
                "title": "Good",
                "url": "https://example.com",
            },
        ]
    }
    (library / "index.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    items = content.load_items()
    assert [item["title"] for item in items] == ["Good"]


def test_resolve_media_rejects_traversal(library, tmp_path):
    (library / "photo" / "abcdef123456.png").write_bytes(b"image")
    assert content.resolve_media("photo/abcdef123456.png") is not None

    assert content.resolve_media("../index.json") is None
    assert content.resolve_media("/etc/passwd") is None
    assert content.resolve_media("photo/../index.json") is None
    assert content.resolve_media("photo/abcdef123456.svg") is None
    assert content.resolve_media("photo/abcdef123456.png\x00") is None

    (tmp_path / "outside.png").write_bytes(b"outside")
    (library / "photo" / "link.png").symlink_to(tmp_path / "outside.png")
    assert content.resolve_media("photo/link.png") is None


def test_download_indexes_fake_ytdlp(library, monkeypatch):
    class FakeYoutubeDL:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            default = Path(
                self.options["outtmpl"]["default"].replace("%(ext)s", "mp4")
            )
            default.write_bytes(b"video")
            thumb = Path(
                self.options["outtmpl"]["thumbnail"].replace("%(ext)s", "jpg")
            )
            thumb.write_bytes(b"thumb")
            return {"title": "Test video", "uploader": "Tester"}

    fake_module = types.SimpleNamespace(YoutubeDL=FakeYoutubeDL)
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_module)

    item = content.download("video", "https://example.com/video")
    assert item["title"] == "Test video"
    assert item["subtitle"] == "Tester"
    assert (library / item["file"]).read_bytes() == b"video"
    assert (library / item["thumb"]).read_bytes() == b"thumb"

    public = content.public_items()[0]
    assert public["type"] == "video"
    assert public["mime"] == "video/mp4"


def test_download_rejects_unsupported_url(library):
    with pytest.raises(content.ContentError):
        content.download("music", "file:///tmp/song.mp3")


def test_cli_link_list_and_remove(library, capsys):
    assert (
        content.main(
            ["link", "https://example.com", "--title", "Domů"]
        )
        == 0
    )
    assert "Přidán odkaz" in capsys.readouterr().out

    items = content.load_items()
    assert len(items) == 1

    assert content.main(["list"]) == 0
    listed = capsys.readouterr().out
    assert "Domů" in listed
    assert items[0]["id"] in listed

    assert content.main(["remove", items[0]["id"]]) == 0
    assert content.load_items() == []


def test_cli_link_popup(library, capsys):
    assert (
        content.main(
            [
                "link",
                "https://example.com/cat",
                "--title",
                "Mačka",
                "--popup",
            ]
        )
        == 0
    )
    items = content.load_items()
    assert items[0]["popup"] == "image"
    assert items[0]["thumb"] == "https://example.com/cat"

    assert content.main(["list"]) == 0
    assert "[popup:image]" in capsys.readouterr().out


def test_cli_reports_invalid_input(library, capsys):
    assert content.main(["link", "javascript:alert(1)"]) == 1
    assert "Chyba" in capsys.readouterr().err
