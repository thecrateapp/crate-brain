# Diseño: catálogo musical precalculado

Fecha: 2026-12-03. Estado: aprobado el 2026-12-03. Fases 0 y 1 construidas y publicadas
([plan](../plans/2026-12-03-catalog-phases-0-1.md)); fase 2 aprobada ese día y
construida y publicada el 2026-12-04 (`2026-12-03-5`), con el objetivo de reconstrucción
sin demostrar de principio a fin
([plan](../plans/2026-12-03-catalog-phase-2.md), sección 14); fase 2b propuesta, sin
aprobar (sección 15). El estado detallado está en el `README.md` del repositorio.

## 1. Objetivo

Dado un artista, devolver en milisegundos y sin GPU un JSON de facetas culturales,
históricas y acústicas; desde la fase 2, también perfiles de álbum y de los tracks de la
biblioteca. La cobertura debe ser la más amplia que permitan las fuentes, no solo la
biblioteca local.

El entregable es un **servicio con su base de datos**, no un modelo. El plan anterior
(SFT/QLoRA de Qwen 2.5 3B) queda aparcado hasta medir qué consultas no cubre el
catálogo.

### Supuestos a confirmar

- El consumidor principal es Crate, mediante una API HTTP local.
- El servicio se ejecuta en una máquina propia solo con CPU.
- Cuando no hay evidencia, la respuesta correcta es `null` o `[]`.

### Criterios de éxito

Objetivos fijados antes de implementar. La construcción de la fase 2 (2026-12-04) cumple
artistas, resolución, fuentes, memoria y la latencia, también la de álbumes y tracks; ver
«Resultados» en el `README.md`. El tiempo de reconstrucción no está demostrado de
principio a fin: solo se ha estimado por etapas (unas 2 h 10 min).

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
| `src/merge/` | Parquet de todas las fuentes | tablas canónicas de artistas, álbumes y tracks, con procedencia |
| `src/catalog/` | tablas canónicas | `catalog.sqlite` validado |
| `src/service/` | `catalog.sqlite` | API HTTP (FastAPI) |
| `src/eval/` | catálogo, biblioteca local y conjunto de referencia | informes de calidad y de escenas |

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
  `data/processed/snapshots/<fecha>/<fuente>/<tabla>-NNNNN.parquet`; las partes de
  `local_library` van en un subdirectorio de `local_library/`, uno por extracción.
- Cada parte se escribe a un temporal y se renombra al terminar.
- Un manifiesto por fuente guarda el volcado (nombre y tamaño), las partes completas,
  la última línea o registro confirmado y si terminó.
- Al reanudar se descomprime desde el principio y se saltan los registros confirmados.
  La biblioteca local no tiene volcado y no reanuda: una extracción nueva solo sustituye
  a la anterior cuando termina.
- Los extractores no comparten fichero de salida, así que pueden ejecutarse en paralelo.
- No se usa `executemany` para cargas masivas.
- La actualización incremental se conserva de otra forma: las filas canónicas de artistas
  y álbumes llevan un hash de contenido (las de tracks y nombres, no), y los artistas
  cambiados salen de comparar dos directorios canónicos. Esto sustituye a las tablas
  `*_entity_hashes` y `*_changes` actuales.

### Qué se extrae

| Fuente | Contenido | Fase |
|---|---|---|
| MusicBrainz `artist` | nombre, alias, tipo, área, fechas, tags, géneros, enlaces; sin filtrar | 1 |
| MusicBrainz `release-group` | créditos, tipo, primera fecha, tags, géneros; desde la fase 2, título y master de Discogs | 1 |
| Discogs `artists` y `masters` | nombres; estilos y géneros por artista | 1 |
| Postgres local | artistas, géneros, perfiles acústicos y vecinos Bliss; desde la fase 2, tracks | 1 |
| MusicBrainz `release` y `label` | estado, fecha, país, sellos, número de pistas y recordings; nombres de sello y enlaces a Discogs | 2 |
| Discogs `releases` | artistas, master, año, país, sellos, estilos, géneros y marca de no oficial. El volcado `labels` no se extrae: cada release trae nombre e ID del sello | 2 |
| Wikidata | P135, P136, P264, P495, P740, P1412 de las entidades con P434 | 4, adelantada a la 1 |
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
| `era.active_decades` | décadas con lanzamientos originales (álbum, single o EP; sin recopilatorios, directos ni remezclas) según `release-group` (los que no tienen ningún release oficial no cuentan), hasta el año de muerte o disolución; en grupos se añade la década de formación. En personas, `life-span` es nacimiento y muerte y no cuenta como actividad |
| `era.peak_era` | década con más álbumes de estudio, con un mínimo de 3; si no, `null` |
| `genres` | voto ponderado: tags de artista 1,0; `release-group` 0,8; Discogs `masters` 0,8; Wikidata 0,6; Last.fm 0,4. Puntuación: `Σ(peso × proporción) / Σ pesos de las fuentes que aportan algún género`. Máximo 5 géneros con 0,15 o más; si ninguno llega, se conserva el primero con confianza baja |
| `scene` | tags clasificados como escena y etiquetas P135 que la taxonomía reconoce como escena, con el nombre de la taxonomía. Desde la fase 2, además, reglas de lugar, época y sonido de un diccionario revisado (sección 14) |
| `labels` | hasta 5, solo de lanzamientos oficiales en las dos fuentes. MusicBrainz cuenta `release-group` distintos con algún release oficial de ese sello; Discogs, masters distintos (o el release si no tiene master) de los artistas del cruce, sin los releases marcados `Unofficial Release`. El recuento de un sello es el máximo de las dos fuentes, y empata por nombre. Confianza alta si todos los sellos mostrados están en las dos fuentes; media si no. Se excluyen `[no label]` y `Not On Label`. Sin sellos por lanzamientos, Wikidata con confianza baja |
| `language` | Wikidata; si no hay dato, `null`. El idioma del texto de una release no se usa |
| `mood` | audio local con media de 0,5 o más (`acoustic` y `electronic` no son moods); después AcousticBrainz; después tags. Máximo 4 |
| `rhythm` | audio local; después AcousticBrainz; si no, `null` y `[]` |
| `sonic_traits` | audio local y tags clasificados como rasgo sonoro |
| `sonic_peers` | solo vecinos Bliss de la biblioteca local, máximo 5; fuera de ella, `[]` |

