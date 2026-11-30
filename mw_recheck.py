"""Check again (1.66): the window's side of recheck.py - the menu items on a person or folder, the list
of doubtful faces, and what the keys do there."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

import recheck
import store


class RecheckMixin:
    def start_recheck(self, target):
        """target: ("person", id) or ("category", id). Looks over the faces and opens the list."""
        c = self.conn
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            thr = store.threshold(self.settings)
            if target[0] == "person":
                res = recheck.check(c, thr, person_ids=[target[1]])
                what = self.person_name(target[1])
            else:
                inside = {target[1]} | store.category_descendants(c, target[1])
                q = ",".join(map(str, inside))
                photos = [r[0] for r in c.execute(f"SELECT id FROM photos WHERE category_id IN ({q})")]
                pids = {r[0] for r in c.execute(
                    f"""SELECT DISTINCT f.person_id FROM faces f JOIN photos ph ON ph.id=f.photo_id
                        WHERE ph.category_id IN ({q}) AND f.person_id IS NOT NULL AND f.ignored=0""")}
                res = recheck.check(c, thr, person_ids=pids, photo_ids=photos)
                what = store.folder_label(c, target[1]) or "this folder"
        finally:
            QApplication.restoreOverrideCursor()
        self._recheck = getattr(self, "_recheck", {})
        self._recheck[tuple(target)] = (what, res)
        if not res:
            QMessageBox.information(self, "Check again", f"Nothing looks out of place in {what}.")
            return
        QApplication.processEvents()         # (the right-click picked the row: let that settle first)
        for tr in getattr(self, "trees", ()):
            tr.blockSignals(True)
            tr.clearSelection()
            tr.setCurrentItem(None)
            tr.blockSignals(False)
        self._sync_pending = False
        self.view = ("recheck", tuple(target))
        self.refresh_grid(keep_selection=False)

    def recheck_rows(self, target):
        """The gallery rows for the doubtful faces, in sections by reason."""
        c = self.conn
        what, res = getattr(self, "_recheck", {}).get(tuple(target), ("?", []))
        res = recheck.still_doubtful(c, res)
        self._recheck[tuple(target)] = (what, res)
        info = {}
        ids = [r[0] for r in res]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = ",".join("?" * len(chunk))
            for fid, path, conf in c.execute(f"""SELECT f.id, ph.path, f.confirmed FROM faces f
                                                 JOIN photos ph ON ph.id=f.photo_id WHERE f.id IN ({q})""", chunk):
                info[fid] = (path, conf)
        names = dict(c.execute("SELECT id, name FROM persons"))
        many = len({r[1] for r in res}) > 1
        rows = []
        for key, title in recheck.REASONS:
            part = [r for r in res if r[2] == key and r[0] in info]
            if not part:
                continue
            rows.append((0, f"{title}   ·   {len(part):,}", None, 1))
            for fid, pid, _k, label, _b, _o in part:
                rows.append((fid, info[fid][0], (f"{names.get(pid, '?')}: " if many else "") + label, info[fid][1]))
        return what, res, rows

    def recheck_selected(self):
        ids = set(self.sel_faces())
        _w, res = getattr(self, "_recheck", {}).get(tuple(self.view[1]), ("", []))
        return [r for r in res if r[0] in ids]

    def act_recheck_ok(self):
        """Looks right: confirmed, and not listed again."""
        ids = self.sel_faces()
        if not ids:
            return
        store.confirm(self.conn, ids)
        recheck.mark_ok(self.conn, ids)
        self.quick_change(regroup=False, drop=ids)

    def act_recheck_move(self):
        """"Looks like <name>": give the picked faces to the person they look like."""
        picked = [r for r in self.recheck_selected() if r[5]]
        if not picked:
            QMessageBox.information(self, "Check again", "Pick faces from “Looks more like someone else” first.")
            return
        by = {}
        for r in picked:
            by.setdefault(r[5], []).append(r[0])
        for pid, ids in by.items():
            store.assign(self.conn, ids, pid)
        self.quick_change(drop=[r[0] for r in picked])

    def act_recheck_again(self):
        self.start_recheck(tuple(self.view[1]))
