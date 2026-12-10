"""Sample plugin (plugin API 2): reads the library, makes albums, adds smart groups and a sidebar entry.
Each of those needs a permission, listed in PLUGIN below - you OK them in Settings > Plugins."""

PLUGIN = {
    "id": "sample-library-tools",
    "name": "Sample: Library tools",
    "version": "1.0",
    "author": "FaceSort",
    "description": "Smart groups for crowded photos and big files, an album maker, look-alike finder and a "
                   "library summary.",
    "api": 2,
    "permissions": ["read_library", "albums", "smart_groups", "sidebar"],
}

from collections import Counter

import numpy as np

from facesort_plugin import PluginError, action, sidebar_entry, smart_group


@smart_group("Crowded photos (5+ faces)", description="Photos with five faces or more.")
def crowded(ctx):
    per_photo = Counter(f["photo_id"] for f in ctx.library.faces())
    return [pid for pid, n in per_photo.items() if n >= 5]


@smart_group("Big files (20 MB+)", description="Photos and videos of 20 MB or more.")
def big_files(ctx):
    return [p["id"] for p in ctx.library.photos() if (p["size"] or 0) >= 20 * 1024 * 1024]


@action("Make an album from these…", on=("photos", "person", "folder"),
        description="Puts these photos in an album (a new one, or one you have).")
def make_album(ctx):
    from PySide6.QtWidgets import QInputDialog
    names = [a["name"] for a in ctx.albums.list()]
    name, ok = QInputDialog.getItem(ctx.window, "Make an album", "Album (pick one or type a new name):",
                                    names or [ctx.name or "New album"], 0, True)
    if not ok or not name.strip():
        return None
    n = ctx.albums.add(name.strip(), [p["id"] for p in ctx.photos])
    return f"Added {n:,} photo{'s' if n != 1 else ''} to “{name.strip()}”."


@action("Find unnamed look-alikes", on=("person",), background=True,
        description="Compares this person's confirmed faces with every face nobody is confirmed on, and puts "
                    "the closest photos in an album to look through.")
def look_alikes(ctx):
    lib = ctx.library
    mine = lib.fingerprints(ctx.name)
    if len(mine) < 2:
        raise PluginError("Confirm at least two of their faces first.")
    others = lib.faces(confirmed=False, fingerprints=True)
    if not others:
        return "There are no unnamed faces to compare."
    ctx.progress(0, len(others), "Comparing faces…")
    E = np.stack([f["fingerprint"] for f in others])
    # likeness to them: the mean of the 3 best matches with their faces (as FaceSort itself does)
    S = E @ mine.T
    k = min(3, S.shape[1])
    score = np.sort(S, axis=1)[:, -k:].mean(axis=1)
    if ctx.cancelled():
        return None
    # "close": as alike as their own faces are to each other, at least
    own = mine @ mine.T
    line = float(np.percentile(own[np.triu_indices(len(mine), 1)], 10)) if len(mine) > 2 else 0.3
    hits = sorted({others[i]["photo_id"] for i in np.nonzero(score >= line * 0.9)[0]})
    ctx.progress(len(others), len(others), "")
    if not hits:
        return f"No unnamed face is close to {ctx.name}."
    album = f"Look-alikes of {ctx.name}"
    ctx.albums.add(album, hits)
    return f"Put {len(hits):,} photo{'s' if len(hits) != 1 else ''} in the album “{album}” to look through."


@sidebar_entry("Library summary", description="How many people, photos and faces there are.")
def summary(ctx):
    lib = ctx.library
    people = lib.people()
    faces = lib.faces()
    named = sum(1 for f in faces if f["confirmed"])
    top = sorted(people, key=lambda p: -p["photos"])[:5]
    lines = [f"{len(people):,} people · {len(lib.photos()):,} photos · {len(faces):,} faces ({named:,} confirmed)",
             f"{len(lib.albums()):,} albums · {len(lib.folders()):,} folders", ""]
    if top:
        lines.append("Most photos: " + ", ".join(f"{p['name']} ({p['photos']:,})" for p in top))
    return "\n".join(lines)