Wikidata se adelantó el 2026-12-03. Desde la fase 2, P264 solo da `labels` a artistas
sin sellos por lanzamientos: hasta 5, con confianza baja y sin los valores genéricos
`[no label]`, `Not On Label`, `independent record label` e `independent music`. La
clave de un sello es su MBID. Un sello de Discogs enlazado desde un único sello de
MusicBrainz toma ese MBID; si lo enlazan varios, toma, para cada artista, el que más
usan los lanzamientos de MusicBrainz de ese artista; sin ninguno, y para cualquier otro
sello, su nombre normalizado sin el sufijo ` (n)`. Las claves de un artista con el mismo
nombre visible son un solo sello: cada fuente conserva su recuento mayor y manda el
nombre de la clave con MBID. Los estilos de releases de Discogs (también los no
oficiales) votan como `discogs` solo si el artista no tiene estilos de masters. Un
snapshot sin fuentes de releases se funde igual: sin sellos por lanzamientos y sin
estado oficial en los `release-group`. Un `discogs_release` extraído sin la columna
`unofficial` detiene la fusión: hay que volver a extraerlo. P135 mezcla escenas con corrientes artísticas e ideas, así
que una etiqueta solo cuenta como `scene` si la taxonomía reconoce en ella una escena, y
se usa el nombre de la taxonomía (`baroque music`, `romanticism` o `atheism` no dan
nada). Una etiqueta P136 solo vota género si entera, normalizada y sin un `music` final
opcional, es un término o alias conocido (`alternative rock music` sí; `abstract art`
no). `language` toma la primera afirmación de P1412, siempre con confianza baja: son los
idiomas que una persona habla, escribe o signa, no necesariamente los que canta.
`origin.country` recurre a P495 cuando MusicBrainz no lo da. Los similares por escuchas,
si se añaden, irán en un campo distinto de `sonic_peers`.

Los datos acústicos locales solo se usan con 3 tracks o más y un MBID sin colisión.
Los tags de artista y los géneros de álbum de la biblioteca votan género como fuente
`local_library`, con peso 0,6. Toda faceta que reciba datos unidos por nombre añade
`name_match` a sus fuentes y baja a confianza baja.

- Un mood o rasgo sacado de tags necesita al menos el 5 % de los votos de tags del
  artista; como máximo 5 rasgos de tags. Las palabras que ya forman parte de un género
  (`heavy metal`) no cuentan. Si se mezclan rasgos de audio y de tags, la confianza es
  media.
- `era.peak_era` lleva su propia entrada de procedencia (`era.peak`) con confianza
  baja. Desde la fase 2, décadas y pico ignoran los `release-group` sin ningún release
  oficial, pero el umbral está sin calibrar y las reediciones mal tipadas aún cuentan.
- Los artistas comodín de MusicBrainz (`Various Artists`, `[unknown]` y los de nombre
  entre corchetes marcados como *special purpose artist*) no acumulan evidencia, tampoco
  géneros ni audio de la biblioteca. Un artista local nunca se une a ellos por nombre y
  no aparecen en `sonic_peers`.

### Taxonomía de tags

`taxonomy.py` clasifica con reglas fijas sobre un vocabulario que reúne los alias
propios, los géneros que MusicBrainz marca como tales y los estilos de Discogs
`masters`. Los estilos que describen una grabación y no un género (`vocal`, `comedy`,
`interview`…) quedan fuera; las variantes `&`, `and` y `n` se unifican y se muestra la
grafía de MusicBrainz. La normalización de un tag da además el país que nombra
(`origin_countries`, decidido el 2026-12-04) con un gentilicio en inglés o español, una
región o una sigla: también cuando forma parte de un género (`french house`), pero no
cuando nombra un idioma (`rap en español`) o una región de varios países (`latin`).
Reconoce décadas en español, y una escena revisada añade sus países y las décadas de sus
años. Nada de esto alimenta las facetas de los artistas, con una excepción:
una década en español data un `hardcore` suelto y cambia su voto de género (ningún caso en
las entradas de la fusión del 2026-12-04). En la fase 3
un modelo frontera clasifica una vez el vocabulario
completo de tags (75.803 análisis distintos en la última construcción de perfiles del
pipeline anterior) en género canónico, escena, era, mood, rasgo sonoro o ruido. El
resultado se guarda como tabla versionada y revisable. Enviar peticiones de pago
requiere aprobación expresa.

