"""Closer look (1.65): two people from Possibly the same person side by side, big - their clearest
faces (click a small one to see it big), the whole photos with F or a click, then Merge or Not the same
right there."""
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QToolButton, QVBoxLayout

from quick_review import FaceStrip

FACES = 7


class CloserLook(QDialog):
    def __init__(self, win, a, b, why, parent=None):
        super().__init__(parent or win)
        self.win, self.a, self.b, self.why = win, a, b, why
        self.setWindowTitle("Closer look")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(1280, 820)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 12, 16, 12)
        top = QHBoxLayout()
        reasons = QLabel(" · ".join(why.split("; ")))
        reasons.setStyleSheet("color: #A9ABB1;")
        reasons.setWordWrap(True)
        top.addWidget(reasons, 1)
        self.full_b = QToolButton()
        self.full_b.setText("Whole photos   F")
        self.full_b.setCheckable(True)
        self.full_b.setToolTip("Show the whole photos (the face outlined) instead of the faces close up")
        self.full_b.toggled.connect(self.set_full)
        top.addWidget(self.full_b)
        v.addLayout(top)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.sides = []
        for i, pid in enumerate((a, b)):
            if i:
                line = QFrame()
                line.setFrameShape(QFrame.VLine)
                line.setStyleSheet("color: #3A3C43;")
                row.addWidget(line)
            s = FaceStrip(win, on_toggle=self.full_b.toggle)
            row.addWidget(s, 1)
            self.sides.append((s, self.unit(pid)))
        v.addLayout(row, 1)
        bar = QHBoxLayout()
        keys = QLabel("Click a small face to see it big  ·  F or click the picture: whole photo  ·  Esc close")
        keys.setStyleSheet("color: #8D8F96;")
        bar.addWidget(keys, 1)
        m = QPushButton("Merge…")
        m.setProperty("primary", "true")
        m.clicked.connect(self.merge)
        ns = QPushButton("Not the same")
        ns.clicked.connect(self.not_same)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for btn in (m, ns, close):
            bar.addWidget(btn)
        v.addLayout(bar)
        sc = QShortcut(QKeySequence("F"), self)
        sc.activated.connect(self.full_b.toggle)
        for s, u in self.sides:
            s.show_unit(u)

    def unit(self, pid):
        c = self.win.conn
        name = (c.execute("SELECT name FROM persons WHERE id=?", (pid,)).fetchone() or ("?",))[0]
        show = [r[0] for r in c.execute("SELECT id FROM faces WHERE person_id=? AND confirmed=1 AND ignored=0 "
                                        "ORDER BY COALESCE(clarity, 0) DESC LIMIT ?", (pid, FACES))]
        if not show:                       # (nobody confirmed yet: their suggestions)
            show = [r[0] for r in c.execute("SELECT id FROM faces WHERE person_id=? AND ignored=0 "
                                            "ORDER BY COALESCE(clarity, 0) DESC LIMIT ?", (pid, FACES))]
        size = c.execute("SELECT COUNT(*) FROM faces WHERE person_id=? AND confirmed=1 AND ignored=0",
                         (pid,)).fetchone()[0]
        return SimpleNamespace(kind="person", name=name, size=size, show=show or [0])

    def set_full(self, on):
        for s, u in self.sides:
            s.full = on
            s.show_unit(u)

    def showEvent(self, e):
        super().showEvent(e)
        for s, u in self.sides:
            s.show_unit(u)

    def merge(self):
        self.accept()
        self.win.merge_selected_pair((self.a, self.b, self.why))

    def not_same(self):
        self.accept()
        self.win.not_same_selected_pair((self.a, self.b, self.why))


def open_closer_look(win, a, b, why):
    dlg = CloserLook(win, a, b, why)
    dlg.setAttribute(Qt.WA_DeleteOnClose)      # (gone when closed - nothing left behind to redraw)
    dlg.exec()
