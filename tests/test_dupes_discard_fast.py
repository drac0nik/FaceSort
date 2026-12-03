"""1.66.6: discarding in Duplicates updates the gallery in place, and the sets aren't worked out again."""
import time

from conftest import pump
from test_ui import window  # noqa: F401  (fixture)


def test_discard_in_duplicates_in_place(window, qapp):
    w = window
    w.resize(1400, 900)
    w.show()
    pump(qapp, 0.3)
    c = w.conn
    base = c.execute("SELECT MAX(id) FROM photos").fetchone()[0] + 1
    c.executemany("INSERT INTO photos(id, path, width, height, size) VALUES(?,?,?,?,?)",
                  [(base + i, f"/fake/s{i // 3}/p{i}.jpg", 4000, 3000, 2_000_000 - i) for i in range(30)])
    c.commit()
    w._dup_key_memo = None
    key = w._dup_key_read()
    w._dup_key_memo = None
    w.dup_key = lambda: key
    w._dups = [{"ids": [base + 3 * k, base + 3 * k + 1, base + 3 * k + 2], "best": base + 3 * k, "exact": True}
               for k in range(10)]
    w._dup_key = key
    w.side_tabs.setCurrentIndex(3)
    w.show_view(("dupes", None))
    pump(qapp, 0.3)
    assert sum(1 for r in w.model.rows if r[0]) == 30
    calls = []
    orig = w.refresh_grid
    w.refresh_grid = lambda *a, **k: (calls.append(1), orig(*a, **k))
    # discard the best copy of set 1 and one copy of set 2 -> set 1 keeps 2 (new Keep), set 2 keeps 2
    rows = w.model.rows
    pick = [i for i, r in enumerate(rows) if r[0] in (-base, -(base + 4))]
    sm = w.grid.selectionModel()
    sm.clearSelection()
    for i in pick:
        sm.select(w.model.index(i), sm.SelectionFlag.Select)
    t = time.perf_counter()
    w.act_discard()
    assert time.perf_counter() - t < 0.5
    assert not calls                                   # no rebuild
    rows = w.model.rows
    assert sum(1 for r in rows if r[0]) == 28 and -base not in [r[0] for r in rows]
    s1 = [r for r in rows if r[0] in (-(base + 1), -(base + 2))]
    assert sum(1 for r in s1 if str(r[2]).startswith("Keep · ")) == 1
    assert w._dup_key[3] == key[3] + 2                 # predicted: the sets count as up to date
    # the library now reads as predicted
    real = w._dup_key_read()
    assert real == w._dup_key, (real, w._dup_key)
    w.dup_key = lambda: real
    # discard one more of set 1: the set (now one photo) goes
    sm.clearSelection()
    i = next(i for i, r in enumerate(rows) if r[0] == -(base + 1))
    sm.select(w.model.index(i), sm.SelectionFlag.Select)
    w.act_discard()
    heads = [r for r in w.model.rows if not r[0]]
    assert len(heads) == 9 and all(h[1].startswith(f"Set {n}  ·") for n, h in enumerate(heads, 1))
    assert not calls
