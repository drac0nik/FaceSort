"""1.65: Closer look on same-person pairs, the rail's Discard button with its bubble, the update button
that stays small until there's an update."""
from PySide6.QtCore import Qt

from conftest import pump
from test_ui import window  # noqa: F401  (fixture)


def test_closer_look(window, qapp, monkeypatch):
    import closer_look
    w = window
    a, b = [r[0] for r in w.conn.execute("SELECT id FROM persons WHERE name IN ('Alice','Bob') ORDER BY name")]
    merged = []
    monkeypatch.setattr(type(w), "merge_selected_pair", lambda self, p: merged.append(p), raising=False)
    dlg = closer_look.CloserLook(w, a, b, "faces look alike; names almost the same")
    dlg.show()
    pump(qapp, 0.3)
    left, right = dlg.sides[0], dlg.sides[1]
    assert left[0].title.text() == "Alice" and right[0].title.text() == "Bob"
    assert left[1].show and right[1].show
    assert not left[0].big.pixmap().isNull()
    dlg.full_b.setChecked(True)               # whole photos
    pump(qapp, 0.2)
    assert left[0].full and right[0].full
    dlg.merge()
    assert merged == [(a, b, "faces look alike; names almost the same")]


def test_pairs_card_has_closer_look(window, qapp):
    from PySide6.QtWidgets import QPushButton
    w = window
    a, b = [r[0] for r in w.conn.execute("SELECT id FROM persons WHERE name IN ('Alice','Bob') ORDER BY name")]
    card = w.pairs_page.card(a, b, "faces look alike", dict(w.conn.execute("SELECT id, name FROM persons")))
    assert any(btn.text() == "Closer look" for btn in card.findChildren(QPushButton))


def test_discard_button_and_bubble(window, qapp):
    w = window
    w.show()
    c = w.conn
    c.execute("UPDATE photos SET discarded=0")
    c.commit()
    w.rebuild_tree()
    pump(qapp, 0.3)
    assert not w.discard_pill.isVisible()
    ids = [r[0] for r in c.execute("SELECT id FROM photos LIMIT 3")]
    c.executemany("UPDATE photos SET discarded=1 WHERE id=?", [(i,) for i in ids])
    c.commit()
    w.rebuild_tree()
    pump(qapp, 0.3)
    assert w.discard_pill.isVisible() and w.discard_pill.text() == "3"
    w.discard_btn.click()
    pump(qapp, 0.3)
    assert tuple(w.view) == ("discarded", None)
    # (the rail order: … History, Settings, Discard, Help)
    lay = w.rail.layout()
    order = [lay.itemAt(i).widget() for i in range(lay.count()) if lay.itemAt(i).widget()]
    assert order.index(w.discard_btn) == order.index(w.help_btn) - 1


def test_update_button_small_until_update(window, qapp):
    w = window
    w.show()
    w.show_update_state(None)
    assert w.update_btn.toolButtonStyle() == Qt.ToolButtonIconOnly
    small = w.update_btn.sizeHint().width()
    w.show_update_state({"version": "9.9.9", "notes": ""})
    assert w.update_btn.toolButtonStyle() == Qt.ToolButtonTextBesideIcon
    pump(qapp, 0.6)                           # (it grows over a third of a second)
    assert w.update_btn.width() > small + 40
    assert "9.9.9" in w.update_btn.text()
    w.show_update_state(None)
    assert w.update_btn.toolButtonStyle() == Qt.ToolButtonIconOnly


def test_closer_look_closing_with_a_redraw_queued(window, qapp):
    """(1.65.1) Closing Closer look right after it resized left a redraw queued for its deleted pictures
    ('Internal C++ object (_Click) already deleted')."""
    import gc
    import closer_look
    w = window
    a, b = [r[0] for r in w.conn.execute("SELECT id FROM persons WHERE name IN ('Alice','Bob') ORDER BY name")]
    errors = []
    import sys
    old = sys.excepthook
    sys.excepthook = lambda *e: errors.append(e)
    try:
        dlg = closer_look.CloserLook(w, a, b, "faces look alike")
        dlg.show()
        pump(qapp, 0.2)
        for s, _u in dlg.sides:                              # queues the strips' redraw…
            s.resize(s.width() + 40, s.height() + 20)
        import shiboken6
        dlg.close()
        strips = [s for s, _u in dlg.sides]
        shiboken6.delete(dlg)                                # …and the window goes before it runs
        del dlg
        gc.collect()
        assert not shiboken6.isValid(strips[0])
        pump(qapp, 0.3)
    finally:
        sys.excepthook = old
    assert not errors, errors


def test_closer_look_picking_keeps_the_small_faces(window, qapp):
    """(1.65.1) Picking another small face only moves the highlight: the row isn't rebuilt (which let the
    big picture cover it), and the big picture stays above the row."""
    import closer_look
    w = window
    a, b = [r[0] for r in w.conn.execute("SELECT id FROM persons WHERE name IN ('Alice','Bob') ORDER BY name")]
    dlg = closer_look.CloserLook(w, a, b, "faces look alike")
    dlg.resize(1100, 700)
    dlg.show()
    pump(qapp, 0.4)
    s = dlg.sides[0][0]
    thumbs = list(s._thumbs)
    assert len(thumbs) >= 2
    s.pick(1)
    pump(qapp, 0.3)
    assert s._thumbs == thumbs and all(t.isVisible() for t in thumbs)
    assert "#2d8cd1" in thumbs[1].styleSheet() and "transparent" in thumbs[0].styleSheet()
    assert s.big.geometry().bottom() < thumbs[0].geometry().top()
    dlg.close()
