# AGENTS.md

Instrucciones para los agentes que trabajen en `crate-brain`.

## Qué estamos construyendo

Un catálogo musical precalculado y una API que devuelven facetas de artistas, álbumes y
tracks de la biblioteca en milisegundos, sin GPU y con la mayor cobertura posible. Lee
antes de cambiar nada:

1. [`README.md`](README.md): estado real, comandos y limitaciones.
2. [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](docs/superpowers/specs/2026-12-03-music-catalog-service-design.md): diseño.

El SFT/QLoRA de un SLM está aparcado. No generes más datasets de entrenamiento ni
lances entrenamientos salvo que se pida.

## Reglas críticas

### Procesos y datos

- Antes de ejecutar un ETL, mira qué está corriendo:
  `ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep`.
- No detengas, reinicies ni relances una importación sin permiso expreso. Cada permiso
  vale para esa acción.
- Excepción aprobada con el plan de la fase 2b (2026-12-04): las ejecuciones mensuales
  del temporizador de actualización (`deploy/`), con sus borrados de volcados sustituidos,
  snapshots automáticos y catálogos antiguos. Activarlo lo hace el usuario. Reanudar o
  relanzar una ejecución fallida, o actualizar a mano, sigue necesitando permiso.
- Antes de decir que algo se puede reanudar, comprueba el checkpoint guardado (tabla o
  manifiesto) y que el proceso en memoria lo esté escribiendo. Un proceso lanzado antes
  de un cambio de código sigue ejecutando el código antiguo. Ya se perdió trabajo por
  no comprobarlo.
- No abras para escritura un DuckDB que otro proceso tenga en uso. Si está bloqueado,
  dilo; no inventes recuentos.
- Con importaciones activas, ejecuta análisis y pruebas con `nice -n 19 ionice -c3` y
  escribe en un directorio temporal.
- No borres ni sobrescribas nada de `data/` sin permiso. Comprueba el espacio libre
  antes de generar salidas grandes.
- La base de trabajo es el Postgres local (`127.0.0.1:55439`). No te conectes a
  servidores de producción sin una petición expresa en la conversación actual.

### Contrato con Crate

- Las métricas de `src/service/metrics.py` (`METRIC_NAMES`, tipos y valores de etiqueta)
  son un contrato que lee Crate. Cambiarlas exige cambiar Crate a la vez (su panel y sus
  reglas) y actualizar la tabla de «Métricas» del `README.md`.
- Una etiqueta nunca lleva un valor abierto (rutas pedidas, identificadores, consultas):
  solo conjuntos cerrados.
- Fusionar en `main` publica `ghcr.io/<owner>/crate-brain:<sha>` (`build-image.yml`).
  Fusionar, hacer push o lanzar un workflow requiere permiso expreso, y cada permiso
  vale para esa acción. Crate fija la imagen por el digest que imprime el trabajo.

### Memoria

- Prohibido cargar volcados completos (`json.load`, `ElementTree.parse`).
- Usa `tarfile` línea a línea (`src/etl/streaming_tar.py`), `iterparse` liberando el
  elemento y sus hermanos anteriores, `ijson`, DuckDB o SQLite.
- Para cargas masivas escribe lotes Arrow o Parquet. No uses `executemany` en DuckDB.

### Identidad

- `artist_mbid` es la clave canónica. Los nombres normalizados son el último recurso,
  solo con candidato único, y la unión se marca con confianza baja.
- Discogs se cruza desde las relaciones de MusicBrainz hacia `discogs.com/artist/<id>`.
- Wikidata se cruza por P434.
- La biblioteca local marca prioridad; nunca limita qué artistas se importan.
- Un artista local sin MBID se une por nombre solo con candidato único (`name_match`);
  si no, conserva `local:<entity_uid>`.
- Deduplica tracks por recording MBID, después por huella Chromaprint y por último por
  ID local.

### Veracidad

