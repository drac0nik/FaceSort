"""1.66: Check again (doubtful faces of a person / in a folder) and the rail's right-click menus."""
import numpy as np

import recheck
import store
from conftest import pump
from test_ui import window  # noqa: F401  (fixture)


def _lib(tmp_path):
    """Three people with tight, separate faces; one of Bob's faces is really Alice's, and Carol is twice
    in one photo."""
    conn = store.connect(str(tmp_path / "lib.db"))
    rng = np.random.default_rng(1)
    base = {n: rng.normal(size=128) for n in ("Alice", "Bob", "Carol")}
    pids = {n: conn.execute("INSERT INTO persons(name) VALUES(?)", (n,)).lastrowid for n in base}
    fid = {}
    photo = 0

    def face(name_emb, pid, photo_id, tag):
        v = base[name_emb] + rng.normal(scale=0.15, size=128)
        v = (v / np.linalg.norm(v)).astype(np.float32)
        cur = conn.execute("INSERT INTO faces(photo_id, x, y, w, h, emb, person_id, confirmed, model) "
                           "VALUES(?,0,0,10,10,?,?,1,?)", (photo_id, v.tobytes(), pid, store.get_model(conn)))
        fid[tag] = cur.lastrowid
    for n in base:
        for i in range(10):
            photo += 1
            conn.execute("INSERT INTO photos(id, path) VALUES(?, ?)", (photo, f"/x/{n}{i}.jpg"))
            face(n, pids[n], photo, f"{n}{i}")
    photo += 1
    conn.execute("INSERT INTO photos(id, path) VALUES(?, ?)", (photo, "/x/wrong.jpg"))
    face("Alice", pids["Bob"], photo, "wrong")                  # named Bob, looks like Alice
    photo += 1
    conn.execute("INSERT INTO photos(id, path) VALUES(?, ?)", (photo, "/x/twice.jpg"))
    face("Carol", pids["Carol"], photo, "twice1")
    face("Carol", pids["Carol"], photo, "twice2")
    conn.commit()
    return conn, pids, fid


def test_check_finds_the_wrong_ones(tmp_path):
    conn, pids, fid = _lib(tmp_path)
    res = recheck.check(conn, 0.42, person_ids=[pids["Bob"]])
    assert res and res[0][0] == fid["wrong"] and res[0][2] == "other" and res[0][5] == pids["Alice"]
    assert "Alice" in res[0][3]
    assert not any(r[0] == fid["Bob3"] for r in res)            # Bob's own faces are fine
    res = recheck.check(conn, 0.42, person_ids=[pids["Carol"]])
    assert sum(1 for r in res if r[2] == "twice") == 1
    # Looks right: not listed again
    recheck.mark_ok(conn, [fid["wrong"]])
    assert not any(r[0] == fid["wrong"] for r in recheck.check(conn, 0.42, person_ids=[pids["Bob"]]))
    # a folder: only faces on its photos
    res = recheck.check(conn, 0.42, person_ids=list(pids.values()), photo_ids={1, 2, 3})
    assert all(r[0] in {fid["Alice0"], fid["Alice1"], fid["Alice2"]} for r in res)


def test_still_doubtful_drops_dealt_with(tmp_path):
    conn, pids, fid = _lib(tmp_path)
    res = recheck.check(conn, 0.42, person_ids=[pids["Bob"]])
    store.assign(conn, [fid["wrong"]], pids["Alice"])
    assert not any(r[0] == fid["wrong"] for r in recheck.still_doubtful(conn, res))


def test_recheck_view_and_menus(window, qapp):
    w = window
    pid = w.conn.execute("SELECT id FROM persons WHERE name='Alice'").fetchone()[0]
    it = w.find_tree_item(("person", pid))
    m = w.build_tree_menu(it)
    acts = {a.text(): a for a in m.actions()}
    assert "Check again for wrong matches…" in acts
    # force something to check: one of Bob's faces named Alice
    bob = w.conn.execute("SELECT id FROM persons WHERE name='Bob'").fetchone()[0]
    f = w.conn.execute("SELECT id FROM faces WHERE person_id=? LIMIT 1", (bob,)).fetchone()[0]
    import mw_recheck
    orig = recheck.check
    recheck.check = lambda *a, **k: [(f, bob, "other", "looks like Alice", 2.0, pid)]
    try:
        w.start_recheck(("person", pid))
    finally:
        recheck.check = orig
    pump(qapp, 0.2)
    assert mw_recheck
    assert w.title.text() == "Check again: Alice"
    assert any(r[0] == f for r in w.model.rows)
    # Move to who they look like
    w.grid.selectAll()
    w.act_recheck_move()
    assert w.conn.execute("SELECT person_id, confirmed FROM faces WHERE id=?", (f,)).fetchone() == (pid, 1)
    assert not any(r[0] == f for r in w.model.rows)


def test_rail_menus(window, qapp):
    w = window
    for k in ("people", "folders", "albums", "smart", "watcher", "history", "settings", "discard", "help"):
        m = w.build_rail_menu(k)
        assert not m.isEmpty(), k
    texts = [a.text() for a in w.build_rail_menu("people").actions()]
    assert "Only people with faces to confirm" in texts and "Expand everything" in texts
    texts = [a.text() for a in w.build_rail_menu("discard").actions()]
    assert texts[0] == "Open ~To Be Discarded"
    assert w.discard_btn.contextMenuPolicy() == w.discard_btn.contextMenuPolicy().CustomContextMenu


def test_window_never_has_to_grow(window, qapp):
    """(1.66.1) A maximized window crept down behind the taskbar: the rail's fixed height (plus the
    progress strip) and long progress text set a minimum size bigger than a scaled screen."""
    w = window
    w.resize(1500, 900)
    w.show()
    pump(qapp, 0.3)
    w.prog_strip.show()
    w.prog_label.setText("Scanning " + "C:/a very long folder/" * 20)
    w.update_status_pill()
    pump(qapp, 0.6)
    m = w.minimumSizeHint()
    print("window minimum", m, "header", w._header.minimumSizeHint(), "central", w.centralWidget().minimumSizeHint())
    assert m.height() < 420 and w._header.minimumSizeHint().width() <= 320, m
    assert m.width() <= w.centralWidget().minimumSizeHint().width() + 40, m
    assert w.status_pill.width() <= 320
    w.resize(1500, 520)                      # a short window: the rail drops its words
    pump(qapp, 0.4)
    assert w._rail_compact and w.discard_btn.height() == 40
    w.resize(1500, 900)
    pump(qapp, 0.4)
    assert not w._rail_compact and w.discard_btn.height() == 54
