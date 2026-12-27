"""Independent local PDF extraction. Importing the reader does not load layout models."""

__version__ = "0.4.0"
READING_API = 1

from . import formulas, reading
from .document import Document, Page
from .engine import extract

__all__ = ["Document", "Page", "extract", "formulas", "reading"]
