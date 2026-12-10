"""What plugins may read and change in the library (1.72), each behind a permission you OK in
Settings > Plugins (facesort_plugin.PERMISSIONS):

  read_library  ctx.library - people, photos, faces (with face fingerprints), albums, folders, tags.
                Read only, through a connection that can't write. Photos in a locked vault are left
                out, as everywhere.
  albums        ctx.albums - make albums, add photos, take photos out. Done on the window's thread, as
                if you'd done it yourself: it's in History and Undo works.
  smart_groups  lists of photos a plugin works out, under Plugins in the Smart groups list
                (refresh_groups; kept in plugin_group_photos).
  sidebar       entries under Plugins in the Smart groups list that run a plugin's command.

These are what FaceSort's API gives a plugin. They aren't a sandbox: a plugin is a program with the
same rights as FaceSort (PLUGINS.txt says so plainly)."""
import threading

import numpy as np

HIDDEN = "COALESCE(ph.sort_later, 0) != 2"         # (photos in a locked vault)

_local = threading.local()


def _log(msg):
    try:
        from ui_common import log
        log(msg)
    except Exception:
        pass


# ------------------------------------------------------------------ reading
class Library:
    """ctx.library: the library, read only. Every method returns plain Python (lists of dicts)."""

    def __init__(self, plugin_id, conn=None):
        self.plugin_id = plugin_id
        self._conn = conn

    def _c(self):
        if self._conn is not None:
            return self._conn
        c = getattr(_local, "conn", None)
        if c is None:
            import store
            c = store.connect()
            c.execute("PRAGMA query_only=ON")        # reads only: a write fails
            _local.conn = c
        return c

    def _rows(self, sql, args=()):
        c = self._c()
        try:
            return c.execute(sql, args).fetchall()
        finally:
            try:
                c.commit()                            # (ends the read, so the window can write)
            except Exception:
                pass

    def _person_id(self, person):
        if person is None or isinstance(person, int):
            return person
        r = self._rows("SELECT id FROM persons WHERE name=?", (str(person),))
        return r[0][0] if r else -1

    @property
    def model(self):
        """The face model the fingerprints come from ("sface", "arcface" ...). Only compare
        fingerprints of the same model."""
        import store
        return store.get_model(self._c())

    def people(self):
        """[{"id", "name", "folder", "photos"}] - everyone you've named; photos: how many photos
        they're confirmed or tagged on."""
        counts = dict(self._rows(f"""SELECT pid, COUNT(*) FROM (
                SELECT f.person_id pid, f.photo_id ph_id FROM faces f JOIN photos ph ON ph.id=f.photo_id
                    WHERE f.confirmed=1 AND f.ignored=0 AND f.person_id IS NOT NULL AND {HIDDEN}
                UNION SELECT pp.person_id, pp.photo_id FROM photo_people pp JOIN photos ph ON ph.id=pp.photo_id
                    WHERE {HIDDEN}) GROUP BY pid"""))
        return [{"id": pid, "name": name, "folder": folder, "photos": counts.get(pid, 0)}
                for pid, name, folder in self._rows(
                    """SELECT p.id, p.name, c.name FROM persons p LEFT JOIN categories c ON c.id=p.category_id
                       ORDER BY p.name COLLATE NOCASE""")]

    def photos(self, ids=None, person=None, folder=None, album=None, limit=None):
        """[{"id", "path", "taken" (unix time or None), "width", "height", "size", "video", "people"}].
        All photos, or only: ids=[...], person= (id or name: confirmed or tagged on it), folder=
        (folder id), album= (album id or name). people: the names confirmed or tagged on each."""
        where, args = [HIDDEN, "ph.error IS NULL"], []
        if ids is not None:
            ids = [int(i) for i in ids]
            if not ids:
                return []
        if person is not None:
            pid = self._person_id(person)
            where.append("""ph.id IN (SELECT photo_id FROM faces WHERE person_id=? AND confirmed=1 AND ignored=0
                            UNION SELECT photo_id FROM photo_people WHERE person_id=?)""")
            args += [pid, pid]
        if folder is not None:
            where.append("ph.category_id=?")
            args.append(int(folder))
        if album is not None:
            aid = album if isinstance(album, int) else (self._rows("SELECT id FROM albums WHERE name=?", (str(album),))
                                                        or [(-1,)])[0][0]
            where.append("ph.id IN (SELECT photo_id FROM album_photos WHERE album_id=?)")
            args.append(aid)
        sql = f"""SELECT ph.id, ph.path, ph.taken, ph.width, ph.height, ph.size, ph.is_video FROM photos ph
                  WHERE {' AND '.join(where)}"""
        rows = []
        if ids is not None:
            for i in range(0, len(ids), 900):
                chunk = ids[i:i + 900]
                rows += self._rows(sql + f" AND ph.id IN ({','.join('?' * len(chunk))})", args + chunk)
            order = {p: n for n, p in enumerate(ids)}
            rows.sort(key=lambda r: order.get(r[0], 0))
        else:
            rows = self._rows(sql + " ORDER BY ph.path" + (f" LIMIT {int(limit)}" if limit else ""), args)
        names = self._names_on([r[0] for r in rows])
        return [{"id": r[0], "path": r[1], "taken": r[2], "width": r[3], "height": r[4], "size": r[5],
                 "video": bool(r[6]), "people": names.get(r[0], [])} for r in rows]

    def _names_on(self, pids):
        out = {}
        for i in range(0, len(pids), 900):
            chunk = pids[i:i + 900]
            q = ",".join("?" * len(chunk))
            for ph, name in self._rows(f"""SELECT f.photo_id, p.name FROM faces f JOIN persons p ON p.id=f.person_id
                                          WHERE f.photo_id IN ({q}) AND f.confirmed=1 AND f.ignored=0
                                          UNION SELECT pp.photo_id, p.name FROM photo_people pp
                                          JOIN persons p ON p.id=pp.person_id WHERE pp.photo_id IN ({q})""",
                                       chunk + chunk):
                out.setdefault(ph, []).append(name)
        return {k: sorted(set(v), key=str.casefold) for k, v in out.items()}

    def faces(self, photo_ids=None, person=None, confirmed=None, fingerprints=False):
        """[{"id", "photo_id", "box": (x, y, w, h) as fractions of the photo, "person" (name or None),
        "person_id", "confirmed" (you said so) , "clarity" (0 blurry .. 1 sharp, or None)}] and, with
        fingerprints=True, "fingerprint": the face's fingerprint (a numpy float32 vector of unit length):
        the likeness of two faces is fp1 @ fp2 (1 the same picture, about 0.3+ the same person - compare
        with what the library's own faces give, and only within the same model).
        Only faces of the library's current model; not faces set aside as "not a face"."""
        import store
        model = store.get_model(self._c())
        where, args = ["f.model=?", "f.ignored IN (0, 4)", HIDDEN], [model]
        if person is not None:
            where.append("f.person_id=?")
            args.append(self._person_id(person))
        if confirmed is not None:
            where.append("f.confirmed=?")
            args.append(1 if confirmed else 0)
        cols = "f.id, f.photo_id, f.x, f.y, f.w, f.h, p.name, f.person_id, f.confirmed, f.clarity" + \
            (", f.emb" if fingerprints else "")
        sql = f"""SELECT {cols} FROM faces f JOIN photos ph ON ph.id=f.photo_id LEFT JOIN persons p ON p.id=f.person_id
                  WHERE {' AND '.join(where)}"""
        if photo_ids is not None:
            ids = [int(i) for i in photo_ids]
            rows = []
            for i in range(0, len(ids), 900):
                chunk = ids[i:i + 900]
                rows += self._rows(sql + f" AND f.photo_id IN ({','.join('?' * len(chunk))})", args + chunk)
        else:
            rows = self._rows(sql, args)
        out = []
        for r in rows:
            d = {"id": r[0], "photo_id": r[1], "box": (r[2], r[3], r[4], r[5]),
                 "person": r[6] if r[8] else None, "person_id": r[7] if r[8] else None,
                 "confirmed": bool(r[8]), "clarity": r[9]}
            if fingerprints:
                e = store.emb_from_blob(r[10]).astype(np.float32)
                d["fingerprint"] = e / (np.linalg.norm(e) or 1.0)
            out.append(d)
        return out

    def fingerprints(self, person):
        """All the confirmed face fingerprints of one person (id or name): numpy array, one row each."""
        fs = self.faces(person=person, confirmed=True, fingerprints=True)
        return np.stack([f["fingerprint"] for f in fs]) if fs else np.zeros((0, 128), np.float32)

    def albums(self):
        """[{"id", "name", "photos"}]."""
        import store
        return [{"id": a, "name": n, "photos": k} for a, n, k in store.albums(self._c())]

    def folders(self):
        """[{"id", "name", "parent_id", "person"}] - FaceSort's folders (your save layout); person:
        whose own folder it's in, or None."""
        return [{"id": i, "name": n, "parent_id": p, "person": who} for i, n, p, who in self._rows(
            """SELECT c.id, c.name, c.parent_id, p.name FROM categories c LEFT JOIN persons p ON p.id=c.owner_id
               ORDER BY c.name COLLATE NOCASE""")]


