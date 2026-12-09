"""Sample plugin: two right-click commands that work on photos, a person's photos or a folder's."""

PLUGIN = {
    "id": "sample-file-lists",
    "name": "Sample: File lists",
    "version": "1.0",
    "author": "FaceSort",
    "description": "Copy file paths to the clipboard, or save a list of the files with who's in them.",
    "api": 1,
}

import csv
import datetime
import os

from facesort_plugin import PluginError, action


@action("Copy file paths", on=("photos", "person", "folder"),
        description="Puts the files' full paths on the clipboard, one per line.")
def copy_paths(ctx):
    from PySide6.QtWidgets import QApplication
    QApplication.clipboard().setText("\n".join(ctx.paths))
    ctx.message(f"Copied {len(ctx.paths):,} path{'s' if len(ctx.paths) != 1 else ''}")


@action("Save a list of the files (CSV)", on=("photos", "person", "folder"),
        description="A spreadsheet of the files: name, folder, size, date and who's tagged in each.")
def save_csv(ctx):
    from PySide6.QtWidgets import QFileDialog
    start = os.path.join(os.path.expanduser("~"), "Documents", (ctx.name or "FaceSort photos") + ".csv")
    dest, _ = QFileDialog.getSaveFileName(ctx.window, "Save a list of the files", start, "CSV (*.csv)")
    if not dest:
        return None                                # (cancelled: nothing to say)
    try:
        with open(dest, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["File", "Folder", "Size (KB)", "Modified", "People"])
            for p in ctx.photos:
                try:
                    st = os.stat(p["path"])
                    size, mod = round(st.st_size / 1024), datetime.datetime.fromtimestamp(st.st_mtime)
                except OSError:
                    size, mod = "", ""
                w.writerow([os.path.basename(p["path"]), os.path.dirname(p["path"]), size,
                            mod and mod.strftime("%Y-%m-%d %H:%M"), "; ".join(p["people"])])
    except PermissionError:
        raise PluginError("That file is open in another program - close it and try again.")
    return f"Saved a list of {len(ctx.photos):,} files to:\n{dest}"
