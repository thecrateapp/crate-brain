"""Review report for the scene dictionary against a published catalog.

For every definition, reviewed or not, it counts the catalog artists whose origin,
genres and active decades meet the rule, how many of them are library artists,
and lists examples by release-group count. It also flags places and genres the
catalog never publishes. The catalog is opened read-only.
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

from src.merge.scenes import DEFAULT_PATH, SceneDefinition, applies, by_country, key, load

EXAMPLES = 10
MAX_EXAMPLE_GENRES = 3


@dataclass(frozen=True)
class Example:
    name: str
    rg_count: int
    library: bool
    city: str | None
    decades: tuple[str, ...]
    genres: tuple[str, ...]


@dataclass
class Tally:
    artists: int = 0
    library: int = 0
    examples: list[Example] = field(default_factory=list)


@dataclass
class Scan:
    tallies: dict[str, Tally]
    # Comparison keys of what the catalog publishes, with artist counts for genres.
    genres: Counter[str]
    countries: set[str]
    places: set[tuple[str, str]]


def scan(rows: Iterable[tuple[str, int | None, int | None, str]],
         definitions: Sequence[SceneDefinition]) -> Scan:
    """Apply every definition to (name, rg_count, local_priority, profile_json) rows."""
    index = by_country(definitions)
    result = Scan({definition.name: Tally() for definition in definitions}, Counter(), set(),
                  set())
    for name, rg_count, local, profile_json in rows:
        profile = json.loads(profile_json)
        origin, genres = profile["origin"], profile["genres"]
        decades = profile["era"]["active_decades"]
        result.genres.update(key(genre) for genre in genres)
        country, city = origin["country"], origin["city"]
        if not country:
            continue
        result.countries.add(key(country))
        if city:
            result.places.add((key(country), key(city)))
        for definition in index.get(key(country), ()):
            if not applies(definition, city=city, country=country, genres=genres,
                           decades=decades):
                continue
            tally = result.tallies[definition.name]
            tally.artists += 1
            tally.library += bool(local)
            tally.examples.append(Example(name, rg_count or 0, bool(local), city, tuple(decades),
                                          tuple(genres)))
            if len(tally.examples) > 4 * EXAMPLES:
                _trim(tally)
    for tally in result.tallies.values():
        _trim(tally)
    return result


def _trim(tally: Tally) -> None:
    tally.examples.sort(key=lambda example: (-example.rg_count, example.name))
    del tally.examples[EXAMPLES:]


def _years(definition: SceneDefinition) -> str:
    return f"{definition.first_year}–{definition.last_year or ''}"


def _place(country: str, city: str | None) -> str:
    return f"{city} ({country})" if city else f"{country} (todo el país)"


def _places(definition: SceneDefinition) -> str:
    return "; ".join(_place(place.country, place.city) for place in definition.places)


def warnings(definition: SceneDefinition, found: Scan) -> list[str]:
    """What in the definition the catalog never publishes, and what approving it changes."""
    notes = []
    for place in definition.places:
        if key(place.country) not in found.countries:
            notes.append(f"el país «{place.country}» no aparece en el catálogo")
        elif place.city and (key(place.country), key(place.city)) not in found.places:
            notes.append(f"la ciudad «{place.city}» no aparece en {place.country}")
    notes += [f"el género «{genre}» no aparece en el catálogo" for genre in definition.genres
              if not found.genres[key(genre)]]
    notes += [f"«{term}» es hoy un género ({found.genres[key(term)]} artistas); al aprobar la "
              "escena deja de serlo y su tag da la escena"
              for term in (definition.name, *definition.aliases) if found.genres[key(term)]]
    return notes


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|")


def render(definitions: Sequence[SceneDefinition], found: Scan, *, catalog: str, version: str,
           scenes_path: str, today: date) -> str:
    reviewed = sum(definition.reviewed for definition in definitions)
    lines = [
        "# Borrador de escenas: revisión",
        "",
        f"Generado el {today.isoformat()} desde `{catalog}` (versión `{version}`) con "
        f"`{scenes_path}`: {len(definitions)} definiciones, {reviewed} revisadas.",
        "",
        "> **Aviso:** este catálogo es anterior a las reglas nuevas de épocas y sellos de la",
        "> fase 2. Sus décadas activas todavía cuentan `release-group` sin ningún release",
        "> oficial, así que los recuentos cambiarán con la próxima fusión.",
        "",
        "## Cómo aprobar",
        "",
        "- Para aprobar una escena, pon `reviewed = true` en su entrada de",
        "  `src/merge/scenes.toml`. Solo se publican las entradas con `reviewed = true`; las",
        "  demás no tienen ningún efecto.",
        "- Para corregirla, cambia `places`, `genres`, `first_year` o `last_year`; para",
        "  descartarla, borra la entrada. País, ciudad y género se escriben como los publica",
        "  el catálogo (`Köln`, `Sankt-Peterburg`, `post punk`).",
        "- Al aprobarla, su nombre y sus alias pasan a reconocerse como escena en los tags y",
        "  en P135, y dejan de poder ser género.",
        "- Los cambios se aplican en la siguiente fusión y construcción del catálogo.",
        "",
        "## Cómo leer los recuentos",
        "",
        "- **Artistas:** artistas del catálogo con país igual (y ciudad igual si el lugar la",
        "  tiene), algún género de la escena y alguna década activa que solapa sus años.",
        "- Es una cota superior: el catálogo no guarda el tipo de artista. En la fusión, una",
        "  persona (su ciudad es la de nacimiento) que ya tenga escena por tag o P135 no",
        "  recibe las de regla, y nadie pasa de 5 escenas. La confianza será media en grupos",
        "  y baja en personas.",
        "- **Biblioteca:** de ellos, los artistas con prioridad local.",
        f"- **Ejemplos:** hasta {EXAMPLES} por número de `release-group`.",
        "",
        "## Resumen",
        "",
        "| Escena | Artistas | Biblioteca | Lugares | Años | Revisada | Avisos |",
        "|---|---:|---:|---|---|---|---:|",
    ]
    ordered = sorted(definitions, key=lambda d: (-found.tallies[d.name].artists, d.name))
    for definition in ordered:
        tally = found.tallies[definition.name]
        lines.append(f"| {_cell(definition.name)} | {tally.artists} | {tally.library} | "
                     f"{_cell(_places(definition))} | {_years(definition)} | "
                     f"{'sí' if definition.reviewed else 'no'} | "
                     f"{len(warnings(definition, found))} |")
    lines += ["", "## Definiciones", "", "En el orden de `scenes.toml`.", ""]
    for definition in definitions:
        tally = found.tallies[definition.name]
        lines += [
            f"### {definition.name}",
            "",
            f"- Alias: {', '.join(definition.aliases) or '—'}",
            f"- Lugares: {_places(definition)}",
            f"- Géneros: {', '.join(definition.genres)}",
            f"- Años: {_years(definition)}",
            f"- Revisada: {'sí' if definition.reviewed else 'no'}",
            f"- Artistas: {tally.artists}; de la biblioteca: {tally.library}",
        ]
        lines += [f"- Aviso: {note}" for note in warnings(definition, found)]
        lines.append("")
        if tally.examples:
            lines += ["| Artista | release-groups | Ciudad | Décadas | Géneros | Biblioteca |",
                      "|---|---:|---|---|---|---|"]
            lines += [f"| {_cell(example.name)} | {example.rg_count} | "
                      f"{_cell(example.city or '—')} | {', '.join(example.decades)} | "
                      f"{_cell(', '.join(example.genres[:MAX_EXAMPLE_GENRES]))} | "
                      f"{'sí' if example.library else ''} |" for example in tally.examples]
            lines.append("")
    return "\n".join(lines)


def _rows(db: sqlite3.Connection) -> Iterable[tuple[str, int | None, int | None, str]]:
    yield from db.execute(
        "SELECT name, rg_count, local_priority, profile_json FROM artists")


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, path)


def report(catalog: Path, definitions: Sequence[SceneDefinition], *, scenes_path: str,
           today: date) -> str:
    db = sqlite3.connect(f"{catalog.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = db.execute("SELECT value FROM meta WHERE key = 'catalog_version'").fetchone()
        found = scan(_rows(db), definitions)
    finally:
        db.close()
    return render(definitions, found, catalog=str(catalog), version=row[0] if row else "?",
                  scenes_path=scenes_path, today=today)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True, help="published catalog.sqlite")
    parser.add_argument("--out", type=Path, required=True, help="Markdown report to write")
    parser.add_argument("--scenes", type=Path, default=DEFAULT_PATH, help="scene dictionary")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing report")
    args = parser.parse_args()
    if args.out.exists() and not args.overwrite:
        parser.error(f"{args.out} exists; pass --overwrite to replace it")
    text = report(args.catalog, load(args.scenes), scenes_path=os.path.relpath(args.scenes),
                  today=date.today())
    write_atomic(args.out, text)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
