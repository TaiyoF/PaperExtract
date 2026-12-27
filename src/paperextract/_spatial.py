"""Page-local line lookup. Keep PDF order when several neighbors qualify."""

import os
from bisect import bisect_left, bisect_right
from functools import lru_cache
from math import isfinite


@lru_cache(maxsize=1)
def accelerator():
    if os.environ.get("PAPEREXTRACT_DISABLE_NATIVE") == "1":
        return None
    try:
        import paperextract_accel
    except (ImportError, OSError):
        return None
    if getattr(paperextract_accel, "API_VERSION", None) != 2 or not all(
        hasattr(paperextract_accel, name) for name in ("RowIndex", "Columns")
    ):
        return None
    return paperextract_accel


class PythonRowIndex:
    def __init__(self, centers):
        self.centers = centers
        self.order = sorted((i for i, y in enumerate(centers) if isfinite(y)), key=centers.__getitem__)
        self.by_y = [centers[i] for i in self.order]

    def band(self, center, radius, limit=None):
        if not isfinite(center) or not radius > 0:
            return []
        # Include both rounded endpoints, then apply the original strict test.
        start = bisect_left(self.by_y, center - radius)
        end = bisect_right(self.by_y, center + radius, start)
        if limit is not None and end - start > limit:
            return None
        return sorted(i for i in self.order[start:end] if abs(self.centers[i] - center) < radius)


def row_index(rows):
    backend = accelerator()
    index = backend.RowIndex if backend is not None else PythonRowIndex
    return index([(line.y + line.bottom) / 2 for line in rows])
