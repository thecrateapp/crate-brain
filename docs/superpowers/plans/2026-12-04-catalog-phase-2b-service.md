# Fase 2b, servicio y actualización automática: plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** dejar `crate-brain` listo para que Crate lo consuma desde un contenedor propio, y actualizar y publicar el catálogo con un solo comando programado.

**Architecture:** la API gana rutas por lotes y una imagen propia. Un paquete `src/update/` descubre, descarga y verifica volcados y encadena las etapas existentes con un fichero de estado. Un paquete `src/publish/` envía el catálogo por `rsync` y lo activa en el servidor con un proceso aparte que comparte imagen.

**Tech Stack:** Python 3.14, FastAPI, SQLite, DuckDB, httpx, rsync, Docker, systemd (unidades de usuario), pytest.

**Spec:** [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](../specs/2026-12-03-music-catalog-service-design.md), sección 15.

Este plan cubre la entrega 1 de la sección 15.10. Las entregas 2 y 3 (Crate) y la 4 (exportación de la biblioteca) tendrán su propio plan en el repositorio de Crate.

## Global Constraints

- Streaming y escritura en bloque; sin `executemany` en DuckDB; cada proceso ETL por debajo de 4 GB.
- `ArtistProfile`, `AlbumProfile` y `TrackProfile` (`src/dataset/schema.py`) no cambian.
- Toda faceta no vacía con fuente y confianza; sin evidencia `null` o `[]`.
- Ningún secreto, dirección de servidor ni acceso en el repositorio: el destino de publicación llega por variable de entorno.
- Ninguna tarea se conecta al servidor de producción. El primer despliegue lo hace el usuario o lo pide expresamente.
- Sin APIs de pago. Las peticiones de descarga se identifican con un `User-Agent` genérico, sin nombre ni correo.
- Pruebas con muestras sintéticas y sin red. La red solo se usa en las tareas 3 (imagen) y 10.
- No se borra ni sobrescribe nada de `data/` durante el desarrollo.
- Documentación en español; código, identificadores y mensajes en inglés.

## Decisiones que apruebas con el plan

| # | Decisión | Motivo | Alternativa |
|---|---|---|---|
| E1 | No se publica un catálogo si una faceta con 1.000 entidades o más cae más de un 2 % respecto al servido; una caída buscada se permite faceta a faceta | la sección 15.9 pide el límite sin definirlo | comparar solo el total |
| E2 | La estación envía el catálogo por `rsync` a un directorio de entrada y un proceso en el servidor lo verifica, activa y, si falla, deshace | la credencial solo puede escribir ficheros, no ejecutar órdenes | ejecutar órdenes remotas por SSH |
| E3 | **Cada volcado antiguo se borra de forma permanente** al verificar el nuevo, sin preguntar en cada actualización | no caben dos juegos (unos 145 GB; 176 GB libres) | conservar los antiguos y ampliar disco |
| E4 | De los snapshots que cree la actualización se conservan dos; **los anteriores se borran**. Los hechos a mano no se tocan | cada uno ocupa unos 10 GB | no borrar ninguno |
| E5 | **Un temporizador mensual lanza la actualización sin pedir permiso.** Si falla, no reintenta: relanzar es cosa tuya | encaja la automatización con la regla de `AGENTS.md` | lanzarla siempre a mano |
| E6 | Wikidata solo se actualiza si hay un volcado fechado cuyo fichero de sumas lo cubra; si no, se conserva el anterior | en el listado consultado el 2026-12-04 las sumas no cubrían el volcado completo | descargar sin verificar |
| E7 | Hasta la entrega 4 la biblioteca sale del Postgres local; si no responde, se reutiliza la anterior | la copia local solo es tan reciente como el último volcado de producción que restaures | detener la actualización |
| E8 | En el servidor quedan la versión nueva y la anterior; **las demás se borran** | 8,45 GB por versión | conservar más |

## Review Focus

1. Descarga cortada y reanudada cuando el volcado ha cambiado en origen: nunca se mezclan dos versiones (tarea 5).
2. Envío interrumpido: un fichero a medias en el directorio de entrada no se activa jamás (tareas 7 y 8).
3. Disco lleno a mitad de descarga o de construcción: el catálogo y el volcado anteriores siguen intactos (tareas 5 y 6).
4. Dos actualizaciones a la vez, o el temporizador sobre una ejecución manual: la segunda no arranca (tarea 6).
5. El servicio no vuelve sano tras activar: se restaura la versión anterior y queda constancia (tarea 7).