### Sellos en la normalización de tags

> **Sustituida el 2026-12-05** por la sección 7 del
> [diseño de facetas y sellos](2026-12-05-facets-and-labels-design.md): los tags solo
> reconocen los sellos del registro y el catálogo ya no calcula la tabla `labels`.

`GET /v1/tags/normalize` añade `labels`: los sellos que nombra el tag, con la grafía que
publica el catálogo. Si un sello tiene varias grafías se devuelven todas, primero la de
más artistas (`sub pop` → `Sub Pop Records`, `Sub Pop`). No cambia ninguna faceta de
artistas, álbumes ni tracks.

Decidido el 2026-12-04: la salida, los sellos reconocidos, la tabla en el catálogo, el
alcance y la regla de comparación D. Esta sustituye a una primera, aprobada ese mismo
día, en la que una palabra suelta nombraba el sello si era el tag entero y una frase sin
género dentro, en cualquier parte: la auditoría con tags de Last.fm la desmintió.

**Qué sellos se reconocen.** Los de la faceta `labels` de al menos 20 artistas y todos
los de los artistas de la biblioteca, tanto los de su faceta (que se queda en 5) como
los de las ediciones de sus álbumes. Medido el 2026-12-04 sobre el catálogo `2026-12-04`:

| Origen | Nombres |
|---|---:|
| faceta de 20 artistas o más | 20.011 |
| añadidos por la faceta de artistas de la biblioteca | 1.348 |
| añadidos por ediciones de álbumes de la biblioteca | 2.489 |
| **total** | **23.848** |

La faceta de artistas tiene 447.017 nombres distintos. `Soñua` (9 artistas) entra por la
biblioteca. `Factory Records` (12 artistas, ninguno local) no entra, aunque
`factory records` devuelve la grafía `Factory` (59).

**Regla (D).** La clave de un sello es su nombre normalizado sin los sufijos
finales `records`, `record`, `recordings`, `music` y `discos`. Una **marca** es
`records`, `record`, `recordings`, `discos` o `label`; `music` no lo es. Una clave de
varias palabras es **corriente** si es un género del vocabulario, un mood, un rasgo, un
gentilicio, región o sigla, un término que no es género, o está en la lista de frases
corrientes de `src/merge/labels.py`. Las escenas no cuentan.

| Forma en el tag | Cuándo nombra el sello |
|---|---|
| clave o nombre completo seguidos de una marca, o nombre completo que la contiene | en cualquier parte |
| clave de varias palabras no corriente, sin marca | solo si es el tag entero |
| clave de una palabra, sin marca | solo si es el tag entero y está en la lista de sellos de una palabra |
| sellos de la lista que se queda con el género (`sub pop`) | en cualquier parte, con o sin marca |

- Lista de sellos de una palabra: `4ad`, `dischord`, `epitaph`, `factory`,
  `island`, `motown`, `soñua`, `virgin` y `warp`.
- Un sello no puede llevarse solo parte del nombre de un género: `hip hop records` no
  nombra `Hop Records` (añadido tras la revisión de la rama, el 2026-12-04).
- Un sello sin género dentro se queda con sus palabras: no dan además mood, rasgo ni país.
- Un sello con un género dentro devuelve sello y género (`classic metal`); `sub pop` se
  queda también con el género (`sub pop grunge` ya no da `pop`).
- Una lista de nombres de relleno nunca es sello: `white label`, `no label`,
  `independent`, `unknown`, `official`…

**Auditoría de colisiones** (23.848 nombres, 22.441 claves: 10.240 de una palabra y
12.201 de varias, 1.068 de ellas con un género dentro; 123 claves iguales a un género).

Parejas artista–tag en las que se afirmaría un sello **sin marca**. No todas son
errores: algunas nombran de verdad el sello.

| Regla | Géneros de artistas de la biblioteca (6.859 parejas, 843 tags) | Tags de Last.fm de la biblioteca (79.459 parejas, 33.355 tags) |
|---|---:|---:|
| A, la aprobada, con 122 palabras corrientes salidas de los tags de MusicBrainz | 0,34 % (15 claves) | 5,37 % (1.296 claves) |
| C, una palabra solo con marca | 0,19 % (7 claves) | 0,39 % (153 claves) |
| **D, la elegida: C más la lista de sellos de una palabra** | **0,23 % (9 claves)** | **0,43 % (159 claves)** |

- Con A, de las 30 claves más frecuentes en Last.fm (`favorite`, `amazing`, `best`,
  `memories`, `nice`, `perfect`…) solo `motown` parece nombrar el sello (lectura manual).
  Ninguna lista de palabras corrientes cubre eso: hay 1.312 sellos de una palabra con
  100 artistas o más fuera de la lista. Un mínimo de artistas tampoco separa: `King`
  (1.276) y `Delta` (519) están junto a `Island` (1.102) y `Motown` (530).
