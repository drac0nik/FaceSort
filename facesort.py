"""FaceSort - sort and tag your photos by the people in them. Runs 100% on your PC."""
import multiprocessing
import os
import sys
import traceback
if __name__ == "__main__":
    # the packaged exe started as one of FaceSort's helper processes (helpers.py): it runs its
    # jobs and ends here, before anything heavy (the window, Qt) is loaded
    multiprocessing.freeze_support()
import cpulimit
cpulimit.APPLIED = cpulimit.apply()    # before numpy/OpenCV load: they read their thread counts once
import engine
import store
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QIntValidator, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListView, QListWidget, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget, QStyle, QTabBar, QToolBar, QToolButton,
    QTreeWidget, QVBoxLayout, QWidget, QWidgetAction)
from icons import app_icon
from ui_common import (
    APP_VERSION, DETECTOR_VERSION, ElidedLabel, FOLDER_BAR_MIN, HEAD_COL, LEGEND_GRAY, log, log_path,
    open_file, path_label, PixCache, show_in_folder, SideTree, std_icon, tool_button)
from gallery import FaceDelegate, FaceModel, GalleryView, HiResLoader, ToolRow
from mw_data import DataMixin
from mw_lists import ListsMixin
from mw_gallery import GalleryMixin
from mw_actions import ActionsMixin
from mw_folders import FoldersMixin
from mw_engine import EngineMixin
from mw_albums import AlbumsMixin
from mw_vaults import VaultsMixin
from mw_settings import SettingsMixin
from mw_jobs import JobsMixin
from mw_files import FilesMixin
from mw_web import WebMixin
from mw_recheck import RecheckMixin


class HeaderBar(QToolBar):
    """(1.66.1) The top bar never sets how wide the window must be (its buttons and the progress pill
    made a maximized window creep wider than the screen). On a narrow window the last buttons fold
    into the » menu at the right instead."""
    def minimumSizeHint(self):
        s = super().minimumSizeHint()
        return QSize(min(s.width(), 320), s.height())