# ------------------------------------------------------------------ changing albums
class _Invoker:
    """Runs a function on the window's thread and waits for it (album changes are made there)."""
    obj = None

    @classmethod
    def install(cls):
        from PySide6.QtCore import QObject, Qt, Signal

        class Obj(QObject):
            run = Signal(object)
        o = Obj()
        o.run.connect(lambda job: job(), Qt.QueuedConnection)
        cls.obj = o


def on_main(fn):
    from PySide6.QtCore import QCoreApplication, QThread
    app = QCoreApplication.instance()
    if app is None or QThread.currentThread() is app.thread() or _Invoker.obj is None:
        return fn()
    done = threading.Event()
    box = {}

    def job():
        try:
            box["v"] = fn()
        except Exception as e:
            box["e"] = e
        done.set()
    _Invoker.obj.run.emit(job)
    done.wait()
    if "e" in box:
        raise box["e"]
    return box.get("v")


class Albums:
    """ctx.albums: make albums and put photos in them (or take them out). Changes show up in the
    Albums list straight away and are in History (Undo works)."""

    def __init__(self, plugin_id, host=None, conn=None):
        self.plugin_id, self.host, self._conn = plugin_id, host, conn

    def _do(self, fn):
        def job():
            import store
            c = self._conn if self._conn is not None else (self.host.conn if self.host is not None else store.connect())
            r = fn(c, store)
            if self.host is not None and hasattr(self.host, "rebuild_tree"):
                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, self.host.rebuild_tree)
            return r
        return on_main(job)

    def _aid(self, c, album, make=False):
        import store
        if isinstance(album, int):
            if not c.execute("SELECT 1 FROM albums WHERE id=?", (album,)).fetchone():
                raise ValueError(f"there's no album {album}")
            return album
        name = " ".join(str(album).split())
        if not name:
            raise ValueError("an album needs a name")
        r = c.execute("SELECT id FROM albums WHERE name=?", (name,)).fetchone()
        if r:
            return r[0]
        if not make:
            raise ValueError(f"there's no album called {name!r}")
        return store.create_album(c, name)

    def list(self):
        """[{"id", "name", "photos"}]."""
        return self._do(lambda c, store: [{"id": a, "name": n, "photos": k} for a, n, k in store.albums(c)])

    def create(self, name):
        """Makes an album (or finds the one with that name). Returns its id."""
        return self._do(lambda c, store: self._aid(c, name, make=True))

    def add(self, album, photo_ids):
        """Adds photos (ids) to an album (id, or name: made if it isn't there). Returns how many were new."""
        ids = [int(p) for p in photo_ids]
        return self._do(lambda c, store: store.add_to_album(c, self._aid(c, album, make=True), ids) if ids else 0)

    def remove(self, album, photo_ids):
        """Takes photos (ids) out of an album (id or name)."""
        ids = [int(p) for p in photo_ids]
        return self._do(lambda c, store: store.remove_from_album(c, self._aid(c, album), ids) if ids else None)


