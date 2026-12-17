"""The desktop window's Save-as bridge (window.pywebview.api.save_file), with a stand-in webview."""
import base64
from types import SimpleNamespace

from closeloop.desktop import DesktopApi


def _fake_webview(answer, calls):
    class Win:
        def create_file_dialog(self, kind, **kw):
            calls.append((kind, kw))
            return answer(kw)
    return SimpleNamespace(FileDialog=SimpleNamespace(SAVE="save", FOLDER="folder"), windows=[Win()])


def test_save_file_writes_where_the_user_picked(tmp_path):
    calls = []
    target = tmp_path / "picked.xlsx"
    api = DesktopApi(_fake_webview(lambda kw: str(target), calls))
    r = api.save_file("Top customers.xlsx", base64.b64encode(b"data").decode(), str(tmp_path))
    assert r["saved"] and r["path"] == str(target) and target.read_bytes() == b"data"
    assert calls[0][0] == "save" and calls[0][1]["save_filename"] == "Top customers.xlsx"


def test_save_file_cancel_bad_name_and_unwritable(tmp_path):
    api = DesktopApi(_fake_webview(lambda kw: None, []))
    assert api.save_file("a.csv", "YQ==")["cancelled"]
    assert "error" in api.save_file("a.exe", "YQ==")
    bad = DesktopApi(_fake_webview(lambda kw: (str(tmp_path / "missing" / "a.csv"),), []))
    assert "Pick another folder" in bad.save_file("a.csv", "YQ==")["error"]
    folder = DesktopApi(_fake_webview(lambda kw: (str(tmp_path),), []))
    assert folder.choose_folder()["folder"] == str(tmp_path)
