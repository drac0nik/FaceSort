"""Plugin support (1.68): finds the plugins in <data folder>/plugins, loads the ones that are on, and
keeps what they add (edit filters, right-click actions). The API plugins use is facesort_plugin.py;
the guide for writing one is PLUGINS.txt.

A plugin is one .py file, or a folder with plugin.py (and anything else it needs); a PLUGIN = {...}
block at the top of the Python file says what it is. Plugins are ordinary Python with the same
rights as FaceSort, so they load only after the user allowed plugins in Settings, and none load
when Shift is held while FaceSort starts (safe mode). A plugin that fails while loading, filtering
or running an action is switched off for the rest of the session and its error is kept for the
Plugins page."""
import importlib.util
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
import zipfile

import facesort_plugin as api

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
MANIFEST = "plugin.json"

_lock = threading.RLock()
_plugins = {}          # id -> Plugin, every one found (on, off or broken)
generation = 0         # +1 on every (re)load, so the editor knows when to rebuild its section
safe_mode = False


def plugins_dir():
    import store
    d = os.path.join(store.data_dir(), "plugins")
    os.makedirs(d, exist_ok=True)
    return d


def plugin_data_dir(pid):
    import store
    d = os.path.join(store.data_dir(), "plugin_data", pid)
    os.makedirs(d, exist_ok=True)
    return d


def samples_dir():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "sample_plugins")


def guide_path():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "PLUGINS.txt")


def _log(msg):
    try:
        from ui_common import log
        log(msg)
    except Exception:
        pass


class Filter:
    def __init__(self, plugin, key, name, params, description, fn):
        self.plugin, self.key, self.name, self.params, self.description, self.fn = \
            plugin, key, name, params, description, fn
        self.id = f"{plugin.id}:{key}"

    def defaults(self):
        return {c.key: c.default for c in self.params}

    def clean(self, values):
        values = values or {}
        return {c.key: c.clean(values.get(c.key, c.default)) for c in self.params}


class Action:
    def __init__(self, plugin, key, name, on, background, description, fn):
        self.plugin, self.key, self.name, self.on, self.background, self.description, self.fn = \
            plugin, key, name, on, background, description, fn
        self.id = f"{plugin.id}:{key}"


class Group:
    """(1.72) A smart group a plugin works out."""

    def __init__(self, plugin, key, name, description, fn):
        self.plugin, self.key, self.name, self.description, self.fn = plugin, key, name, description, fn
        self.id = f"{plugin.id}:{key}"


class Entry(Group):
    """(1.72) A sidebar entry that runs a plugin's command."""


class Plugin:
    """One plugin folder. status: "off", "on", "error" (failed; .error has why) or "invalid"."""

    def __init__(self, path, main, meta, problem=None):
        self.path = path                       # the .py file, or the plugin's folder
        self.main = main                       # its Python file
        self.folder = path if os.path.isdir(path) else os.path.dirname(path)
        self.single = not os.path.isdir(path)
        self.meta = meta
        self.id = meta.get("id") or os.path.splitext(os.path.basename(path))[0].lower()
        self.name = meta.get("name") or self.id
        self.version = str(meta.get("version", ""))
        self.author = meta.get("author", "")
        self.description = meta.get("description", "")
        perms = meta.get("permissions") or []
        self.permissions = sorted({str(x) for x in perms}) if isinstance(perms, (list, tuple)) else []
        bad = [x for x in self.permissions if x not in api.PERMISSIONS]
        if bad and not problem:
            problem = f"asks for permissions FaceSort doesn't know: {', '.join(bad)} (update FaceSort?)"
        self.status = "invalid" if problem else "off"
        self.error = problem
        self.filters = []
        self.actions = []
        self.groups = []                       # (1.72) smart groups
        self.entries = []                      # (1.72) sidebar entries
        self.module = None

    def has(self, perm):
        return perm in self.permissions

    def _need(self, perm, what):
        if perm not in self.permissions:
            raise api.PluginError(f"it adds {what}, which needs \"{perm}\" in its PLUGIN block's \"permissions\"")

    def add_group(self, key, name, description, fn):
        self._need("smart_groups", "a smart group")
        self.groups.append(Group(self, key, name, description, fn))

    def add_entry(self, key, name, description, fn):
        self._need("sidebar", "a sidebar entry")
        self.entries.append(Entry(self, key, name, description, fn))

    def add_filter(self, key, name, params, description, fn):
        self.filters.append(Filter(self, key, name, params, description, fn))

    def add_action(self, key, name, on, background, description, fn):
        self.actions.append(Action(self, key, name, on, background, description, fn))

    def fail(self, where, exc=None):
        """Switched off for this session; the Plugins page shows why."""
        global generation
        generation += 1                      # (the editor drops its filters next time)
        detail = traceback.format_exc() if exc is not None and sys.exc_info()[0] else (str(exc) if exc else "")
        self.status = "error"
        self.error = f"{where}:\n{detail}".strip()
        _log(f"plugin {self.id} failed ({where}): {exc}")