# ------------------------------------------------------------------ smart groups
def ready(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS plugin_group_photos(gid TEXT NOT NULL, photo_id INTEGER NOT NULL,
                    PRIMARY KEY(gid, photo_id))""")


def compute_groups(groups=None):
    """Runs every loaded smart group (on this thread): {group id: [photo ids]}. A group that fails
    switches its plugin off (as any plugin failure)."""
    import plugins
    out = {}
    for g in (groups if groups is not None else plugins.groups()):
        if g.plugin.status != "on":
            continue
        ctx = plugins.Ctx(kind="group", library=Library(g.plugin.id), plugin_dir=g.plugin.folder,
                          data_dir=plugins.plugin_data_dir(g.plugin.id),
                          log=lambda text, _g=g: _log(f"[{_g.plugin.id}] {text}"))
        try:
            res = g.fn(ctx) or []
            ids = []
            for x in res:
                ids.append(int(x["id"]) if isinstance(x, dict) else int(x))
            out[g.id] = sorted(set(ids))
        except Exception as e:
            g.plugin.fail(f"smart group “{g.name}”", e)
    return out


def save_groups(conn, results, keep=()):
    """Stores what compute_groups worked out; groups not in results or keep are dropped."""
    ready(conn)
    keep = set(keep) | set(results)
    for (gid,) in conn.execute("SELECT DISTINCT gid FROM plugin_group_photos").fetchall():
        if gid not in keep:
            conn.execute("DELETE FROM plugin_group_photos WHERE gid=?", (gid,))
    for gid, ids in results.items():
        conn.execute("DELETE FROM plugin_group_photos WHERE gid=?", (gid,))
        conn.executemany("INSERT OR IGNORE INTO plugin_group_photos(gid, photo_id) SELECT ?, ? WHERE EXISTS "
                         "(SELECT 1 FROM photos WHERE id=?)", [(gid, p, p) for p in ids])
    conn.commit()


def group_photo_ids(conn, gid):
    ready(conn)
    return [r[0] for r in conn.execute(f"""SELECT g.photo_id FROM plugin_group_photos g JOIN photos ph ON ph.id=g.photo_id
                                          WHERE g.gid=? AND {HIDDEN} AND ph.error IS NULL""", (gid,))]


def group_counts(conn):
    ready(conn)
    return dict(conn.execute(f"""SELECT g.gid, COUNT(*) FROM plugin_group_photos g JOIN photos ph ON ph.id=g.photo_id
                                 WHERE {HIDDEN} AND ph.error IS NULL GROUP BY g.gid"""))


def refresh_groups(host):
    """Works the plugins' smart groups out again in the background, then stores them and redraws the
    lists (on the window's thread)."""
    import plugins
    gs = plugins.groups()
    if getattr(host, "_plugin_groups_busy", False):
        host._plugin_groups_again = True
        return
    if not gs:
        try:
            save_groups(host.conn, {})
        except Exception:
            pass
        return
    host._plugin_groups_busy = True

    def work():
        try:
            res = compute_groups(gs)
        except Exception as e:
            _log(f"plugin smart groups: {e}")
            res = {}

        def done():
            host._plugin_groups_busy = False
            try:
                save_groups(host.conn, res)
                host.rebuild_tree()
                if any(g.plugin.status == "error" for g in gs) and hasattr(host, "plugins_reloaded"):
                    host.plugins_reloaded()
            except Exception as e:
                _log(f"plugin smart groups: {e}")
            if getattr(host, "_plugin_groups_again", False):
                host._plugin_groups_again = False
                refresh_groups(host)
        on_main_later(done)
    threading.Thread(target=work, daemon=True, name="plugin groups").start()


def on_main_later(fn):
    """fn on the window's thread, without waiting."""
    if _Invoker.obj is None:
        fn()
    else:
        _Invoker.obj.run.emit(fn)
