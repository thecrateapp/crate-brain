"""How albums are ordered by first date, in SQLite.

The catalog builder indexes these terms and the service sorts by them; they must
stay the same text for SQLite to use the index.
"""
from __future__ import annotations

# As with editions, a partial date counts as the end of its period ("1971" after
# "1971-08-20"); undated albums go last, and the identifier keeps ties stable.
ALBUM_ORDER = ("first_date IS NULL, "
               "CASE length(first_date) WHEN 4 THEN first_date || '-99-99' "
               "WHEN 7 THEN first_date || '-99' ELSE first_date END, "
               "rg_mbid")