- Con D, de las 30 más frecuentes en Last.fm unas 10 parecen sellos (`motown`,
  `def jam`, `ninja tune`, `studio one`…) y el resto son frases (`stand up`,
  `i feel good`, `at ease`). En la biblioteca, 8 de las 9 parecen sellos.
- Los sellos vistos solo en ediciones de la biblioteca causan 37 de las apariciones sin
  marca de D en Last.fm (de unas 340) y 1 en los géneros de la biblioteca.

**Dónde vive.** El catálogo gana la tabla `labels(name, artists)`, calculada al
construirlo; las reglas de comparación viven en el código y cambiarlas no obliga a
reconstruir. Un catálogo sin la tabla sirve `labels: []`. La fusión no usa sellos al
normalizar tags.

**Alcance.** Solo la normalización de tags. Los géneros de artistas no cambian: los tags
que coinciden con los 282 sellos de 50 artistas o más con un género dentro aparecen en
43 artistas y 56 `release-group` (48 tags distintos, como `classic metal`,
`a state of trance` o `grand piano`).

## 7. Contrato de salida y API

`profile` cumple exactamente `ArtistProfile` de `src/dataset/schema.py` (`AlbumProfile`
y `TrackProfile` en álbumes y tracks). La procedencia va aparte, en `meta`, para no
alterar esos esquemas. Ejemplo de artista:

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
| `GET /v1/tags/normalize?q=<tag>` | `80s spanish rap` → era, país de origen y género canónico; `sub pop grunge` → sello y género | 1 |
| `GET /v1/health` | versión, recuentos y fuentes ausentes | 1 |
| `GET /v1/albums/{rg_mbid}` | álbum por `release-group` | 2 |
| `GET /v1/artists/{id}/albums?limit=&offset=` | álbumes de un artista por primera fecha | 2 |
| `GET /v1/albums?artist={id}&q=<título>` | álbum por artista y título exacto normalizado | 2 |
| `GET /v1/tracks/{recording_mbid o entity_id}` | track de la biblioteca | 2 |

Resolución por nombre: coincidencias exactas de nombre o alias, juntas; solo si no hay
ninguna, búsqueda FTS5. Con varios candidatos exactos se devuelve el primero solo si
tiene al menos diez veces más `release-group` que el segundo; en otro caso `status` es `ambiguous`,
`profile` es `null` y `alternatives` lista candidatos con país, fechas y
desambiguación. Una coincidencia solo aproximada nunca se devuelve como `found`.

Un artista ausente devuelve 404 con `status: "not_found"` y queda en el registro de
consultas sin cubrir.

## 8. Errores y publicación

- Un registro mal formado se cuenta y se guarda su posición; si supera el 0,1 % de la
  fuente, el extractor falla. Wikidata solo decodifica una parte de las líneas, así que
  su 0,1 % se mide sobre las decodificadas, en cada pasada y también tras reanudar.
- Un archivo truncado o con error de compresión hace fallar la fuente completa.
- La fusión solo lee fuentes cuyo manifiesto indique que terminaron. Las ausentes
  quedan anotadas en la versión del catálogo.
- El catálogo se construye en un temporal, se valida (integridad, facetas con fuente,
  recuentos y casos de control) y se publica con un renombrado atómico. Por defecto se
  conservan las dos versiones anteriores y, en esa publicación, la que estaba en
  servicio (sección 14).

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
| 2 | releases, sellos, escenas, álbumes y tracks | `labels` sale de lanzamientos reales y la reconstrucción cumple el tiempo |
| 2b | integración con Crate y actualización automática (sección 15) | Crate usa el catálogo sin pisar lo curado y un solo comando lo actualiza |
| 3 | taxonomía de tags con modelo frontera | mejora la precisión de géneros y escenas en la evaluación |
| 4 | Wikidata (adelantado), ampliación de Last.fm, artistas solo en Discogs | mejora `language`, `scene` y cobertura |
| 5 | AcousticBrainz, popularidad y similares por escuchas | licencias confirmadas |
| 6 | decidir si hace falta un respaldo con modelo | hay datos del registro de consultas sin cubrir |

Hay un plan de implementación para las fases 0 y 1 y otro para la fase 2.

## 11. Código existente

| Fichero (en `src/`) | Destino |
|---|---|
| `etl/streaming_tar.py` | se reutiliza |
| `etl/parse_*.py` | sustituidos por los extractores `etl/extract_*.py`; se conservan. Los lugares y el volcado de sellos de Discogs no tienen sustituto |
| `etl/incremental.py` | `content_hash` se reutiliza; las tablas de cambios solo las usan los importadores antiguos |
| `etl/aggregate_audio_features.py` | `extract_local_library` reutiliza su cálculo; salida a Parquet |
| `etl/enrich_lastfm.py` | se reutiliza en fase 4 |
| `merge/genre_normalizer.py` | se reutiliza |
| `merge/build_master_kb.py` | sustituido por la fusión nueva |
| `merge/build_music_entity_profiles.py` | los tracks reutilizan su consulta y su perfil; los álbumes tienen regla nueva (`merge/albums.py`). Su salida no cambia |
| `dataset/schema.py` | contrato de salida |
| `dataset/build_entity_sft_dataset.py` | aparcado |
| `distillation/` | se reorienta a taxonomía y evaluación |

