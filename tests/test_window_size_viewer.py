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
    assert open_min.height() < 560 and open_min.width() < 1100, open_min
    # a narrow window: the button row steps aside instead of widening it
    w.resize(1000, 700)
    pump(qapp, 0.4)
    assert w.viewer.btn_row.dropped
    w.resize(1500, 900)
    pump(qapp, 0.4)
    assert not w.viewer.btn_row.dropped
    w.close_viewer()
    pump(qapp, 0.3)
    after = w.minimumSizeHint()
    assert after.height() <= before.height() + 5 and after.width() <= before.width() + 5, (before, after)
