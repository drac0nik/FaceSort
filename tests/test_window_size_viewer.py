"""1.66.6: opening the viewer must not make the window's minimum size bigger than a screen - and
closing it gives the gallery's back (the viewer stays, hidden, for next time)."""
from conftest import pump
from test_ui import window  # noqa: F401  (fixture)


def test_viewer_doesnt_grow_the_window(window, qapp):
    w = window
    w.resize(1500, 900)
    w.show()
    pump(qapp, 0.3)
    before = w.minimumSizeHint()
    pid = w.conn.execute("SELECT id FROM persons LIMIT 1").fetchone()[0]
    w.show_view(("person", pid))
    pump(qapp, 0.2)
    r0 = next(i for i, r in enumerate(w.model.rows) if r[0])
    w.open_viewer(w.model.index(r0))
    pump(qapp, 0.5)
    open_min = w.minimumSizeHint()
    print("gallery minimum", before, "viewer open: window minimum", open_min)
    # no bigger than the gallery itself needs (or than a 1000-px-wide screen)
    assert open_min.height() < 560 and open_min.width() <= max(before.width() + 20, 1000), (before, open_min)
    assert w.viewer.legend.isVisible()                    # room enough: the key list shows
    # a narrow window: the button row steps aside instead of widening it
    w.resize(900, 700)
    pump(qapp, 0.4)
    narrow = len(w.viewer.btn_row.dropped)
    assert narrow and not w.viewer.legend.isVisible()
    w.resize(1500, 900)
    pump(qapp, 0.4)
    # wider again: they come back (all of them where the screen allows - a test machine's may be small)
    assert len(w.viewer.btn_row.dropped) < narrow or w.width() < 1400
    w.close_viewer()
    pump(qapp, 0.3)
    after = w.minimumSizeHint()
    assert after.height() <= before.height() + 5 and after.width() <= before.width() + 5, (before, after)