---

### Task 1: Identificadores locales estables

**Files:** Modify `src/etl/extract_local_library.py`, `src/merge/evidence.py`, `src/merge/tracks.py` y sus pruebas.

**Interfaces:**
- `local_library.artists` gana `entity_uid: str`; `local_library.tracks` gana `entity_uid: str`.
- Claves: `local:<entity_uid del artista>`; `local-track:<entity_uid del track>`.

- [ ] **Step 1: pruebas**

```python
def test_artist_without_mbid_is_keyed_by_entity_uid(ev):
    assert "local:0b0e7d2c-0000-0000-0000-000000000001" in ev

def test_track_without_recording_or_fingerprint_is_keyed_by_entity_uid(tracks):
    assert tracks["bare"].entity_id == "local-track:0b0e7d2c-0000-0000-0000-000000000002"

def test_library_without_entity_uid_stops_the_merge(old_library_snapshot, work_db):
    with pytest.raises(SourceError, match="re-extract"):
        list(iter_evidence(old_library_snapshot, work_db))
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar; los ID numéricos se siguen usando para los cruces internos.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan.
- [ ] **Step 5:** commit `feat: key local library entities by entity uid`.

### Task 2: Rutas por lotes

**Files:** Create `src/service/batch.py`, `tests/service/test_batch.py`; Modify `src/service/app.py`, `README.md`.

**Interfaces:**
- `POST /v1/artists/batch` con `{"items": [{"id": str, "name": str}]}`.
- `POST /v1/albums/batch` con `{"items": [{"id": str, "title": str, "artist": str}]}` (`id` es el `release-group`).
- Respuesta: `{"catalog_version": str, "results": [...]}` en el orden pedido. Cada resultado: `id`, `status` (`found`/`not_found`), `profile`, `meta` y `name_match` (artistas) o `title_match` y `artist_match` (álbumes); los `match` son `null` en `not_found`.
- `batch.MAX_ITEMS = 200`.

Reglas: un nombre coincide si, normalizado, es un nombre o alias del artista; el artista de un álbum, si es nombre o alias de su `artist_mbid`. Los no encontrados van al registro de consultas. Toda la petición se lee de la misma versión del catálogo.

- [ ] **Step 1: pruebas**

```python
def test_results_keep_request_order_and_flag_names(client):
    body = post(client, "/v1/artists/batch", [{"id": MBID, "name": "Bowie"}, {"id": "nope", "name": "x"}])
    assert [(r["status"], r["name_match"]) for r in body["results"]] == [("found", True), ("not_found", None)]

def test_wrong_name_for_a_known_id_is_flagged(client):
    assert post(client, "/v1/artists/batch", [{"id": MBID, "name": "Someone Else"}])["results"][0]["name_match"] is False

def test_album_flags_title_and_artist(client):
    r = post(client, "/v1/albums/batch", [{"id": RG, "title": "Tago Mago", "artist": "Other"}])["results"][0]
    assert (r["title_match"], r["artist_match"]) == (True, False)

@pytest.mark.parametrize("count", [0, 201])
def test_item_count_limits(client, count):
    assert client.post("/v1/artists/batch", json={"items": [{"id": "a", "name": "b"}] * count}).status_code == 422
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar con consultas `IN` por lote, no una por elemento.
- [ ] **Step 4:** `.venv/bin/pytest tests/service -q` → pasan.
- [ ] **Step 5:** commit `feat: batch lookups for artists and albums`.

### Task 3: Dirección de escucha e imagen

**Files:** Create `requirements-service.txt`, `Dockerfile`, `.dockerignore`, `tests/service/test_image_requirements.py`; Modify `src/service/app.py`, `README.md`.

**Interfaces:**
- `app.parser() -> argparse.ArgumentParser`, con `--host` (por defecto `127.0.0.1`).
- La imagen contiene `src/` y las dependencias de `requirements-service.txt` (`fastapi`, `uvicorn`, `pydantic`, `httpx`), con los mismos límites de versión que `requirements.txt` (no necesita `rsync`: los ficheros llegan al volumen desde el anfitrión); arranca la API en `0.0.0.0:8077` con el catálogo en `/catalog/catalog.sqlite`; usuario sin privilegios.

