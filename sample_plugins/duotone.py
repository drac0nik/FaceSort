"""Sample plugin: two edit filters. Copy this file, change PLUGIN and the filters, and you have your own."""

PLUGIN = {
    "id": "sample-duotone",
    "name": "Sample: Duotone and film grain",
    "version": "1.0",
    "author": "FaceSort",
    "description": "Two looks for the photo editor: a two-color duotone, and film grain.",
    "api": 1,
}

import numpy as np

from facesort_plugin import Check, Choice, Slider, edit_filter

# shadow color, highlight color (RGB)
PALETTES = {
    "Blue and gold": ((20, 30, 80), (255, 210, 120)),
    "Teal and orange": ((10, 60, 70), (255, 170, 90)),
    "Purple and pink": ((40, 10, 70), (255, 150, 200)),
    "Sepia": ((40, 25, 10), (250, 230, 190)),
}


@edit_filter("Duotone", description="Maps the picture's light and dark to two colors.",
             params=[Choice("palette", "Colors", list(PALETTES), "Blue and gold"),
                     Slider("strength", "Strength", 0, 100, 100)])
def duotone(rgb, params, ctx):
    dark, light = (np.array(c, np.float32) for c in PALETTES[params["palette"]])
    f = rgb.astype(np.float32)
    lum = (f @ np.array([0.299, 0.587, 0.114], np.float32))[..., None] / 255.0
    toned = dark + (light - dark) * lum
    a = params["strength"] / 100.0
    return f * (1 - a) + toned * a                 # (FaceSort turns a float result back into 0-255)


@edit_filter("Film grain", description="Random grain, like high-speed film.",
             params=[Slider("amount", "Amount", 0, 100, 30),
                     Slider("size", "Grain size", 1, 4, 1.5, step=0.5),
                     Check("mono", "Black & white grain", True)])
def film_grain(rgb, params, ctx):
    h, w = rgb.shape[:2]
    # grain size is in pixels of a 1600 px picture: ctx.scale keeps it the same on the small preview
    size = max(0.5, params["size"] * ctx.scale)
    gh, gw = max(1, int(h / size)), max(1, int(w / size))
    rng = np.random.default_rng(1234)              # (the same grain every time, so the preview matches the save)
    n = rng.normal(size=(gh, gw, 1 if params["mono"] else 3)).astype(np.float32)
    import cv2
    n = cv2.resize(n, (w, h), interpolation=cv2.INTER_LINEAR)
    if n.ndim == 2:
        n = n[..., None]
    return rgb.astype(np.float32) + n * params["amount"] * 0.4
