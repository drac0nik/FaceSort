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