- [ ] **Step 1: pruebas**

```python
def test_service_requirements_are_a_subset_with_the_same_bounds():
    assert lines("requirements-service.txt") <= lines("requirements.txt")

def test_service_imports_only_what_the_image_installs():
    assert third_party_roots("src.service.app") <= installed_closure("requirements-service.txt")

def test_host_defaults_to_loopback():
    assert parser().parse_args([]).host == "127.0.0.1"
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar. `.dockerignore` excluye `data/`, `.venv/`, `.git/` y `eval/`.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan; `docker build -t crate-brain:dev .` termina.
- [ ] **Step 5:** commit `feat: container image for the catalog service`.

### Task 4: Límite de caída de cobertura

**Files:** Create `src/catalog/coverage.py`, `tests/catalog/test_coverage.py`; Modify `src/catalog/build.py`.

**Interfaces:**
- `coverage.measure(db: sqlite3.Connection) -> dict[str, int]` con claves `artists.<faceta>`, `albums.<faceta>`, `tracks.<faceta>`.
- `coverage.regressions(old: dict, new: dict, *, max_drop: float = 0.02, floor: int = 1000, allow: Sequence[str] = ()) -> list[str]`.
- La cobertura se guarda en `meta` (`coverage`, JSON); si el catálogo de referencia no la tiene, se mide de sus tablas.
- `build(..., baseline: Path | None = None, allow_drop: Sequence[str] = ())`. CLI: `--baseline PATH` (por defecto, el servido en `--out-dir`), `--no-baseline`, `--allow-drop CLAVE` (repetible).

- [ ] **Step 1: pruebas**

```python
def test_drop_over_two_percent_is_a_regression():
    assert regressions({"artists.genres": 10_000}, {"artists.genres": 9_799}) == ["artists.genres"]

def test_small_facets_and_allowed_ones_are_ignored():
    old = {"artists.mood": 999, "artists.scene": 5000}
    assert regressions(old, {"artists.mood": 0, "artists.scene": 100}, allow=("artists.scene",)) == []

def test_vanished_facet_is_a_regression():
    assert regressions({"albums.labels": 5000}, {}) == ["albums.labels"]

def test_regressing_candidate_is_not_published_and_nothing_is_pruned(canonical, served, out):
    before = versions(out)
    with pytest.raises(CatalogError, match="artists.genres"):
        build(canonical, out, 1, [], baseline=served)
    assert versions(out) == before
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar contando durante la carga, sin segunda pasada sobre el candidato.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan.
- [ ] **Step 5:** commit `feat: refuse catalogs that lose coverage`.

### Task 5: Volcados: descubrir, descargar y verificar

**Files:** Create `src/update/__init__.py`, `src/update/sources.py`, `src/update/download.py`, `tests/update/test_sources.py`, `tests/update/test_download.py`.

**Interfaces:**
- `DumpFile(name: str, url: str, algorithm: str, digest: str, target: str)`; `Release(source: str, version: str, files: tuple[DumpFile, ...])`.
- `sources.musicbrainz(fetch)`, `sources.discogs(fetch, today)`, `sources.wikidata(fetch) -> Release | None`; `fetch: Callable[[str], str]`.
- `download.fetch_file(dump: DumpFile, data_dir: Path, client: httpx.Client, *, margin_bytes: int = 40 * 10**9) -> Path`; errores como `DownloadError`.

Orígenes (consultados el 2026-12-04):
- MusicBrainz: `https://data.metabrainz.org/pub/musicbrainz/data/json-dumps/LATEST` da el directorio; `SHA256SUMS` con líneas `<hex> *<nombre>`. Ficheros: `artist`, `release-group`, `release`, `label` (`.tar.xz`).
- Discogs: `https://data.discogs.com/?download=data%2F<año>%2F<fichero>`; ficheros `discogs_AAAAMM01_{artists,masters,releases}.xml.gz` y `discogs_AAAAMM01_CHECKSUM.txt` (`<hex>  <nombre>`; SHA-256 deducido de la longitud). Si el mes en curso no está, el anterior.
- Wikidata: directorios `https://dumps.wikimedia.org/wikidatawiki/entities/AAAAMMDD/`; se elige el más reciente cuyo `wikidata-AAAAMMDD-sha1sums.txt` liste un `…-all.json.bz2`; destino `latest-all.json.bz2` (E6).

