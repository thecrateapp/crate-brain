"""File names of published catalogues, shared by the builder and the server."""
from __future__ import annotations

import re

CURRENT = "catalog.sqlite"
# The unsuffixed name is the first publication of its version; later ones count from 2.
SUFFIX = r"(?:-([2-9]|[1-9]\d+))?\.sqlite"
# Only dated versions can be ordered, so only they are ever deleted.
DATED = re.compile(r"catalog-(\d{4}-\d{2}-\d{2})" + SUFFIX)
