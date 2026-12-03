# Diseño: catálogo musical precalculado

Fecha: 2026-12-03. Estado: aprobado el 2026-12-03. Plan de las fases 0 y 1:
[`../plans/2026-12-03-catalog-phases-0-1.md`](../plans/2026-12-03-catalog-phases-0-1.md).

## 1. Objetivo

Dado un artista, devolver en milisegundos y sin GPU un JSON de facetas culturales,
históricas y acústicas. La cobertura debe ser la más amplia que permitan las fuentes,
no solo la biblioteca local.

El entregable es un **servicio con su base de datos**, no un modelo. El plan anterior
(SFT/QLoRA de Qwen 2.5 3B) queda aparcado hasta medir qué consultas no cubre el
catálogo.

### Supuestos a confirmar

- El consumidor principal es Crate, mediante una API HTTP local.
- El servicio se ejecuta en una máquina propia solo con CPU.
- Cuando no hay evidencia, la respuesta correcta es `null` o `[]`.

### Criterios de éxito

Son objetivos propuestos; ninguno se ha medido sobre el sistema nuevo.

| Criterio | Objetivo |
|---|---|
| Artistas con al menos un género canónico | 700.000 o más |
| Artistas de la biblioteca local con MBID que se resuelven | 100 % |
| Latencia p95 de consulta por MBID o nombre, en CPU | menor de 50 ms |
| Facetas no vacías con fuente registrada | 100 % |
| Reconstrucción desde los volcados, fases 1 y 2 | menor de 12 h |
| Memoria máxima de cada proceso ETL | menor de 4 GB |

## 2. Evidencia que motiva el cambio

Medido el 2026-12-03 sobre los volcados de `./data`.

| Medida | Resultado |
|---|---:|
| Artistas en MusicBrainz | 3.054.843 |
| Con tags o géneros de artista | 274.886 (9 %) |
| Sumando tags de sus `release-group` | 621.667 (20 %) |
| Sumando estilos de Discogs `masters` | 757.475 (25 %) |
| De estos últimos, con algún dato de origen | 539.230 |
| Artistas de MusicBrainz con enlace a Discogs | 1.288.024 |
| Artistas de Discogs con URL de MusicBrainz | 2.641 de 10.327.729 |
| Escritura DuckDB con `executemany` (20.000 filas) | 288 filas/s |
| Escritura DuckDB en bloque con Arrow (mismas filas) | 46.903 filas/s |

Las cifras de cobertura cuentan tags sin normalizar; algunos no son géneros. La prueba
de escritura usó una tabla vacía con clave primaria y no mide el pipeline completo.