Reglas: se descarga a `<data>/downloads/<nombre>.<digest[:12]>.part` y se reanuda con `Range` solo ese fichero; con el digest correcto se renombra sobre el destino y, en Discogs, se borra el volcado anterior del mismo tipo (E3). Sin espacio para el fichero más el margen, no se empieza. Sin suma publicada, no se descarga. Un volcado cuyo destino ya tiene ese digest registrado no se vuelve a bajar.

- [ ] **Step 1: pruebas**

```python
def test_musicbrainz_checksum_lines_with_asterisk():
    assert (release.files[0].digest, release.files[0].target) == ("a" * 64, "artist.tar.xz")

def test_discogs_falls_back_to_previous_month():
    assert discogs(fetch_only_november, date(2026, 12, 1)).version == "20261101"

def test_wikidata_without_a_covering_checksum_is_none():
    assert wikidata(fetch_lexemes_only) is None

def test_wrong_digest_keeps_the_old_file(tmp_path):
    with pytest.raises(DownloadError):
        fetch_file(bad_digest, tmp_path, client)
    assert (tmp_path / "artist.tar.xz").read_bytes() == b"old"

def test_interrupted_download_keeps_the_old_file_and_the_part(tmp_path):
    with pytest.raises(DownloadError):
        fetch_file(dump, tmp_path, client_that_drops_midway)
    assert (tmp_path / "artist.tar.xz").read_bytes() == b"old" and list(tmp_path.glob("downloads/*.part"))

def test_changed_upstream_starts_a_new_part(tmp_path):
    fetch_file(newer, tmp_path, client)                 # a part of the older digest exists
    assert client.ranges == [None]

def test_not_enough_space_requests_nothing(tmp_path):
    with pytest.raises(DownloadError, match="space"):
        fetch_file(dump, tmp_path, client, margin_bytes=10**18)
    assert client.ranges == []
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar con `httpx` en streaming.
- [ ] **Step 4:** `.venv/bin/pytest tests/update -q` → pasan.
- [ ] **Step 5:** commit `feat: discover, download and verify dumps`.

### Task 6: Orquestador de la actualización

**Files:** Create `src/update/pipeline.py`, `src/update/run.py`, `tests/update/test_pipeline.py`.

**Interfaces:**
- `pipeline.Stage(name: str, run: Callable[[Context], None])`; `pipeline.execute(stages, state_path: Path) -> State`; `AlreadyRunning`.
- `python -m src.update.run [--check] [--resume AAAA-MM-DD] [--no-publish] [--data data]`.
- Estado en `data/processed/update/<AAAA-MM-DD>/state.json`; snapshot en `data/processed/snapshots/auto/<AAAA-MM-DD>/`.

Etapas, en orden: descubrir; descargar cada fuente; extraer cada fuente; biblioteca (E7); `build_canonical`; `catalog.build` con el límite de cobertura; publicar (tarea 8); podar snapshots automáticos (E4).

Reglas: un cerrojo de fichero impide dos ejecuciones; una etapa terminada no se repite al reanudar; una fuente se reutiliza del snapshot anterior (enlaces duros) solo si coinciden volcado, tamaño y huella del código del extractor; sin ninguna fuente nueva no se construye; al fallar se detiene sin reintentar y el catálogo servido no cambia. `--check` solo descubre y escribe qué haría, cuánto bajaría y cuánto disco hay.

- [ ] **Step 1: pruebas**

```python
def test_completed_stages_are_skipped_on_resume(tmp_path):
    assert calls == ["a", "b", "b"]                     # b failed once; a ran only once

def test_second_run_cannot_take_the_lock(tmp_path):
    with held_lock(tmp_path), pytest.raises(AlreadyRunning):
        execute(stages, tmp_path / "state.json")

def test_unchanged_source_with_same_extractor_is_linked(previous, new):
    assert os.stat(new_part).st_ino == os.stat(old_part).st_ino

def test_changed_extractor_forces_extraction(previous_with_old_code):
    assert "extract:mb_artist" in executed

def test_nothing_new_builds_nothing(tmp_path):
    assert executed == ["discover"]