## 12. Transición

Al escribir este diseño había dos importaciones activas, artistas de Discogs y releases
de MusicBrainz. La primera terminó el 2026-12-03 y la segunda se detuvo ese día sin
completarse. El catálogo no usa sus bases: como el importador antiguo de releases no
guardaba recordings ni pistas, `extract_mb_releases` leyó el volcado de nuevo.

## 13. Riesgos y preguntas abiertas

- **Licencias.** Discogs, Last.fm, Wikidata, MusicBrainz y AcousticBrainz tienen
  condiciones que hay que revisar antes de distribuir el catálogo. La página de
  descarga de AcousticBrainz no indica licencia.
- **AcousticBrainz** está discontinuado, con volcados de 2022, y no usa el mismo
  análisis que Crate.
- **Last.fm** solo cubre hoy 4.833 tracks y 2.334 artistas, por el puente de
  `lastfm_subset.zip`. La base de metadatos completa del Million Song Dataset podría
  ampliarlo; no se pudo verificar su disponibilidad.
- **Wikidata:** el riesgo del importador antiguo (descompresión `bz2` de Python sobre
  unos 100 GB) se resolvió con `extract_wikidata`, que descomprime en paralelo con
  `indexed_bzip2`; tarda alrededor de una hora.
- **Rust, pospuesto pero no descartado.** El 2026-12-03 un prototipo en Rust
  (`serde_json`, un hilo) parseó a 604–621 MB/s por núcleo y Python con `msgspec`
  tipado a 609–723 MB/s, frente a 88–93 MB/s con `json`. Se sigue en Python con
  `msgspec`. Reconsiderar Rust para Wikidata, para las releases de Discogs o si la
  reconstrucción no cumple su objetivo.
- **Disco:** con álbumes y tracks una versión ocupa 8,45 GB (2026-12-04; las de la fase 1,
  2,21 GB), y por defecto al publicar se conservan al menos tres.
- **Popularidad:** sin ella, el desempate de homónimos es aproximado.
- **Tiempo de reconstrucción:** extraer las fuentes nuevas o ampliadas de la fase 2
  costó 39,6 min el 2026-12-03; el 2026-12-04, la fusión 1.004 s y la publicación 416 s.
  La reconstrucción completa no se ha ejecutado de principio a fin: la estimación por
  etapas (`README.md`) ronda las 2 h 10 min.

## 14. Detalle de la fase 2

Aprobada el 2026-12-03 junto con su plan,
[`../plans/2026-12-03-catalog-phase-2.md`](../plans/2026-12-03-catalog-phase-2.md); las
escenas se añadieron como tarea ese día. El código está implementado y probado con datos
sintéticos, y el 2026-12-04 se construyó con los datos reales y se publicó
(`2026-12-03-5`: 3.054.869 artistas, 4.368.882 álbumes y 136.662 tracks, 8,45 GB). En la
aceptación, `labels` sale de lanzamientos y la memoria y la latencia cumplen. La
reconstrucción en menos de 12 h se midió después, en la primera actualización real
(2 h 52 min, sin descargar Discogs ni Wikidata). La precisión sigue sin medir y del
borrador de escenas solo hay una definición revisada.

- **Sellos:** lanzamientos oficiales de MusicBrainz y releases de Discogs no marcados
  `Unofficial Release`, por `release-group` o master distinto, unidos por el enlace de
  sello a Discogs. Wikidata queda como respaldo. Reglas completas en la sección 6.
- **Épocas:** un `release-group` sin ningún release oficial no cuenta.
- **Escenas** (decidido el 2026-12-03): una escena es un lugar, una época y un sonido,
  como Madchester o el punk del East Bay. Las subculturas y las ideologías no cuentan.
  Un diccionario versionado define nombre, alias, lugares, géneros y años. Solo se
  publican las definiciones revisadas. Un artista recibe la escena por tag o P135 si el
  nombre o un alias no es ya un género, un mood o un rasgo; si lo es, sigue votando como
  tal y la escena solo sale de la regla (los nueve nombres que ya reconocía la
  taxonomía se quedan como estaban). La regla, con la fuente `scene_rule` y confianza
  media (baja con `name_match`), solo vale para grupos: país igual (y ciudad, si el
  lugar la tiene), algún género de la escena, alguna década activa que solape sus años
  y un debut no posterior al último año. El debut es el menor entre el año de formación
  y el primer lanzamiento que cuenta para la época. Las personas y los demás tipos solo
  reciben escenas por tag o P135: su ciudad es la de nacimiento. Como máximo 5
  escenas, primero las de tag o P135. El rock radical vasco cuenta como escena aunque
  tenga identidad política (decidido el 2026-12-04) y es la primera definición revisada.
  El borrador (`src/merge/scenes.toml`, 105 escenas, 1 revisada) se revisa con
  `src.eval.scene_report`, que cuenta solo
  grupos con el tipo y el debut de un snapshot. Una definición descartada se deja con
  `reviewed = false`: una prueba exige entre 100 y 150 entradas.