class MainWindow(DataMixin, ListsMixin, GalleryMixin, ActionsMixin, FoldersMixin,
                 EngineMixin, AlbumsMixin, VaultsMixin, SettingsMixin, JobsMixin, FilesMixin, WebMixin, RecheckMixin,
                 QMainWindow):
    """The main window. Its methods are spread over the mixins (mw_*.py) by topic;
    this file has the window's layout and start-up."""
    def __init__(self):
        super().__init__()
        self.settings = store.load_settings()
        self.conn = store.connect()
        import history
        history.install(store)            # (1.47) the window's changes go into the history
        # the window's changes are saved by commit(); anything an action leaves open is saved as
        # soon as the window is idle, so it never holds the write gate (dbgate) for long
        self._save_timer = QTimer(self)
        self._save_timer.timeout.connect(self._save_if_idle)
        self._save_timer.start(250)
        try:
            store.ensure_vault(self.conn)          # there's always a Vault for private photos
            store.apply_vault_hiding(self.conn)    # locked vaults stay hidden, from the very start
        except Exception as e:
            log(f"vaults: {e}")
        self.pix_cache = PixCache()
        self.rep_cache = {}                        # side-list face icons: face id -> (picture checksum, icon)
        self.rep_cache_checked = -1
        self.hi_cache = {}
        self.safe_on, self._safe_photos, self._safe_faces, self._safe_cache = False, set(), set(), {}
        import dialogs
        dialogs.gpu_names(wait=False)              # (Settings shows them; asking Windows can take seconds)
        import stallwatch                          # speed report: notes moments the window is slow
        self.stallwatch = stallwatch.StallWatch(os.path.join(store.data_dir(), "speed.log"),
                                                lambda: f"view={getattr(self, 'view', ('',))[0]}"
                                                + (f" plugin={self._busy_plugin}" if getattr(self, "_busy_plugin", None)
                                                   else ""))
        if not os.environ.get("FACESORT_NO_STALLWATCH"):
            self.stallwatch.start(self)
        self.cell = int(self.settings.get("thumb_size", 120))
        self.viewer_mode = self.settings.get("view_mode") == "viewer"
        self._data_gen = 0
        self._pid_cache = {}
        self.hires = HiResLoader()
        self.worker = None          # scan / tags / export
        self.regroup_worker = None
        self.regroup_pending = False
        self.view = ("unknown", None)
        self.anchor = []            # face ids used to find "the same group" after regrouping

        self.setWindowTitle(f"FaceSort {APP_VERSION}")      # so you can see which version is running
        self.resize(1280, 820)
        icon_path = engine.resource_path("icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self.regroup_timer = QTimer(self, singleShot=True, interval=2500)   # waits until you pause
        self.regroup_timer.timeout.connect(self.start_regroup)
        self.refresh_timer = QTimer(self, singleShot=True, interval=450)
        self.refresh_timer.timeout.connect(self._deferred_refresh)
        self.content_timer = QTimer(self, singleShot=True, interval=5000)     # learn Safe / Suggestive / Explicit
        self.content_timer.timeout.connect(lambda: self.start_content_learning())
        self.ckpt_timer = QTimer(self, interval=120000)     # (1.45.3) keep the write-ahead log short
        self.ckpt_timer.timeout.connect(lambda: self.start_checkpoint())
        self.ckpt_timer.start()
        self.sex_timer = QTimer(self, singleShot=True, interval=5000)         # learn from corrections, once you pause
        self.sex_timer.timeout.connect(lambda: self.start_sex_learning())
        self.pending_timer = QTimer(self, singleShot=True, interval=6000)     # Sort into folders (N)
        self.pending_timer.timeout.connect(lambda: None if self.busy() else self.start_misplaced())
        # remembering people (known-people file + reference file) is saved in the background a
        # little while after you stop, not after every confirm
        self.remember_timer = QTimer(self, singleShot=True, interval=15000)
        self.remember_timer.timeout.connect(self.start_remember)
        self.remember_worker = None
        self._last_input = 0.0
        # notices when you're busy clicking / typing (1.56: from Windows' own last-input time - an
        # application-wide event filter crashed with the built-in browser's own objects)
        self.input_timer = QTimer(self, interval=300)
        self.input_timer.timeout.connect(self.poll_input)
        self.input_timer.start()
        self.dup_timer = QTimer(self, singleShot=True, interval=1200)     # duplicates: worked out in the background
        self.dup_timer.timeout.connect(self.start_dup_sets)
        self._remember_dirty = False

        self._build_toolbar()
        self._build_body()
        self._build_status()
        self.setAcceptDrops(True)       # drop photos, videos or folders anywhere on the window
        self._scan_after = False
        self.safe_view_changed()                   # (what Safe view blurs, before anything is drawn)
        if self.load_list_questions() and os.environ.get("FACESORT_SYNC_LISTS") != "1":
            # (1.61) the lists as they were when FaceSort closed are drawn at once; their numbers are then
            # read again in the background and anything that changed is swapped in
            ans = self.load_list_answers()
            if ans:
                try:
                    import treespec
                    boot = getattr(self, "_boot_spec", None)
                    self.apply_lists(ans, True, True, spec=(boot, treespec.digest(boot)) if boot else None)
                    self._boot_spec = None
                except Exception as e:
                    log(f"lists from last time: {e}")
            self.refresh_all()
            QTimer.singleShot(60000, self.save_list_questions)
        else:
            self.refresh_all(first=True)
            QTimer.singleShot(5000, self.save_list_questions)
        try:
            import known
            known.warm_names()                     # (1.51.1) the first right-click doesn't wait for it
        except Exception:
            pass
        if self.settings.get("detector_version", 1) < DETECTOR_VERSION:
            # face detection improved since these photos were scanned: re-check the ones
            # where nothing was found (names and photo tags are kept)
            self.conn.execute("UPDATE photos SET mtime=NULL WHERE error IS NULL AND nfaces=0")
            self.conn.commit()
            self.settings["detector_version"] = DETECTOR_VERSION
            store.save_settings(self.settings)
        QTimer.singleShot(300, self.startup)
        # (1.61) the window's changes are saved as soon as it's idle: an open transaction holds the write gate,
        # and background jobs (and the helpers) wait for it - the log showed it held for 2-3 s at a time
        self.commit_timer = QTimer(self, interval=150)
        self.commit_timer.timeout.connect(self._commit_open)
        self.commit_timer.start()

    def _commit_open(self):
        try:
            c = self.conn
            if c is not None and c.in_transaction and not getattr(c, "_block", 0):
                c.commit()
        except Exception:
            pass

    # ------------------------------------------------------------------ layout
    def _build_toolbar(self):
        """(1.63) The header: the app's name, one search box, what's running, Next task, Import, and the
        Library / Help menus - everything the old row of buttons had, nothing removed."""
        tb = HeaderBar("Main")
        tb.setObjectName("header")
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.setIconSize(QSize(18, 18))
        tb.setContextMenuPolicy(Qt.PreventContextMenu)
        self.addToolBar(tb)
        self.header = tb

        def action(text, icon, fn, tip="", std=True):
            a = QAction(std_icon(icon) if std else app_icon(icon), text, self)
            a.triggered.connect(fn)
            a.setToolTip(tip or text)
            return a

        # the app's name
        brand = QLabel()
        brand.setTextFormat(Qt.RichText)
        brand.setText("<span style='font-size: 11.5pt; font-weight: 600'>FaceSort</span>")
        brand.setContentsMargins(4, 0, 18, 0)
        logo = QLabel()
        icon_path = engine.resource_path("icon.png")
        if os.path.exists(icon_path):
            logo.setPixmap(QIcon(icon_path).pixmap(24, 24))
        tb.addWidget(logo)
        tb.addWidget(brand)
        self._brand = brand
        # one search box: typing narrows the lists on the left; Enter searches photos by description
        self.omni = QLineEdit()
        self.omni.setObjectName("omni")
        self.omni.setPlaceholderText("Search people, folders, photos - or describe one: “beach at sunset”   (Ctrl K)")
        self.omni.addAction(app_icon("search"), QLineEdit.LeadingPosition)
        self.omni.setClearButtonEnabled(True)
        self.omni.setToolTip("Type to find a person or folder in the lists (Smart Groups: file names too).\n"
                             "Press Enter to search your photos by what's in them - a small AI model on this PC.")
        self.omni.textChanged.connect(self.omni_changed)
        self.omni.returnPressed.connect(self.omni_enter)
        self.omni.setParent(tb)                 # (1.63.1) centred on the window, over the header row
        self._header = tb
        tb.installEventFilter(self)
        sc = QShortcut(QKeySequence("Ctrl+K"), self)
        sc.setContext(Qt.WindowShortcut)
        sc.activated.connect(lambda: (self.omni.setFocus(), self.omni.selectAll()))
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        # what's running (the progress strip below has Stop and the details)
        self.status_pill = QLabel()
        self.status_pill.setObjectName("statuspill")
        self.status_pill.setMaximumWidth(320)          # (1.66.1) long progress text can't widen the window
        self.status_pill.hide()
        self.a_pill = tb.addWidget(self.status_pill)
        self.a_pill.setVisible(False)
        pill_timer = QTimer(self, interval=500)
        pill_timer.timeout.connect(self.update_status_pill)
        pill_timer.start()
        # the actions (all kept - the menus below hold them)
        self.a_add = action("Add folder…", QStyle.SP_DirOpenIcon, self.add_folder, "Add a folder of photos")
        self.a_scan = action("Scan", QStyle.SP_BrowserReload, self.toggle_scan, "Look for new or changed photos")
        self.a_scan_videos = action("Scan videos", QStyle.SP_DriveDVDIcon, lambda: self.start_scan(videos_only=True),
                                    "Look for faces in new videos (Settings › Videos: only when I click Scan videos)")
        self.a_scan_videos.setVisible(self.settings.get("video_mode", "after") == "separate")
        self.limit_edit = QLineEdit(str(int(self.settings.get("import_limit", 0) or 0)))
        self.limit_edit.setValidator(QIntValidator(0, 10_000_000, self))
        self.limit_edit.setFixedWidth(80)
        self.limit_edit.setAlignment(Qt.AlignRight)
        self.limit_edit.setToolTip("How many new files each Scan imports. 0 = no limit.\n"
                                   "With a limit, FaceSort stops at that many, groups and suggests, and waits - click "
                                   "Scan when you're ready for the next batch. (It also won't import anything by "
                                   "itself at start-up.)")
        self.limit_edit.editingFinished.connect(self.save_import_limit)
        self.a_tags = action("Write tags", QStyle.SP_DialogSaveButton, self.write_tags,
                             "Save people's names into the photo files")
        self.a_export = action("Sort into folders…", QStyle.SP_DirLinkIcon, self.export_folders,
                               "Copy or move photos into one folder per person")
        self.a_bring = action("Bring everything into the library…", QStyle.SP_DirIcon, lambda: self.bring_into_library())
        self.a_reconnect = action("Reconnect files to their galleries…", QStyle.SP_DirLinkIcon,
                                  lambda: self.reconnect_galleries())
        self.a_review = action("Quick review", QStyle.SP_MediaPlay, self.quick_review,
                               "Answer yes/no questions that sort the most faces per keypress   (Ctrl R)")
        self.a_review.setShortcut(QKeySequence("Ctrl+R"))
        self.a_next = action("Next task", QStyle.SP_MediaSkipForward, lambda: self.next_task(),
                             "Go to the job that sorts the most photos: the person whose suggestions, or the unnamed "
                             "group, covering the most photos not sorted yet")
        self.a_galleries = action("Check galleries", QStyle.SP_ArrowDown, self.check_galleries,
                                  "Gallery watcher: download what's new in the galleries you watch (and set them up)")
        self.a_browser = action("Gallery Watcher", QStyle.SP_ComputerIcon, lambda: self.open_gallery_watcher(),
                                "The browser (stays signed in, Max Image Saver built in) and the galleries you watch")
        self.a_safe = QAction(app_icon("safe"), "Safe view", self)    # blur explicit photos everywhere
        self.a_safe.setCheckable(True)
        self.a_safe.setChecked(bool(self.settings.get("safe_view")))
        self.a_safe.setToolTip("Safe view: blur explicit photos everywhere (and suggestive ones, if chosen in Settings)")
        self.a_safe.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.a_safe.toggled.connect(self.toggle_safe_view)
        self.addAction(self.a_safe)
        self.addAction(self.a_review)
        self.a_history = action("History", QStyle.SP_BrowserReload, self.show_history,
                                "Everything you've done in the last 30 days - undo any of it (Ctrl+Z undoes the last change)")
        self.a_settings = action("Settings", QStyle.SP_FileDialogDetailedView, self.open_settings)
        self.a_help = action("Help", QStyle.SP_DialogHelpButton, self.show_help)
        self.a_details = QAction(app_icon("info"), "Details", self)      # its button sits by the thumbnail slider
        self.a_details.triggered.connect(lambda on: self.show_details(on))
        self.a_details.setToolTip("Show / hide the details panel on the right (size, dimensions, EXIF…)")
        self.a_details.setCheckable(True)
        self.a_details.setChecked(bool(self.settings.get("details_panel", False)))

        def menu_button(text, icon, menu, tip, primary=False, default=None):
            b = QToolButton()
            b.setText(text)
            if icon is not None:
                b.setIcon(icon)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setToolTip(tip)
            b.setMenu(menu)
            if default is not None:
                b.setDefaultAction(default)
                b.setPopupMode(QToolButton.MenuButtonPopup)
                b.setText(text)
            else:
                b.setPopupMode(QToolButton.InstantPopup)
            b.setProperty("primary" if primary else "pill", "true")
            tb.addWidget(b)
            return b
        # Next task (Quick review and the one-offs in its menu)
        mn = QMenu(self)
        mn.addAction(self.a_next)
        mn.addAction(self.a_review)
        mn.addSeparator()
        mn.addAction("Set aside one-off faces as strangers…", lambda: self.set_aside_one_offs())
        self.next_btn = menu_button("Next task", std_icon(QStyle.SP_MediaSkipForward), mn,
                                    self.a_next.toolTip(), default=self.a_next)
        # Library: tags, sorting into folders, galleries, Safe view, History
        ml = QMenu(self)
        ml.addAction(self.a_export)
        ml.addAction(self.a_bring)
        ml.addAction(self.a_reconnect)
        ml.addAction(self.a_tags)
        ml.addSeparator()
        ml.addAction(self.a_galleries)
        ml.addSeparator()
        ml.addAction(self.a_safe)
        ml.addAction(self.a_history)
        self.library_btn = menu_button("Library", app_icon("folder"), ml,
                                       "Sort into folders, write tags, check galleries, Safe view and History")
        self.a_export.changed.connect(self._library_badge)
        # Import: add a folder, scan, the import limit
        mi = QMenu(self)
        mi.addAction(self.a_add)
        mi.addAction(self.a_scan)
        mi.addAction(self.a_scan_videos)
        lim = QWidget()
        ll = QHBoxLayout(lim)
        ll.setContentsMargins(12, 4, 12, 4)
        lt = QLabel("Import limit (0 = none)")
        lt.setToolTip(self.limit_edit.toolTip())
        ll.addWidget(lt, 1)
        ll.addWidget(self.limit_edit)
        wa = QWidgetAction(mi)
        wa.setDefaultWidget(lim)
        mi.addAction(wa)
        self.import_btn = menu_button("+  Import", None, mi,
                                      "Add a folder of photos, scan for new ones, and the import limit", primary=True)
        # "Check for updates", which becomes a green "Update to x.y.z" when a newer version is out
        self.update_btn = QToolButton()
        self.update_btn.setIcon(app_icon("export"))
        self.update_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.update_btn.clicked.connect(self.update_clicked)
        self.a_update = tb.addWidget(self.update_btn)
        self.show_update_state(None)
        QTimer.singleShot(0, self.place_omni)

    def place_omni(self):
        """(1.63.1) The search box in the middle of the window's width - as wide as it can be without
        running into the name on the left or the buttons on the right."""
        tb = getattr(self, "_header", None)
        if tb is None or not hasattr(self, "omni"):
            return
        right = [w for w in (self.status_pill, self.next_btn, self.library_btn, self.import_btn, self.update_btn)
                 if w.isVisible()]
        right_x = min((w.geometry().x() for w in right), default=tb.width())
        left_x = self._brand.geometry().right() if self._brand.isVisible() else 0
        half = min(tb.width() // 2 - left_x, right_x - tb.width() // 2) - 14
        w = max(160, min(620, 2 * half))
        h = self.omni.sizeHint().height()
        self.omni.setGeometry((tb.width() - w) // 2, (tb.height() - h) // 2, w, h)
        self.omni.raise_()
        self.omni.show()

    def rail_buttons(self):
        return [b for b in self.rail.findChildren(QToolButton) if b.property("rail") == "true"]

    def fit_rail(self):
        """(1.66.1) Words under the rail's icons when there's room; icons only when the window is short
        (the words are in each button's tooltip). The rail scrolls if even that doesn't fit."""
        if not hasattr(self, "rail_scroll"):
            return
        btns = self.rail_buttons()
        lay = self.rail.layout()
        m = lay.contentsMargins()
        fixed = m.top() + m.bottom() + 8 + lay.spacing() * max(0, len(btns))
        full = fixed + 54 * len(btns)
        avail = self.rail_scroll.viewport().height()
        compact = avail < full
        if compact == self._rail_compact:
            return
        self._rail_compact = compact
        for b in btns:
            b.setToolButtonStyle(Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextUnderIcon)
            b.setFixedSize(52, 40 if compact else 54)
        if hasattr(self, "update_discard_badge"):
            self.update_discard_badge()

    def build_rail_menu(self, key):
        """(1.66) The right-click menu of a rail button (separate so it can be tested)."""
        m = QMenu(self)
        tabs = {"people": 0, "folders": 1, "albums": 2, "smart": 3}
        if key in tabs:
            i = tabs[key]
            tree = self.trees[i]
            m.addAction(f"Show {('People', 'Folders', 'Albums', 'Smart groups')[i]}",
                        lambda: self.side_tabs.setCurrentIndex(i))
            if key == "people":
                a = m.addAction("Only people with faces to confirm")
                a.setCheckable(True)
                a.setChecked(self.pending_only_cb.isChecked())
                a.toggled.connect(self.pending_only_cb.setChecked)
                m.addAction("Quick review…\tCtrl+R", self.a_review.trigger)
            elif key == "folders":
                m.addAction("New folder…\tCtrl+Shift+N", self.new_category)
                m.addAction("New vault…", self.new_vault)
            elif key == "albums":
                m.addAction("New album…", self.new_album)
                m.addAction("New smart album…", lambda: self.new_smart_album())
                m.addAction("Suggested smart albums…", self.choose_smart_suggestions)
            elif key == "smart":
                for k, label in (("smart_home", "Overview"), ("same", "Possibly the same person"),
                                 ("unknown", "Unknown faces"), ("dupes", "Duplicates"),
                                 ("unassoc", "Unassociated files")):
                    m.addAction(label, lambda k=k: (self.side_tabs.setCurrentIndex(3), self.show_view((k, None))))
            m.addSeparator()
            m.addAction("Expand everything", lambda: (self.side_tabs.setCurrentIndex(i), tree.expandAll()))
            m.addAction("Collapse everything", lambda: (self.side_tabs.setCurrentIndex(i), tree.collapseAll()))
        elif key == "watcher":
            m.addAction("Open Gallery Watcher", self.a_browser.trigger)
            m.addAction(self.a_galleries)
        elif key == "history":
            m.addAction("Open History…", self.show_history)
        elif key == "settings":
            m.addAction("Open Settings…", self.a_settings.trigger)
            m.addAction(self.a_safe)
            m.addAction("Keyboard keys…", self.show_keys)
        elif key == "discard":
            n = self.update_discard_badge()
            m.addAction("Open ~To Be Discarded", self.open_discarded)
            a = m.addAction(f"Move all {n:,} to the Recycle Bin…" if n else "Move everything to the Recycle Bin…",
                            self.recycle_discarded)
            a.setEnabled(bool(n))
        elif key == "help":
            for a in self.help_menu(m).actions():
                m.addAction(a)
        return m

    def rail_menu(self, key, global_pos):
        m = self.build_rail_menu(key)
        if not m.isEmpty():
            m.exec(global_pos)

    def open_discarded(self):
        """The rail's Discard button: Smart groups > ~To Be Discarded."""
        self.side_tabs.setCurrentIndex(3)
        for tr in getattr(self, "trees", ()):
            tr.blockSignals(True)
            tr.clearSelection()
            tr.blockSignals(False)
        self.show_view(("discarded", None))

    def update_discard_badge(self, spec=None):
        """The bubble on the rail's Discard button: how many files are in ~To Be Discarded (none: hidden)."""
        import re
        spec = spec or getattr(self, "_last_spec", None)
        n = 0
        if spec:
            stack = list(spec[3]) if len(spec) > 3 else []
            while stack:
                r = stack.pop()
                if getattr(r, "txt", "").startswith("~To Be Discarded"):
                    m = re.search(r"([\d,]+)\s*$", r.txt)
                    n = int(m.group(1).replace(",", "")) if m else 0
                    break
                stack.extend(getattr(r, "kids", []))
        pill = getattr(self, "discard_pill", None)
        if pill is None:
            return n
        if not n:
            pill.hide()
            return n
        pill.setText(f"{n:,}" if n < 1000 else f"{n // 1000}k" if n < 100000 else "99k+")
        pill.adjustSize()
        w = max(18, pill.sizeHint().width())
        pill.setFixedSize(w, 18)
        pill.move(self.discard_btn.width() - w - 2, 2)
        pill.raise_()
        pill.show()
        return n

    def help_menu(self, parent):
        mh = QMenu(parent)
        mh.addAction(self.a_help)
        mh.addAction("Keyboard keys…", self.show_keys)
        mh.addSeparator()
        mh.addAction("Check for updates", self.update_clicked)
        return mh

    def _library_badge(self):
        """The Library button shows how many photos are waiting to be sorted into folders."""
        import re
        m = re.search(r"\(([\d,]+)\)", self.a_export.text())
        b = getattr(self, "library_btn", None)
        if b is not None:
            b.setText(f"Library  ({m.group(1)})" if m else "Library")

    def omni_changed(self, text):
        """The header's search box narrows the side lists as you type."""
        if self.search.text() != text:
            self.search.setText(text)

    def omni_enter(self):
        """Enter: search the photos by description."""
        text = self.omni.text().strip()
        if not text:
            return
        self.search_box.setText(text)
        self.describe_search()

    def update_status_pill(self):
        """What's running, in the header (the strip at the bottom keeps Stop and the details)."""
        on = self.prog_strip.isVisible() if hasattr(self, "prog_strip") else False
        txt = self.prog_label.text() if on else ""
        if on and not txt:
            txt = "Working…"
        if on:
            short = txt if len(txt) <= 48 else txt[:46] + "…"
            short = self.status_pill.fontMetrics().elidedText(short, Qt.ElideMiddle, 280)   # (1.66.1)
            self.status_pill.setText("●  " + short)
            self.status_pill.setToolTip(txt)
        if self.a_pill.isVisible() != bool(on):
            self.a_pill.setVisible(bool(on))
            self.status_pill.setVisible(bool(on))

    def show_keys(self):
        """Every keyboard key, in one place."""
        keys = [("Enter", "Name the selected faces"), ("C", "Confirm a suggestion"), ("R", "Not this person / not in this group"),
                ("N", "Not a face"), ("I", "Ignore (a stranger)"), ("L", "Sort later"), ("D", "Discard"),
                ("T", "Draw a missed face"), ("A", "Set folder"), ("[  ]", "Turn left / right"),
                ("F", "Faces / whole photos (gallery and Quick review)"), ("Double-click", "Open the photo"),
                ("Ctrl K", "Search"), ("Ctrl R", "Quick review"), ("Ctrl Z", "Undo the last change"),
                ("Ctrl Shift S", "Safe view"), ("Ctrl Shift N", "New folder"), ("Ctrl Shift L", "Lock now"),
                ("F11", "Full screen"), ("Quick review", "Y yes · N no · Space skip · Z undo · F whole photo")]
        rows = "".join(f"<tr><td style='padding: 3px 18px 3px 0'><b>{k}</b></td><td>{v}</td></tr>" for k, v in keys)
        QMessageBox.information(self, "Keyboard keys", f"<table>{rows}</table>")

    def _build_body(self):
        self.stack = QStackedWidget()
        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self.stack, 1)
        # progress gets its own full-width strip, so the file name never sits under the bar
        self.prog_strip = QFrame()
        self.prog_strip.setObjectName("prog_strip")
        self.prog_strip.setFrameShape(QFrame.StyledPanel)
        # bar centred in the row (Stop beside it), the file being worked on centred underneath
        pv = QVBoxLayout(self.prog_strip)
        pv.setContentsMargins(10, 5, 10, 4)
        pv.setSpacing(2)
        pl = QHBoxLayout()
        self.prog = QProgressBar()
        self.prog.setFixedWidth(420)
        self.prog.setTextVisible(False)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.clicked.connect(self.stop_worker)
        pl.addStretch(1)
        pl.addSpacing(self.stop_btn.sizeHint().width() + 8)   # balances Stop, so the bar sits in the middle
        pl.addWidget(self.prog)
        pl.addSpacing(8)
        pl.addWidget(self.stop_btn)
        pl.addStretch(1)
        pv.addLayout(pl)
        self.prog_label = ElidedLabel(mode=Qt.ElideMiddle)
        self.prog_label.setMinimumWidth(80)
        self.prog_label.setAlignment(Qt.AlignCenter)
        pv.addWidget(self.prog_label)
        cl.addWidget(self.prog_strip)
        self.setCentralWidget(central)

        # welcome page
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.addStretch()
        t = QLabel("Sort your photos by the people in them")
        f = t.font()
        f.setPointSize(20)
        f.setBold(True)
        t.setFont(f)
        t.setAlignment(Qt.AlignCenter)
        sub = QLabel("Add a folder of photos. FaceSort finds the faces, groups the same person together,\n"
                     "and you give each group a name. Nothing leaves your PC.")
        sub.setAlignment(Qt.AlignCenter)
        sub.setStyleSheet("color: gray;")
        b = QPushButton("  Add a photo folder…  ")
        b.setMinimumHeight(44)
        bf = b.font()
        bf.setPointSize(12)
        b.setFont(bf)
        b.clicked.connect(self.add_folder)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(b)
        row.addStretch()
        for x in (t, sub):
            wl.addWidget(x)
        wl.addSpacing(18)
        wl.addLayout(row)
        wl.addStretch()
        self.stack.addWidget(w)

        # main page
        split = QSplitter()
        split.setChildrenCollapsible(False)
        side = QWidget()
        side.setObjectName("sidepanel")
        self.side_panel = side
        side.setMinimumWidth(240)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(8, 8, 0, 8)
        self.panel_title = QLabel()              # (1.63) the list shown (the rail on the left picks it)
        self.panel_title.setObjectName("paneltitle")
        self.panel_title.setContentsMargins(6, 2, 0, 4)
        sl.addWidget(self.panel_title)
        self.search = QLineEdit()                # (the header's search box types into this one)
        self.search.hide()
        self.search.setPlaceholderText("Find a person or folder (Smart Groups: also file names)…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.search_changed)
        sl.addWidget(self.search)
        # which library folders to look at (narrows the lists and galleries - nothing leaves the library)
        self.scope_btn = QToolButton()
        self.scope_btn.setPopupMode(QToolButton.InstantPopup)
        self.scope_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.scope_btn.setIcon(std_icon(QStyle.SP_DirIcon))
        self.scope_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.scope_btn.setToolTip("Show only photos from some of your library folders - handy in a big library.\n"
                                  "Nothing is removed: the other folders are just hidden from the lists and "
                                  "galleries until you tick them again.")
        self.scope_menu = QMenu(self.scope_btn)
        self.scope_list = QListWidget()
        self.scope_list.setFrameShape(QFrame.NoFrame)
        self.scope_list.itemClicked.connect(self.scope_clicked)    # (a click anywhere on a row)
        wa = QWidgetAction(self.scope_menu)
        wa.setDefaultWidget(self.scope_list)
        self.scope_menu.addAction(wa)
        self.scope_menu.aboutToShow.connect(self.fill_scope_list)
        self.scope_btn.setMenu(self.scope_menu)
        sl.addWidget(self.scope_btn)
        # one tall list, in four tabs: People (folders with the people in them), Folders (just the
        # folders), Albums, and Smart groups (everything still to sort, with its Sort by)
        self._cat_collapsed = set()
        self._view_section = None
        self.tree = SideTree()                  # People
        self.treeF = SideTree()                 # Folders
        self.treeA = SideTree(drag=False)       # Albums
        self.tree2 = SideTree(drag=False)       # Smart groups
        self.trees = (self.tree, self.treeF, self.treeA, self.tree2)
        self._active_tree = self.tree
        for t in self.trees:
            t.dropped.connect(self.tree_drop)
            t.photos_dropped.connect(self.photos_to_album)
            tf = QFont(t.font())
            tf.setWeight(QFont.DemiBold)
            t.setFont(tf)
            t.setHeaderHidden(True)
            t.setIconSize(QSize(36, 36))
            t.setIndentation(10)
            t.setFrameShape(QFrame.NoFrame)
            t.setSelectionMode(QAbstractItemView.ExtendedSelection)   # Ctrl+click / drag to pick several
            t.currentItemChanged.connect(lambda cur, prev, t=t: self.tree_changed(cur, prev, t))
            t.itemSelectionChanged.connect(lambda t=t: self.tree_selection_changed(t))
            # clicking the row that's already picked still takes you back from the viewer
            t.itemPressed.connect(lambda _it, _col: self.leave_viewer_for_list())
            t.setContextMenuPolicy(Qt.CustomContextMenu)
            t.customContextMenuRequested.connect(lambda pos, t=t: self.tree_menu(pos, t))

        def fold_buttons(row, tree):
            for text, tip, fn in (("expand", "Expand everything in this list", tree.expandAll),
                                  ("collapse", "Collapse everything in this list", tree.collapseAll)):
                b = QToolButton()
                b.setIcon(app_icon(text))
                b.setAutoRaise(True)
                b.setToolTip(tip)
                b.clicked.connect(fn)
                row.addWidget(b)

        def page(tree, controls=None):
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(0, 2, 0, 0)
            v.setSpacing(2)
            row = QHBoxLayout()
            row.setSpacing(2)
            combos = [c for c in (controls or []) if isinstance(c, QComboBox)]
            if combos:                     # (1.63) the order boxes get a row of their own - legible
                crow = QHBoxLayout()
                crow.setContentsMargins(6, 0, 6, 0)
                crow.setSpacing(4)
                for c in combos:
                    crow.addWidget(c, 1)
                v.addLayout(crow)
            for c in (controls or []):
                if isinstance(c, QComboBox):
                    continue
                if isinstance(c, QWidget):
                    row.addWidget(c)
                else:
                    row.addSpacing(c)
            row.addStretch(1)
            fold_buttons(row, tree)
            v.addLayout(row)
            v.addWidget(tree, 1)
            return w
        self.pending_only_cb = QCheckBox("Only to confirm")
        self.pending_only_cb.setToolTip("Show only the people with suggestions waiting for you to confirm")
        self.pending_only_cb.setChecked(bool(self.settings.get("people_pending_only")))
        self.pending_only_cb.toggled.connect(self.set_pending_only)
        self.sort_box = QComboBox()
        self.sort_modes = [("face", "By face"), ("taken", "By date taken"), ("created", "By date created"),
                           ("location", "By original location")]
        for _, label in self.sort_modes:
            self.sort_box.addItem(label)
        self.sort_box.setCurrentIndex(next((i for i, (k, _) in enumerate(self.sort_modes)
                                            if k == self.settings.get("bottom_sort", "face")), 0))
        self.sort_box.setToolTip("Unnamed groups: by face, or the photos still to sort by date or place")
        self.sort_box.currentIndexChanged.connect(self.set_bottom_sort)
        self.other_box = QComboBox()
        self.other_modes = [("default", "Usual order"), ("most", "Most first"), ("fewest", "Fewest first"), ("az", "A–Z")]
        for _, label in self.other_modes:
            self.other_box.addItem(label)
        self.other_box.setCurrentIndex(next((i for i, (k, _) in enumerate(self.other_modes)
                                             if k == self.settings.get("other_sort", "default")), 0))
        self.other_box.setToolTip("The order of the smart groups in each section (Needs you, Faces, Photos, Library health)")
        self.other_box.currentIndexChanged.connect(self.set_other_sort)
        self.side_tabs = QTabBar()
        self.side_tabs.setExpanding(True)
        self.side_tabs.setDrawBase(False)
        self.side_tabs.setUsesScrollButtons(False)
        self.side_tabs.setElideMode(Qt.ElideNone)
        self.side_tabs.setStyleSheet(
            "QTabBar::tab { padding: 5px 7px; margin-right: 2px; border: 1px solid palette(mid); "
            "border-bottom: none; border-top-left-radius: 6px; border-top-right-radius: 6px; "
            "background: palette(button); }"
            "QTabBar::tab:selected { background: palette(highlight); color: palette(highlighted-text); "
            "font-weight: bold; }"
            "QTabBar::tab:hover:!selected { background: palette(midlight); }")
        for name, tip in (("People", "People, in the folders they're saved in"),
                          ("Folders", "Just the folders (easier to arrange them)"),
                          ("Albums", "Albums - photos in any number of them, files never move"),
                          ("Smart Groups", "Everything still to sort: look-alike faces, unknown faces, "
                                           "tattoo matches, duplicates…")):
            i = self.side_tabs.addTab(name)
            self.side_tabs.setTabToolTip(i, tip)
        self.side_stack = QStackedWidget()
        self.side_stack.addWidget(page(self.tree, [self.pending_only_cb]))
        self.side_stack.addWidget(page(self.treeF))
        self.side_stack.addWidget(page(self.treeA))
        self.sort_box.setMinimumWidth(96)
        self.other_box.setMinimumWidth(80)
        self.side_stack.addWidget(page(self.tree2, [self.sort_box, self.other_box]))
        self.side_tabs.currentChanged.connect(self.side_tab_changed)
        start_tab = int(self.settings.get("side_tab", 0))
        self.side_tabs.setCurrentIndex(max(0, min(3, start_tab)))
        self.side_stack.setCurrentIndex(self.side_tabs.currentIndex())
        sl.addWidget(self.side_tabs)
        sl.addWidget(self.side_stack, 1)
        self.side_tabs.hide()                   # (1.63) the rail picks the list; the tabs stay as its model
        side.setMinimumWidth(220)
        # the rail: People, Folders, Albums, Smart groups - and History
        self.rail = QWidget()
        self.rail.setObjectName("rail")
        self.rail.setFixedWidth(64)
        rl = QVBoxLayout(self.rail)
        rl.setContentsMargins(6, 10, 6, 10)
        rl.setSpacing(6)
        self.rail_group = QButtonGroup(self)
        self.rail_group.setExclusive(True)
        for i, (text, icon, tip) in enumerate((("People", "person", "People, in the folders they're saved in"),
                                               ("Folders", "folder", "Just the folders (easier to arrange them)"),
                                               ("Albums", "album", "Albums - photos in any number of them"),
                                               ("Smart", "sparkle", "Smart groups: everything still to sort, "
                                                                     "duplicates, matches to check…"))):
            b = QToolButton()
            b.setText(text)
            b.setIcon(app_icon(icon))
            b.setIconSize(QSize(22, 22))
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setProperty("rail", "true")
            b.setFixedSize(52, 54)
            self.rail_group.addButton(b, i)
            rl.addWidget(b)
        self.rail_group.idClicked.connect(self.side_tabs.setCurrentIndex)
        rl.addSpacing(8)

        def rail_button(text, icon, tip, fn=None, size=20):
            b = QToolButton()
            b.setText(text)
            b.setIcon(icon)
            b.setIconSize(QSize(size, size))
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setProperty("rail", "true")
            b.setFixedSize(52, 54)
            b.setToolTip(tip)
            if fn is not None:
                b.clicked.connect(fn)
            rl.addWidget(b)
            return b
        # (1.63.1) Gallery Watcher: its own place on the rail (opens its window)
        self.watcher_btn = rail_button("Watcher", self.a_browser.icon(), self.a_browser.toolTip(),
                                       self.a_browser.trigger, 22)
        rl.addStretch(1)
        hb = QToolButton()
        hb.setText("History")
        hb.setIcon(std_icon(QStyle.SP_BrowserReload))
        hb.setIconSize(QSize(20, 20))
        hb.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        hb.setProperty("rail", "true")
        hb.setFixedSize(52, 54)
        hb.setToolTip("Everything you've done in the last 30 days - undo any of it")
        hb.clicked.connect(self.show_history)
        rl.addWidget(hb)
        self.settings_btn = rail_button("Settings", self.a_settings.icon(), "Settings", self.a_settings.trigger)
        # (1.65) ~To Be Discarded, one click away, with how many files are waiting in a bubble
        self.discard_btn = rail_button("Discard", std_icon(QStyle.SP_TrashIcon),
                                       "~To Be Discarded: the files waiting to go to the Recycle Bin",
                                       self.open_discarded)
        self.discard_pill = QLabel(self.discard_btn)
        self.discard_pill.setObjectName("railpill")
        self.discard_pill.setStyleSheet("background: #E5534B; color: #FFFFFF; border-radius: 9px; padding: 0 5px; "
                                        "font-size: 7.5pt; font-weight: 600;")
        self.discard_pill.setAlignment(Qt.AlignCenter)
        self.discard_pill.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.discard_pill.hide()
        self.help_btn = rail_button("Help", std_icon(QStyle.SP_DialogHelpButton), "Help, the keyboard keys, updates")
        self.help_btn.setMenu(self.help_menu(self.help_btn))
        self.help_btn.setPopupMode(QToolButton.InstantPopup)
        self.help_btn.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        # (1.66) right-click on any rail button: what that place offers
        self.history_btn = hb
        rail_keys = [(self.rail_group.button(i), k) for i, k in enumerate(("people", "folders", "albums", "smart"))]
        rail_keys += [(self.watcher_btn, "watcher"), (hb, "history"), (self.settings_btn, "settings"),
                      (self.discard_btn, "discard"), (self.help_btn, "help")]
        for btn, k in rail_keys:
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, btn=btn, k=k: self.rail_menu(k, btn.mapToGlobal(pos)))

        def rail_sync(i):
            b = self.rail_group.button(i)
            if b is not None and not b.isChecked():
                b.setChecked(True)
            self.panel_title.setText(("People", "Folders", "Albums", "Smart groups")[max(0, min(3, i))])
        self.side_stack.currentChanged.connect(rail_sync)      # (also when a view switches the list itself)
        rail_sync(self.side_tabs.currentIndex())
        sidewrap = QWidget()
        sw = QHBoxLayout(sidewrap)
        sw.setContentsMargins(0, 0, 0, 0)
        sw.setSpacing(0)
        # (1.66.1) the rail never sets how tall the window must be: on a short screen (or with Windows
        # scaling) its buttons drop their words, and if even that doesn't fit it scrolls. Before, its
        # fixed height plus the progress strip could push a maximized window down behind the taskbar.
        self.rail_scroll = QScrollArea()
        self.rail_scroll.setObjectName("rail")
        self.rail_scroll.setWidget(self.rail)
        self.rail_scroll.setWidgetResizable(True)
        self.rail_scroll.setFixedWidth(64)
        self.rail_scroll.setFrameShape(QFrame.NoFrame)
        self.rail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rail_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rail_scroll.setMinimumHeight(0)
        self.rail_scroll.viewport().installEventFilter(self)
        self._rail_compact = False
        sw.addWidget(self.rail_scroll)
        sw.addWidget(side, 1)
        sidewrap.setMinimumWidth(64 + 220)
        split.addWidget(sidewrap)

        main = QWidget()
        main.setMinimumWidth(380)            # (1.66.1 was 460: fits a scaled laptop screen)
        ml = QVBoxLayout(main)
        ml.setContentsMargins(12, 10, 10, 6)
        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        self.title = ElidedLabel()
        tf = self.title.font()
        tf.setPointSize(17)
        tf.setBold(True)
        self.title.setFont(tf)
        self.subtitle = ElidedLabel()
        self.subtitle.setStyleSheet("color: gray;")
        tcol.addWidget(self.title)
        tcol.addWidget(self.subtitle)
        hdr.addLayout(tcol, 1)
        # search by description (a small AI model on this PC - no tags needed); (1.63) the header's search
        # box fills it in when you press Enter
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search by description - “beach at sunset”, “red dress”, “dog”…")
        self.search_box.addAction(app_icon("search"), QLineEdit.LeadingPosition)
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setMinimumWidth(260)
        self.search_box.setMaximumWidth(420)
        self.search_box.setToolTip("Finds photos by what's in them, with no tags needed. A small AI model (CLIP) does "
                                   "this entirely on your PC - it's downloaded once (about 150 MB) the first time.")
        self.search_box.returnPressed.connect(self.describe_search)
        # the Face matching slider (the same one as in Settings), to its left
        mw = QWidget()
        mrow = QHBoxLayout(mw)
        mrow.setContentsMargins(0, 0, 8, 0)
        mrow.setSpacing(4)
        ml_ = QLabel("Face matching")
        ml_.setStyleSheet("color: gray;")
        mrow.addWidget(ml_)
        lo_l = QLabel("Looser")
        lo_l.setStyleSheet("color: gray; font-size: 8pt;")
        mrow.addWidget(lo_l)
        self.match_slider = QSlider(Qt.Horizontal)
        self.match_slider.setFixedWidth(130)
        self.match_slider.setToolTip("How alike two faces must be to be grouped or suggested as the same person.\n"
                                     "Looser: more suggestions, more mistakes · Stricter: fewer, surer ones.\n"
                                     "Suggestions update a moment after you let go (the same setting as in Settings).")
        mrow.addWidget(self.match_slider)
        hi_l = QLabel("Stricter")
        hi_l.setStyleSheet("color: gray; font-size: 8pt;")
        mrow.addWidget(hi_l)
        self.match_timer = QTimer(self)
        self.match_timer.setSingleShot(True)
        self.match_timer.setInterval(700)
        self.match_timer.timeout.connect(self.apply_match_slider)
        self.match_slider.valueChanged.connect(lambda _v: self.match_timer.start())
        self.sync_match_slider()
        hdr.addWidget(mw, 0, Qt.AlignVCenter)
        hdr.addWidget(self.search_box, 0, Qt.AlignVCenter)
        self.search_box.hide()
        ml.addLayout(hdr)
        self.zoom_row = ToolRow(self.fit_tool_row)
        zoom = QHBoxLayout(self.zoom_row)
        zoom.setContentsMargins(0, 2, 0, 2)
        zoom.setSpacing(6)
        # Sort / Viewer: face thumbnails or whole photos
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        for i, (text, icon, tip) in enumerate((
                ("Sort", "person", "Sort: face thumbnails - name, confirm and sort people   (F switches)"),
                ("Viewer", "image", "Viewer: the whole photo instead of the face (everything still works)   (F switches)"))):
            b = tool_button(text, icon, tip, checkable=True)
            b.setChecked((i == 1) == self.viewer_mode)
            self.mode_group.addButton(b, i)
            zoom.addWidget(b)
        self.mode_group.idClicked.connect(self.set_view_mode)
        sep0 = QFrame()
        sep0.setFrameShape(QFrame.VLine)
        sep0.setFrameShadow(QFrame.Sunken)
        zoom.addWidget(sep0)
        # All media / Pictures / Video: which kind of file the gallery shows
        self.media_group = QButtonGroup(self)
        self.media_group.setExclusive(True)
        cur = self.settings.get("media_filter", "all")
        for i, (key, text, icon, tip) in enumerate((
                ("all", "All media", "filmstrip", "Show photos and videos"),
                ("photos", "Pictures", "image", "Show only photos (no videos)"),
                ("videos", "Video", "video", "Show only videos"))):
            b = tool_button(text, icon, tip, checkable=True)
            b.setChecked(key == cur)
            b.setProperty("media", key)
            self.media_group.addButton(b, i)
            zoom.addWidget(b)
        self.media_group.idClicked.connect(self.set_media_filter)
        self.dupes_btn = tool_button("Duplicates", "dupes", "Show only the duplicates in this gallery, copies side by "
                                     "side (greyed out when there aren't any here)", checkable=True)
        self.dupes_btn.toggled.connect(lambda _on: self.refresh_grid())
        zoom.addWidget(self.dupes_btn)
        sep = QFrame()
        sep.setFrameShape(QFrame.VLine)
        sep.setFrameShadow(QFrame.Sunken)
        zoom.addWidget(sep)
        # sort the pictures shown (within each section)
        self.sort_btn = tool_button("Sort", "sort", "How the pictures in each section are ordered")
        self.sort_btn.setPopupMode(QToolButton.InstantPopup)
        sm = QMenu(self.sort_btn)
        self.grid_sorts = [("default", "Best first (default)"), ("downloaded", "Date downloaded (newest first)"),
                           ("taken", "Date taken (newest first)"), ("name_az", "File name (A-Z)"),
                           ("name_za", "File name (Z-A)"), ("size_up", "File size (small to large)"),
                           ("size_down", "File size (large to small)"),
                           ("res_down", "Resolution (largest first)"), ("res_up", "Resolution (smallest first)"),
                           ("type_micro", "Sort by type (Micro: JPG, PNG, MP4, PDF…)"),
                           ("type_macro", "Sort by type (Macro: Images, Video, Documents…)")]
        for key, label in self.grid_sorts:
            a = sm.addAction(label)
            a.setCheckable(True)
            a.setData(key)
            a.triggered.connect(lambda _=False, key=key: self.set_grid_sort(key))
        self.sort_menu = sm
        self.sort_btn.setMenu(sm)
        self.update_sort_button()
        zoom.addWidget(self.sort_btn)
        # (1.50.6) narrow this gallery by file / folder name
        self.gallery_filter = QLineEdit()
        self.gallery_filter.setPlaceholderText("Filter by file name…")
        self.gallery_filter.addAction(app_icon("search"), QLineEdit.LeadingPosition)
        self.gallery_filter.setClearButtonEnabled(True)
        self.gallery_filter.setMinimumWidth(120)
        self.gallery_filter.setMaximumWidth(220)
        self.gallery_filter.setToolTip("Show only the pictures in this gallery whose file name (or folder name, inside "
                                       "the library folder) has every word you type")
        self.gallery_filter_timer = QTimer(self, singleShot=True, interval=250)
        self.gallery_filter_timer.timeout.connect(lambda: self.refresh_grid(keep_selection=True))
        self.gallery_filter.textChanged.connect(lambda _t: self.gallery_filter_timer.start())
        zoom.addWidget(self.gallery_filter)
        # this view's own buttons (Rename, Set folder, Delete person…), in the same style
        self.btn_row = QHBoxLayout()
        self.btn_row.setSpacing(6)
        zoom.addLayout(self.btn_row)
        zoom.addStretch()
        zoom.addStretch()
        small = QLabel("Thumbnail size")
        small.setStyleSheet("color: gray;")
        self.size_slider = QSlider(Qt.Horizontal)
        self.size_slider.setRange(72, 400)
        self.size_slider.setValue(self.cell)
        self.size_slider.setMinimumWidth(80)        # gives way first when the row is full
        self.size_slider.setMaximumWidth(240)
        self.size_slider.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.size_slider.setToolTip("Make the face thumbnails bigger or smaller (Ctrl + mouse wheel works too)")
        self.size_slider.valueChanged.connect(self.set_cell)
        zoom.addWidget(small)
        zoom.addWidget(self.size_slider)
        self.details_btn = tool_button("Details", "info", self.a_details.toolTip(), checkable=True)
        self.details_btn.setDefaultAction(self.a_details)
        self.details_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        zoom.addWidget(self.details_btn)
        ml.addWidget(self.zoom_row)

        self.model = FaceModel(self)
        self.hires.ready.connect(self.hires_ready)
        self.grid = GalleryView()
        self.grid.setObjectName("gallery")
        self.grid.viewport().installEventFilter(self)          # (Ctrl + wheel: thumbnail size)
        self.grid.setModel(self.model)
        self.grid.setItemDelegate(FaceDelegate(self, self.grid))
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setGridSize(QSize(self.cell, self.cell))
        self.grid.viewport().installEventFilter(self)
        self.grid.setUniformItemSizes(True)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setLayoutMode(QListView.Batched)
        self.grid.setBatchSize(300)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.setDragEnabled(True)                    # drag photos onto the folder bar
        self.grid.setDragDropMode(QAbstractItemView.DragOnly)
        self.grid.setFrameShape(QFrame.NoFrame)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.grid_menu)
        self.grid.doubleClicked.connect(self.open_viewer)
        self.grid.selectionModel().selectionChanged.connect(self.update_hint)
        self.err_list = QTreeWidget()
        self.err_list.setHeaderLabels(["File", "Problem"])
        self.err_list.setRootIsDecorated(False)
        self.err_list.setUniformRowHeights(True)
        self.err_list.setTextElideMode(Qt.ElideMiddle)
        self.err_list.setFrameShape(QFrame.NoFrame)
        self.err_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        eh = self.err_list.header()
        eh.setStretchLastSection(False)
        eh.setSectionResizeMode(0, QHeaderView.Stretch)
        eh.setSectionResizeMode(1, QHeaderView.Interactive)
        eh.resizeSection(1, 300)
        self.err_list.itemDoubleClicked.connect(lambda it, _c: show_in_folder(it.data(0, Qt.UserRole)))
        self.center = QStackedWidget()
        self.center.addWidget(self.grid)
        self.center.addWidget(self.err_list)
        import smart_pages                       # (1.63) Smart groups overview, and pairs as cards
        self.smart_home = smart_pages.SmartHome(self)
        self.pairs_page = smart_pages.PairsPage(self)
        self.center.addWidget(self.smart_home)
        self.center.addWidget(self.pairs_page)
        import unassoc_view                      # (1.64) Unassociated files as a Details-style list
        self.unassoc_view = unassoc_view.UnassocView(self)
        self.center.addWidget(self.unassoc_view)
        import selbar
        self.selbar = selbar.SelectionBar(self, self.center)
        self.center.currentChanged.connect(lambda _i: self.selbar.hide() if self.center.currentWidget()
                                           not in (self.grid, self.unassoc_view) else None)
        # folder bar (stacked, left of the gallery): one button per section of the gallery - click
        # to jump there, drop photos on a person's folder to put them in it
        self.folder_bar_area = QScrollArea()
        self.folder_bar_area.setWidgetResizable(True)
        self.folder_bar_area.setFrameShape(QFrame.NoFrame)
        self.folder_bar_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.folder_bar_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.folder_bar_area.setMinimumWidth(FOLDER_BAR_MIN)     # drag the line beside it to make it wider
        fbw = QWidget()
        self.folder_bar = QVBoxLayout(fbw)
        self.folder_bar.setContentsMargins(0, 2, 8, 2)
        self.folder_bar.setSpacing(2)
        self.folder_bar_area.setWidget(fbw)
        self.folder_bar_area.hide()
        self.folder_split = QSplitter(Qt.Horizontal)
        self.folder_split.setChildrenCollapsible(False)
        self.folder_split.setHandleWidth(7)
        self.folder_split.setStyleSheet("QSplitter::handle:horizontal { border-left: 1px solid palette(mid); "
                                        "margin: 0 3px; } QSplitter::handle:horizontal:hover { "
                                        "border-left: 2px solid rgba(59,130,246,0.8); }")
        self.folder_split.addWidget(self.folder_bar_area)
        self.folder_split.addWidget(self.center)
        self.folder_split.setStretchFactor(0, 0)
        self.folder_split.setStretchFactor(1, 1)
        self.folder_split.setSizes([max(FOLDER_BAR_MIN, int(self.settings.get("folder_bar_w", 190))), 1000])
        self.folder_split.splitterMoved.connect(self.folder_bar_resized)
        # the gallery and the Details panel share this row, so the title and buttons above run
        # the full width of the window and Details starts level with the pictures
        self.gal_split = QSplitter(Qt.Horizontal)
        self.gal_split.setChildrenCollapsible(False)
        self.gal_split.addWidget(self.folder_split)
        ml.addWidget(self.gal_split, 1)
        self.grid.verticalScrollBar().valueChanged.connect(lambda _v: self.mark_folder_bar())
        # Recently dropped: the drop's other files, and where they'll go
        self.extra_box = QWidget()
        xb = QVBoxLayout(self.extra_box)
        xb.setContentsMargins(0, 6, 0, 0)
        self.extra_title = QLabel()
        xf = self.extra_title.font()
        xf.setBold(True)
        xf.setPointSizeF(xf.pointSizeF() * 1.15)
        self.extra_title.setFont(xf)
        self.extra_title.setStyleSheet(f"color: {HEAD_COL.name()};")
        xb.addWidget(self.extra_title)
        self.extra_list = QTreeWidget()
        self.extra_list.setHeaderLabels(["File", "Goes into", "Under"])
        self.extra_list.setRootIsDecorated(False)
        self.extra_list.setUniformRowHeights(True)
        self.extra_list.setMaximumHeight(190)
        self.extra_list.setTextElideMode(Qt.ElideMiddle)
        self.extra_list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.extra_list.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.extra_list.header().setSectionResizeMode(2, QHeaderView.Interactive)
        self.extra_list.header().resizeSection(2, 280)
        self.extra_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.extra_list.itemDoubleClicked.connect(lambda it, _c: open_file(it.data(0, Qt.UserRole)))
        self.extra_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.extra_list.customContextMenuRequested.connect(self.extra_menu)
        xb.addWidget(self.extra_list)
        self.extra_box.hide()
        ml.addWidget(self.extra_box)
        self.path_label = path_label()     # full path of the one selected photo
        self.path_label.hide()
        ml.addWidget(self.path_label)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Sunken)
        ml.addWidget(line)
        self.hint = QLabel()               # shortcut legend: (R)emove Face ... (key letters in blue)
        self.hint.setTextFormat(Qt.RichText)
        self.hint.setWordWrap(True)
        self.hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.hint.setStyleSheet(f"color: {LEGEND_GRAY};")
        ml.addWidget(self.hint)
        # the gallery, or (double-click a photo) the viewer in its place
        self.main_stack = QStackedWidget()
        self.main_stack.addWidget(main)
        self.viewer = None
        self.review = None
        split.addWidget(self.main_stack)
        # details panel on the right (Details button in the toolbar shows / hides it)
        self.details = QWidget()
        self.details.setObjectName("details")
        self.details.setMinimumWidth(240)
        dl = QVBoxLayout(self.details)
        dl.setContentsMargins(6, 10, 8, 6)
        dt = QLabel("<b>Details</b>")
        dl.addWidget(dt)
        # (1.63) "Looks like": the suggestion for the selected face, to confirm or not right here
        self.looks_card = QFrame()
        self.looks_card.setObjectName("card")
        lc = QVBoxLayout(self.looks_card)
        lc.setContentsMargins(12, 10, 12, 10)
        lc.setSpacing(8)
        self.looks_face = QLabel()
        self.looks_text = QLabel()
        self.looks_text.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(self.looks_face)
        top.addWidget(self.looks_text, 1)
        lc.addLayout(top)
        lb = QHBoxLayout()
        self.looks_yes = QPushButton("Yes   C")
        self.looks_yes.setProperty("primary", "true")
        self.looks_yes.clicked.connect(lambda: self.act_confirm())
        self.looks_no = QPushButton("Someone else   R")
        self.looks_no.clicked.connect(lambda: self.act_remove())
        lb.addWidget(self.looks_yes)
        lb.addWidget(self.looks_no)
        lc.addLayout(lb)
        self.looks_card.hide()
        dl.addWidget(self.looks_card)
        self.details_top = QTreeWidget()
        self.details_meta = QTreeWidget()
        for t in (self.details_top, self.details_meta):
            t.setColumnCount(2)
            t.setHeaderHidden(True)
            t.setRootIsDecorated(False)
            t.setFrameShape(QFrame.NoFrame)
            t.setWordWrap(True)
            t.setTextElideMode(Qt.ElideMiddle)
            t.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
            t.header().setStretchLastSection(True)
            t.setSelectionMode(QAbstractItemView.NoSelection)
            t.setFocusPolicy(Qt.NoFocus)
        dl.addWidget(self.details_top)
        hr = QFrame()
        hr.setFrameShape(QFrame.HLine)
        hr.setFrameShadow(QFrame.Sunken)
        dl.addWidget(hr)
        dl.addWidget(QLabel("<b>EXIF / metadata</b>"))
        dl.addWidget(self.details_meta, 1)
        dl.setContentsMargins(6, 0, 0, 0)
        self.gal_split.addWidget(self.details)
        self.gal_split.setStretchFactor(0, 1)
        self.gal_split.setStretchFactor(1, 0)
        self.gal_split.setSizes([900, 300])
        self.main_split = split
        split.setStretchFactor(1, 1)
        split.setSizes([290, 1290])
        self.details.setVisible(bool(self.settings.get("details_panel", False)))
        self.details_timer = QTimer(self, singleShot=True, interval=120)
        self.details_timer.timeout.connect(self.update_details)
        self.stack.addWidget(split)

        self._main_shortcuts = []
        # Letter keys work anywhere in the window (also right after clicking a person or group on
        # the left); the search box still gets normal typing. Enter stays with the face grid.
        for keys, fn, ctx in ((("Return", "Enter"), self.act_name, Qt.WidgetShortcut),
                              (("C",), self.act_confirm, Qt.WindowShortcut),
                              (("R",), self.act_remove, Qt.WindowShortcut),
                              (("D",), self.act_discard, Qt.WindowShortcut),
                              (("I",), self.act_ignore, Qt.WindowShortcut),
                              (("T",), self.act_tag_person, Qt.WindowShortcut),
                              (("N",), self.act_notface, Qt.WindowShortcut),
                              (("A",), self.act_category, Qt.WindowShortcut),
                              (("L",), self.act_sort_later, Qt.WindowShortcut),
                              (("[",), lambda: self.rotate_selected(False), Qt.WindowShortcut),
                              (("]",), lambda: self.rotate_selected(True), Qt.WindowShortcut),
                              (("F",), self.toggle_view_mode, Qt.WindowShortcut)):     # (1.62.1) Sort / Viewer
            for k in keys:
                sc = QShortcut(QKeySequence(k), self.grid if ctx == Qt.WidgetShortcut else self)
                sc.setContext(ctx)
                sc.activated.connect(fn)
                self._main_shortcuts.append(sc)
        sc = QShortcut(QKeySequence("Ctrl+Z"), self)            # (1.47) undo the last change (History: any of them)
        sc.activated.connect(self.undo_last)
        sc = QShortcut(QKeySequence("F11"), self)
        sc.activated.connect(self.toggle_fullscreen)
        sc = QShortcut(QKeySequence("Ctrl+Shift+N"), self)       # new folder, as in Windows Explorer
        sc.setContext(Qt.WindowShortcut)
        sc.activated.connect(self.new_folder_here)
        sc = QShortcut(QKeySequence("Ctrl+Shift+E"), self)       # (1.63) show the selection in its folder
        sc.setContext(Qt.WindowShortcut)
        sc.activated.connect(self.reveal_selection)
        import privacy_ui
        self.locker = privacy_ui.LockController(self)           # (1.55) idle / minimized locking
        self.gallery_timer = QTimer(self, interval=5 * 60 * 1000)   # (1.56) gallery checks that are due
        self.gallery_timer.timeout.connect(self.gallery_timer_tick)
        self.gallery_timer.start()
        self.automove_timer = QTimer(self, interval=10 * 1000)     # (1.57.3) tagged photos leave ~Unsorted
        self.automove_timer.timeout.connect(self.automove_tick)
        self.automove_timer.start()
        sc = QShortcut(QKeySequence("Ctrl+Shift+L"), self)       # lock now
        sc.setContext(Qt.ApplicationShortcut)
        sc.activated.connect(self.locker.lock_now)

    def changeEvent(self, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.WindowStateChange and self.isMinimized() and getattr(self, "locker", None):
            self.locker.minimized()
        super().changeEvent(e)

    def _build_status(self):
        sb = self.statusBar()
        self.stats_label = QLabel()
        sb.addWidget(self.stats_label)
        self.engine_label = QLabel()
        self.engine_label.setStyleSheet("color: gray;")
        sb.addPermanentWidget(self.engine_label)
        self.set_busy(False)


# =========================================================================== startup
def excepthook(etype, value, tb):
    text = "".join(traceback.format_exception(etype, value, tb))
    log(text)
    try:
        QMessageBox.critical(None, "FaceSort error", f"{value}\n\nDetails were saved to:\n{log_path()}")
    except Exception:
        pass


def apply_look(app):
    """Easier-to-read text (a slightly larger, heavier font) and the app icon's blue for
    selections and highlights."""
    from PySide6.QtGui import QFontDatabase, QPalette
    fams = set(QFontDatabase.families())
    f = QFont(app.font())
    for fam in ("Segoe UI Variable Text", "Segoe UI", "Inter", "Noto Sans", "Cantarell", "DejaVu Sans"):
        if fam in fams:
            f.setFamily(fam)
            break
    f.setPointSizeF(max(10.0, f.pointSizeF() + 0.5))
    f.setWeight(QFont.Medium)
    app.setFont(f)
    pal = app.palette()
    blue = QColor(47, 116, 230)
    for group in (QPalette.Active, QPalette.Inactive):
        pal.setColor(group, QPalette.Highlight, blue)
        pal.setColor(group, QPalette.HighlightedText, QColor(255, 255, 255))
    pal.setColor(QPalette.Link, QColor(59, 130, 246))
    app.setPalette(pal)
    app.setStyleSheet("QTreeView::item { padding: 2px 0; } QToolTip { padding: 4px; }")


def selftest_helpers(out_path):
    """FaceSort.exe --selftest-helpers <file>: start the helper processes, run a check in a CPU
    helper and in the graphics card helper (including a write each), and report to the file.
    The release build runs this on Windows, so a packaged exe whose helpers can't start never
    ships. Exit code 0 = all fine."""
    import helpers
    lines, ok = [], True
    p = helpers.pool()
    p.configure(2, True)
    done = {}
    try:
        conn = store.connect()
        conn.close()
        import dbshim                    # (1.55) the packaged app must have SQLCipher (encrypted libraries)
        lines.append(f"sqlcipher: {dbshim.CIPHER} (SQLite {dbshim.sqlite3.sqlite_version})")
        if not dbshim.CIPHER:
            ok = False
        else:
            import privacy
            import cryptbox
            t = os.path.join(store.data_dir(), "selftest-cipher.db")
            c = dbshim.sqlite3.connect(t)
            c.execute("CREATE TABLE IF NOT EXISTS x(a)")
            c.execute("INSERT INTO x VALUES(1)")
            c.commit()
            c.close()
            cryptbox.set_master(os.urandom(32))
            privacy.convert_db(t, True, cryptbox.subkey(cryptbox.master(), "library database").hex())
            enc = not open(t, "rb").read(16).startswith(b"SQLite format 3")
            lines.append(f"encrypting a database: {'ok' if enc else 'FAILED'}")
            ok = ok and enc
            try:                         # (1.58) a photo file in and out of its encrypted form
                f1 = os.path.join(store.data_dir(), "selftest-file.bin")
                with open(f1, "wb") as fh:
                    fh.write(os.urandom(3 * cryptbox.CHUNK + 17))
                h1 = cryptbox.seal_stream(f1, f1 + ".v")
                fok = cryptbox.unseal_stream(f1 + ".v", f1 + ".o") == h1 and open(f1 + ".v", "rb").read(4) == cryptbox.FILE_MAGIC
                for x in (f1, f1 + ".v", f1 + ".o"):
                    os.remove(x)
            except Exception:
                fok = False
            lines.append(f"encrypting a photo file: {'ok' if fok else 'FAILED'}")
            ok = ok and fok
            cryptbox.lock()
            os.remove(t)
        try:                             # (1.56) the built-in browser is packaged
            import inbrowser
            import PySide6.QtWebEngineCore as _wec
            ok_web = inbrowser.available() and bool(inbrowser._read("content.js")) and bool(inbrowser._read("shim.js"))
            if getattr(sys, "frozen", False):
                base = os.path.dirname(sys.executable)
                found = any("QtWebEngineProcess" in f for _r, _d, fs in os.walk(base) for f in fs)
                ok_web = ok_web and found
            lines.append(f"browser: {'ok' if ok_web else 'MISSING'} ({_wec.__name__})")
            ok = ok and ok_web
        except Exception as e:
            lines.append(f"browser: FAILED {e}")
            ok = False
        for role_ in ("cpu", "gpu"):
            p.submit("jobfuncs:ping_job", (), {"write": 3}, role_, helpers.NOW,
                     cb=lambda kind, data, r=role_: done.__setitem__(r, (kind, data)) if kind != "progress" else None)
        import time as _t
        end = _t.monotonic() + 120
        while len(done) < 2 and _t.monotonic() < end:
            p.poll()
            _t.sleep(0.01)
        for role_ in ("cpu", "gpu"):
            kind, data = done.get(role_, ("timeout", None))
            good = kind == "ok" and data[1] == role_ and data[0] != os.getpid()
            ok = ok and good
            lines.append(f"{role_}: {kind} {data!r}")
        import onnxruntime as ort
        lines.append("onnxruntime providers: " + ", ".join(ort.get_available_providers()))
        # FP16 conversion is packaged and works (the face finder, converted and run once)
        import fp16
        import engine
        import tempfile
        tmp = os.path.join(tempfile.mkdtemp(), "det16.onnx")
        fp16.convert(engine.DET_MODEL, tmp)
        so = ort.SessionOptions()
        so.log_severity_level = 3
        import numpy as np
        s16 = ort.InferenceSession(tmp, so, providers=["CPUExecutionProvider"])
        s32 = ort.InferenceSession(engine.DET_MODEL, so, providers=["CPUExecutionProvider"])
        feed = {"input": (np.random.default_rng(1).random((1, 3, 320, 320)) * 255).astype(np.float32)}
        same, detail = fp16.compare(s32.run(None, feed), s16.run(None, feed))
        lines.append(f"fp16: {'ok' if same else 'MISMATCH'} ({detail[:120]})")
        ok = ok and same
    except Exception:
        ok = False
        lines.append(traceback.format_exc())
    finally:
        p.shutdown(5.0)
    lines.append("OK" if ok else "FAILED")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


_crash_file = None


def _quiet_native_dialogs():
    """(1.51.1) Windows' own file / folder pickers raise harmless COM errors inside themselves
    (0x8001010e, "wrong thread", handled by Windows) - and the crash recorder wrote each one into
    facesort.log as a "fatal exception" with every thread's stack: hundreds of lines per dialog.
    It's paused while one of those pickers is open."""
    import faulthandler
    from PySide6.QtWidgets import QFileDialog

    def quiet(fn):
        def wrapped(*a, **k):
            was = faulthandler.is_enabled()
            if was:
                faulthandler.disable()
            try:
                return fn(*a, **k)
            finally:
                if was and _crash_file is not None:
                    faulthandler.enable(_crash_file)
        return staticmethod(wrapped)
    for name in ("getExistingDirectory", "getOpenFileName", "getOpenFileNames", "getSaveFileName",
                 "getExistingDirectoryUrl", "getOpenFileUrl", "getOpenFileUrls", "getSaveFileUrl"):
        fn = getattr(QFileDialog, name, None)
        if fn is not None and not getattr(fn, "_quiet", False):
            q = quiet(fn)
            q.__func__._quiet = True
            setattr(QFileDialog, name, q)


def finish_restore():
    """A restore asked for in Settings > Backups happens here, before the library is opened. Then, if the
    backup's photo folders aren't where they were (a new PC, another drive letter), ask where they are now."""
    import backup
    path = backup.pending()
    if not path:
        return
    try:
        backup.restore(path)
        log(f"restored backup {path}")
    except Exception as e:
        log(f"restore failed: {e}")
        QMessageBox.warning(None, "FaceSort", f"The backup couldn't be restored:\n{e}\n\nYour library wasn't changed.")
        return
    settings = store.load_settings()
    missing = backup.missing_roots(settings)
    if missing:
        conn = store.connect()
        try:
            for old in missing:
                if QMessageBox.question(None, "Restored backup - photo folder not found",
                                        f"The restored library had photos in\n\n{old}\n\nwhich isn't on this PC. "
                                        "Point FaceSort to where that folder is now?") != QMessageBox.Yes:
                    continue
                new = QFileDialog.getExistingDirectory(None, f"Where is \"{os.path.basename(old) or old}\" now?")
                if new:
                    backup.remap(conn, settings, old, os.path.normpath(new))
            conn.commit()
            store.save_settings(settings)
        finally:
            conn.close()
    QMessageBox.information(None, "FaceSort", "The backup has been restored.")


def main():
    global _crash_file
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest-helpers":
        return selftest_helpers(sys.argv[2])
    if len(sys.argv) >= 2 and sys.argv[1] == "--backup-now":
        import backup
        return backup.backup_now_main()
    sys.excepthook = excepthook
    # (1.73) background threads hand Python's lock back to the window's thread more often (2 ms, not 5):
    # the window waits less behind a busy helper thread
    sys.setswitchinterval(0.002)
    try:
        import faulthandler
        _crash_file = open(log_path(), "a", encoding="utf-8")
        faulthandler.enable(_crash_file)
        _quiet_native_dialogs()
    except Exception:
        pass
    log(f"FaceSort {APP_VERSION} starting")
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FaceSort.App")
        except Exception:
            pass
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)    # (1.56) needed by the built-in browser
    app = QApplication(sys.argv)
    app.setApplicationName("FaceSort")
    app.setStyle("Fusion")
    apply_look(app)
    try:
        import theme                          # (1.63) Graphite, unless Settings says Classic
        theme.apply(app, store.load_settings())
    except Exception as e:
        log(f"theme: {e}")
    icon_path = engine.resource_path("icon.png")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    import privacy_ui
    if not privacy_ui.gate():                # (1.55) a locked profile opens only with its password
        return 0
    privacy_ui.finish_pending()              # encrypting / decrypting asked for in Settings
    import fsx
    fsx.wipe()                               # (1.58) readable copies left by a crash or power cut
    finish_restore()
    try:
        engine.FaceEngine()  # fail early and clearly if the models are missing
    except Exception as e:
        QMessageBox.critical(None, "FaceSort", f"Couldn't load the face recognition models:\n{e}")
        return 1
    try:                                      # (1.68) plugins; none with Shift held (safe mode)
        import plugins
        from PySide6.QtGui import QGuiApplication
        safe = bool(QGuiApplication.queryKeyboardModifiers() & Qt.ShiftModifier)
        plugins.load_all(store.load_settings(), safe=safe)
    except Exception as e:
        log(f"plugins: {e}")
    win = MainWindow()
    try:                                      # (1.72) plugins change albums / smart groups through the window
        import plugins_ui
        plugins_ui.attach(win)
    except Exception as e:
        log(f"plugins: {e}")
    win.show()
    code = app.exec()
    import helpers
    if helpers.has_pool():
        helpers.pool().shutdown(3.0)      # the helper processes end with FaceSort
    fsx.wipe()                            # (1.58) readable copies of encrypted photos go
    if getattr(win, "_restart_after_close", False):
        try:
            import backup
            backup.relaunch()                  # the new FaceSort restores the backup before opening the library
        except Exception as e:
            log(f"reopening after restore: {e}")
    return code



