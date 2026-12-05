"""T-009-112: a box smaller than one thumbnail pixel is still drawn (FR-009-64).

Found on the real dataset on 2026-12-01: the person class has boxes of a few pixels at 1280 x 720, so at the scale 0.25
of the 320 x 180 thumbnail a box rounds to a width of zero and the first sheet build stopped with `x1 must be greater
than or equal to x0`. Expected: the outline is at least one pixel in each direction, inside the thumbnail, in the class
colour.
"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image
from pitstudio_pipeline.perception import gallery


@pytest.mark.req("FR-009-64")
@pytest.mark.parametrize(
    "box", [[40.0, 20.0, 2.0, 3.0], [41.0, 21.0, 1.0, 1.0], [0.0, 0.0, 1.0, 1.0], [316.0, 176.0, 4.0, 4.0]]
)
def test_a_box_below_one_thumbnail_pixel_is_drawn_as_one_pixel(box: list[float]) -> None:
    image = Image.fromarray(np.full((18, 32, 3), (60, 60, 60), dtype=np.uint8))
    ann = [{"category_id": 4, "bbox": box, "segmentation": []}]
    out = np.asarray(gallery.draw_annotations(image, ann, scale=0.1))  # a 320 x 180 frame shown at 32 x 18
    drawn = np.argwhere((out != 60).any(axis=2))
    assert len(drawn) >= 1
    colour = np.array(gallery.CLASS_COLOURS["person"])
    assert all(tuple(out[r, c]) == tuple(colour) for r, c in drawn)
