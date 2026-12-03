# Extractores

Cada extractor lee una fuente y escribe Parquet en `<snapshot>/<fuente>/`, en partes
`<tabla>-NNNNN.parquet` citadas por un `manifest.json`. Las órdenes de construcción, los
snapshots en disco y las mediciones están en el [`README.md`](../../README.md) de la raíz.

Desde la raíz, como módulo y siempre con `--snapshot-dir`:

```sh
.venv/bin/python -m src.etl.extract_mb_artists --snapshot-dir data/processed/snapshots/AAAA-MM-DD
```

Antes, comprueba que no haya otro proceso en marcha:

```sh
ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep
```

## Extractores del catálogo

| Módulo | Entrada por defecto (`--dump`) | Fuentes que escribe: tablas |
|---|---|---|
| `extract_mb_artists` | `data/artist.tar.xz` | `mb_artist`: `artists`, `aliases`, `tags`, `links` |
| `extract_mb_release_groups` | `data/release-group.tar.xz` | `mb_release_group`: `release_groups`, `credits`, `tags`, `links` |
| `extract_mb_releases` | `data/release.tar.xz` | `mb_release`: `releases`, `labels`, `tracks` |
| `extract_mb_labels` | `data/label.tar.xz` | `mb_label`: `labels`, `links` |
| `extract_discogs_artists` | el `*_artists.xml.gz` más reciente de `data/` | `discogs_artist`: `artists` |
| `extract_discogs_masters` | el `*_masters.xml.gz` más reciente | `discogs_master`: `master_artists`, `styles` |
| `extract_discogs_releases` | el `*_releases.xml.gz` más reciente | `discogs_release`: `releases`, `artists`, `labels`, `styles` |
| `extract_wikidata` | `data/latest-all.json.bz2` | `wikidata_artist`: `artists`, `claims`; `wikidata_term`: `terms` |
| `extract_local_library` | Postgres (`--dsn` o `CRATE_DATABASE_URL`) | `local_library`: `artists`, `audio`, `genres`, `tracks` |

- Los que leen un volcado reanudan desde el manifiesto: descomprimen desde el principio y
  saltan lo confirmado. Una fuente ya completa no se repite, y un volcado distinto (nombre
  o tamaño) exige otro directorio de snapshot.
- Fallan si los registros mal formados superan el 0,1 % (en Wikidata, de las líneas que
  decodifica).
- `extract_local_library` no reanuda: cada ejecución escribe en un subdirectorio y solo al
  terminar sustituye a la extracción anterior.
- Los de MusicBrainz descomprimen con `xz -T0` sin expandir el archivo en disco;
  `--xz-threads 1` usa el lector LZMA de Python.

## Módulos de apoyo

| Módulo | Contenido |
|---|---|
| `snapshot.py` | escritura por lotes, manifiesto, reanudación y sustitución de una fuente |
| `streaming_tar.py` | lectura línea a línea de un miembro de un `tar.xz` |
| `discogs_xml.py` | recorrido de los XML de Discogs liberando cada registro |
| `incremental.py` | `content_hash`, que usa la fusión; las tablas de hashes son de los importadores antiguos |

## Anteriores al catálogo

Se conservan sin borrar. El catálogo no lee sus bases DuckDB.

| Script | Situación |
|---|---|
| `parse_musicbrainz_releases.py` | **sustituido** por `extract_mb_releases` |
| `parse_musicbrainz_reference.py` | **sustituido** por `extract_mb_labels` en los sellos; los lugares no tienen sustituto |
| `parse_discogs.py` | **sustituido** por los tres `extract_discogs_*`; el volcado de sellos no tiene sustituto |
| `parse_musicbrainz.py` | su sustituto es `extract_mb_artists` |
| `parse_wikidata.py` | su sustituto es `extract_wikidata` |
| `aggregate_audio_features.py` | escribe `artist_audio_profiles` en `music_kb.duckdb`; `extract_local_library` reutiliza su cálculo |
| `enrich_lastfm.py` | único importador de Last.fm hasta la fase 4 |
