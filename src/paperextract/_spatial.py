"""Page-local geometry lookups. Keep PDF order when several neighbors qualify."""

import os
from bisect import bisect_left, bisect_right
from functools import lru_cache
from math import isfinite, isnan, nan

API_VERSION = 3


class _ColumnsAdapter:
    """Compatibility adapter applying Python's grid rules to GuideIndex candidates."""

    def __init__(self, index, em):
        self.nearest = index.nearest
        self.em = em

    def assign(self, spans):
        from .grid import _select_columns

        return _select_columns(self.nearest(spans), self.em)


class _NativeAccelerator:
    """Expose native geometry classes alongside a Python rule adapter for Columns."""

    def __init__(self, module):
        self.__file__ = getattr(module, "__file__", None)
        self.API_VERSION = module.API_VERSION
        self.RowIndex = module.RowIndex
        self.GuideIndex = module.GuideIndex

    def Columns(self, guides, em):
        return _ColumnsAdapter(self.GuideIndex(guides), em)


@lru_cache(maxsize=1)
def accelerator():
    if os.environ.get("PAPEREXTRACT_DISABLE_NATIVE") == "1":
        return None
    try:
        import paperextract_accel
    except (ImportError, OSError):
        return None
    if getattr(paperextract_accel, "API_VERSION", None) != API_VERSION or not all(
        hasattr(paperextract_accel, name) for name in ("RowIndex", "GuideIndex")
    ):
        return None
    return _NativeAccelerator(paperextract_accel)


class PythonRowIndex:
    def __init__(self, centers):
        self.order = sorted((i for i, y in enumerate(centers) if isfinite(y)), key=centers.__getitem__)
        self.by_y = [centers[i] for i in self.order]

    def band(self, center, radius, limit=None):
        if not isfinite(center) or not radius > 0:
            return []

        # Subtract first for identical rounding to abs(y - center) < radius.
        # Only points strictly inside the band count towards the limit.
        def delta(y):
            return y - center

        start = bisect_right(self.by_y, -radius, key=delta)
        end = bisect_left(self.by_y, radius, lo=start, key=delta)
        if limit is not None and end - start > limit:
            return None
        return sorted(self.order[start:end])


def guide_distance(left, center, right, guide):
    a, b, c = abs(left - guide[0]), abs(center - guide[1]), abs(right - guide[2])
    return nan if isnan(a) or isnan(b) or isnan(c) else min(a, b, c)


class PythonGuideIndex:
    def __init__(self, guides):
        self.guides = tuple((float(a), float(b), float(c)) for a, b, c in guides)

    def nearest(self, spans):
        return [self._nearest(float(left), float(right)) for left, right in spans]

    def _nearest(self, left, right):
        center = (left + right) / 2
        rank = []
        for index, guide in enumerate(self.guides):
            distance = guide_distance(left, center, right, guide)
            if isnan(distance):
                return None
            rank.append((distance, index))
        if not rank:
            return None
        rank.sort()
        best, index = rank[0]
        return index, best, rank[1][0] if len(rank) > 1 else None


def row_index(rows):
    backend = accelerator()
    index = backend.RowIndex if backend is not None else PythonRowIndex
    return index([(line.y + line.bottom) / 2 for line in rows])


def guide_index(guides):
    backend = accelerator()
    index = backend.GuideIndex if backend is not None else PythonGuideIndex
    return index(guides)
