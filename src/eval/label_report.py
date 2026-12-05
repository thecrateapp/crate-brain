"""Review report for the featured labels against a snapshot and its canonical tables.

For every registry entry, reviewed or not, it lists the names MusicBrainz gives its
IDs, its release groups by role, what the library holds of them, other labels with
editions under the same name and the artist tags the entry would capture once marked.
The snapshot is only read; the memberships are computed in a temporary directory.
"""
from __future__ import annotations

import argparse
import os
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Iterator, Sequence

import duckdb
import pyarrow as pa

from src.eval.scene_report import write_atomic
from src.merge.evidence import MEMORY_LIMIT, THREADS, _register, genre_vocabulary
from src.merge.featured_labels import DEFAULT_PATH, FeaturedLabel, load
from src.merge.labels import LabelIndex, core
from src.merge.memberships import write_discography
from src.merge.taxonomy import Taxonomy, _tokens

TOP_ARTISTS = 5
EXAMPLE_TAGS = 8
MAX_HOMONYMS = 10
BATCH = 50_000
ROLES = ("original", "reissue", "undated")
MISSING = "⚠ no está en el volcado"


@dataclass
class Entry:
    """What the dumps and the library say about one registry entry."""

    names: dict[str, str] = field(default_factory=dict)
    discs: dict[str, int] = field(default_factory=dict)
    # (albums, tracks) of the library by role.
    library: dict[str, tuple[int, int]] = field(default_factory=dict)
    artists: list[tuple[str, int]] = field(default_factory=list)
    # (name, MBID, editions) of other labels called alike.
    homonyms: list[tuple[str, str, int]] = field(default_factory=list)
    # (tag, artists) the entry would capture.
    tags: list[tuple[str, int]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(self.discs.values())


def _stream(db: duckdb.DuckDBPyConnection, sql: str) -> Iterator[tuple]:
    cursor = db.execute(sql)
    while rows := cursor.fetchmany(BATCH):
        yield from rows


def _register_mbids(db: duckdb.DuckDBPyConnection, name: str, mbids: Sequence[str]) -> None:
    db.register(name, pa.table({"mbid": pa.array(sorted(set(mbids)), pa.string())}))


def _memberships(db: duckdb.DuckDBPyConnection, canonical: Path,
                 found: dict[str, Entry]) -> None:
    """Discs by role, and what the library holds of the original and reissued ones."""
    for slug, role, count in db.execute(
            "SELECT slug, role, count(*) FROM relations GROUP BY ALL").fetchall():
        found[slug].discs[role] = count
    tracks = canonical / "tracks.parquet"
    if tracks.exists():
        db.read_parquet(str(tracks)).create_view("tracks")
        db.execute("""
          CREATE TABLE library AS
            SELECT rg_mbid, count(*) AS tracks FROM (
              SELECT json_extract_string(profile_json, '$.release_group_mbid') AS rg_mbid
              FROM tracks)
            WHERE rg_mbid IS NOT NULL GROUP BY rg_mbid""")
    else:
        db.execute("CREATE TABLE library(rg_mbid VARCHAR, tracks BIGINT)")
    db.execute("""
      CREATE TABLE held AS
        SELECT r.slug, r.role, r.artist_mbid, l.tracks
        FROM relations r JOIN library l USING (rg_mbid)
        WHERE r.role IN ('original', 'reissue')""")
    for slug, role, albums, count in db.execute(
            "SELECT slug, role, count(*), sum(tracks) FROM held GROUP BY ALL").fetchall():
        found[slug].library[role] = (albums, int(count))
    top = db.execute(f"""
      SELECT slug, artist_mbid, sum(tracks) AS tracks FROM held GROUP BY slug, artist_mbid
      QUALIFY row_number() OVER (PARTITION BY slug ORDER BY sum(tracks) DESC, artist_mbid)
              <= {TOP_ARTISTS}
      ORDER BY slug, tracks DESC, artist_mbid""").fetchall()
    _register_mbids(db, "top_artists", [mbid for _, mbid, _ in top])
    names = dict(db.execute("""
      SELECT mbid, min(name) FROM mb_artist__artists
      WHERE mbid IN (SELECT mbid FROM top_artists) GROUP BY mbid""").fetchall())
    for slug, mbid, count in top:
        found[slug].artists.append((names.get(mbid) or mbid, int(count)))


def _label_names(db: duckdb.DuckDBPyConnection, labels: Sequence[FeaturedLabel],
                 found: dict[str, Entry]) -> None:
    """The names of each entry's IDs, and the other labels called like the entry."""
    _register_mbids(db, "entry_ids", [mbid for label in labels for mbid in label.mbids])
    names = dict(db.execute("""
      SELECT mbid, min(name) FROM mb_label__labels
      WHERE mbid IN (SELECT mbid FROM entry_ids) GROUP BY mbid""").fetchall())
    wanted: dict[tuple[str, ...], list[FeaturedLabel]] = defaultdict(list)
    for label in labels:
        found[label.slug].names = {mbid: names.get(mbid) or MISSING for mbid in label.mbids}
        for key in {core(_tokens(spelling)) for spelling in (label.facet, *label.aliases)}:
            if key:
                wanted[key].append(label)
    alike: dict[str, tuple[str, list[FeaturedLabel]]] = {}
    for mbid, name in _stream(db, "SELECT mbid, name FROM mb_label__labels "
                                  "WHERE name IS NOT NULL"):
        if entries := wanted.get(core(_tokens(name))):
            alike[mbid] = (name, entries)
    _register_mbids(db, "alike", list(alike))
    for mbid, editions in db.execute("""
          SELECT label_mbid, count(DISTINCT release_mbid) AS editions FROM mb_release__labels
          WHERE label_mbid IN (SELECT mbid FROM alike)
          GROUP BY label_mbid ORDER BY editions DESC, label_mbid""").fetchall():
        name, entries = alike[mbid]
        for label in entries:
            if mbid not in label.mbids:
                found[label.slug].homonyms.append((name, mbid, editions))


def _captured_tags(db: duckdb.DuckDBPyConnection, snapshot: Path,
                   labels: Sequence[FeaturedLabel], found: dict[str, Entry]) -> None:
    """The MusicBrainz artist tags that would name each entry if all were reviewed."""
    marked = [replace(label, reviewed=True) for label in labels]
    index = LabelIndex(marked, _tokens)
    taxonomy = Taxonomy(genre_vocabulary(snapshot), labels=marked)
    slugs = {label.facet: label.slug for label in labels}
    for tag, artists in _stream(db, """
          SELECT tag, count(DISTINCT mbid) AS artists FROM mb_artist__tags
          WHERE votes > 0 AND tag IS NOT NULL GROUP BY tag"""):
        # The index alone is cheap; only the tags it matches are fully analysed.
        if index.match(_tokens(tag)):
            for name in taxonomy.analyze(tag).labels:
                if name in slugs:
                    found[slugs[name]].tags.append((tag, artists))
    for entry in found.values():
        entry.tags.sort(key=lambda item: (-item[1], item[0]))
        del entry.tags[EXAMPLE_TAGS:]


def collect(snapshot: Path, labels: Sequence[FeaturedLabel],
            today: date) -> dict[str, Entry]:
    """The facts of every entry, by slug."""
    canonical = snapshot / "canonical"
    albums = canonical / "albums.parquet"
    if not albums.exists():
        raise SystemExit(f"{albums} is missing: build the canonical tables of the snapshot first")
    found = {label.slug: Entry() for label in labels}
    with tempfile.TemporaryDirectory(prefix="label-report-") as work:
        write_discography(snapshot, albums, labels, Path(work), today, release_years=False)
        db = duckdb.connect(str(Path(work) / "report.duckdb"), config={
            "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
            "temp_directory": str(Path(work) / "spill")})
        try:
            _register(db, snapshot)
            db.read_parquet(str(Path(work) / "album_labels.parquet")).create_view("relations")
            _memberships(db, canonical, found)
            _label_names(db, labels, found)
            _captured_tags(db, snapshot, labels, found)
        finally:
            db.close()
    return found


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _held(entry: Entry, role: str) -> str:
    albums, tracks = entry.library.get(role, (0, 0))
    return f"{_count(albums, 'álbum', 'álbumes')} ({_count(tracks, 'track', 'tracks')})"


def _warnings(entry: Entry) -> int:
    return sum(name == MISSING for name in entry.names.values()) + len(entry.homonyms)


def _summary(labels: Sequence[FeaturedLabel], found: dict[str, Entry]) -> list[str]:
    lines = ["## Resumen", "",
             "| Sello | Revisada | Original | Reedición | Sin fecha | Biblioteca: original | "
             "Biblioteca: reedición | Avisos |",
             "|---|---|---:|---:|---:|---|---|---:|"]
    for label in labels:
        entry = found[label.slug]
        discs = " | ".join(str(entry.discs.get(role, 0)) for role in ROLES)
        lines.append(f"| {label.facet} | {'sí' if label.reviewed else 'no'} | {discs} | "
                     f"{_held(entry, 'original')} | {_held(entry, 'reissue')} | "
                     f"{_warnings(entry)} |")
    return lines


def _section(label: FeaturedLabel, entry: Entry) -> list[str]:
    artists = ", ".join(f"{name} ({_count(count, 'track', 'tracks')})"
                        for name, count in entry.artists)
    homonyms = ", ".join(f"{name} `{mbid}` ({_count(editions, 'edición', 'ediciones')})"
                         for name, mbid, editions in entry.homonyms[:MAX_HOMONYMS])
    if len(entry.homonyms) > MAX_HOMONYMS:
        homonyms += f" y {len(entry.homonyms) - MAX_HOMONYMS} más"
    tags = ", ".join(f"`{tag}` ({_count(count, 'artista', 'artistas')})"
                     for tag, count in entry.tags)
    return [
        f"## {label.facet}", "",
        f"- Revisada: {'sí' if label.reviewed else 'no'}; en tags: {label.tag_match}",
        "- MusicBrainz:",
        *(f"  - `{mbid}`: {name}" for mbid, name in entry.names.items()),
        f"- Discos: original {entry.discs.get('original', 0)}, reedición "
        f"{entry.discs.get('reissue', 0)}, sin fecha {entry.discs.get('undated', 0)}",
        f"- Biblioteca: original {_held(entry, 'original')}, reedición {_held(entry, 'reissue')}",
        f"- Artistas con más en la biblioteca: {artists or '—'}",
        f"- Otros sellos con el mismo nombre y ediciones: {homonyms or '—'}",
        f"- Tags de artista que capturaría: {tags or '—'}",
    ]


def report(snapshot: Path, labels: Sequence[FeaturedLabel], today: date) -> str:
    snapshot = Path(snapshot)
    found = collect(snapshot, labels, today)
    reviewed = sum(label.reviewed for label in labels)
    lines = [
        "# Sellos destacados: informe de revisión", "",
        f"Generado el {today.isoformat()} desde el snapshot `{snapshot}`: {len(labels)} "
        f"entradas, {reviewed} revisadas. Se calculan todas, revisadas o no.", "",
        *_summary(labels, found),
    ]
    for label in labels:
        lines += ["", *_section(label, found[label.slug])]
    empty = [f"- {label.facet}" for label in labels if not found[label.slug].total]
    lines += ["", "## Entradas sin discos", "", *(empty or ["Ninguna."]), ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-dir", type=Path, required=True,
                        help="snapshot with its canonical tables")
    parser.add_argument("--out", type=Path, required=True, help="Markdown report to write")
    parser.add_argument("--labels", type=Path, default=DEFAULT_PATH, help="label registry")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing report")
    args = parser.parse_args()
    if args.out.exists() and not args.overwrite:
        parser.error(f"{args.out} exists; pass --overwrite to replace it")
    write_atomic(args.out, report(args.snapshot_dir, load(args.labels), date.today()))
    print(f"wrote {os.fspath(args.out)}")


if __name__ == "__main__":
    main()
