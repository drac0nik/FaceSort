"""MainWindow, part: background jobs, startup checks and closing."""
import os
import sys
import time
import traceback
import engine
import jobs
import known
import bodies
import content
import helpers
import jobfuncs
import face_attrs
import updater
import store
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QMessageBox
from ui_common import (APP_VERSION, bodies_job, clarity_job, log, log_path, open_file, regroup_job, remember_job,
                       scan_and_group, stats_job, Worker, bg_job, ProcessWorker)
from dialogs import ExportDialog, ScanDialog

LOOK_ONLY_JOBS = {"discardlook", "colordl", "facedl", "contentdl", "posedl", "exportfiles", "contactsheet",
                  "reconnect_find"}   # jobs that only read or download (no redraw after)
REGROUP_IDLE = 3.0       # (gentle background mode) seconds without a key / click before suggestions update


class JobsMixin:
    """Part of MainWindow (see facesort.py): background jobs, startup checks and closing."""

    # ------------------------------------------------------------------ background jobs
    def _save_if_idle(self):
        try:
            self.conn.save_if_idle()
        except Exception as e:
            log(f"saving left-open changes: {e}")

    def busy(self):
        return self.worker is not None and self.worker.isRunning()

    def bg_running(self):
        """Any background job at work (scan, regroup, duplicate / copies / place checks, indexing)."""
        if self.busy():
            return True
        for name in ("regroup_worker", "remember_worker", "dup_worker", "copies_worker", "mis_worker",
                     "clip_worker", "subjects_worker", "ckpt_worker", "rules_worker", "pose_worker", "stats_worker", "clarity_worker", "bodies_worker", "attrs_worker", "sex_worker",
                     "content_worker"):
            wk = getattr(self, name, None)
            if wk is not None and wk.isRunning():
                return True
        return bool(getattr(self, "regroup_timer", None) and self.regroup_timer.isActive())

    def check_off_thread(self, name, check, then):
        """(1.73) "Is there anything to do?" asked on a helper thread with its own connection, then
        then() on the window's thread if there is. Asking here took 0.3-1.5 s on a big library (photos
        not yet described, faces not yet read...)."""
        if os.environ.get("FACESORT_SYNC_LISTS") == "1":          # (tests: at once)
            if check(self.conn):
                then()
            return
        busy = self.__dict__.setdefault("_checks_busy", set())
        if name in busy:
            return
        busy.add(name)
        try:
            if self.conn.in_transaction:
                self.conn.commit()
        except Exception:
            pass

        import bgread

        def ask(c):
            try:
                return bool(check(c))
            finally:
                busy.discard(name)

        def done(found):
            if found and not getattr(self, "_closing", False):
                then()
        bgread.ask(ask, done)

    def bg_tick(self):
        """Start the next startup check once everything else has finished."""
        if getattr(self, "_closing", False) or not self._bg_queue:
            self._bg_timer.stop()
            return
        if self.bg_running():
            return
        fn = self._bg_queue.pop(0)
        try:
            fn()
        except Exception:
            log(traceback.format_exc())

    # ------------------------------------------------------------------ updates
    def start_update_check(self, force=False, startup=False):
        """Ask GitHub (in the background) whether a newer FaceSort is out: at start-up and hourly
        (updater.due), or now (force - the button)."""
        if getattr(self, "_closing", False):
            return
        if not (force or updater.due(self.settings, startup)):
            return
        w = getattr(self, "update_worker", None)
        if w and w.isRunning():
            return
        self.update_worker = Worker(updater.check_job, dict(self.settings))

        def done(info):
            self.settings["update_checked"] = time.time()
            store.save_settings(self.settings)
            self._update_info = info
            self.show_update_state(info)
            if not info and force:
                self.statusBar().showMessage(f"FaceSort {APP_VERSION} is the newest version.", 8000)

        def failed(tb):
            log(tb)
            self.show_update_state(getattr(self, "_update_info", None))
            if force:
                self.statusBar().showMessage("Couldn't check for updates: " + tb.strip().splitlines()[-1][:160], 12000)
        self.update_worker.ok.connect(done)
        self.update_worker.failed.connect(failed)
        if force:
            self.update_btn.setToolTip("Checking for updates…")
            self.update_btn.setEnabled(False)
            self.statusBar().showMessage("Checking for updates…", 8000)
        self.update_worker.start()

    def show_update_state(self, info):
        """(1.65) The toolbar button: a small icon while there's nothing new; once an update is out it
        grows to the left into a green "Update to x.y.z"."""
        b = self.update_btn
        b.setEnabled(True)
        if info:
            b.setText(f"Update to {info['version']}")
            b.setStyleSheet("QToolButton { color: #22c55e; font-weight: bold; }")
            b.setToolTip(f"FaceSort {info['version']} is out (you have {APP_VERSION}) - click to see what's new "
                         "and install it")
            if b.toolButtonStyle() != Qt.ToolButtonTextBesideIcon:
                b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
                self.grow_update_button()
        else:
            b.setText("Check for updates")
            b.setStyleSheet("")
            b.setToolButtonStyle(Qt.ToolButtonIconOnly)
            b.setMaximumWidth(16777215)
            every = "when FaceSort starts and every hour" if self.settings.get("check_updates", True) else \
                "only when you click (automatic checks are off in Settings)"
            b.setToolTip(f"Check for updates\nYou have FaceSort {APP_VERSION}. FaceSort asks GitHub {every}.")
        self.a_update.setVisible(bool(info) or bool(updater.repo(self.settings)))
        QTimer.singleShot(0, self.place_omni)

    def grow_update_button(self):
        """Widen the button from its icon to its full text (it grows leftwards - the bar is right-aligned)."""
        from PySide6.QtCore import QEasingCurve, QPropertyAnimation
        b = self.update_btn
        start = max(24, b.width() if b.isVisible() else b.iconSize().width() + 16)
        end = b.sizeHint().width()
        an = QPropertyAnimation(b, b"maximumWidth", self)
        an.setDuration(350)
        an.setStartValue(start)
        an.setEndValue(end)
        an.setEasingCurve(QEasingCurve.OutCubic)
        an.valueChanged.connect(lambda _v: self.place_omni())
        an.finished.connect(lambda: (b.setMaximumWidth(16777215), self.place_omni()))
        self._grow_anim = an
        an.start()

    def update_clicked(self):
        if getattr(self, "_update_info", None):
            self.show_update()
        else:
            self.start_update_check(force=True)

    def show_update(self):
        info = getattr(self, "_update_info", None)
        if not info:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Update available")
        box.setIcon(QMessageBox.Information)
        box.setText(f"FaceSort {info['version']} is out. You have {APP_VERSION}.")
        notes = info.get("notes", "").strip()
        box.setInformativeText(("What's new:\n\n" + notes[:1500] + ("…" if len(notes) > 1500 else "")) if notes else "")
        installed = updater.is_installed()
        built = getattr(sys, "frozen", False) and not installed      # a FaceSort.exe made by Setup.bat
        if built:
            # (1.45.3) a Setup.bat build updates from inside too: the installer puts the new version in
            # FaceSort's usual place and the desktop shortcut points there; the library and settings
            # are shared, so nothing else changes - and from then on updates install by themselves
            notes_extra = ("\n\nThis copy of FaceSort was built with Setup.bat. The update installs FaceSort in its "
                           "usual place (your library and settings stay exactly as they are) and the desktop "
                           "shortcut will start the installed one - later updates then install by themselves.")
            box.setInformativeText(box.informativeText() + notes_extra)
        go = box.addButton("Download and install" if (installed or built) else "Open the download page",
                           QMessageBox.AcceptRole)
        box.addButton("Later", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not go:
            return
        if not (installed or built):
            # (running from the source files with Python: nothing to install over)
            open_file(info["page"])
            return

        def downloaded(path):
            if not path:
                return
            if QMessageBox.question(self, "Install the update",
                                    f"FaceSort {info['version']} is downloaded and checked. FaceSort will close, update "
                                    "and start again (your library and settings stay as they are). Install now?"
                                    ) != QMessageBox.Yes:
                return
            updater.run_installer(path)
            self.close()

        def job(conn, progress, cancelled):
            return updater.download(info, progress, cancelled)
        if not self.run_job("update", job, on_done=downloaded):
            QMessageBox.information(self, "Busy", "Wait for the current task to finish, then try again.")

    def start_clarity(self):
        """Faces scanned before 1.36: read how clearly each can be recognised (from its thumbnail,
        in the background), then group again with that in mind."""
        w = getattr(self, "clarity_worker", None)
        if w and w.isRunning():
            return
        if not self.conn.execute("SELECT 1 FROM faces WHERE clarity IS NULL AND manual<2 LIMIT 1").fetchone():
            return
        self.clarity_worker = bg_job(self.settings, clarity_job, shards=helpers.cpu_helpers(self.settings),
                                     shard_fn=jobfuncs.clarity_shard_job)
        self.clarity_worker.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 4000))
        self.clarity_worker.ok.connect(lambda n: n and self.schedule_regroup())
        self.clarity_worker.failed.connect(lambda tb: log(tb))
        self.clarity_worker.start_background(self.settings)

    def start_face_details(self):
        """Men / Unsure and head angle for faces that don't have them yet (from their thumbnails,
        in the background); the lists catch up when it's done."""
        if not self.settings.get("face_details") or not face_attrs.ready():
            return
        w = getattr(self, "attrs_worker", None)
        if w and w.isRunning():
            return
        if not self.conn.execute("SELECT 1 FROM faces WHERE male IS NULL AND thumb IS NOT NULL LIMIT 1").fetchone():
            return
        self.attrs_worker = bg_job(self.settings, jobfuncs.attrs_job, role="gpu")
        self.attrs_worker.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 4000))
        self.attrs_worker.ok.connect(lambda n: n and (self.schedule_regroup(), self.start_sex_learning()))
        self.attrs_worker.failed.connect(lambda tb: log(tb))
        self.attrs_worker.start_background(self.settings)

    def start_content(self):
        """In the background: what's in photos not read yet (levels, tags, people or not)."""
        if not self.settings.get("content_on") or not content.ready():
            return
        w = getattr(self, "content_worker", None)
        if w and w.isRunning():
            return
        self.check_off_thread("content", lambda c: c.execute(
            """SELECT 1 FROM photos ph LEFT JOIN photo_content pc ON pc.photo_id=ph.id
               WHERE pc.photo_id IS NULL AND ph.error IS NULL AND ph.is_video=0
               AND COALESCE(ph.is_other, 0)=0 LIMIT 1""").fetchone(), self._start_content_now)

    def _start_content_now(self):
        w = getattr(self, "content_worker", None)
        if w and w.isRunning():
            return
        self.content_worker = bg_job(self.settings, jobfuncs.content_job, role="gpu")
        self.content_worker.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 4000))
        self.content_worker.ok.connect(lambda n: n and (self.refresh_timer.start(), self.safe_view_changed()))
        self.content_worker.failed.connect(lambda tb: log(tb))
        self.content_worker.start_background(self.settings)

    def start_pose(self):
        """(1.46) Poses for photos not read yet - in the graphics card helper."""
        import pose
        if not self.settings.get("pose_on") or not pose.ready() or getattr(self, "_closing", False):
            return
        w = getattr(self, "pose_worker", None)
        if w and w.isRunning():
            return
        if not self.conn.execute("""SELECT 1 FROM photos WHERE COALESCE(pose_done, 0)=0 AND is_video=0
                                    AND error IS NULL AND nfaces > 0 LIMIT 1""").fetchone():
            return
        self.pose_worker = bg_job(self.settings, jobfuncs.pose_job, role="gpu")
        self.pose_worker.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 3000) if m else None)
        self.pose_worker.ok.connect(lambda n: n and QTimer.singleShot(1000, self.start_rules))
        self.pose_worker.failed.connect(lambda tb: log(tb))
        self.pose_worker.start_background(self.settings)

    def start_rules(self):
        """(1.46) Rules for new photos: after a scan and when suggestions change."""
        if getattr(self, "_closing", False):
            return
        if not self.conn.execute("SELECT 1 FROM rules WHERE enabled=1").fetchone():
            return
        w = getattr(self, "rules_worker", None)
        if w and w.isRunning():
            self._rules_again = True
            return
        self._rules_again = False
        self.rules_worker = bg_job(self.settings, jobfuncs.rules_job, dict(self.settings), priority=helpers.SOON)

        def done(res):
            if res:
                n = sum(k for _name, k in res)
                self.statusBar().showMessage("Rules: " + "; ".join(f"{name} ({k:,})" for name, k in res[:3])
                                             + (" …" if len(res) > 3 else "") + f" - {n:,} photo"
                                             f"{'s' if n != 1 else ''}", 10000)
                self.after_change(regroup=False, defer=True)
            if getattr(self, "_rules_again", False):
                QTimer.singleShot(500, self.start_rules)
        self.rules_worker.ok.connect(done)
        self.rules_worker.failed.connect(lambda tb: log(tb))
        self.rules_worker.start_background(self.settings)

    def same_people_sig(self):
        return self.conn.execute("SELECT (SELECT COUNT(*) FROM faces WHERE confirmed=1), (SELECT COUNT(*) FROM persons), "
                                 "(SELECT COALESCE(MAX(id), 0) FROM persons), "
                                 "(SELECT COUNT(*) FROM not_same_people)").fetchone()

    def start_same_people(self, force=False):
        """(1.49) In the background: pairs of people who may be one (when people or names changed)."""
        if getattr(self, "_closing", False):
            return
        sig = self.same_people_sig()
        if not force and (sig == getattr(self, "_same_sig", None)
                          or time.monotonic() - getattr(self, "_same_at", -1e9) < 120):
            return
        w = getattr(self, "same_worker", None)
        if w and w.isRunning():
            return
        self._same_sig, self._same_at = sig, time.monotonic()
        try:
            from ui_common import generic_names
            gens = [g["name"] for g in generic_names(self.settings)]
        except Exception:
            gens = []
        try:
            hidden = [r[0] for r in self.conn.execute(
                "SELECT id FROM persons WHERE name IN (%s)" % ",".join("?" * len(self.hidden_names())),
                list(self.hidden_names()))] if self.hidden_names() else []
        except Exception:
            hidden = []
        self.same_worker = bg_job(self.settings, jobfuncs.same_people_job, dict(self.settings), gens, hidden,
                                  priority=helpers.IDLE)

        def done(n):
            had = getattr(self, "_same_count", None)
            import samepeople
            self._same_count = len(samepeople.pairs(self.conn))
            if had != self._same_count:
                self.update_lists(grid=bool(self.view and self.view[0] == "same"), stats=False)
        self.same_worker.ok.connect(done)
        self.same_worker.failed.connect(lambda tb: log(tb))
        self.same_worker.start_background(self.settings)

    def start_checkpoint(self):
        """Every couple of minutes, when you've paused: fold a big write-ahead log back into the library."""
        if getattr(self, "_closing", False) or time.monotonic() - getattr(self, "_last_input", 0) < 5:
            return
        w = getattr(self, "ckpt_worker", None)
        if w and w.isRunning():
            return
        self.ckpt_worker = bg_job(self.settings, jobfuncs.checkpoint_job)
        self.ckpt_worker.ok.connect(lambda r: r and r.get("frames") and log(f"write-ahead log: {r}"))
        self.ckpt_worker.failed.connect(lambda tb: log(tb))
        self.ckpt_worker.start_background(self.settings)

    def start_subjects(self):
        """No people's sub-groups (food, landscapes…) again, once more photos have a CLIP description."""
        if not self.settings.get("content_on") or getattr(self, "_closing", False):
            return
        w = getattr(self, "subjects_worker", None)
        if w and w.isRunning():
            return
        self.subjects_worker = bg_job(self.settings, jobfuncs.subjects_job, priority=helpers.SOON)
        self.subjects_worker.ok.connect(lambda n: n and self.refresh_timer.start())
        self.subjects_worker.failed.connect(lambda tb: log(tb))
        self.subjects_worker.start_background(self.settings)

    def start_content_learning(self):
        """Your Safe / Suggestive / Explicit corrections: FaceSort learns from them (background)."""
        w = getattr(self, "content_learn_worker", None)
        if w and w.isRunning():
            self.content_timer.start()
            return
        self.content_learn_worker = bg_job(self.settings, jobfuncs.content_learn_job, priority=helpers.SOON)
        self.content_learn_worker.ok.connect(lambda n: n and (self.refresh_timer.start(), self.safe_view_changed()))
        self.content_learn_worker.failed.connect(lambda tb: log(tb))
        self.content_learn_worker.start_background(self.settings)

    def learned_changed(self):
        """(1.48) Models imported / forgotten: tags suggested again and levels worked out again."""
        from PySide6.QtWidgets import QApplication
        import tagcolumn
        for tc in QApplication.allWidgets():
            if isinstance(tc, tagcolumn.TagColumn):
                tc._scorer = None
        if self.settings.get("content_on"):
            self.start_content_learning()

    def start_sex_learning(self):
        """In the background: look-alikes of faces you corrected, FaceSort's own model trained on
        your corrections and the people you set as Man / Woman, and the Men / Unsure decision."""
        if not self.settings.get("face_details"):
            return
        w = getattr(self, "sex_worker", None)
        if w and w.isRunning():
            self.sex_timer.start()                  # once more when this one's done
            return
        model = self.settings.get("engine", "sface")
        self.sex_worker = bg_job(self.settings, jobfuncs.sex_learn_job, model, store.threshold(self.settings, model),
                                 priority=helpers.SOON)
        self.sex_worker.ok.connect(lambda res: res and self.refresh_timer.start())
        self.sex_worker.failed.connect(lambda tb: log(tb))
        self.sex_worker.start_background(self.settings)

    def start_bodies(self):
        """Same-shoot suggestions: find the people in photos not looked at yet (in the background,
        carries on where it left off), then work out who they probably are."""
        if not (self.settings.get("same_shoot") and bodies.available()):
            return
        w = getattr(self, "bodies_worker", None)
        if w and w.isRunning():
            return
        if not self.conn.execute("""SELECT 1 FROM photos WHERE COALESCE(body_done, 0)=0 AND is_video=0
                                    AND error IS NULL AND COALESCE(sort_later, 0)<>2 LIMIT 1""").fetchone():
            return
        self.bodies_worker = bg_job(self.settings, bodies_job, role="gpu")
        self.bodies_worker.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 4000))

        def done(n):
            self._data_gen += 1
            self.refresh_timer.start()
        self.bodies_worker.ok.connect(done)
        self.bodies_worker.failed.connect(lambda tb: (log(tb), self.statusBar().showMessage(
            "Same-shoot suggestions: couldn't read the photos - " + tb.strip().splitlines()[-1][:160], 15000)))
        self.bodies_worker.start_background(self.settings)

    def start_looks(self):
        """(1.67) Hair & retouching: read the faces that need it in the background (the model is
        downloaded first, once); afterwards suggestions are worked out again with the readings.
        Settings > Faces turns it off."""
        if getattr(self, "_closing", False) or not self.settings.get("look_check", True):
            return
        import looks
        if not looks.available():
            if getattr(self, "_looks_dl_tried", False):
                return
            self._looks_dl_tried = True
            w = bg_job(self.settings, jobfuncs.looks_download_job, priority=helpers.SOON)
            w.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 4000))
            w.ok.connect(lambda ok: ok and QTimer.singleShot(2000, self.start_looks))
            w.failed.connect(lambda tb: log("hair & retouching model: couldn't download - " + tb.strip().splitlines()[-1]))
            self.looks_dl_worker = w
            w.start_background(self.settings)
            return
        w = getattr(self, "looks_worker", None)
        if w and w.isRunning():
            return
        self.check_off_thread("looks", lambda c: looks.todo(c, limit=1), self._start_looks_now)

    def _start_looks_now(self):
        w = getattr(self, "looks_worker", None)
        if w and w.isRunning():
            return
        self.looks_worker = bg_job(self.settings, jobfuncs.looks_job, role="gpu")
        self.looks_worker.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 4000))

        def done(n):
            if n:
                log(f"hair & retouching: read {n:,} faces")
                self.schedule_regroup()               # suggestions again, with the readings
        self.looks_worker.ok.connect(done)
        self.looks_worker.failed.connect(lambda tb: log(tb))
        self.looks_worker.start_background(self.settings)

    def _plugin_groups_after_scan(self):
        try:
            import plugin_library
            import plugins
            if plugins.groups():
                plugin_library.refresh_groups(self)
        except Exception:
            pass

    def start_collages(self):
        """(1.69) Collages: check the photos with two or more faces that haven't been checked (in the
        background), then tag the repeats of people already named on them, and work out suggestions
        again. Settings > Faces turns it off."""
        if getattr(self, "_closing", False) or not self.settings.get("collage_check", True):
            return
        w = getattr(self, "collages_worker", None)
        if w and w.isRunning():
            return
        import collage
        self.check_off_thread("collages", lambda c: collage.todo(c, limit=1), self._start_collages_now)

    def _start_collages_now(self):
        w = getattr(self, "collages_worker", None)
        if w and w.isRunning():
            return
        self.collages_worker = bg_job(self.settings, jobfuncs.collages_find_job)
        self.collages_worker.progress.connect(lambda d, t, m: self.statusBar().showMessage(m, 4000))

        def done(found):
            if found:
                log(f"collages: found {len(found):,}")
                self.collage_repeats_now(found)
        self.collages_worker.ok.connect(done)
        self.collages_worker.failed.connect(lambda tb: log(tb))
        self.collages_worker.start_background(self.settings)

    def collage_repeats_now(self, photo_ids=None):
        """Tags the repeats on these collages (all of them if None) - one History entry - and works out
        suggestions again."""
        import collage
        try:
            ids = list(photo_ids) if photo_ids is not None else sorted(collage.collage_ids(self.conn))
            hits = collage.repeats(self.conn, ids, store.threshold(self.settings, store.get_model(self.conn)))
            self.conn.commit()
        except Exception as e:
            log(f"collage repeats: {e}")
            return 0
        if hits:
            q = ",".join("?" * len(hits))
            photos = sorted({r[0] for r in self.conn.execute(
                f"SELECT photo_id FROM faces WHERE id IN ({q})", [f for f, _ in hits])})
            n = store.tag_collage_repeats(self.conn, photos)
            if n:
                self.statusBar().showMessage(f"Collages: tagged {n:,} repeat face{'s' if n != 1 else ''} "
                                             "with the person already named there (History can undo it)", 10000)
        self.schedule_regroup()
        return len(hits)

    def start_stats(self):
        w = getattr(self, "stats_worker", None)
        if w and w.isRunning():
            return
        self.stats_worker = bg_job(self.settings, stats_job, priority=helpers.SOON)
        self.stats_worker.start()

    def set_busy(self, on, text=""):
        self.prog_strip.setVisible(on)
        self.prog_label.setText(text)
        self.a_tags.setEnabled(not on)
        if hasattr(self, "a_review"):
            self.a_review.setEnabled(not on)
        self.a_export.setEnabled(not on)
        self.a_scan.setText("Stop scan" if on and getattr(self, "_job", "") == "scan" else "Scan")

    def run_job(self, name, fn, *args, on_done=None, **kw):
        if self.busy() and self._job == "dupes" and name != "dupes":
            # the background duplicate check gives way (it carries on next time)
            self._after_dupes = lambda: self.run_job(name, fn, *args, on_done=on_done, **kw)
            self.worker.stop()
            return True
        if self.busy():
            return False
        if name != "dupes" and self._remember_dirty:
            # jobs read who's who from the known-people file: it's brought up to date first - in the
            # job's own thread (on a big library that takes seconds the window shouldn't wait for)
            self.remember_timer.stop()
            self._remember_dirty = False
            job = fn

            def fn(conn, *a, _job=job, **k):
                try:
                    known.sync_from_library(conn)
                except Exception as ex:
                    log(f"saving known people: {ex}")
                return _job(conn, *a, **k)
            fn._scan = job is scan_and_group          # (the helper's scan saves who's who itself)
        self._job = name
        if name == "scan" and fn is scan_and_group or getattr(fn, "_scan", False):
            # (1.45.2) the scan runs in the graphics card helper (thread if helpers are off)
            sync = getattr(fn, "_scan", False)
            self.worker = bg_job(self.settings, jobfuncs.scan_job, *args, role="gpu", priority=helpers.NOW,
                                 sync_known=sync, **kw)
            if not isinstance(self.worker, ProcessWorker):
                self.worker = Worker(fn, *args, **kw)
        else:
            self.worker = Worker(fn, *args, **kw)
        self.worker.progress.connect(self.on_progress)
        self.worker.ok.connect(lambda res: self.job_done(name, res, on_done))
        self.worker.failed.connect(lambda tb: self.job_failed(name, tb))
        self.prog.setRange(0, 0)
        self.set_busy(True, "Working…")
        self.worker.start()
        return True

    def on_progress(self, done, total, msg):
        if msg.startswith(jobs.GROUPED_MSG):                # (1.59) the faces found so far are grouped
            if msg[len(jobs.GROUPED_MSG):] != "all":
                self.statusBar().showMessage("The faces found so far are grouped - you can start naming people "
                                             "while the scan carries on", 12000)
            self.refresh_all()
            return
        if msg.startswith(jobfuncs.ENGINE_MSG):             # the helper's face engine status
            st = msg[len(jobfuncs.ENGINE_MSG):]
            self._engine_status = (st[:1] == "1", st[1:])
            self.update_engine_label()
            return
        if total <= 0:
            self.prog.setRange(0, 0)
            self.prog_label.setText(msg)
        else:
            if total > 2_000_000_000:                  # (a progress bar counts to about 2 billion)
                done, total = int(done * 1000 // total), 1000
            self.prog.setRange(0, int(total))
            self.prog.setValue(int(min(done, total)))
            label = {"scan": "Scanning", "tags": "Writing tags", "export": "Copying",
                     "tattoo": "Tattoo search", "download": "", "dupes": "Duplicates", "recycle": "Recycle Bin", "rawcopy": "JPEG copies"}.get(self._job, "")
            if self._job == "download":
                self.prog_label.setText(msg)
                return
            if msg.startswith(("Grouping", "Updating")):
                self.prog_label.setText(msg)
            else:
                self.prog_label.setText(f"{label} {done:,} / {total:,}  ·  {msg}")
        if self._job == "scan" and total > 0 and done:
            # (1.59) time left, from how fast it's going (the last few minutes count most)
            now = time.monotonic()
            st = getattr(self, "_scan_rate", None)
            if st is None or st[2] != total or done < st[1]:
                self._scan_rate = (now, done, total)
                self._scan_eta = (done, total, None)
            else:
                t0, d0, _t = st
                if now - t0 > 20 and done > d0:
                    left = (total - done) * (now - t0) / (done - d0)
                    self._scan_eta = (done, total, left)
                    if now - t0 > 300:
                        self._scan_rate = (now - 150, d0 + (done - d0) // 2, total)
                else:
                    self._scan_eta = (done, total, (self._scan_eta or (0, 0, None))[2])
        if self._job == "scan" and done and done % 200 == 0:
            self.refresh_stats_later()                     # (1.73: both read on a helper thread)
            if self.view and self.view[0] == "dropped":
                view = tuple(self.view)
                self.drop_progress_later(view[1], lambda text, view=view: self.subtitle.setText(text)
                                         if tuple(self.view or ()) == view else None)
        if self._job == "scan" and done:
            self.update_engine_label()

    def update_engine_label(self):
        active, text = engine.gpu_status()
        if text == "not started yet" and getattr(self, "_engine_status", None):
            active, text = self._engine_status            # (the scan ran in the graphics card helper)
        if text != "not started yet":
            short = text if (active or text.startswith("High accuracy")) else "Standard · CPU"
            if text.startswith("GPU"):
                short = "Standard · " + text
            self.engine_label.setText("Face engine: " + short)
            self.engine_label.setToolTip(text)

    def prune_imported(self):
        """(1.46) Imported-once folders with none of their photos left in the library (sorted away,
        say) are forgotten - nothing to keep track of."""
        imp = self.settings.get("imported") or []
        if not imp:
            return
        paths = [r[0] for r in self.conn.execute("SELECT path FROM photos")]
        keep = [d for d in imp if any(p.startswith(d.rstrip("\\/") + os.sep) for p in paths)]
        if keep != imp:
            self.settings["imported"] = keep
            store.save_settings(self.settings)

    def _gone(self):
        """FaceSort is closing (or its library is already shut): a job that ends now leaves the
        window alone."""
        if getattr(self, "_closing", False):
            return True
        try:
            self.conn.execute("SELECT 1")
            return False
        except Exception:
            return True

    def job_done(self, name, res, on_done):
        if self._gone():
            self.worker = None
            return
        self._am_dirty = True                    # (1.61) auto-move takes another look after any job
        try:
            self.prune_imported()
        except Exception as e:
            log(f"imported folders: {e}")
        if name == "scan":
            QTimer.singleShot(1500, self.start_rules)          # (1.46) rules for the new photos
            QTimer.singleShot(6000, self.start_pose)           # and their poses
        if isinstance(res, dict) and res.get("moves"):
            import history
            history.record_files(res.get("history_label") or f"Moved {len(res['moves']):,} files (Sort into folders)",
                                 res["moves"])
            history.flush(self.conn)
        if isinstance(res, dict) and res.get("engine_status"):
            self._engine_status = tuple(res["engine_status"])
        self.update_engine_label()
        self.set_busy(False)
        self.worker = None
        look_only = name in LOOK_ONLY_JOBS      # changed nothing in the library: no redraw needed
        if not look_only:
            self._job_refresh(name)
        if on_done:
            on_done(res)
        if self.regroup_pending:
            self.schedule_regroup(now=True)
        self._after_job(name)
        if name not in ("seal", "unseal", "originals") and not look_only:
            QTimer.singleShot(2500, self, self.seal_soon)     # (1.58) anything new: encrypted (when that's on)

    def _job_refresh(self, name):
        self.pix_cache.clear()
        try:
            store.apply_vault_hiding(self.conn)      # newly scanned photos that belong in a locked vault
        except Exception as e:
            log(f"vaults: {e}")
        # whole-photo pictures (Viewer tab) were cached by photo number: after a scan or a move a
        # number can stand for a different / changed file, so reload them (from the disk cache: quick)
        self.hi_cache.clear()
        self.hires.clear()
        goto = getattr(self, "_goto_after_scan", None)
        if name == "scan" and goto:
            self._goto_after_scan = None
            if self.conn.execute("SELECT 1 FROM photos WHERE dropped=?", (goto[1],)).fetchone():
                self.view = goto
        self.refresh_all()

    def _after_job(self, name):
        if self._scan_after:
            drop = self._scan_after if isinstance(self._scan_after, dict) else None
            self._scan_after = False
            QTimer.singleShot(200, lambda: self.start_scan(opts=drop))
        queued = getattr(self, "_scan_queue", None)
        if queued:
            self._scan_queue = []
            QTimer.singleShot(100, lambda: self.scan_paths(queued))
        if name in ("scan", "export", "rescan"):
            QTimer.singleShot(1500, self.start_misplaced)      # anything now in the wrong folder?
            QTimer.singleShot(4000, self.start_clip_index)     # new photos: searchable by description
            if getattr(self, "_shoot_after", True):
                QTimer.singleShot(6000, self.start_bodies)     # ... and the people in them (same shoot)
            QTimer.singleShot(3000, self.start_face_details)   # men / unsure and head angle for new faces
            QTimer.singleShot(4000, self.start_content)        # what's in the new photos
            QTimer.singleShot(5000, self.start_looks)          # (1.67) hair & retouching of the new faces
            QTimer.singleShot(4000, self.start_collages)       # (1.69) new photos with several faces
            QTimer.singleShot(6000, self._plugin_groups_after_scan)   # (1.72) plugins' smart groups
        nxt = getattr(self, "_after_dupes", None)
        if name == "dupes" and nxt:
            self._after_dupes = None
            QTimer.singleShot(0, nxt)

    def job_failed(self, name, tb):
        if self._gone():
            self.worker = None
            return
        self.set_busy(False)
        self.worker = None
        self.refresh_all()
        QMessageBox.critical(self, "Something went wrong", tb.strip().splitlines()[-1] +
                             f"\n\nDetails were saved to:\n{log_path()}")

    def stop_worker(self):
        if self.worker:
            self.worker.stop()
            self.prog_label.setText("Stopping…")

    def toggle_scan(self):
        if self.busy() and self._job == "scan":
            self.stop_worker()
        else:
            self.open_scan_window()

    def open_scan_window(self):
        """The Scan button: choose what this scan does, then scan."""
        if not self.settings["folders"]:
            return self.add_folder()
        if self.busy():
            QMessageBox.information(self, "Busy", "Wait for the current task to finish (or stop it), then scan.")
            return
        c = self.conn
        nofaces = c.execute("SELECT COUNT(*) FROM photos WHERE error IS NULL AND nfaces=0 "
                            "AND COALESCE(is_other, 0)=0").fetchone()[0]
        dark = c.execute("SELECT COUNT(*) FROM photos WHERE COALESCE(dark_seen, 0)=0 AND is_video=0 "
                         "AND error IS NULL").fetchone()[0]
        scope = [f for f in self.scope_folders() if f != self.OTHER_PLACES] if self.scope_on() else None
        dlg = ScanDialog(self, self.settings, chosen_folders=scope, waiting=getattr(self, "waiting", (0, 0))[0],
                         dark_unchecked=dark, nofaces=nofaces)
        if dlg.exec() != QDialog.Accepted or not dlg.opts:
            return
        o = dlg.opts
        self.settings["scan_remember"] = dlg.remember
        if dlg.remember:
            self.settings["scan_opts"] = {k: v for k, v in o.items()
                                          if k not in ("nofaces_again", "dark_again", "folders")}
            self.settings["import_limit"] = o["limit"]
            self.limit_edit.setText(str(o["limit"]))
        store.save_settings(self.settings)
        self.start_scan(opts=o)

    def remembered_scan_opts(self):
        return self.settings.get("scan_opts") if self.settings.get("scan_remember", True) else None

    def import_limit(self):
        try:
            return max(0, int(self.settings.get("import_limit", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def save_import_limit(self):
        try:
            v = max(0, int(self.limit_edit.text() or 0))
        except ValueError:
            v = 0
        self.limit_edit.setText(str(v))
        if v != self.import_limit():
            self.settings["import_limit"] = v
            store.save_settings(self.settings)
            self.statusBar().showMessage("No import limit - Scan imports everything new." if not v else
                                         f"Each Scan now imports up to {v:,} new files.", 8000)

    def start_scan(self, videos_only=False, check_only=False, opts=None):
        if not self.settings["folders"]:
            return self.add_folder()
        o = opts or {}
        self._shoot_after = o.get("shoot_after", True)
        if self.regroup_worker and self.regroup_worker.isRunning():
            self.regroup_worker.stop()
            self.regroup_worker.wait()

        def done(stats):
            n = stats.get("scanned", 0)
            v = stats.get("videos", 0)
            pl = lambda k, word: f"{k:,} {word}" + ("" if k == 1 else "s")
            what = pl(n - v, "photo") + (f" and {pl(v, 'video')}" if v else "") if v != n else pl(v, "video")
            msg = (f"Imported {what}, found {stats.get('faces', 0):,} faces." if n else
                   "Nothing new imported." if check_only and stats.get("waiting") else "No new photos found.")
            waiting = stats.get("waiting", 0)
            sep_v = stats.get("waiting_videos", 0) if self.settings.get("video_mode") == "separate" \
                and not videos_only else 0
            self.waiting = (waiting, sep_v)
            if waiting:
                lim = self.import_limit()
                msg += (f"  {waiting:,} more waiting - click Scan to import the next "
                        f"{min(lim, waiting):,}." if lim else f"  {waiting:,} more waiting - click Scan to import them.")
            if sep_v and not waiting:
                msg += f"  {sep_v:,} new videos - click Scan videos when you want them."
            self.refresh_stats()
            if stats.get("errors"):
                msg += f" {stats['errors']} files couldn't be read."
            if stats.get("removed"):
                msg += f" {stats['removed']} deleted photos removed."
            if stats.get("others"):
                msg += f" {stats['others']:,} other files recorded (Smart Groups › Unassociated files)."
            if stats.get("skipped_small"):
                msg += f" {stats['skipped_small']:,} small pictures skipped."
            self.statusBar().showMessage(msg, 12000)
            if o.get("dupes_after") and not stats.get("cancelled"):
                QTimer.singleShot(500, self.start_dup_sets)
            if stats.get("missing"):
                self.show_missing(stats["missing"])

        self.run_job("scan", scan_and_group, self.settings, on_done=done, videos_only=videos_only,
                     check_only=check_only, opts=opts)

    def show_missing(self, paths):
        """Scan with "keep them, and show me the list": the files that weren't there any more."""
        p = os.path.join(store.data_dir(), "Missing files.txt")
        try:
            if store.encrypted_now():
                raise OSError("encrypted library: no list on disk")
            with open(p, "w", encoding="utf-8") as f:
                f.write(f"{len(paths):,} files in the library weren't found by the scan on "
                        f"{time.strftime('%Y-%m-%d %H:%M')} (kept in the library):\n\n")
                f.write("\n".join(paths) + "\n")
        except OSError:
            p = None
        box = QMessageBox(self)
        box.setWindowTitle("Missing files")
        box.setText(f"{len(paths):,} file{'s' if len(paths) != 1 else ''} in the library weren't found "
                    "(moved, renamed or deleted outside FaceSort). They're still in the library.")
        box.setDetailedText("\n".join(paths[:2000]) + ("\n…" if len(paths) > 2000 else ""))
        show = box.addButton("Open the list", QMessageBox.ActionRole) if p else None
        box.addButton(QMessageBox.Close)
        box.exec()
        if show is not None and box.clickedButton() is show:
            open_file(p)

    def remember_now(self):
        """Save who's who right away (before anything that reads it back)."""
        self.remember_timer.stop()
        w = self.remember_worker
        if w and w.isRunning():
            w.wait(30000)
        if not self._remember_dirty:
            return
        self._remember_dirty = False
        try:
            known.sync_from_library(self.conn)
        except Exception as ex:
            log(f"saving known people: {ex}")

    def start_remember(self):
        if not self._remember_dirty or getattr(self, "_closing", False):
            return
        if self.busy() or (self.regroup_worker and self.regroup_worker.isRunning()) or \
                (self.remember_worker and self.remember_worker.isRunning()):
            self.remember_timer.start(3000)
            return
        self._remember_dirty = False
        self.remember_worker = bg_job(self.settings, remember_job, priority=helpers.SOON)
        self.remember_worker.failed.connect(lambda tb: log(tb))
        self.remember_worker.start_background(self.settings)

    def sync_match_slider(self):
        """The header's Face matching slider shows the setting (its range follows the face engine)."""
        sl = self.match_slider
        sl.blockSignals(True)
        lo, hi = store.THRESHOLD_RANGE[self.settings.get("engine", "sface")]
        sl.setRange(round(lo * 100), round(hi * 100))
        sl.setValue(round(store.threshold(self.settings) * 100))
        sl.blockSignals(False)
        self.match_timer.stop()

    def apply_match_slider(self):
        key = store.threshold_key(self.settings.get("engine", "sface"))
        v = self.match_slider.value() / 100
        if abs(float(self.settings.get(key, 0)) - v) < 1e-6:
            return
        self.settings[key] = v
        store.save_settings(self.settings)
        self.statusBar().showMessage(f"Face matching set to {self.match_slider.value()} - updating suggestions…", 6000)
        self.schedule_regroup(now=True)

    def schedule_regroup(self, now=False):
        self._remember_dirty = True
        self.remember_timer.start()
        if now:
            self.regroup_timer.start(10)
        else:
            self.regroup_timer.start()

    def start_regroup(self):
        if getattr(self, "_closing", False):
            return
        if self.busy() or (self.regroup_worker and self.regroup_worker.isRunning()):
            self.regroup_pending = True
            if self.regroup_worker and self.regroup_worker.isRunning():
                self.regroup_timer.start(800)
            return
        wait = self.regroup_wait()
        if wait > 0:                     # still tagging: update the suggestions once you pause
            self.regroup_pending = True
            self.regroup_timer.start(int(wait * 1000) + 50)
            return
        self.regroup_pending = False
        self.regroup_worker = bg_job(self.settings, regroup_job, store.threshold(self.settings),
                                     same_shoot=bool(self.settings.get("same_shoot")), priority=helpers.SOON)
        self.regroup_worker.ok.connect(self.regroup_done)
        self.regroup_worker.failed.connect(lambda tb: log(tb))
        self.statusBar().showMessage("Updating suggestions…")
        self.regroup_worker.start_background(self.settings)

    def regroup_wait(self):
        """Seconds to hold off updating the suggestions: in gentle mode they wait until you've
        stopped tagging for a few seconds, so the work never competes with your clicks."""
        if self.settings.get("background_cpu", "gentle") == "full":
            return 0.0
        quiet = time.monotonic() - getattr(self, "_last_input", 0.0)
        return max(0.0, REGROUP_IDLE - quiet)

    def regroup_done(self, changed):
        self._data_gen += 1
        self.statusBar().clearMessage()
        if changed:
            QTimer.singleShot(2000, self.start_rules)       # (1.46) new suggestions: rules may match now
        QTimer.singleShot(4000, self.start_same_people)     # (1.49) possibly the same person
        if not changed and not self.refresh_timer.isActive():
            return          # nothing changed: don't redraw (no stutter)
        if getattr(self, "review", None) is not None:
            return          # (1.61) Quick review is open: the gallery is redrawn when it closes
        self.refresh_timer.start()         # redrawn once you pause (never under your fingers)

    def write_tags(self):
        s = self.settings
        named = self.conn.execute("SELECT COUNT(DISTINCT photo_id) FROM faces WHERE person_id IS NOT NULL AND ignored=0"
                                  + ("" if s["tag_suggestions"] else " AND confirmed=1")).fetchone()[0]
        where = ("as .xmp sidecar files next to the photos" if s["always_sidecar"] else
                 "into JPEG/PNG files (losslessly - the image itself is not touched) and as .xmp sidecar "
                 "files for other formats")
        if QMessageBox.question(
                self, "Write tags",
                f"Save people's names as tags for {named:,} photos?\n\n"
                f"Names are written {where}. Other tags you already have are kept."
                + ("" if s["tag_suggestions"] else "\n\nOnly confirmed faces are tagged (suggestions are skipped).")
        ) != QMessageBox.Yes:
            return

        def done(st):
            msg = (f"Updated {st['written']:,} photos" + (f" and {st['sidecars']:,} sidecar files" if st['sidecars'] else "")
                   + f". {st['unchanged']:,} were already up to date.")
            if st["errors"]:
                msg += f"\n\n{len(st['errors'])} files couldn't be updated:\n" + "\n".join(
                    f"• {os.path.basename(p)}: {e}" for p, e in st["errors"][:10])
            QMessageBox.information(self, "Tags written", msg)

        self.run_job("tags", jobs.write_tags, self.settings, on_done=done)

    def export_folders(self):
        try:                                       # (1.58.3) other files: going with their photos
            import libmove
            libmove.sync_follow(self.conn, libmove.library(self.settings))
        except Exception:
            pass
        dlg = ExportDialog(self, self.settings)
        if dlg.exec() != QDialog.Accepted:
            return
        d, move = dlg.dest(), dlg.move()
        self.settings["export_dir"], self.settings["export_move"] = d, move
        store.save_settings(self.settings)
        inc = self.settings["tag_suggestions"]

        def done(st):
            verb = "Moved" if move else "Copied"
            if move:
                msg = f"Moved {st['moved']:,} photos into person folders in:\n{d}"
                if st["copied"]:
                    msg += f"\n\nPlus {st['copied']:,} copies for photos with more than one person."
            else:
                msg = f"Copied {st['copied']:,} photos into person folders in:\n{d}"
            if st.get("discarded"):
                msg += f"\n\n{st['discarded']:,} discarded photos went into '{jobs.DISCARD_FOLDER}'."
            if st.get("webp"):
                parts = [f"{st[k]:,} as {k[3:].upper()}" for k in ("as_jpeg", "as_png") if st.get(k)]
                msg += (f"\n\n{st['webp']:,} photo{'s' if st['webp'] != 1 else ''} converted so they open everywhere ("
                        + ", ".join(parts) + ")"
                        + (f" - the originals went into '{jobs.DISCARD_FOLDER}'." if move else "."))
            if st.get("folders_cleaned"):
                msg += (f"\n\nCleanup: {st['folders_cleaned']:,} empty folder"
                        f"{'s' if st['folders_cleaned'] != 1 else ''} left behind went into '{jobs.DISCARD_FOLDER}'. "
                        "Folders with any other files in them were left where they are.")
            if st["skipped"]:
                msg += f"\n\n{st['skipped']:,} were already there."
            if st.get("log"):
                msg += f"\n\nA list of every move was saved in FaceSort's data folder:\n{st['log']}"
            if st["errors"]:
                msg += f"\n\n{len(st['errors'])} couldn't be {verb.lower()}:\n" + "\n".join(
                    f"• {os.path.basename(p)}: {e}" for p, e in st["errors"][:8])
            if move and st["moved"]:
                # keep the moved photos in the library: watch the destination folder too
                nd = store.norm_path(d)
                inside = any(nd == f or nd.startswith(f.rstrip("\\/") + os.sep) for f in self.settings["folders"])
                if not inside:
                    self.settings["folders"].append(nd)
                    store.save_settings(self.settings)
                    msg += f"\n\n“{nd}” was added to your photo folders so the moved photos stay in FaceSort."
                self.pix_cache.clear()
                self.refresh_all()
            box = QMessageBox(self)
            box.setWindowTitle("Done")
            box.setText(msg)
            op = box.addButton("Open folder", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Ok)
            box.exec()
            if box.clickedButton() is op:
                open_file(d)

        self.settings["export_ai_folder"] = dlg.ai_folder()
        self.settings["export_convert"] = dlg.convert()
        if dlg.rename():
            self.settings["sort_rename_pattern"] = dlg.rename()
        store.save_settings(self.settings)
        self.run_job("export", jobs.export_folders, d, inc, move, on_done=done,
                     roots=list(self.settings["folders"]), imported=list(self.settings.get("imported") or []),
                     ai_folder=dlg.ai_folder(),
                     include_dropped=dlg.include_dropped(), convert_webp=dlg.convert(), rename=dlg.rename())

    def restart_for_restore(self):
        """Settings > Backups > Restore: close; main() opens FaceSort again, which restores first."""
        self._restart_after_close = True
        QTimer.singleShot(0, self.close)

    def closeEvent(self, e):
        self._closing = True              # (a timer or job signal still on its way must not start anything)
        getattr(self, "stallwatch", None) and self.stallwatch.stop()
        try:
            self.save_list_questions()        # (1.61) the next start reads them in the background
        except Exception:
            pass
        try:
            store.save_settings(self.settings)  # remembers the thumbnail size
        except Exception:
            pass
        # no timer may fire after the library is closed (they'd hit a closed database)
        for t in self.findChildren(QTimer):
            t.stop()
        if getattr(self, "_bg_timer", None):
            self._bg_timer.stop()
        workers = [w for w in (self.worker, self.regroup_worker, self.remember_worker, getattr(self, "dup_worker", None),
                               getattr(self, "mis_worker", None), getattr(self, "collage_worker", None),
                               getattr(self, "copies_worker", None), getattr(self, "clip_worker", None),
                               getattr(self, "stats_worker", None), getattr(self, "lowlight_worker", None),
                               getattr(self, "clarity_worker", None), getattr(self, "bodies_worker", None),
                               getattr(self, "dest_worker", None), getattr(self, "attrs_worker", None),
                               getattr(self, "sex_worker", None), getattr(self, "content_worker", None),
                               getattr(self, "subjects_worker", None), getattr(self, "ckpt_worker", None),
                               getattr(self, "rules_worker", None), getattr(self, "pose_worker", None),
                               getattr(self, "content_learn_worker", None))
                   if w is not None]
        for w in workers:
            if w.isRunning():
                w.stop()
        for w in workers:
            if w.isRunning():
                w.wait(15000)
        still = [w for w in workers if w.isRunning()]
        from ui_common import ProcessWorker
        ProcessWorker.abandon_all()          # (helpers' results still on their way: nothing left to show them)
        still = [w for w in still if not isinstance(w, ProcessWorker)]
        if self._remember_dirty:
            try:
                known.sync_from_library(self.conn)
            except Exception as ex:
                log(f"saving known people on close: {ex}")
        self.conn.close()
        e.accept()
        try:
            import backup
            import privacy
            if backup.pending() is None and not privacy.pending() and backup.due(self.settings) \
                    and not os.environ.get("FACESORT_NO_AUTO_BACKUP"):
                backup.run_detached_backup(self.settings)      # its own process: closing isn't slowed down
                log("backup on close started")
        except Exception as ex:
            log(f"backup on close: {ex}")
        if still:
            # a background job that wouldn't stop in time (deep inside a long video, say): Qt aborts
            # the whole program if its thread is destroyed while running ("Fatal Python error:
            # Aborted" in the log). Everything is saved by now, so just end here.
            log(f"closing with {len(still)} background job(s) still busy - ending without waiting")
            logging_flush = getattr(sys.stderr, "flush", None)
            if logging_flush:
                logging_flush()
            os._exit(0)
