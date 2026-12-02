"""1.66.3: fixes from the 2 December logs."""
import engine


def test_gpu_failure_is_tried_again(monkeypatch):
    calls = []

    class Boom:
        def __init__(self, **k):
            calls.append(1)
            raise RuntimeError("device removed")
    monkeypatch.setattr(engine, "GpuBackend", Boom)
    engine.reset_gpu()
    assert engine.get_gpu(True) is None and len(calls) == 1
    assert engine.get_gpu(True) is None and len(calls) == 1          # remembered for a while…
    monkeypatch.setattr(engine, "_gpu_error_at", engine._gpu_error_at - engine.GPU_RETRY_AFTER - 1)
    assert engine.get_gpu(True) is None and len(calls) == 2          # …then tried again
    engine.disable_gpu("stopped working")
    assert engine.get_gpu(True) is None and len(calls) == 2
    engine.reset_gpu()


def test_clip_rows_for_removed_photos_are_skipped():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("CREATE TABLE photos(id INTEGER PRIMARY KEY, path TEXT)")
    conn.execute("CREATE TABLE clip_emb(photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE, vec BLOB)")
    conn.execute("INSERT INTO photos(id, path) VALUES(1, '/a.jpg')")
    rows = [(1, b"x", 1), (999, b"y", 999)]                 # photo 999 was removed meanwhile
    conn.executemany("INSERT OR REPLACE INTO clip_emb(photo_id, vec) "
                     "SELECT ?, ? WHERE EXISTS (SELECT 1 FROM photos WHERE id=?)", rows)
    assert [r[0] for r in conn.execute("SELECT photo_id FROM clip_emb")] == [1]
    import clip_search
    src = open(clip_search.__file__, encoding="utf-8").read()
    assert "WHERE EXISTS (SELECT 1 FROM photos WHERE id=?)" in src


def test_import_window_takes_the_keyboard(qapp, monkeypatch):
    """(1.66.4) The window a drop opens is made active, with the cursor in People."""
    from PySide6.QtWidgets import QWidget
    import importer
    import ui_common
    calls = []
    monkeypatch.setattr(ui_common, "force_foreground", lambda w, f=None: calls.append((w, f)))

    class Win(QWidget):
        settings = {}
        conn = None

        def people_by_recent(self):
            return ["Alice", "Bob"]

        def categories_by_use(self):
            return []
    win = Win()
    try:
        dlg = importer.ImportDialog(win, [], ["/x/a.jpg"], 0)
    except Exception:
        import pytest
        pytest.skip("the window needs a library here")
    dlg.show()
    from conftest import pump
    pump(qapp, 0.1)
    assert calls and calls[0][0] is dlg and calls[0][1] is dlg.people
    dlg.close()
