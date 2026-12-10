"""Plugins in the window (1.68): the Plugins page in Settings, and the Plugins submenu of the
right-click menus (photos, people, folders)."""
import os

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLabel, QMenu, QMessageBox, QPlainTextEdit,
                               QProgressDialog, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import plugins

WARNING = ("Plugins add edit filters and right-click commands written by other people. A plugin is a "
           "program: it can read, change or delete your files and send things over the internet, just "
           "like FaceSort itself. Only add plugins from people you trust.")
STATUS = {"on": "On", "off": "Off", "error": "Failed - switched off", "invalid": "Can't be used",
          "needs_ok": "Needs your OK (permissions)"}


def _open(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


class PluginsPage(QWidget):
    def __init__(self, win, s, parent=None):
        super().__init__(parent)
        self.win = win
        self.allowed0 = bool(s.get("plugins_allowed"))
        self.off = set(s.get("plugins_off") or [])
        self.grants = {k: list(v) for k, v in (s.get("plugins_grants") or {}).items()}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 14, 10)
        warn = QLabel(WARNING)
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #F2B544;")
        lay.addWidget(warn)
        self.allow = QCheckBox("Allow plugins")
        self.allow.setChecked(self.allowed0)
        self.allow.toggled.connect(self._allow_toggled)
        lay.addWidget(self.allow)
        if plugins.safe_mode:
            sm = QLabel("Safe mode: Shift was held while FaceSort started, so no plugins were loaded this time.")
            sm.setWordWrap(True)
            sm.setStyleSheet("color: gray;")
            lay.addWidget(sm)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Plugin", "Version", "Author", "Adds", "Status"])
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnWidth(0, 190)
        self.tree.setColumnWidth(3, 140)
        self.tree.currentItemChanged.connect(self._show_detail)
        self.tree.itemChanged.connect(self._item_changed)
        lay.addWidget(self.tree, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(130)
        self.detail.setPlaceholderText("Pick a plugin to see what it does (and why, if it failed).")
        lay.addWidget(self.detail)
        row = QHBoxLayout()
        for text, fn, tip in (("Install…", self.install, "A plugin shared as a .py file or a .zip"),
                              ("Add sample plugins", self.samples, "Small plugins to try or copy"),
                              ("Remove", self.remove, "Deletes the plugin's folder"),
                              ("Reload", self.reload, "Load the plugins again now (after changing one)")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
            if text == "Remove":
                self.remove_b = b
        self.perm_b = QPushButton("Allow permissions…")
        self.perm_b.setToolTip("What the picked plugin asks to be allowed to do (read your library, make albums ...)")
        self.perm_b.clicked.connect(self.allow_permissions)
        row.insertWidget(3, self.perm_b)
        row.addStretch()
        lay.addLayout(row)
        row = QHBoxLayout()
        b = QPushButton("Open plugins folder")
        b.clicked.connect(lambda: _open(plugins.plugins_dir()))
        row.addWidget(b)
        b = QPushButton("How to write a plugin")
        b.clicked.connect(lambda: _open(plugins.guide_path()))
        row.addWidget(b)
        b = QPushButton("Open log")
        b.setToolTip("FaceSort's log: plugins' errors and ctx.log() lines")
        b.clicked.connect(self._open_log)
        row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        import sys
        import facesort_plugin
        ver = QLabel(f"Plugin API {facesort_plugin.API_VERSION} · Python {sys.version.split()[0]} "
                     f"({'64' if sys.maxsize > 2 ** 32 else '32'}-bit)")
        ver.setStyleSheet("color: gray; font-size: 11px;")
        ver.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(ver)
        self.fill()

    def _open_log(self):
        from ui_common import log_path
        if os.path.exists(log_path()):
            _open(log_path())
        else:
            QMessageBox.information(self, "Log", "Nothing has been written to the log yet.")

    # ---------------------------------------------------------------- the list
    def fill(self):
        cur = self.tree.currentItem()
        cur_id = cur.data(0, Qt.UserRole) if cur else None
        self.tree.blockSignals(True)
        self.tree.clear()
        found = plugins.all_plugins() or list(plugins.discover().values())
        for p in sorted(found, key=lambda p: p.name.lower()):
            adds = []
            if p.filters:
                adds.append(f"{len(p.filters)} filter{'s' if len(p.filters) != 1 else ''}")
            if p.actions:
                adds.append(f"{len(p.actions)} command{'s' if len(p.actions) != 1 else ''}")
            status = p.status
            if status == "off" and p.id not in self.off and not self.allow.isChecked():
                status_t = "Off (plugins not allowed)"
            elif status == "off" and p.id not in self.off:
                status_t = "On after Reload / OK"
            elif status == "on" and p.id in self.off:
                status_t = "Off after Reload / OK"
            elif status == "needs_ok" and set(p.permissions) <= set(self.grants.get(p.id, [])):
                status_t = "On after Reload / OK"
            else:
                status_t = STATUS.get(status, status)
            it = QTreeWidgetItem([p.name, p.version, p.author, ", ".join(adds), status_t])
            it.setData(0, Qt.UserRole, p.id)
            if p.status != "invalid":
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Unchecked if p.id in self.off else Qt.Checked)
            if p.status in ("error", "invalid"):
                it.setForeground(4, Qt.red)
            elif status_t.startswith("Needs"):
                it.setForeground(4, Qt.darkYellow)
            self.tree.addTopLevelItem(it)
            if p.id == cur_id:
                self.tree.setCurrentItem(it)
        self.tree.blockSignals(False)
        if not found:
            self.detail.setPlainText("No plugins yet. Add the samples to try them, or put a plugin's folder in "
                                     f"the plugins folder:\n{plugins.plugins_dir()}")
        self._show_detail(self.tree.currentItem())

    def _plugin(self, it):
        if it is None:
            return None
        pid = it.data(0, Qt.UserRole)
        for p in plugins.all_plugins() or plugins.discover().values():
            if p.id == pid:
                return p
        return None

    def _show_detail(self, it, _prev=None):
        p = self._plugin(it)
        self.remove_b.setEnabled(p is not None)
        if p is None:
            return
        lines = [p.description or "(no description)"]
        for f in p.filters:
            lines.append(f"• Edit filter: {f.name}" + (f" - {f.description}" if f.description else ""))
        for a in p.actions:
            where = ", ".join({"photos": "photos", "person": "people", "folder": "folders"}[w] for w in a.on)
            lines.append(f"• Right-click on {where}: {a.name}" + (f" - {a.description}" if a.description else ""))
        for g in p.groups:
            lines.append(f"• Smart group: {g.name}" + (f" - {g.description}" if g.description else ""))
        for e in p.entries:
            lines.append(f"• Sidebar entry: {e.name}" + (f" - {e.description}" if e.description else ""))
        if p.permissions:
            import facesort_plugin
            ok = set(self.grants.get(p.id, []))
            lines.append("Permissions it asks for:")
            for perm in p.permissions:
                lines.append(f"   {'✓' if perm in ok else '✗'} {facesort_plugin.PERMISSIONS.get(perm, perm)}")
            if not set(p.permissions) <= ok:
                lines.append("   Press “Allow permissions…” to use it.")
        lines.append(f"{'File' if p.single else 'Folder'}: {p.path}")
        if p.error:
            lines.append("")
            lines.append("Problem: " + p.error)
        self.detail.setPlainText("\n".join(lines))

    def allow_permissions(self):
        """(1.72) OK (or take back) what the picked plugin asks to be allowed to do."""
        import facesort_plugin
        p = self._plugin(self.tree.currentItem())
        if p is None:
            return
        if not p.permissions:
            QMessageBox.information(self, "Permissions", f"“{p.name}” doesn't ask for any permissions.")
            return
        have = set(self.grants.get(p.id, []))
        lines = "".join(f"<li>{facesort_plugin.PERMISSIONS[x]}</li>" for x in p.permissions)
        box = QMessageBox(self)
        box.setWindowTitle("Permissions")
        box.setTextFormat(Qt.RichText)
        box.setText(f"<b>{p.name}</b> {p.version}" + (f" by {p.author}" if p.author else "")
                    + f" asks to be allowed to:<ul>{lines}</ul>"
                    "Permissions decide what FaceSort gives the plugin. They aren't a lock: a plugin is a program "
                    "and could still read your files directly - only allow plugins from people you trust.")
        yes = box.addButton("Allow", QMessageBox.AcceptRole)
        no = box.addButton("Don't allow" if have else "Cancel", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is yes:
            self.grants[p.id] = list(p.permissions)
        elif box.clickedButton() is no and have:
            self.grants.pop(p.id, None)
        self.fill()

    def _item_changed(self, it, col):
        if col != 0:
            return
        pid = it.data(0, Qt.UserRole)
        if it.checkState(0) == Qt.Checked:
            self.off.discard(pid)
        else:
            self.off.add(pid)
        QTimer.singleShot(0, self.fill)

    def _allow_toggled(self, on):
        if on and not self.allowed0:
            if QMessageBox.warning(self, "Allow plugins?", WARNING + "\n\nAllow plugins?",
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                self.allow.blockSignals(True)
                self.allow.setChecked(False)
                self.allow.blockSignals(False)
                return
            self.allowed0 = True
        self.fill()

    # ---------------------------------------------------------------- buttons
    def settings_now(self):
        s = dict(getattr(self.win, "settings", {}) or {})
        self.save_to(s)
        return s

    def reload(self):
        s = self.settings_now()
        plugins.load_all(s)
        if hasattr(self.win, "plugins_reloaded"):
            self.win.plugins_reloaded()
        self.fill()

    def install(self):
        path, _ = QFileDialog.getOpenFileName(self, "Install a plugin", "", "Plugin (*.py *.zip)")
        if not path:
            return
        meta, _top, problem = plugins.inspect(path)
        if problem:
            QMessageBox.warning(self, "Install a plugin", f"That isn't a FaceSort plugin: {problem}")
            return
        there = any(os.path.exists(os.path.join(plugins.plugins_dir(), meta["id"] + x)) for x in ("", ".py"))
        text = (f"<b>{meta.get('name') or meta['id']}</b> {meta.get('version', '')}"
                + (f" by {meta['author']}" if meta.get("author") else "")
                + (f"<br>{meta['description']}" if meta.get("description") else "")
                + ("<br><br>It replaces the copy you have." if there else "")
                + f"<br><br>{WARNING}<br><br>Install it?")
        if QMessageBox.question(self, "Install a plugin", text) != QMessageBox.Yes:
            return
        try:
            plugins.install(path)
        except Exception as e:
            QMessageBox.warning(self, "Install a plugin", str(e))
            return
        self.reload()

    def samples(self):
        done = plugins.add_samples()
        self.reload()
        QMessageBox.information(self, "Sample plugins",
                                (f"Added {len(done)} sample plugin{'s' if len(done) != 1 else ''}." if done else
                                 "The samples are already in your plugins folder.")
                                + ("" if self.allow.isChecked() else "\n\nTick “Allow plugins” to use them."))

    def remove(self):
        p = self._plugin(self.tree.currentItem())
        if p is None:
            return
        if QMessageBox.question(self, "Remove plugin", f"Delete the plugin “{p.name}”?\n{p.path}") != QMessageBox.Yes:
            return
        try:
            plugins.remove(p.id)
        except Exception as e:
            QMessageBox.warning(self, "Remove plugin", str(e))
        self.off.discard(p.id)
        self.reload()

    def save_to(self, s):
        s["plugins_allowed"] = self.allow.isChecked()
        s["plugins_off"] = sorted(self.off)
        s["plugins_grants"] = {k: sorted(v) for k, v in self.grants.items()}


# ------------------------------------------------------------------ right-click menus
class _Bridge(QObject):
    progress = Signal(int, int, str)
    message = Signal(str)
    changed = Signal()
    done = Signal(bool, str)


def add_menu(win, menu, what="selection", ident=None):
    """A Plugins submenu with the actions for what was right-clicked (nothing if there are none)."""
    where = {"selection": "photos", "person": "person", "folder": "folder"}.get(what, what)
    acts = plugins.actions(where)
    if not acts:
        return None
    sub = QMenu("Plugins", menu)
    for a in sorted(acts, key=lambda a: (a.plugin.name.lower(), a.name.lower())):
        act = sub.addAction(a.name + ("…" if a.background else ""), lambda a=a: run(win, a, what, ident))
        if a.description:
            act.setToolTip(a.description)
    sub.setToolTipsVisible(True)
    menu.addMenu(sub)
    return sub


def photo_list(conn, pids):
    """[{"id", "path", "people"}] in pids' order; encrypted photos as readable copies."""
    pids = [int(p) for p in pids]
    paths, people = {}, {}
    for i in range(0, len(pids), 500):
        chunk = pids[i:i + 500]
        q = ",".join("?" * len(chunk))
        for pid, path in conn.execute(f"SELECT id, path FROM photos WHERE id IN ({q})", chunk):
            paths[pid] = path
        for pid, name in conn.execute(
                f"""SELECT DISTINCT f.photo_id, p.name FROM faces f JOIN persons p ON p.id=f.person_id
                    WHERE f.photo_id IN ({q}) AND f.confirmed=1 AND f.ignored=0
                    UNION SELECT pp.photo_id, p.name FROM photo_people pp JOIN persons p ON p.id=pp.person_id
                    WHERE pp.photo_id IN ({q})""", chunk + chunk):
            people.setdefault(pid, []).append(name)
    try:
        import fsx
        plain = lambda p: fsx.plain(p, conn)
    except Exception:
        plain = lambda p: p
    return [{"id": pid, "path": plain(paths[pid]), "people": sorted(set(people.get(pid, [])))}
            for pid in pids if pid in paths]


def run(win, a, what, ident=None):
    pids, label, _person, order = win._target(what, ident)
    photos = photo_list(win.conn, order or pids)
    if not photos:
        win.statusBar().showMessage("No photos to give the plugin.", 6000)
        return
    kind = {"selection": "photos"}.get(what, what)
    name = label if what in ("person", "folder") else ""

    def files_changed():
        if win.busy():
            win.statusBar().showMessage("FaceSort will pick up the plugin's changes at the next scan.", 8000)
        else:
            win.start_scan(check_only=True)

    def show(ok, msg):
        if msg:
            (QMessageBox.information if ok else QMessageBox.warning)(win, a.name, msg)
        elif ok:
            win.statusBar().showMessage(f"{a.name}: done", 5000)
        if not ok and a.plugin.status == "error" and hasattr(win, "plugins_reloaded"):
            win.plugins_reloaded()

    msg = lambda text: win.statusBar().showMessage(str(text), 8000)
    if not a.background:
        ctx = plugins.make_action_ctx(a, kind, name, photos, window=win, message=msg,
                                      files_changed=lambda: QTimer.singleShot(0, files_changed))
        win._busy_plugin = a.id                  # (1.73) the speed report names a plugin that holds the window
        try:
            ok, text = plugins.run_action(a, ctx)
        finally:
            win._busy_plugin = None
        show(ok, text)
        return
    import threading
    br = _Bridge(win)
    dlg = QProgressDialog(f"{a.name}…", "Cancel", 0, 0, win)
    dlg.setWindowTitle(a.plugin.name)
    dlg.setMinimumDuration(400)
    dlg.setWindowModality(Qt.NonModal)
    stop = threading.Event()
    dlg.canceled.connect(stop.set)

    def prog(d, t, text):
        dlg.setMaximum(max(0, t))
        dlg.setValue(min(d, t) if t else 0)
        if text:
            dlg.setLabelText(text)
    br.progress.connect(prog)
    br.message.connect(msg)
    br.changed.connect(files_changed)

    def finished(ok, text):
        dlg.reset()
        dlg.deleteLater()
        br.deleteLater()
        show(ok, text)
    br.done.connect(finished)
    ctx = plugins.make_action_ctx(a, kind, name, photos, window=None, message=br.message.emit,
                                  files_changed=br.changed.emit,
                                  progress=lambda d, t, text="": br.progress.emit(int(d), int(t), str(text or "")),
                                  cancelled=stop.is_set)

    def work():
        ok, text = plugins.run_action(a, ctx)
        if stop.is_set() and ok and not text:
            text = "Stopped."
        br.done.emit(ok, text)
    threading.Thread(target=work, daemon=True, name=f"plugin {a.id}").start()


def run_entry(win, eid):
    """(1.72) A plugin's sidebar entry was clicked: run its command (on this thread)."""
    e = plugins.find("entry", eid)
    if e is None:
        return
    library, albums = plugins._grants(e.plugin)
    ctx = plugins.Ctx(kind="sidebar", name="", photos=[], paths=[], library=library, albums=albums,
                      plugin_dir=e.plugin.folder, data_dir=plugins.plugin_data_dir(e.plugin.id), window=win,
                      message=lambda text: win.statusBar().showMessage(str(text), 8000),
                      log=lambda text: plugins._log(f"[{e.plugin.id}] {text}"),
                      files_changed=lambda: QTimer.singleShot(0, lambda: None if win.busy() else
                                                              win.start_scan(check_only=True)),
                      progress=lambda d, t, text="": None, cancelled=lambda: False)
    win._busy_plugin = e.id
    try:
        ok, text = plugins.run_action(e, ctx)
    finally:
        win._busy_plugin = None
    if text:
        (QMessageBox.information if ok else QMessageBox.warning)(win, e.name, text)
    if not ok and e.plugin.status == "error" and hasattr(win, "plugins_reloaded"):
        win.plugins_reloaded()


def attach(win):
    """(1.72) Called once the window exists: plugins' album changes and smart groups go through it."""
    import plugin_library
    plugins.host = win
    plugin_library._Invoker.install()
    QTimer.singleShot(3000, lambda: plugin_library.refresh_groups(win))