- **Álbumes:** un `AlbumProfile` por `release-group` con título y un primer crédito
  conocido que no sea un artista comodín; géneros solo de sus propios tags y ediciones
  oficiales, como máximo 20. Las ediciones se ordenan por fecha; una fecha
  parcial cuenta como el final de su periodo (`1971` va después de todas las ediciones
  fechadas de 1971 y antes de 1972; `1971-08`, después de los días de agosto) y las
  que no tienen fecha van al final. Con la misma fecha van antes las que tienen lista de
  pistas, después las que tienen sello y después las del número de pistas y el conjunto
  de sellos más repetidos; el MBID solo desempata para que el orden sea determinista. La
  primera de ese orden da `track_count` y el sello; si las empatadas con ella discrepan,
  esa faceta baja un grado de confianza.
- **Tracks:** solo los de la biblioteca, con `TrackProfile`, enlazados por recording y
  release MBID (el del track o, si no tiene, el de su álbum). Publicar los ~41 M de
  grabaciones queda fuera. El artista sale de la identidad local (`artist_mbid` `null`
  con `local:<id>`; unido por nombre a MusicBrainz, o a la biblioteca sin el nombre
  exacto, confianza baja y `name_match` en `artist_mbid`); un artista comodín no es una
  identidad y deja `artist_key` y `artist_mbid` a `null`. `release_group_mbid` sale solo
  de `mb_release` por el release MBID. Los géneros se leen con la taxonomía del catálogo
  y los moods con la regla del audio local de los artistas; `entity_id`, deduplicación y
  confianza son los del constructor de perfiles anterior. Cada faceta no vacía lleva
  fuente y confianza en `facets_json`; `release_group_mbid` dice si el release MBID era
  del track o del álbum, con menos confianza en el segundo caso. Un `local_library` sin
  la tabla `tracks` detiene la fusión, y una extracción nueva de `local_library` solo
  sustituye a la anterior cuando termina.
- **Catálogo:** tablas `albums` y `tracks`; se conservan la versión nueva y las dos
  anteriores (`--keep-previous`), y la que estaba en servicio nunca se borra al
  publicar. Impiden publicar, y por tanto podar, una faceta no vacía sin fuente, unos
  recuentos de álbumes o tracks distintos de los del manifiesto (son los únicos que se
  comparan con él), menos artistas que `--min-artists` o menos álbumes que
  `--min-albums` (4.000.000; `0` publica a propósito un canónico sin álbumes). Las
  rutas están en la sección 7.

## 15. Fase 2b: integración con Crate y actualización automática

Estado: la entrega 1 (`crate-brain`) está implementada según su
[plan](../plans/2026-12-04-catalog-phase-2b-service.md); las demás están pendientes. La
primera actualización real se hizo el 2026-12-04, solo en local; no hay despliegue ni
temporizador instalado. Confirmado el 2026-12-03: Crate
consulta el catálogo bajo demanda y habrá «Infer facets» de álbum con géneros, década y
sello.
Confirmado el 2026-12-04: el servicio corre en el servidor de Crate en un contenedor
propio, las facetas de confianza baja se ocultan, la publicación en el servidor es
automática, «Infer facets» de álbum tiene respaldo con LLM y Crate habla con el
servicio por API REST. Se ejecuta después de la fase 2 y antes de las fases 3 a 5.
Requiere un plan por repositorio.
El diseño de
[facetas de artista, álbum y track](2026-12-05-facets-and-labels-design.md), aprobado el
2026-12-05, sustituye las secciones 15.5 a 15.7 y los sellos de la sección 6.

### 15.1 Punto de partida en Crate (comprobado el 2026-12-03)

- `library_artists` guarda MBID, país, área, fechas y tags; el enriquecimiento corre a
  diario y al entrar contenido nuevo.
- El MBID se toma del primero de cinco resultados de búsqueda por nombre con similitud
  de 80 o más (`app/crate/musicbrainz_ext.py`), así que puede ser erróneo.
- El PR #487, fusionado en `main` el 2026-12-03 (`ca057d8e1`), deja que un tag crudo se
  traduzca en un género y una faceta (`80s hardcore` → `hardcore punk` y época 1980s),
  añade facetas de artista (`scene`, `era`, `origin`, `label`) con confianza y
  procedencia, la acción «Infer facets» solo para revisión y su consumo en listas
  inteligentes, radio, Paths y mezclas de inicio. Añade las migraciones 173 a 178.
- «Infer facets» existe solo para artistas (tarea `infer_artist_facets`). Los álbumes
  tienen «Enrich» (`process_new_content`), sin inferencia de facetas.
- Los trabajos periódicos se declaran en `app/crate/scheduler.py`. La exploración no
  encontró un evento de «artista añadido» en el que apoyarse.

Medido sobre la copia local de la biblioteca, con el catálogo de la fase 1 (2026-12-03)
y con el de la fase 2 (`2026-12-03-5`, 2026-12-04):

