"""Share one layout inference between the Markdown and ruled-table readers.

PyMuPDF 2.3 infers a layout in both readers. The public Markdown boxes
are rounded, so reusing them would move cell boundaries. Only the full
precision result from the same page and rendering settings is suitable.
"""

from contextlib import ExitStack, contextmanager
from math import isfinite

import pymupdf as pdf

_SUPPORTED = {"2.3"}


def _boxes(raw):
    boxes = []
    for group in raw:
        box = tuple(float(v) for v in group["group_bbox"])
        name = group["class_name"]
        if len(box) != 4 or not all(map(isfinite, box)) or not isinstance(name, str):
            raise ValueError("unexpected layout format")
        boxes.append((*box, name))
    return boxes


class PageLayout:
    """An observation belongs to exactly one pass over one private document."""

    def __init__(self, doc, number):
        self.doc = doc
        self.number = number
        self.calls = 0
        self.boxes = None
        self.aa = None

    @contextmanager
    def observe(self):
        doc = self.doc
        if pdf.__version__ not in _SUPPORTED or "load_page" in vars(doc):
            yield
            return
        load = doc.load_page
        # Only touch instances we opened in extract(). Restore all methods
        # even if the Markdown converter raises or loads the page twice.
        with ExitStack() as cleanup:

            def load_page(*args, **kwargs):
                page = load(*args, **kwargs)
                if page.number != self.number or "get_layout" in vars(page):
                    return page
                infer = page.get_layout

                def record(**options):
                    self.calls += 1
                    # find_tables switches to small glyph heights. That can change
                    # the inference unless quad corrections are already disabled.
                    stable = pdf.TOOLS.unset_quad_corrections() and not page.rotation
                    aa = pdf.TOOLS.show_aa_level()
                    result = infer(**options)
                    if stable and options == {"return_raw": True}:
                        try:
                            self.boxes = _boxes(page.layout_information)
                            self.aa = aa
                        except (KeyError, TypeError, ValueError, OverflowError):
                            self.boxes = None
                    return result

                page.get_layout = record
                cleanup.callback(vars(page).pop, "get_layout", None)
                return page

            doc.load_page = load_page
            cleanup.callback(vars(doc).pop, "load_page", None)
            yield

    @contextmanager
    def for_tables(self, page):
        if (
            self.calls != 1
            or self.boxes is None
            or page.parent is not self.doc
            or page.number != self.number
            or page.rotation
            or self.aa != pdf.TOOLS.show_aa_level()
            or "get_layout" in vars(page)
        ):
            yield
            return

        infer = page.get_layout

        def reuse(**options):
            # The first argument-free call is the only one we can replace.
            vars(page).pop("get_layout", None)
            if options:
                return infer(**options)
            page.layout_information = self.boxes

        page.get_layout = reuse
        try:
            yield
        finally:
            vars(page).pop("get_layout", None)