def test_failed_download_stops_before_any_build(tmp_path):
    assert not any(name.startswith(("extract", "build", "publish")) for name in executed)

def test_pruning_keeps_two_auto_snapshots_and_ignores_manual_ones(snapshots):
    assert remaining == {"auto/2027-02-01", "auto/2027-03-01", "phase2b/2026-12-03"}
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar lanzando cada etapa pesada como subproceso `python -m …`, con su registro y su memoria máxima en el estado.
- [ ] **Step 4:** `.venv/bin/pytest tests/update -q` → pasan.
- [ ] **Step 5:** commit `feat: resumable catalog update pipeline`.

### Task 7: Activación en el servidor

**Files:** Create `src/publish/__init__.py`, `src/publish/activate.py`, `tests/publish/test_activate.py`.

**Interfaces:**
- Directorio: `<root>/incoming/`, `<root>/catalog-<versión>.sqlite`, `<root>/catalog.sqlite`, `<root>/status/status.json`.
- Señal de envío completo: `incoming/<fichero>.sha256` con la suma del fichero.
- `Status(version: str, state: Literal["active", "rejected", "rolled_back"], detail: str)`.
- `activate.activate_once(root: Path, health: Callable[[], str], *, timeout_s: float = 60) -> Status | None`.
- `python -m src.publish.activate --root /catalog --health-url URL --interval 30`.

Reglas: sin `.sha256` no se toca nada; con suma distinta se borra solo lo recibido y se marca `rejected`; el cambio de enlace es atómico; si `health` no devuelve la versión nueva a tiempo, se restaura el enlace anterior y se marca `rolled_back`; tras activar quedan la nueva y la anterior (E8); solo se borran ficheros `catalog-AAAA-MM-DD[-N].sqlite`.

- [ ] **Step 1: pruebas**

```python
def test_file_without_checksum_is_left_alone(root):
    assert activate_once(root, health) is None and (root / "incoming" / NAME).exists()

def test_checksum_mismatch_is_rejected_and_served_version_stays(root):
    assert (activate_once(root, health).state, served(root)) == ("rejected", OLD)

def test_unhealthy_service_is_rolled_back(root):
    assert (activate_once(root, lambda: "old", timeout_s=0).state, served(root)) == ("rolled_back", OLD)

def test_activation_keeps_new_and_previous_only(root_with_three):
    activate_once(root_with_three, healthy)
    assert catalogs(root_with_three) == [OLD, NEW]
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/publish -q` → pasan.
- [ ] **Step 5:** commit `feat: verify and activate received catalogs`.

### Task 8: Envío desde la estación

**Files:** Create `src/publish/push.py`, `tests/publish/test_push.py`; Modify `src/update/run.py`.

**Interfaces:**
- `push.push(catalog: Path, target: str, *, run=subprocess.run, timeout_s: float = 1800) -> Status`; errores como `PushError`.
- Destino: variable `CRATE_BRAIN_PUSH_TARGET` (destino de `rsync`, local o remoto). Sin ella, la etapa de publicación se salta y se dice.
- `python -m src.publish.push --catalog PATH`.

Reglas: `rsync --partial` del catálogo a `incoming/`; la suma se envía **después** y solo si el primero terminó bien; luego se lee `status/status.json` hasta ver esa versión; `rejected`, `rolled_back` o sin respuesta son error.

- [ ] **Step 1: pruebas**