| Artistas locales (1.140) con | Fase 1 | Fase 2 |
|---|---|---|
| géneros | 1.128 (1.080 con confianza alta o media) | 1.128 (1.080) |
| época | 1.101 | 1.101 |
| país | 1.077 | 1.077 |
| ciudad | 836 | 836 |
| sellos | 526, todos de confianza baja | 1.087, ninguno de confianza baja |
| escena | 27 | 15 |

De 11.806 álbumes, 10.306 tienen `release-group` MBID, 10.294 de ellos están en el
volcado y 8.403 tienen algún tag con votos positivos. Es el máximo de álbumes con
género antes de aplicar la taxonomía.

### 15.2 Objetivo y criterios de éxito

| Criterio | Objetivo propuesto |
|---|---|
| Artista nuevo con MBID correcto | sus facetas aparecen en menos de 24 h |
| Álbum con `release-group` MBID y datos en el catálogo | «Infer facets» propone géneros, década y sello sin llamar a ningún modelo |
| Datos manuales o aprobados sobrescritos | ninguno |
| Llamadas al catálogo dentro de una petición de usuario | ninguna |
| Catálogo apagado o sin configurar | Crate funciona igual que sin él |
| Actualización con volcados nuevos | un solo comando, sin intervención salvo fallo |

### 15.3 Motores y datos servidos

| Pieza | Motor | Uso |
|---|---|---|
| Construcción | Parquet y DuckDB | cada actualización, en la estación de trabajo |
| Catálogo servido | SQLite de solo lectura con FTS5 | consultas de la API |
| Datos aplicados a la biblioteca | Postgres de Crate | interfaz, radio, mezclas y listas |

Se usa SQLite porque en servicio nadie escribe: es un fichero (8,45 GB el publicado el
2026-12-04, con álbumes y tracks), no añade otro servidor de base de datos y se publica o
se revierte cambiando un enlace. La búsqueda por nombre no tolera erratas. La API no
tiene autenticación. El p95 de las consultas de artistas por MBID, nombre o búsqueda
parcial, medido en la estación de trabajo sobre el catálogo publicado el 2026-12-04,
está entre 1,0 y 2,6 ms; en el servidor no se ha medido.

| Ruta | Estado |
|---|---|
| `GET /v1/artists/{id}` | existe |
| `GET /v1/artists?q=` | existe |
| `GET /v1/albums/{rg_mbid}` | existe (fase 2) |
| `GET /v1/albums?artist=&q=` | existe (fase 2) |
| `GET /v1/artists/{id}/albums` | existe (fase 2) |
| `GET /v1/tracks/{recording_mbid o entity_id}` | existe (fase 2) |
| `POST /v1/artists/batch` | fase 2b: hasta 200 artistas con ID y nombre; indica si el nombre coincide con el nombre o un alias |
| `POST /v1/albums/batch` | fase 2b: hasta 200 álbumes con ID, título y artista; indica si coinciden |

Desde la fase 2, la respuesta de un álbum incluye en `meta` la primera fecha, si hay
release oficial y la confianza y las fuentes de cada faceta, entre ellas géneros, década
y sello.

### 15.4 Despliegue

- El catálogo se construye en la estación de trabajo, que tiene los volcados. El
  servidor solo recibe `catalog.sqlite`.
- `crate-brain` es un servicio más del compose de Crate, en su red interna, sin puerto
  publicado y con el catálogo montado en solo lectura.
- En este repositorio hacen falta una opción de dirección de escucha (hoy fija en
  `127.0.0.1`) y una imagen solo con las dependencias del servicio.
- La publicación copia a un temporal, verifica una suma y cambia el enlace. La API ya
  recoge el catálogo nuevo sin reiniciar.

**Canal:** API REST por HTTP en la red interna (decidido el 2026-12-04). Alternativas
consideradas:

| Canal | A favor | En contra |
|---|---|---|
| API REST por HTTP en la red interna | ya existe; Crate habla así con otros de sus contenedores; el catálogo cambia sin tocar Crate | un cliente HTTP y un salto de red |
| Fichero SQLite montado en los trabajadores de Crate | sin servicio ni red | Crate dependería del esquema, la resolución de nombres habría que moverla o duplicarla y cada cambio de fichero afecta a varios contenedores |
| Cola en Redis | reutiliza los trabajadores | pregunta y respuesta por cola es más compleja y no aporta nada con este volumen |
| gRPC | contrato tipado | herramientas nuevas sin beneficio a este volumen |

### 15.5 Consulta desde Crate

Cliente nuevo, desactivado si no hay URL configurada, con tiempos de espera. Todas las
llamadas salen de tareas en segundo plano, idempotentes y cancelables, y lo recibido se
guarda en Postgres.

| Momento | Qué pide | Qué hace con la respuesta |
|---|---|---|
| Enriquecimiento | el artista y los álbumes nuevos | aplica lo de confianza alta o media según la precedencia |
| «Infer facets» de artista | el artista | lo propone para revisión |
| «Infer facets» de álbum (nuevo) | el álbum | lo propone para revisión |
| Primera carga y cambio de `catalog_version` | la biblioteca, por lotes | refresca lo guardado |