- No inventes facetas. Sin evidencia: `null` o `[]`.
- Cada faceta no vacía conserva fuente y confianza.
- `sonic_peers` sale solo de vectores Bliss. Otras similitudes van en otro campo.
- En solistas, `life-span` de MusicBrainz es nacimiento y muerte, no carrera.
- Los perfiles cumplen exactamente `ArtistProfile`, `AlbumProfile` y `TrackProfile`
  (`src/dataset/schema.py`). Cambiar esos contratos requiere aprobación.
- De `src/merge/scenes.toml` solo se publican las escenas con `reviewed = true`; no
  marques ninguna sin revisión del usuario. Las descartadas se quedan con
  `reviewed = false`. Aparte, los nueve nombres fijos de `SCENES`
  (`src/merge/taxonomy.py`) se publican desde tags y P135 sin pasar revisión:
  `madchester`, `detroit techno`, `seattle grunge`, `east bay punk`,
  `bristol trip hop`, `motown`, `riot grrrl`, `new york punk` y `c86`. Seis de ellos
  son además entradas sin revisar de `scenes.toml` (todos salvo `madchester`, `motown`
  y `riot grrrl`); su regla de lugar, época y sonido no se aplica hasta revisarlas.

### Servicios externos, secretos y publicación

- No envíes peticiones a Gemini ni a otra API de pago sin aprobación expresa.
  `run_gemini_pilot.py` solo envía con `--execute`; sin él es una simulación.
- Las claves van en variables de entorno, nunca en ficheros ni en el chat.
- `data/` y `.venv/` no se versionan. `crate-prod.dump` contiene datos de producción.
- No escribas en el repositorio direcciones de servidores, accesos ni datos personales.
- No publiques datos derivados antes de revisar las licencias de cada fuente.

## Forma de trabajar

- Cambios de arquitectura: diseño y plan aprobados antes de implementar.
- Código nuevo con pruebas en `tests/`. Prueba los parsers con muestras pequeñas, nunca
  con el volcado completo.
- Rust está pospuesto, no descartado: ver riesgos del diseño antes de proponerlo.
- Presenta las estimaciones como tales, separadas de lo medido.
- Al informar de un ETL indica: proceso, tiempo, último checkpoint confirmado y qué no
  se ha podido comprobar.
- Si cambias el estado, los comandos o las limitaciones, actualiza `README.md`.
- Documentación en español; código, identificadores, docstrings y mensajes en inglés.

## Convenciones de código

- Python con anotaciones de tipo y `from __future__ import annotations`.
- Un extractor por fuente en `src/etl/`, con `argparse` y reanudación desde el
  manifiesto de `src/etl/snapshot.py`.
- Los JSON de MusicBrainz se decodifican con estructuras tipadas de `msgspec`.
- Ejecuta desde la raíz como módulo: `.venv/bin/python -m src.…`.
- Escritura atómica: fichero temporal y renombrado.
- Modelos Pydantic estrictos (`extra="forbid"`) para todo lo que se publique.
- Dependencias en `requirements.txt` con límites de versión.

## Estructura

| Ruta | Contenido |
|---|---|
| `src/etl/` | extractores, snapshots y agregación acústica |
| `src/merge/` | taxonomía, escenas, evidencia, reglas de faceta y tablas canónicas |
| `src/catalog/`, `src/service/` | catálogo SQLite y API local |
| `src/eval/`, `eval/` | evaluación, informe de escenas y conjunto de referencia |
| `src/common/` | utilidades compartidas |
| `src/update/`, `src/publish/`, `deploy/` | actualización con volcados nuevos, envío y activación en el servidor |
| `src/dataset/` | contrato Pydantic; generadores ChatML aparcados |
| `src/distillation/` | piloto con Gemini |
| `data/`, `data/processed/` | volcados y derivados |

## Verificación

```sh
.venv/bin/pytest -q                                              # sin volcados ni Postgres
.venv/bin/python src/distillation/run_gemini_pilot.py --limit 3   # simulación, sin red
docker compose ps
```

Un cambio en extractores, reglas o catálogo se da por bueno cuando las pruebas pasan.
Para comprobarlo con datos reales, usa un directorio de snapshot nuevo.
