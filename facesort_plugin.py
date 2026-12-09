"""What a FaceSort plugin imports (1.68). See PLUGINS.txt for the whole guide.

    from facesort_plugin import edit_filter, action, Slider, Check, Choice

    @edit_filter("Warm glow", params=[Slider("amount", "Amount", 0, 100, 40)])
    def warm_glow(rgb, params, ctx):
        ...                     # rgb: numpy uint8 array, height x width x 3 (RGB). Return one like it.

    @action("Copy the file names", on=("photos", "person", "folder"))
    def copy_names(ctx):
        ...                     # ctx.paths: the files right-clicked (or the person's / folder's files)

API_VERSION is raised only when something a plugin relies on changes in a way that breaks it;
additions keep the number."""

API_VERSION = 1

# filled while a plugin's file runs (by plugins.load_one), so the decorators know whose it is
_loading = None


class PluginError(Exception):
    """Raise it to show the user a plain message instead of a traceback ("Pick at least two photos")."""


# ------------------------------------------------------------------ controls for an edit filter
class Slider:
    """A slider. The filter gets a number (an int unless step < 1)."""
    kind = "slider"

    def __init__(self, key, label, min=0, max=100, default=0, step=1):
        if not (min <= default <= max):
            raise ValueError(f"Slider {key!r}: default {default} isn't between {min} and {max}")
        self.key, self.label, self.min, self.max, self.default, self.step = key, label, min, max, default, step

    def clean(self, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return self.default
        v = min(self.max, max(self.min, v))
        return int(round(v)) if self.step >= 1 else round(v / self.step) * self.step


class Check:
    """A tick box. The filter gets True or False."""
    kind = "check"

    def __init__(self, key, label, default=False):
        self.key, self.label, self.default = key, label, bool(default)

    def clean(self, v):
        return bool(v)


class Choice:
    """A drop-down list. The filter gets the chosen option (one of the strings in options)."""
    kind = "choice"

    def __init__(self, key, label, options, default=None):
        options = [str(o) for o in options]
        if not options:
            raise ValueError(f"Choice {key!r} needs at least one option")
        self.key, self.label, self.options = key, label, options
        self.default = default if default in options else options[0]

    def clean(self, v):
        return v if v in self.options else self.default


# ------------------------------------------------------------------ what a plugin adds
def _owner():
    if _loading is None:
        raise RuntimeError("facesort_plugin decorators only work while FaceSort loads the plugin")
    return _loading


def edit_filter(name, params=(), description=""):
    """Adds a filter to the photo editor's "Plugin filters" section.

    The function is called as fn(rgb, params, ctx):
      rgb     numpy uint8 array, height x width x 3, RGB - the photo after light and color, before
              sharpening. Don't change it in place; return a new array of the SAME height and width.
      params  {key: value} for the controls in params=
      ctx     .scale (1.0 for a picture 1600 px on its long side; the preview is smaller, so multiply
              any radius or size in pixels by it), .preview (True while the user is adjusting),
              .plugin_dir (the plugin's own folder)
    It runs on a background thread: no windows, no Qt, nothing slow on the preview."""
    def wrap(fn):
        p = _owner()
        keys = [c.key for c in params]
        if len(set(keys)) != len(keys):
            raise ValueError(f"edit_filter {name!r}: two controls share a key")
        p.add_filter(fn.__name__, name, list(params), description, fn)
        return fn
    return wrap


def action(name, on=("photos",), background=False, description=""):
    """Adds a command to the right-click menu, under Plugins.

    on: where it appears - any of "photos" (the selected photos), "person" (a person in the
    sidebar: all their photos) and "folder" (a folder in the sidebar: its photos).

    The function is called as fn(ctx):
      ctx.kind          "photos", "person" or "folder"
      ctx.name          the person's or folder's name ("" for a selection)
      ctx.paths         the files, in gallery order
      ctx.photos        [{"id": .., "path": .., "people": [names tagged on it]}, ...]
      ctx.plugin_dir    the plugin's own folder;  ctx.data_dir: a folder for its settings / output
      ctx.window        the FaceSort window, as a parent for dialogs (None when background=True)
      ctx.message(text) shows text in the status bar;  ctx.log(text) writes it to FaceSort's log
      ctx.files_changed()  call after changing, moving or adding files: FaceSort checks them again
    background=True: runs on a background thread with a progress window, for long jobs. Then call
      ctx.progress(done, total, text) now and then and stop when ctx.cancelled() is True. No Qt
      windows on that thread; ctx.message, ctx.log and ctx.files_changed are safe to call.
    Return a string to show it to the user when the action is done."""
    on = (on,) if isinstance(on, str) else tuple(on)
    bad = set(on) - {"photos", "person", "folder"}
    if bad:
        raise ValueError(f"action {name!r}: on= can't include {sorted(bad)}")

    def wrap(fn):
        _owner().add_action(fn.__name__, name, on, bool(background), description, fn)
        return fn
    return wrap