# (scripts and tests written before the split reach everything through facesort)
from ui_common import *      # noqa: F401,F403
from gallery import *        # noqa: F401,F403
from viewer_parts import *   # noqa: F401,F403
from dialogs import *        # noqa: F401,F403
from viewer import *         # noqa: F401,F403
from quick_review import *   # noqa: F401,F403

if __name__ == "__main__":
    code = main()
    # Everything is saved by now (the window closed the library). Ending here skips Python
    # and Qt tearing each other down in a random order, which can crash on the way out
    # ("Fatal Python error: Aborted" in the log after a normal close).
    for f in (sys.stdout, sys.stderr, globals().get("_crash_file")):
        try:
            f.flush()
        except Exception:
            pass
    if sys.platform == "win32":
        # (1.45.1) Windows: end the process outright. os._exit still lets every loaded library
        # (Qt, ONNX Runtime, OpenCV) run its unload code while background threads exist, and one of
        # them occasionally crashed on the way out ("access violation" / "Aborted" in the log after
        # a normal close). Everything is saved by now.
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            # (1.49.2) with the types spelled out: by default the handle came back cut to 32 bits, so
            # TerminateProcess failed quietly and the slower exit below (which can crash) ran instead
            k.GetCurrentProcess.restype = wintypes.HANDLE
            k.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
            k.TerminateProcess.restype = wintypes.BOOL
            k.TerminateProcess(k.GetCurrentProcess(), int(code or 0))
        except Exception:
            pass
    os._exit(code or 0)