Si el servicio no responde, la tarea sigue sin datos del catálogo y la entidad queda
pendiente. Un trabajo de mantenimiento diario reintenta lo pendiente y comprueba
`catalog_version`.

### 15.6 «Infer facets»

**Artista.** Se consulta primero el catálogo. Una dimensión (`scene`, `era`, `origin`,
`label`) queda cubierta si el catálogo da un valor de confianza alta o media. El LLM se
usa solo para las demás y recibe los valores del catálogo como datos de partida; si las
cuatro están cubiertas, no se llama. Los valores de confianza baja se muestran marcados
y no cubren la dimensión. Todo sale en el mismo diálogo de revisión con su origen
(fuentes o modelo) y nada se guarda sin aprobación. Sin catálogo, funciona como hoy.

Con escena en 15 de 1.140 artistas, casi todos seguirán llamando al LLM. La ganancia
inicial es que origen y época llegan con fuente, no hacer menos llamadas. Lo que el
catálogo no cubra alimenta la decisión de la fase 6.

**Álbum.** Función nueva en Crate, posterior a la fase 2:

- Géneros: de los tags propios del `release-group`; no se heredan del artista.
- Década: de la primera fecha del `release-group`, solo si la respuesta trae la faceta
  `decade`.
- Sello: los de la primera edición oficial.
- No hay escena.
- Sin `release-group` MBID se busca por MBID de artista y título; solo vale un
  candidato único y nunca se aplica sin revisión.
- Respaldo con LLM, como en artistas: solo para las dimensiones sin valor de confianza
  alta o media, con los valores del catálogo como datos de partida y siempre para
  revisión. Si las tres están cubiertas, no se llama. El enriquecimiento automático no
  llama al LLM.

### 15.7 Almacenamiento, precedencia e identidad

- Tabla propia con entidad (artista o álbum), faceta, valor, confianza, fuentes y
  versión de catálogo. No se escribe con la función que reemplaza el conjunto de
  facetas, porque borraría la curación, ni en `album_genres`, cuyo origen por defecto
  son los tags.
- Precedencia: manual, IA aprobada, catálogo con confianza alta o media, datos antiguos.
  Lo de confianza baja se guarda, pero no se muestra fuera de la revisión ni alimenta
  radio o mezclas.
- Correspondencia de artista: `era` desde las décadas, `origin` desde ciudad y país,
  `scene` y `label` directas, en minúsculas como en Crate. Género, mood, ritmo, rasgos
  y similares se guardan; usarlos queda para una entrega posterior.
- Si el nombre o el título no coincide con el MBID, no se aplica nada y la entidad queda
  listada para revisión.
- Antes de integrar, los ID `local:<id>` pasan a usar `entity_uid`, estable entre
  copias de la base.

### 15.8 Datos de la biblioteca hacia el catálogo

Hoy se necesita una copia completa de la base de producción. En su lugar, un trabajo de
Crate exportará en Parquet solo lo que usa `local_library`: artistas, audio agregado,
géneros y tracks. Así `crate-brain` deja de necesitar Postgres y el volcado completo.

### 15.9 Actualización automática

- Un comando único: comprobar volcados nuevos, descargar y verificar, extraer en un
  snapshot nuevo, fundir, construir, validar y publicar en local.
- La validación exige los casos de control y que ninguna faceta que el catálogo servido
  daba a 1.000 entidades o más caiga más de un 2 %; una caída buscada se permite faceta
  a faceta. Si algo falla, sigue en servicio el catálogo anterior.
- Cada etapa se reanuda. Un temporizador de usuario de `systemd` lo lanza una vez al
  mes e impide la suspensión mientras corre (una suspensión detuvo tres horas la
  extracción de Wikidata).
- Disco: no caben dos juegos completos de volcados. Cada fuente se sustituye después de
  verificar su descarga; se conservan dos snapshots. Este borrado se aprueba con el
  plan.
- La publicación en el servidor es automática: tras construir y validar, el mismo
  comando envía por `rsync` el catálogo y, después, su suma. Un proceso del servidor lo
  verifica, cambia el enlace, comprueba la salud del servicio y, si falla, vuelve al
  anterior; la estación lee el resultado. La credencial solo transfiere ficheros al
  directorio del catálogo y se guarda fuera del repositorio.
- En el servidor se conservan la versión nueva y la anterior. Con 8,45 GB por versión
  hacen falta unos 25 GB libres mientras se copia (estimación).

### 15.10 Entregas

1. `crate-brain`: rutas por lotes, opción de escucha, imagen, comando de actualización
   con publicación en el servidor y temporizador. El `meta` de álbum ya lo dio la
   fase 2.
2. Crate, artistas: tabla, cliente, consulta en el enriquecimiento y en «Infer facets»,
   sincronización y vista de administración de solo lectura. Parte del modelo de facetas
   del PR #487; sus migraciones van después de la 178.
3. Crate, álbumes: consulta en el enriquecimiento y «Infer facets» de álbum con
   respaldo LLM.
4. Crate y `crate-brain`: exportación de la biblioteca.