Sobre el enfoque de modelo: [Gekhman et al.](https://arxiv.org/abs/2405.05904) asocian
el ajuste fino con hechos nuevos a más alucinaciones, y
[Mallen et al.](https://arxiv.org/abs/2212.10511) observan que la recuperación supera
a la memoria del modelo en entidades poco populares.

## 3. Arquitectura

```
volcados (./data)          Postgres local (biblioteca y audio)
      │                                │
      ▼                                ▼
extractores en streaming ──► Parquet por fuente y snapshot
                                       │
                                       ▼
                         fusión y reglas de faceta (DuckDB)
                                       │
                                       ▼
                    catalog.sqlite (solo lectura, versionado)
                                       │
                                       ▼
                        API HTTP (resolución y consulta)
                                       │
                                       ▼
                          registro de consultas sin cubrir
```

Cada bloque tiene una sola responsabilidad:

| Unidad | Entrada | Salida |
|---|---|---|
| `src/etl/` | un volcado o Postgres | ficheros Parquet de esa fuente |
| `src/merge/` | Parquet de todas las fuentes | tablas canónicas con procedencia |
| `src/catalog/` (nuevo) | tablas canónicas | `catalog.sqlite` validado |
| `src/service/` (nuevo) | `catalog.sqlite` | API HTTP (FastAPI) |
| `src/eval/` (nuevo) | catálogo y conjunto verificado | informe de calidad |

Se publica en SQLite porque el servicio hace consultas puntuales y concurrentes de
solo lectura, con búsqueda de texto FTS5. DuckDB se queda en la fusión.

## 4. Identidad

1. `artist_mbid` es la clave canónica.
2. Discogs se une por el enlace `discogs.com/artist/<id>` de las relaciones de
   MusicBrainz. La URL inversa, de Discogs a MusicBrainz, es solo un complemento.
3. Wikidata se une por la propiedad P434.
4. El texto normalizado es el último recurso, solo si el candidato es único. La unión
   queda marcada como `name_match` con confianza baja.
5. Un enlace de Discogs compartido por varios MBID no se usa para fusionar facetas.
6. Todos los artistas de MusicBrainz entran en el catálogo, tengan o no facetas, para
   poder resolver su nombre.
7. Los artistas que solo existen en Discogs entran más adelante con ID `discogs:<id>`.
   Un artista de la biblioteca sin MBID se une por nombre o alias (regla 4) si el
   candidato es único, ningún otro artista local lo ocupa y los países no se
   contradicen; si no, entra con ID `local:<id>`.
8. Pertenecer a la biblioteca local es un atributo (`local_priority`), nunca un filtro.
9. Si dos artistas de la biblioteca comparten MBID, sus datos acústicos no se asignan
   hasta resolverlo.

## 5. Extracción y snapshots

- Streaming obligatorio: `tarfile` línea a línea e `iterparse` liberando elementos.
- Cada extractor escribe lotes con `pyarrow` en
  `data/processed/snapshots/<fecha>/<fuente>/part-NNNNN.parquet`.
- Cada parte se escribe a un temporal y se renombra al terminar.
- Un manifiesto por fuente guarda el volcado (nombre y tamaño), las partes completas,
  la última línea o registro confirmado y si terminó.
- Al reanudar se descomprime desde el principio y se saltan los registros confirmados.
- Los extractores no comparten fichero de salida, así que pueden ejecutarse en paralelo.
- No se usa `executemany` para cargas masivas.
- La actualización incremental se conserva de otra forma: cada fila canónica lleva un
  hash de contenido, y los artistas cambiados salen de comparar dos snapshots. Esto
  sustituye a las tablas `*_entity_hashes` y `*_changes` actuales.

### Qué se extrae

| Fuente | Contenido | Fase |
|---|---|---|
| MusicBrainz `artist` | nombre, alias, tipo, área, fechas, tags, géneros, enlaces; sin filtrar | 1 |
| MusicBrainz `release-group` | créditos, tipo, primera fecha, tags, géneros | 1 |
| Discogs `artists` y `masters` | nombres; estilos y géneros por artista | 1 |
| Postgres local | perfiles acústicos y vecinos Bliss | 1 |
| MusicBrainz `release` y `label` | sellos, país, ediciones, pistas y recordings | 2 |
| Discogs `releases` y `labels` | sellos y estilos | 2 |
| Wikidata | P135, P136, P264, P1412, filtrando antes las líneas con P434 | 4 |
| Last.fm | tags ponderados | 4 |
| AcousticBrainz (por descargar) | BPM, tonalidad, bailabilidad, mood por recording | 5 |

## 6. Reglas de faceta

Los modelos no inventan facetas. Los pesos y umbrales son valores iniciales que se
calibran contra el conjunto de evaluación.

| Faceta | Regla |
|---|---|
| `artist` | nombre canónico de MusicBrainz |
| `origin.country` | `country` de MusicBrainz; si falta, Wikidata |
| `origin.city` | `begin-area` de MusicBrainz si no coincide con el país. En la muestra revisada el área no indica su tipo, así que la confianza es media hasta contrastarla con el volcado `area` |
| `era.active_decades` | décadas con lanzamientos originales (álbum, single o EP; sin recopilatorios, directos ni remezclas) según `release-group`, hasta el año de muerte o disolución; en grupos se añade la década de formación. En personas, `life-span` es nacimiento y muerte y no cuenta como actividad |
| `era.peak_era` | década con más álbumes de estudio, con un mínimo de 3; si no, `null` |
| `genres` | voto ponderado: tags de artista 1,0; `release-group` 0,8; Discogs `masters` 0,8; Wikidata 0,6; Last.fm 0,4. Puntuación: `Σ(peso × proporción) / Σ pesos de las fuentes que aportan algún género`. Máximo 5 géneros con 0,15 o más; si ninguno llega, se conserva el primero con confianza baja |
| `scene` | tags clasificados como escena y P135 |
| `labels` | hasta 5, por número de `release-group` distintos en lanzamientos oficiales; se excluye `[no label]` |
| `language` | Wikidata; si no hay dato, `null`. El idioma del texto de una release no se usa |
| `mood` | audio local con media de 0,5 o más (`acoustic` y `electronic` no son moods); después AcousticBrainz; después tags. Máximo 4 |
| `rhythm` | audio local; después AcousticBrainz; si no, `null` y `[]` |
| `sonic_traits` | audio local y tags clasificados como rasgo sonoro |
| `sonic_peers` | solo vecinos Bliss de la biblioteca local, máximo 5; fuera de ella, `[]` |

Wikidata se adelantó el 2026-12-03. Hasta la fase 2, `labels` es provisional: P264,
hasta 5, con confianza baja. `language` toma la primera afirmación de P1412 (confianza
baja si hay varias) y `origin.country` recurre a P495 cuando MusicBrainz no lo da. Los
similares por escuchas, si se añaden, irán en un campo distinto de `sonic_peers`.

Los datos acústicos locales solo se usan con 3 tracks o más y un MBID sin colisión.
Los tags de artista y los géneros de álbum de la biblioteca votan género como fuente
`local_library`, con peso 0,6. Toda faceta que reciba datos unidos por nombre añade
`name_match` a sus fuentes y baja a confianza baja.

- Un mood o rasgo sacado de tags necesita al menos el 5 % de los votos de tags del
  artista; como máximo 5 rasgos de tags. Las palabras que ya forman parte de un género
  (`heavy metal`) no cuentan. Si se mezclan rasgos de audio y de tags, la confianza es
  media.
- `era.peak_era` lleva su propia entrada de procedencia (`era.peak`) con confianza
  baja: los `release-group` no indican si un lanzamiento es oficial.
- Los artistas comodín de MusicBrainz (nombre entre corchetes y marcados como
  *special purpose artist*) no acumulan evidencia.

### Taxonomía de tags

`taxonomy.py` clasifica con reglas fijas sobre un vocabulario que reúne los alias
propios, los géneros que MusicBrainz marca como tales y los estilos de Discogs. Los
estilos que describen una grabación y no un género (`vocal`, `comedy`, `interview`…)
quedan fuera; las variantes `&`, `and` y `n` se unifican y se muestra la grafía de
MusicBrainz. En la fase 3 un modelo frontera
clasifica una vez el vocabulario completo (75.803 tags en la última construcción) en
género canónico, escena, era, mood, rasgo sonoro o ruido. El resultado se guarda como
tabla versionada y revisable. Enviar peticiones de pago requiere aprobación expresa.

## 7. Contrato de salida y API

`profile` cumple exactamente `ArtistProfile` de `src/dataset/schema.py`. La
procedencia va aparte para no alterar ese esquema.

```json
{
  "status": "found",
  "profile": {
    "artist": "Example Band",
    "origin": { "city": null, "country": "Spain" },
    "era": { "active_decades": ["1990s"], "peak_era": null },
    "genres": ["post rock"],
    "scene": [],
    "labels": [],
    "language": null,
    "mood": [],
    "rhythm": { "tempo_profile": null, "feel": [] },
    "sonic_traits": [],
    "sonic_peers": []
  },
  "meta": {
    "id": "00000000-0000-0000-0000-000000000000",
    "catalog_version": "2026-12-03",
    "local_priority": false,
    "facets": { "genres": { "sources": ["musicbrainz"], "confidence": "high" } }
  },
  "alternatives": []
}
```

| Endpoint | Uso | Fase |
|---|---|---|
| `GET /v1/artists/{id}` | consulta por MBID | 1 |
| `GET /v1/artists?q=<nombre>` | resolución por nombre o alias | 1 |
| `GET /v1/tags/normalize?q=<tag>` | `80s hardcore` → era y género canónico | 1 |
| `GET /v1/health` | versión y recuentos del catálogo | 1 |
| álbumes y tracks | perfiles por `release-group` y recording | 2 |

Resolución por nombre: coincidencias exactas de nombre o alias, juntas; solo si no hay
ninguna, búsqueda FTS5. Con varios candidatos exactos se devuelve el primero solo si
tiene al menos diez veces más `release-group` que el segundo; en otro caso `status` es `ambiguous`,
`profile` es `null` y `alternatives` lista candidatos con país, fechas y
desambiguación. Una coincidencia solo aproximada nunca se devuelve como `found`.

Un artista ausente devuelve 404 con `status: "not_found"` y queda en el registro de
consultas sin cubrir.

## 8. Errores y publicación

- Un registro mal formado se cuenta y se guarda su posición; si supera el 0,1 % de la
  fuente, el extractor falla.
- Un archivo truncado o con error de compresión hace fallar la fuente completa.
- La fusión solo lee fuentes cuyo manifiesto indique que terminaron. Las ausentes
  quedan anotadas en la versión del catálogo.
- El catálogo se construye en un temporal, se valida (esquema, recuentos y casos de
  control) y se publica con un renombrado atómico. Se conserva la versión anterior.

## 9. Pruebas y evaluación

- Pruebas unitarias de cada regla de faceta y de cada parser con muestras pequeñas.
- Prueba de reanudación: interrumpir un extractor y comparar con una pasada completa.
- Conjunto de 100 artistas verificados a mano, con artistas populares, de cola larga,
  homónimos, solistas y artistas de la biblioteca. La muestra del piloto de Gemini
  puede servir de punto de partida, pero hoy está sin revisar.
- Se mide precisión y cobertura por faceta, y latencia p95.

## 10. Fases

| Fase | Contenido | Se da por buena cuando |
|---|---|---|
| 0 | control de versiones, `.gitignore`, pruebas | las pruebas corren en limpio |
| 1 | escritura en bloque, fuentes de fase 1, cruce correcto con Discogs, catálogo y API | cumple cobertura, resolución y latencia |
| 2 | releases, sellos, álbumes y tracks | `labels` sale de lanzamientos reales y la reconstrucción cumple el tiempo |
| 3 | taxonomía de tags con modelo frontera | mejora la precisión de géneros y escenas en la evaluación |
| 4 | Wikidata, ampliación de Last.fm, artistas solo en Discogs | mejora `language`, `scene` y cobertura |
| 5 | AcousticBrainz, popularidad y similares por escuchas | licencias confirmadas |
| 6 | decidir si hace falta un respaldo con modelo | hay datos del registro de consultas sin cubrir |

El primer plan de implementación cubrirá las fases 0 y 1.

## 11. Código existente

| Fichero (en `src/`) | Destino |
|---|---|
| `etl/streaming_tar.py` | se reutiliza |
| `etl/parse_*.py` | se reutiliza el parseo; cambia la escritura |
| `etl/incremental.py` | `content_hash` se reutiliza; las tablas de cambios se retiran |
| `etl/aggregate_audio_features.py` | se reutiliza; salida a Parquet |
| `etl/enrich_lastfm.py` | se reutiliza en fase 4 |
| `merge/genre_normalizer.py` | se reutiliza y se amplía |
| `merge/build_master_kb.py` | se sustituye por la fusión nueva |
| `merge/build_music_entity_profiles.py` | base para álbumes y tracks en fase 2 |
| `dataset/schema.py` | contrato de salida |
| `dataset/build_entity_sft_dataset.py` | aparcado |
| `distillation/` | se reorienta a taxonomía y evaluación |

## 12. Transición

Al escribir este diseño hay dos importaciones activas: artistas de Discogs y releases
de MusicBrainz. Se dejan correr. Detenerlas requiere permiso expreso, que se pedirá
cuando el extractor nuevo esté probado. El de releases actual no guarda recordings ni
pistas, así que ese volcado tendrá que leerse otra vez.

## 13. Riesgos y preguntas abiertas

- **Licencias.** Discogs, Last.fm, Wikidata, MusicBrainz y AcousticBrainz tienen
  condiciones que hay que revisar antes de distribuir el catálogo. La página de
  descarga de AcousticBrainz no indica licencia.
- **AcousticBrainz** está discontinuado, con volcados de 2022, y no usa el mismo
  análisis que Crate.
- **Last.fm** solo cubre hoy 4.833 tracks y 2.334 artistas, por el puente de
  `lastfm_subset.zip`. La base de metadatos completa del Million Song Dataset podría
  ampliarlo; no se pudo verificar su disponibilidad.
- **Wikidata** no se ha verificado y su importador actual (descompresión `bz2` de
  Python sobre unos 100 GB) previsiblemente será muy lento. No hay `lbzip2` ni
  `pbzip2` instalados.
- **Rust, pospuesto pero no descartado.** El 2026-12-03 un prototipo en Rust
  (`serde_json`, un hilo) parseó a 604–621 MB/s por núcleo y Python con `msgspec`
  tipado a 609–723 MB/s, frente a 88–93 MB/s con `json`. Se sigue en Python con
  `msgspec`. Reconsiderar Rust para Wikidata, para las releases de Discogs o si la
  reconstrucción no cumple su objetivo.
- **Disco:** 157 GB libres. El tamaño del catálogo no está medido.
- **Popularidad:** sin ella, el desempate de homónimos es aproximado.
- **Tiempo de reconstrucción:** extrapolando la lectura de `artist` y `release-group`,
  la de `release` rondaría 1 o 2 horas con escritura en bloque. No se ha medido.
