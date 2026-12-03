"""Review report for the scene dictionary against a published catalog.

For every definition, reviewed or not, it lists the catalog groups that meet the
rule: origin, genres and active decades from the catalog; artist type and debut
year from a snapshot, computed with the same rules as the era facet. It also
flags places and genres the catalog never publishes and scene terms that are
genres today. The catalog and the snapshot are only read.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Iterable, Sequence

import duckdb
import pyarrow as pa

from src.etl.snapshot import part_paths, read_manifest
from src.merge.evidence import ArtistEvidence, ReleaseGroup
from src.merge.facets import debut_of
from src.merge.scenes import DEFAULT_PATH, SceneDefinition, applies, by_country, key, load

EXAMPLES = 10
TAIL = 5
MAX_OTHER_GENRES = 3
GROUP = "Group"


@dataclass(frozen=True)
class Candidate:
    """A catalog artist whose origin, genres and decades meet at least one definition."""
    mbid: str
    name: str
    rg_count: int
    library: bool
    city: str | None
    decades: tuple[str, ...]
    genres: tuple[str, ...]
    scenes: tuple[str, ...]


@dataclass(frozen=True)
class Facts:
    artist_type: str | None
    debut: int | None


@dataclass(frozen=True)
class Match:
    name: str
    rg_count: int
    library: bool
    city: str | None
    debut: int | None
    decades: tuple[str, ...]
    matched: tuple[str, ...]
    others: tuple[str, ...]


@dataclass
class Tally:
    groups: list[Match] = field(default_factory=list)
    library: int = 0
    # Groups that meet place, sound and decades but debuted after the last year.
    late: int = 0
    # Artists of another type, or missing from the snapshot, that would otherwise match.
    not_groups: int = 0

    def ranked(self) -> list[Match]:
        return sorted(self.groups, key=lambda match: (-match.rg_count, match.name))

    def top(self) -> list[Match]:
        return self.ranked()[:EXAMPLES]

    def tail(self) -> list[Match]:
        """Up to ``TAIL`` evenly spaced matches after the top ones, ending with the last."""
        rest = self.ranked()[EXAMPLES:]
        if len(rest) <= TAIL:
            return rest
        step = len(rest) / TAIL
        return [rest[min(len(rest) - 1, round((n + 1) * step) - 1)] for n in range(TAIL)]


@dataclass
class Found:
    tallies: dict[str, Tally]
    # Comparison keys of what the catalog publishes, with artist counts for genres.
    genres: Counter[str]
    countries: set[str]
    places: set[tuple[str, str]]


@dataclass
class Scan:
    candidates: list[Candidate]
    genres: Counter[str]
    countries: set[str]
    places: set[tuple[str, str]]


def candidates(rows: Iterable[tuple[str, str, int | None, int | None, str]],
               definitions: Sequence[SceneDefinition]) -> Scan:
    """Catalog artists that meet a definition before type and debut are known.

    ``rows`` are (mbid, name, rg_count, local_priority, profile_json).
    """
    index = by_country(definitions)
    result = Scan([], Counter(), set(), set())
    for mbid, name, rg_count, local, profile_json in rows:
        profile = json.loads(profile_json)
        origin, genres = profile["origin"], tuple(profile["genres"])
        decades = tuple(profile["era"]["active_decades"])
        result.genres.update(key(genre) for genre in genres)
        country, city = origin["country"], origin["city"]
        if not country:
            continue
        result.countries.add(key(country))
        if city:
            result.places.add((key(country), key(city)))
        scenes = tuple(definition.name for definition in index.get(key(country), ())
                       if applies(definition, city=city, country=country, genres=genres,
                                  decades=decades))
        if scenes:
            result.candidates.append(Candidate(mbid, name, rg_count or 0, bool(local), city,
                                               decades, genres, scenes))
    return result


def _completed(root: Path, source: str) -> bool:
    manifest = read_manifest(root, source)
    return bool(manifest and manifest["completed"])


def _parquet(root: Path, source: str, table: str) -> str:
    paths = [str(path) for path in part_paths(root, source, table)]
    if not paths:
        raise SystemExit(f"{source}.{table} has no parts under {root}")
    return f"read_parquet({paths!r})"


def snapshot_facts(root: Path, mbids: Iterable[str], today: date) -> dict[str, Facts]:
    """Type and debut year of the given artists, from mb_artist and release groups.

    Reads only mb_artist, mb_release_group and (if complete) mb_release; a release
    group counts as in the era facet. Artists absent from mb_artist are left out.
    """
    for source in ("mb_artist", "mb_release_group"):
        if not _completed(root, source):
            raise SystemExit(f"{source} is missing or incomplete under {root}")
    db = duckdb.connect()
    try:
        db.execute("SET memory_limit='1GB'; SET threads=2")
        db.register("wanted", pa.table({"mbid": pa.array(sorted(set(mbids)), pa.string())}))
        artists = db.execute(f"""
          SELECT mbid, type, begin_date, end_date, ended
          FROM {_parquet(root, 'mb_artist', 'artists')} WHERE mbid IN (SELECT mbid FROM wanted)
        """).fetchall()
        db.execute(f"""
          CREATE TABLE groups AS
          SELECT c.artist_mbid AS mbid, g.rg_mbid, g.primary_type, g.secondary_types,
                 g.first_release_date
          FROM {_parquet(root, 'mb_release_group', 'credits')} c
          JOIN {_parquet(root, 'mb_release_group', 'release_groups')} g USING (rg_mbid)
          WHERE c.artist_mbid IN (SELECT mbid FROM wanted)""")
        if _completed(root, "mb_release"):
            official = f"""g.rg_mbid IN (
              SELECT rg_mbid FROM {_parquet(root, 'mb_release', 'releases')}
              WHERE status = 'Official' AND rg_mbid IN (SELECT rg_mbid FROM groups))"""
        else:
            official = "NULL::BOOLEAN"
        releases: dict[str, list[ReleaseGroup]] = {}
        for mbid, primary, secondary, first, is_official in db.execute(f"""
              SELECT mbid, primary_type, secondary_types, first_release_date, {official}
              FROM groups g""").fetchall():
            releases.setdefault(mbid, []).append(
                ReleaseGroup(primary, tuple(secondary or ()), first, is_official))
    finally:
        db.close()
    facts = {}
    for mbid, artist_type, begin, end, ended in artists:
        evidence = ArtistEvidence(
            mbid=mbid, name=mbid, artist_type=artist_type, disambiguation=None,
            country_code=None, area_name=None, area_iso=None, begin_area_name=None,
            begin_area_iso=None, begin_date=begin, end_date=end, ended=bool(ended), aliases=(),
            mb_tags={}, rg_tags={}, discogs_styles={}, discogs_genres={},
            release_groups=tuple(releases.get(mbid, ())), audio=None, local_priority=False,
            from_local_only=False)
        facts[mbid] = Facts(artist_type, debut_of(evidence, today))
    return facts


def tally(scan: Scan, facts: dict[str, Facts],
          definitions: Sequence[SceneDefinition]) -> Found:
    """Apply type and debut to the candidates of each definition."""
    by_name = {definition.name: definition for definition in definitions}
    result = Found({definition.name: Tally() for definition in definitions}, scan.genres,
                   scan.countries, scan.places)
    for candidate in scan.candidates:
        fact = facts.get(candidate.mbid, Facts(None, None))
        for name in candidate.scenes:
            definition, counts = by_name[name], result.tallies[name]
            if fact.artist_type != GROUP:
                counts.not_groups += 1
                continue
            last = definition.last_year
            if fact.debut is not None and last is not None and fact.debut > last:
                counts.late += 1
                continue
            wanted = {key(genre) for genre in definition.genres}
            matched = tuple(genre for genre in candidate.genres if key(genre) in wanted)
            others = tuple(genre for genre in candidate.genres if key(genre) not in wanted)
            counts.groups.append(Match(candidate.name, candidate.rg_count, candidate.library,
                                       candidate.city, fact.debut, candidate.decades, matched,
                                       others[:MAX_OTHER_GENRES]))
            counts.library += candidate.library
    return result


def _years(definition: SceneDefinition) -> str:
    return f"{definition.first_year}–{definition.last_year or ''}"


def _place(country: str, city: str | None) -> str:
    return f"{city} ({country})" if city else f"{country} (todo el país)"


def _places(definition: SceneDefinition) -> str:
    return "; ".join(_place(place.country, place.city) for place in definition.places)


def warnings(definition: SceneDefinition, found: Found) -> list[str]:
    """What in the definition the catalog never publishes, and which terms are genres."""
    notes = []
    for place in definition.places:
        if key(place.country) not in found.countries:
            notes.append(f"el país «{place.country}» no aparece en el catálogo")
        elif place.city and (key(place.country), key(place.city)) not in found.places:
            notes.append(f"la ciudad «{place.city}» no aparece en {place.country}")
    notes += [f"el género «{genre}» no aparece en el catálogo" for genre in definition.genres
              if not found.genres[key(genre)]]
    notes += [f"«{term}» es hoy un género ({found.genres[key(term)]} artistas): su tag sigue "
              "siendo género y la escena solo sale de la regla"
              for term in (definition.name, *definition.aliases) if found.genres[key(term)]]
    return notes


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|")


def _examples(matches: list[Match]) -> list[str]:
    lines = ["| Artista | release-groups | Ciudad | Debut | Décadas | Géneros que coinciden | "
             "Otros géneros | Biblioteca |",
             "|---|---:|---|---:|---|---|---|---|"]
    lines += [f"| {_cell(match.name)} | {match.rg_count} | {_cell(match.city or '—')} | "
              f"{match.debut or '?'} | {', '.join(match.decades)} | "
              f"{_cell(', '.join(match.matched))} | {_cell(', '.join(match.others))} | "
              f"{'sí' if match.library else ''} |" for match in matches]
    return lines


def render(definitions: Sequence[SceneDefinition], found: Found, *, catalog: str, version: str,
           snapshot: str, scenes_path: str, today: date, has_albums: bool) -> str:
    reviewed = sum(definition.reviewed for definition in definitions)
    lines = [
        "# Borrador de escenas: revisión",
        "",
        f"Generado el {today.isoformat()} desde `{catalog}` (versión `{version}`), el snapshot "
        f"`{snapshot}` y `{scenes_path}`: {len(definitions)} definiciones, {reviewed} "
        "revisadas.",
        "",
    ]
    # Albums came with the phase 2 era and label rules, so a catalog holding them has both.
    if not has_albums:
        lines += [
            "> **Aviso:** este catálogo no tiene álbumes: es anterior a la fase 2 y a sus reglas",
            "> de épocas y sellos, o se publicó sin ellos. Origen, géneros y décadas salen de él;",
            "> tipo de artista y año de debut, del snapshot con las reglas actuales. Los",
            "> recuentos pueden cambiar con una fusión nueva.",
            "",
        ]
    lines += [
        "## Cómo aprobar",
        "",
        "- Para aprobar una escena, pon `reviewed = true` en su entrada de",
        "  `src/merge/scenes.toml`. Solo se publican las entradas con `reviewed = true`; las",
        "  demás no tienen ningún efecto.",
        "- Para corregirla, cambia `places`, `genres`, `first_year` o `last_year`; para",
        "  descartarla, déjala con `reviewed = false`, que no tiene ningún efecto, y no borres",
        "  la entrada: una prueba exige entre 100 y 150 definiciones. País, ciudad y género se",
        "  escriben como los publica el catálogo (`Köln`, `Sankt-Peterburg`, `post punk`).",
        "- Al aprobarla, su nombre y sus alias dan la escena en tags y P135, salvo los que",
        "  hoy son un género, un mood o un rasgo: esos siguen siéndolo y la escena solo sale",
        "  de la regla.",
        "- Los cambios se aplican en la siguiente fusión y construcción del catálogo.",
        "",
        "## Cómo leer los recuentos",
        "",
        "- **Grupos:** solo los grupos reciben escenas por regla. Cuenta los de tipo `Group`",
        "  con país igual (y ciudad igual si el lugar la tiene), algún género de la escena,",
        "  alguna década activa que solape sus años y un debut (formación o primer",
        "  lanzamiento que cuenta para la época) no posterior a `last_year`. Sin debut",
        "  conocido, basta lo demás.",
        "- **Biblioteca:** de esos grupos, los que tienen prioridad local.",
        "- **Debut tardío:** grupos que cumplirían lo demás pero debutaron después.",
        "- **No grupos:** personas, otros tipos o artistas sin tipo en el snapshot que",
        "  cumplirían lo demás; no reciben la escena por regla.",
        "- En la fusión nadie pasa de 5 escenas, y las de tag o P135 van primero.",
        f"- **Ejemplos:** los {EXAMPLES} con más `release-group` y hasta {TAIL} repartidos por "
        "el resto, del más al menos publicado.",
        "",
        "## Resumen",
        "",
        "| Escena | Grupos | Biblioteca | Debut tardío | No grupos | Lugares | Años | Avisos |",
        "|---|---:|---:|---:|---:|---|---|---:|",
    ]
    ordered = sorted(definitions, key=lambda d: (-len(found.tallies[d.name].groups), d.name))
    for definition in ordered:
        counts = found.tallies[definition.name]
        lines.append(f"| {_cell(definition.name)} | {len(counts.groups)} | {counts.library} | "
                     f"{counts.late} | {counts.not_groups} | {_cell(_places(definition))} | "
                     f"{_years(definition)} | {len(warnings(definition, found))} |")
    lines += ["", "## Definiciones", "", "En el orden de `scenes.toml`.", ""]
    for definition in definitions:
        counts = found.tallies[definition.name]
        lines += [
            f"### {definition.name}",
            "",
            f"- Alias: {', '.join(definition.aliases) or '—'}",
            f"- Lugares: {_places(definition)}",
            f"- Géneros: {', '.join(definition.genres)}",
            f"- Años: {_years(definition)}",
            f"- Revisada: {'sí' if definition.reviewed else 'no'}",
            f"- Grupos: {len(counts.groups)}; de la biblioteca: {counts.library}; debut tardío: "
            f"{counts.late}; no grupos: {counts.not_groups}",
        ]
        lines += [f"- Aviso: {note}" for note in warnings(definition, found)]
        lines.append("")
        if counts.groups:
            lines += _examples(counts.top()) + [""]
        if tail := counts.tail():
            lines += ["Muestra del resto:", ""] + _examples(tail) + [""]
    return "\n".join(lines)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, path)


def _has_albums(db: sqlite3.Connection) -> bool:
    """Catalogs published before phase 2 have no albums table."""
    table = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'albums'")
    return table.fetchone() is not None and db.execute(
        "SELECT 1 FROM albums LIMIT 1").fetchone() is not None


def report(catalog: Path, snapshot: Path, definitions: Sequence[SceneDefinition], *,
           scenes_path: str, today: date) -> str:
    db = sqlite3.connect(f"{catalog.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = db.execute("SELECT value FROM meta WHERE key = 'catalog_version'").fetchone()
        has_albums = _has_albums(db)
        scan = candidates(db.execute(
            "SELECT mbid, name, rg_count, local_priority, profile_json FROM artists"),
            definitions)
    finally:
        db.close()
    facts = snapshot_facts(snapshot, [candidate.mbid for candidate in scan.candidates], today)
    return render(definitions, tally(scan, facts, definitions), catalog=str(catalog),
                  version=row[0] if row else "?", snapshot=str(snapshot),
                  scenes_path=scenes_path, today=today, has_albums=has_albums)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True, help="published catalog.sqlite")
    parser.add_argument("--snapshot-dir", type=Path, required=True,
                        help="snapshot with complete mb_artist and mb_release_group")
    parser.add_argument("--out", type=Path, required=True, help="Markdown report to write")
    parser.add_argument("--scenes", type=Path, default=DEFAULT_PATH, help="scene dictionary")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing report")
    args = parser.parse_args()
    if args.out.exists() and not args.overwrite:
        parser.error(f"{args.out} exists; pass --overwrite to replace it")
    text = report(args.catalog, args.snapshot_dir, load(args.scenes),
                  scenes_path=os.path.relpath(args.scenes), today=date.today())
    write_atomic(args.out, text)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
