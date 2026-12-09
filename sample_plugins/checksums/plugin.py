"""Sample plugin in a folder (a plugin that needs more than one file can be a folder like this).
A long job: runs in the background with a progress window and a Cancel button."""

PLUGIN = {
    "id": "sample-checksums",
    "name": "Sample: Checksums",
    "version": "1.0",
    "author": "FaceSort",
    "description": "Makes a SHA-256 checksum list of files, to check later that backups are complete and unchanged.",
    "api": 1,
}

import datetime
import hashlib
import os

from checksums_util import safe_name     # (a folder plugin can import its own files - give them unique names)

from facesort_plugin import action


@action("Make checksums (SHA-256)", on=("photos", "person", "folder"), background=True,
        description="Saves a .sha256 list in the plugin's data folder.")
def checksums(ctx):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M")
    out = os.path.join(ctx.data_dir, f"{safe_name(ctx.name or 'photos')} {stamp}.sha256")
    total, done, missing = len(ctx.paths), 0, 0
    with open(out, "w", encoding="utf-8") as f:
        for i, path in enumerate(ctx.paths):
            if ctx.cancelled():
                return f"Stopped after {done:,} files. The list so far:\n{out}"
            ctx.progress(i, total, f"Checking {os.path.basename(path)}")
            h = hashlib.sha256()
            try:
                with open(path, "rb") as src:
                    for block in iter(lambda: src.read(1 << 20), b""):
                        h.update(block)
            except OSError:
                missing += 1
                continue
            f.write(f"{h.hexdigest()} *{path}\n")
            done += 1
    ctx.log(f"checksums: {done} files -> {out}")
    return (f"Checksums for {done:,} files saved to:\n{out}"
            + (f"\n\n{missing:,} couldn't be read." if missing else ""))