def read_header(pyfile):
    """The PLUGIN = {...} block at the top of a plugin's Python file, read without running it."""
    import ast
    with open(pyfile, encoding="utf-8-sig") as f:
        tree = ast.parse(f.read(), pyfile)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(tg, ast.Name) and tg.id == "PLUGIN" for tg in node.targets):
            return ast.literal_eval(node.value)
    return None


def _check(meta, base, main):
    if not isinstance(meta, dict):
        return "the PLUGIN block (or plugin.json) should be one {...} with \"id\", \"name\" ..."
    pid = meta.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        return "\"id\" should be lower case letters, digits, - _ or . (like \"my-filters\")"
    if not isinstance(main, str) or os.path.isabs(main) or ".." in main.replace("\\", "/").split("/"):
        return "\"main\" should be a file name inside the plugin's folder"
    if not os.path.isfile(os.path.join(base, main)):
        return f"its Python file {main} isn't there"
    need = meta.get("api", 1)
    if not isinstance(need, int) or need > api.API_VERSION:
        return f"needs plugin API {need}; this FaceSort has {api.API_VERSION} - update FaceSort"
    return None


def read_manifest(path):
    """(meta, main file, problem or None) for a plugin: a single .py file, or a folder with plugin.py
    (or the file plugin.json's "main" names). The PLUGIN block in the Python file describes it;
    a plugin.json in the folder, if there is one, is used instead."""
    if os.path.isfile(path):
        base, main = os.path.dirname(path), os.path.basename(path)
        meta = None
    else:
        base, meta = path, None
        js = os.path.join(path, MANIFEST)
        if os.path.exists(js):
            try:
                with open(js, encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception as e:
                return {}, "", f"{MANIFEST} can't be read: {e}"
        main = meta.get("main", "plugin.py") if isinstance(meta, dict) else "plugin.py"
        if meta is None and not os.path.isfile(os.path.join(path, main)):
            return {}, "", "no plugin.py in the folder"
    full = os.path.join(base, main) if isinstance(main, str) else ""
    if meta is None:
        try:
            meta = read_header(full)
        except SyntaxError as e:
            return {}, full, f"{main} has a mistake on line {e.lineno}: {e.msg}"
        except Exception as e:
            return {}, full, f"{main} can't be read: {e}"
        if meta is None:
            return {}, full, f"{main} has no PLUGIN = {{...}} block at the top"
    problem = _check(meta, base, main)
    return (meta if isinstance(meta, dict) else {}), full, problem


def discover(root=None):
    """Every plugin under root (single .py files and folders), by id; a second one with the same id
    is marked as unusable."""
    root = root or plugins_dir()
    found = {}
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return found
    for n in names:
        path = os.path.join(root, n)
        if n.startswith((".", "_")) or n.endswith(".installing"):
            continue
        if not (os.path.isdir(path) or (os.path.isfile(path) and n.lower().endswith(".py"))):
            continue
        meta, main, problem = read_manifest(path)
        if not meta.get("id"):
            meta = dict(meta, id=os.path.splitext(n)[0].lower())
        p = Plugin(path, main, meta, problem)
        if p.id in found:
            p = Plugin(path, main, meta, f"another plugin ({os.path.basename(found[p.id].path)}) has the id {p.id!r}")
            p.id = f"{p.id}@{n}"
        found[p.id] = p
    return found


def load_one(p):
    """Runs the plugin's file; its decorators register what it adds. False if it failed."""
    main = p.main
    modname = "fsplugin_" + re.sub(r"\W", "_", p.id)
    lib = os.path.join(p.folder, "lib")              # (a folder plugin can bring its own libraries in lib\)
    added = []
    for extra in (() if p.single else (p.folder, lib)):
        if os.path.isdir(extra) and extra not in sys.path:
            sys.path.insert(0, extra)
            added.append(extra)
    p.filters, p.actions, p.groups, p.entries = [], [], [], []
    try:
        spec = importlib.util.spec_from_file_location(modname, main)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[modname] = mod
        api._loading = p
        try:
            spec.loader.exec_module(mod)
        finally:
            api._loading = None
        if not (p.filters or p.actions or p.groups or p.entries):
            raise api.PluginError("it loaded, but added no filters, commands, smart groups or sidebar entries")
    except Exception as e:
        p.filters, p.actions, p.groups, p.entries = [], [], [], []
        sys.modules.pop(modname, None)
        for extra in added:
            try:
                sys.path.remove(extra)
            except ValueError:
                pass
        p.fail("loading", e)
        return False
    p.module = mod
    p.status = "on"
    p.error = None
    return True


def load_all(settings, safe=False, root=None):
    """(Re)loads: finds every plugin and loads those that are on. Returns the plugins by id."""
    global generation, safe_mode
    with _lock:
        safe_mode = bool(safe)
        found = discover(root)
        off = set(settings.get("plugins_off") or [])
        allowed = bool(settings.get("plugins_allowed")) and not safe
        t0 = time.time()
        grants = settings.get("plugins_grants") or {}
        for p in found.values():
            if p.status == "invalid":
                continue
            if allowed and p.id not in off:
                if not set(p.permissions) <= set(grants.get(p.id) or []):
                    p.status = "needs_ok"          # (1.72) asks for permissions you haven't OK'd (yet)
                    continue
                load_one(p)
        _plugins.clear()
        _plugins.update(found)
        generation += 1
        on = [p.id for p in found.values() if p.status == "on"]
        if found:
            _log(f"plugins: {len(found)} found, on: {', '.join(on) or 'none'}"
                 + (" (safe mode)" if safe else "") + f" ({time.time() - t0:.2f}s)")
        return dict(found)


def all_plugins():
    with _lock:
        return list(_plugins.values())


def filters():
    with _lock:
        return [f for p in _plugins.values() if p.status == "on" for f in p.filters]


def filter_by_id(fid):
    with _lock:
        for f in filters():
            if f.id == fid:
                return f
    return None


def groups():
    with _lock:
        return [g for p in _plugins.values() if p.status == "on" for g in p.groups]


def entries():
    with _lock:
        return [e for p in _plugins.values() if p.status == "on" for e in p.entries]


def find(kind, oid):
    """A loaded plugin's group / entry / action by id (None if it's gone)."""
    pool = {"group": groups, "entry": entries}.get(kind)
    if pool is None:
        with _lock:
            pool_list = [a for p in _plugins.values() if p.status == "on" for a in p.actions]
    else:
        pool_list = pool()
    return next((x for x in pool_list if x.id == oid), None)


def actions(where):
    with _lock:
        return [a for p in _plugins.values() if p.status == "on" for a in p.actions if where in a.on]


# ------------------------------------------------------------------ edit filters
class Ctx:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FilterMissing(Exception):
    pass


def apply_filters(rgb, fx, scale=1.0, preview=False):
    """fx: {filter id: {param: value}} in the order they're applied (photoedit's "fx" setting).
    While previewing, a filter that isn't loaded is skipped; when saving it's an error, so a copy
    is never saved without an effect the user saw."""
    import numpy as np
    if not fx:
        return rgb
    out = rgb
    for fid, values in fx.items():
        f = filter_by_id(fid)
        if f is None:
            if preview:
                continue
            raise FilterMissing(f"The plugin filter “{fid}” isn't loaded - turn it back on in "
                                "Settings > Plugins, or switch it off in the editor")
        ctx = Ctx(scale=float(scale), preview=bool(preview), plugin_dir=f.plugin.folder)
        try:
            res = f.fn(out, f.clean(values), ctx)
            if res is None:
                raise api.PluginError("the filter returned nothing")
            res = np.asarray(res)
            if res.ndim != 3 or res.shape[2] != 3 or res.shape[:2] != out.shape[:2]:
                raise api.PluginError(f"the filter returned a {res.shape} picture; it should be {out.shape}")
            if res.dtype != np.uint8:
                res = np.clip(res, 0, 255).astype(np.uint8)
            out = np.ascontiguousarray(res)
        except api.PluginError as e:
            raise api.PluginError(f"{f.name}: {e}") from None
        except Exception as e:
            f.plugin.fail(f"edit filter “{f.name}”", e)
            raise api.PluginError(f"The plugin “{f.plugin.name}” failed and was switched off: {e}") from None
    return out


def _install_hook():
    import photoedit
    photoedit.FX_HOOK = apply_filters


_install_hook()


# ------------------------------------------------------------------ actions
host = None              # (1.72) the main window, for what plugins change (set by the window)


def _grants(plugin):
    """(1.72) ctx.library / ctx.albums for a plugin, when it has those permissions (else None)."""
    import plugin_library
    lib = plugin_library.Library(plugin.id) if plugin.has("read_library") or plugin.has("smart_groups") else None
    alb = plugin_library.Albums(plugin.id, host) if plugin.has("albums") else None
    return lib, alb


def make_action_ctx(a, kind, name, photos, window=None, message=None, files_changed=None,
                    progress=None, cancelled=None):
    library, albums = _grants(a.plugin)
    return Ctx(kind=kind, name=name or "", photos=photos, paths=[p["path"] for p in photos],
               library=library, albums=albums,
               plugin_dir=a.plugin.folder, data_dir=plugin_data_dir(a.plugin.id), window=window,
               message=message or (lambda text: None), log=lambda text, _a=a: _log(f"[{_a.plugin.id}] {text}"),
               files_changed=files_changed or (lambda: None),
               progress=progress or (lambda done, total, text="": None),
               cancelled=cancelled or (lambda: False))


def run_action(a, ctx):
    """Runs an action: (ok, message). A PluginError is the plugin's own message; anything else
    switches the plugin off."""
    try:
        res = a.fn(ctx)
        return True, (str(res) if res else "")
    except api.PluginError as e:
        return False, str(e)
    except Exception as e:
        a.plugin.fail(f"action “{a.name}”", e)
        return False, f"The plugin “{a.plugin.name}” failed and was switched off: {e}"


# ------------------------------------------------------------------ installing
def inspect(path):
    """(meta, top folder inside a zip or "", problem or None) for a plugin .py file or .zip."""
    if path.lower().endswith(".py"):
        meta, _main, problem = read_manifest(path)
        return meta, "", problem
    try:
        with zipfile.ZipFile(path) as z:
            names = [n.replace("\\", "/") for n in z.namelist() if not n.endswith("/")]
            cands = [n for n in names if n.split("/")[-1] in (MANIFEST, "plugin.py")]
            if not cands:
                return {}, "", "there's no plugin.py (or plugin.json) in it"
            best = min(cands, key=lambda n: (n.count("/"), n.endswith("plugin.py")))
            if best.count("/") > 1:
                return {}, "", "its plugin.py is too deep inside the zip"
            top = best[:best.rfind("/") + 1]
            raw = z.read(best).decode("utf-8-sig")
            if best.endswith(MANIFEST):
                meta = json.loads(raw)
            else:
                import ast
                meta = None
                for node in ast.parse(raw).body:
                    if isinstance(node, ast.Assign) and any(isinstance(tg, ast.Name) and tg.id == "PLUGIN"
                                                            for tg in node.targets):
                        meta = ast.literal_eval(node.value)
    except Exception as e:
        return {}, "", f"it can't be read: {e}"
    if not isinstance(meta, dict) or not isinstance(meta.get("id"), str) or not ID_RE.match(meta["id"]):
        return meta if isinstance(meta, dict) else {}, top, "it has no PLUGIN block with a valid \"id\""
    return meta, top, None


inspect_zip = inspect


def install(path, root=None):
    """Installs a plugin .py file (as plugins\\<id>.py) or .zip (unpacked into plugins\\<id>),
    replacing an older copy. Returns where it went."""
    meta, top, problem = inspect(path)
    if problem:
        raise api.PluginError(f"That isn't a FaceSort plugin: {problem}")
    root = root or plugins_dir()
    pid = meta["id"]
    if path.lower().endswith(".py"):
        dest = os.path.join(root, pid + ".py")
        _remove_copies(root, pid)
        shutil.copyfile(path, dest)
        return dest
    dest = os.path.join(root, pid)
    tmp = dest + ".installing"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    real = os.path.realpath(tmp)
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            n = info.filename.replace("\\", "/")
            if not n.startswith(top) or n.endswith("/"):
                continue
            target = os.path.realpath(os.path.join(tmp, n[len(top):]))
            if not target.startswith(real + os.sep):
                shutil.rmtree(tmp, ignore_errors=True)
                raise api.PluginError(f"That zip has a file that would land outside the plugin's folder: {n}")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    _, _, problem = read_manifest(tmp)
    if problem:
        shutil.rmtree(tmp, ignore_errors=True)
        raise api.PluginError(f"That plugin can't be used: {problem}")
    _remove_copies(root, pid)
    os.replace(tmp, dest)
    return dest


install_zip = install


def _remove_copies(root, pid):
    for cand in (os.path.join(root, pid), os.path.join(root, pid + ".py")):
        if os.path.isdir(cand):
            shutil.rmtree(cand)
        elif os.path.isfile(cand):
            os.remove(cand)


def add_samples(root=None):
    """Copies the sample plugins in (never over one that's there). Returns the names copied."""
    root = root or plugins_dir()
    src = samples_dir()
    done = []
    if not os.path.isdir(src):
        return done
    for n in sorted(os.listdir(src)):
        s = os.path.join(src, n)
        if n.startswith(("_", ".")) or not (os.path.isdir(s) or n.endswith(".py")):
            continue
        d = os.path.join(root, n)
        if os.path.exists(d):
            continue
        if os.path.isdir(s):
            shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copyfile(s, d)
        done.append(n)
    return done


def remove(pid, root=None):
    """Deletes a plugin's file or folder (only ever one directly in the plugins folder)."""
    with _lock:
        p = _plugins.get(pid)
    if p is None:
        return False
    root = os.path.realpath(root or plugins_dir())
    path = os.path.realpath(p.path)
    if os.path.dirname(path) != root:
        return False
    if os.path.isdir(path):
        shutil.rmtree(path)
    else:
        os.remove(path)
    return True
