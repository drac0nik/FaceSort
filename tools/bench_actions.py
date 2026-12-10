"""Times everyday actions on the big made-up library (1.73): each action's own time on the window's
thread, and the longest freeze in the 2 s after it (what follows on from it).

    python tools/bench_big.py build <folder>          (once)
    python tools/bench_actions.py <folder> [filter]
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(folder, only=None):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
    import bench_big
    bench_big._fresh(folder)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["FACESORT_NO_PROMPT"] = "1"
    sys.setswitchinterval(float(os.environ.get("BENCH_SWITCH", "0.002")))   # (as FaceSort sets it)
    import stallwatch
    stallwatch.MIN_STALL = float(os.environ.get("BENCH_STALL", "0.06"))
    from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMenu, QMessageBox
    app = QApplication.instance() or QApplication([])
    for name in ("information", "warning", "question", "critical"):
        setattr(QMessageBox, name, staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
    QMessageBox.exec = lambda self: QMessageBox.StandardButton.No
    QDialog.exec = lambda self: QDialog.Rejected
    QMenu.exec = lambda self, *a, **k: None
    QInputDialog.getText = staticmethod(lambda *a, **k: ("", False))

    def pump(sec, until=None):
        end = time.time() + sec
        last = time.perf_counter()
        worst = 0.0
        while time.time() < end:
            app.processEvents()
            now = time.perf_counter()
            worst = max(worst, now - last)
            last = now
            if until is not None and until():
                break
            time.sleep(0.002)
        return worst * 1000

    import facesort
    w = facesort.MainWindow()
    w.resize(1400, 860)
    w.show()
    pump(15)
    end = time.time() + 120
    while time.time() < end and w.busy():
        pump(0.3)
    pump(3)
    import collections
    w.stallwatch.recent = collections.deque(maxlen=100000)
    out = {}
    c = w.conn
    pid = c.execute("SELECT id FROM persons WHERE name='Person 0007'").fetchone()[0]
    photo = c.execute("SELECT photo_id FROM faces WHERE person_id=? LIMIT 1", (pid,)).fetchone()[0]
    fids = [r[0] for r in c.execute("SELECT id FROM faces WHERE person_id IS NULL AND cluster IS NOT NULL LIMIT 3")]
    cat = c.execute("SELECT id FROM categories LIMIT 1").fetchone()

    def view(k):
        return lambda: (setattr(w, "view", None), w.show_view(k))

    def grid_select(n=1):
        def go():
            g = w.grid
            m = g.model()
            if m.rowCount():
                g.selectionModel().clearSelection()
                for r in range(min(n, m.rowCount())):
                    g.selectionModel().select(m.index(r, 0), g.selectionModel().SelectionFlag.Select)
        return go

    def menu():
        g = w.grid
        if g.model().rowCount():
            w.grid_menu(g.visualRect(g.model().index(0, 0)).center())

    def rename_and_back():
        w.rename_person_to(pid, "Person 0007 x") if hasattr(w, "rename_person_to") else \
            __import__("store").rename_person(w.conn, pid, "Person 0007 x")
        __import__("store").rename_person(w.conn, pid, "Person 0007")

    actions = [
        ("show a person", view(("person", pid))),
        ("show unknown faces", view(("unknown", None))),
        ("show unnamed group", view(("group", 5))),
        ("show a folder", view(("category", cat[0])) if cat else None),
        ("show Unassociated files", view(("unassoc", None))),
        ("show To Be Discarded", view(("discarded", None))),
        ("show overview", view(("smart_home", None))),
        ("select 1 photo", grid_select(1)),
        ("select 50 photos", grid_select(50)),
        ("right-click menu (built)", menu),
        ("open Settings (built)", lambda: w.open_settings()),
        ("open the viewer", lambda: w.open_viewer(w.grid.model().index(0, 0))),
        ("close the viewer", lambda: w.close_viewer() if hasattr(w, "close_viewer") else None),
        ("name 3 faces", lambda: w.assign_ids(fids, "Person 0009")),
        ("rename a person (store, there and back)", rename_and_back),
        ("rebuild the side lists", lambda: w.rebuild_tree()),
        ("open the name dialog (built)", lambda: w.ask_name()),
        ("open the name dialog again", lambda: w.ask_name()),
        ("auto-move tick after a change", lambda: (setattr(w, "_am_dirty", True), setattr(w, "_last_input", 0),
                                                   w.automove_tick())),
        ("side lists: what they need (tree_ctx)", lambda: w.tree_ctx()),
        ("refresh everything", lambda: w.refresh_all()),
    ]
    reps = int(os.environ.get("BENCH_REPEAT", "1"))
    actions = [a for a in actions for _ in range(reps)]
    for label, fn in actions:
        if fn is None or (only and only not in label):
            continue
        pump(0.5)
        prof = None
        if os.environ.get("BENCH_PROFILE") and os.environ["BENCH_PROFILE"] in label:
            import cProfile
            prof = cProfile.Profile()
            prof.enable()
        t = time.perf_counter()
        try:
            fn()
        except Exception as e:
            print(f"{label:<44} failed: {e}")
            continue
        own = (time.perf_counter() - t) * 1000
        n0 = len(w.stallwatch.recent)
        after = pump(2.0)
        pump(0.3)
        if os.environ.get("BENCH_STALLS"):
            for line in list(w.stallwatch.recent)[n0:]:
                print("      ", line[20:400])
        if prof is not None:
            prof.disable()
            import pstats
            st = pstats.Stats(prof)
            st.sort_stats("cumulative").print_stats(r"FaceSort/[a-z_]+\.py", 30)
        out[label] = (own, after)
        flag = "  <-- over 100 ms" if max(own, after) > 100 else ""
        print(f"{label:<44} {own:8.1f} ms   then longest freeze {after:7.1f} ms{flag}")
    print("stallwatch:", w.stallwatch.thread.is_alive(), len(w.stallwatch.recent), stallwatch.MIN_STALL)
    w._closing = True
    w.close()
    pump(1)
    json.dump(out, open(os.path.join(folder, f"actions-{int(time.time())}.json"), "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