```python
def test_checksum_is_sent_only_after_the_catalog(recorder):
    push(catalog, "dest:", run=recorder)
    assert [Path(u).suffix for u in recorder.uploaded] == [".sqlite", ".sha256"]

def test_failed_upload_sends_no_checksum(failing):
    with pytest.raises(PushError):
        push(catalog, "dest:", run=failing)
    assert len(failing.uploaded) == 1

@pytest.mark.parametrize("state", ["rejected", "rolled_back"])
def test_bad_activation_is_an_error(answering, state):
    with pytest.raises(PushError, match=state):
        push(catalog, "dest:", run=answering(state))

def test_end_to_end_between_local_directories(tmp_path, activator_thread):   # real rsync
    assert push(catalog, f"{tmp_path}/server/").state == "active"
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan.
- [ ] **Step 5:** commit `feat: push the catalog and wait for activation`.

### Task 9: Despliegue y programación

**Files:** Create `deploy/README.md`, `deploy/compose.example.yml`, `deploy/systemd/crate-brain-update.service`, `deploy/systemd/crate-brain-update.timer`, `tests/deploy/test_units.py`; Modify `AGENTS.md`, `README.md`.

- Compose de ejemplo: servicio `crate-brain` (API, catálogo en solo lectura, sin puertos publicados) y `crate-brain-activator` (misma imagen, catálogo en escritura), en la red interna.
- `deploy/README.md`: preparar el directorio del servidor, una clave limitada con `rrsync` a ese directorio, la variable de destino en un fichero de entorno fuera del repositorio y unos 25 GB libres. Sin direcciones.
- Temporizador mensual con `Persistent=true`; el servicio usa `systemd-inhibit --what=sleep:idle` y no declara `Restart`.
- `AGENTS.md`: la ejecución del temporizador está autorizada por este plan; relanzar tras un fallo sigue necesitando permiso.

- [ ] **Step 1: pruebas**

```python
def test_update_unit_never_restarts_itself():
    assert "Restart=" not in unit("crate-brain-update.service")

def test_api_service_publishes_no_port_and_mounts_read_only(compose):
    api = compose["services"]["crate-brain"]
    assert "ports" not in api and api["volumes"][0].endswith(":ro")

def test_no_server_addresses_in_deploy_files(deploy_text):
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", deploy_text.replace("0.0.0.0", ""))
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar. El temporizador no se instala ni se activa.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan.
- [ ] **Step 5:** commit `feat: deployment example and monthly update timer`.

### Task 10: Aceptación

- [ ] **Step 1:** `python -m src.update.run --check` contra los orígenes reales: informar de versiones encontradas, bytes a descargar, disco y qué origen no se puede verificar. No descarga volcados.
- [ ] **Step 2:** construir la imagen, arrancar en local los dos servicios con un catálogo sintético y publicar en ellos con `src.publish.push`; comprobar la activación y la vuelta atrás.
- [ ] **Step 3:** extraer `local_library` en un directorio temporal fuera de `data/` y comprobar que ningún identificador local es numérico.
- [ ] **Step 4:** medir las dos rutas por lotes con 200 elementos sobre el catálogo publicado: p95 menor de 500 ms (objetivo nuevo).
- [ ] **Step 5:** actualizar la documentación; commit; revisión independiente de la rama.

**Resultado (2026-12-04):**

- Step 1: `--check` encontró MusicBrainz `20261202-001001`, Discogs `20261201` y Wikidata `20261130`, los tres con suma (la consulta previa solo había mirado el directorio del día 2, sin el volcado completo). Como máximo 144,2 GB; 188,7 GB libres. No escribió nada en `data/`.
- Step 2: con los contenedores en local, sin catálogo la API responde 503; dos publicaciones activas (21 y 31 s) y una rota deshecha a los 60 s.
- Step 3: extracción temporal de la biblioteca: 136.662 tracks, 1.806 con clave de artista local y 14.261 identificados como `local-track`, todos UUID; datos borrados después.
- Step 4: 100 peticiones de 200 elementos sobre el catálogo publicado: p95 72 ms (artistas) y 92 ms (álbumes). Cumplido.

**Autorrevisión de la rama** (sin subagentes, a petición del usuario): un fallo importante corregido (los restos de una ejecución fallida desplazaban en la poda al último snapshot completado).

## Menores aplazados

- Un fichero de señal que no sea texto hace caer en bucle al activador en vez de rechazarlo.
- Si el activador muere entre el cambio de enlace y la poda, queda un catálogo antiguo de más en el servidor.
- Una ejecución terminada sin destino de publicación cuenta como hecha: configurar el destino después no envía nada hasta que haya volcados nuevos, salvo con `src.publish.push` a mano.
- La primera publicación compara con un catálogo sin cobertura guardada y la mide de sus tablas, lo que añade minutos.

## Fuera de este plan

- La primera actualización real (descarga unos 145 GB y borra los volcados actuales) y el primer despliegue en el servidor: cada uno con tu permiso expreso.
- El cliente, las tablas, «Infer facets» y la exportación en Crate.
- La revisión de licencias, necesaria antes de distribuir el catálogo a terceros.
