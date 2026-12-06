# Crate: facetas del catálogo para artistas. Plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Objetivo:** Crate consulta `crate-brain` en segundo plano, guarda sus facetas de artista (`origin`, `era`, `scene`, `label`) en una tabla propia con confianza y fuentes, las aplica según una política configurable (con vista previa y deshacer) y las ofrece en «Infer facets» antes de llamar a ningún LLM.

**Arquitectura:** un cliente HTTP opcional (desactivado sin URL) alimenta un motor puro que calcula cambios (`add`, `update`, `remove`) respetando lo curado y lo rechazado. Los cambios se agrupan en lotes que se pueden previsualizar, aplicar y deshacer. Las facetas activas del catálogo entran en la vista `artist_facet_assignments`, que ya leen la radio, los recorridos, las listas inteligentes y las mezclas de inicio, así que esos consumidores no cambian.

**Stack:** Python 3 (`httpx`, SQLAlchemy con SQL en `crate/db/`, Dramatiq), Postgres, React 19 + Vite + Vitest.

**Repositorio de destino:** `/home/diego/Code/Ninja/crate`, en una rama nueva desde `main` (hoy está en `fix/home-facet-mix-profile`). La entrega 2 del diseño; las entregas 3 (álbumes y tracks) y 5 (despliegue) tienen su propio plan.

**Spec:** [`docs/superpowers/specs/2026-12-05-facets-and-labels-design.md`](../specs/2026-12-05-facets-and-labels-design.md), secciones 5, 8, 9.1 a 9.3 y 11; sustituye las secciones 15.5 a 15.7 del [diseño del catálogo](../specs/2026-12-03-music-catalog-service-design.md). Aprobado el 2026-12-05.

## Contrato del servicio que se consume

`POST /v1/artists/batch`, hasta 200 elementos `{"id": <mbid>, "name": <nombre>}`. Respuesta:

```json
{"catalog_version": "2026-12-05",
 "results": [{"id": "…", "status": "found" | "not_found", "name_match": true | false | null,
              "profile": {…}, "meta": {"facet_values": [
                {"dimension": "origin|era|scene|label", "slug": "irun", "name": "Irun",
                 "confidence": "high|medium|low", "sources": ["discogs", "mb"],
                 "role": "original" (solo label), "label_mbid": "…" (solo label)}]}}]}
```

`GET /v1/health` devuelve `catalog_version`. Un artista sin `facet_values` útiles no es un error. Un catálogo anterior a la entrega 1 no trae `meta.facet_values`: se trata como «sin facetas».

## Global Constraints

- Toda llamada al catálogo sale de una tarea en segundo plano (cola `maintenance`), nunca de un manejador de petición; las tareas son idempotentes y cancelables (`is_cancelled`).
- Sin URL configurada (`CRATE_BRAIN_URL`), el cliente está desactivado, las tareas programadas no se encolan y Crate funciona como hoy.
- Nunca se usa `replace_artist_facets` para valores del catálogo, y los valores `manual` o `ai_inference` no se tocan.
- Nivel mínimo por defecto `medium` por dimensión. Lo de nivel `low` se guarda con `active = false`: no se muestra fuera de la revisión ni alimenta radio, recorridos o mezclas.
- Lotes de 200 como máximo (`MAX_ITEMS` del servicio), con timeout y tope de tamaño de respuesta.
- Nombres en minúsculas y slug con `slugify_facet` (`crate/genre_facets.py:35`); como máximo 12 facetas por artista, con preferencia manual, `origin`, `scene`, `label`, `era`.
- Si `status = not_found` o `name_match = false`, no se aplica nada: la entidad queda en la lista de revisión.
- La clave de la entidad es `library_artists.id`, no `entity_uid` (cambia al aprender un MBID).
- Reglas de Crate (`AGENTS.md`, `db/AGENTS.md`): SQL solo en `crate/db/`, `queries/` solo lee, no se añaden exportaciones a `crate/db/__init__.py`, `__all__` explícito en cada módulo, migraciones inmutables e idempotentes con el DDL en `db/schema_sections/`. Las migraciones nuevas son la 179 y la 180.
- Verificación: `cd app && ../.venv/bin/python -m pytest <fichero> -q`; `uv run ruff check app/crate app/tests`; `uv run ruff format --check app/crate app/tests`; `uv run pyright`; `npm run --workspace=app/ui lint|typecheck|test|build`.

## Review Focus

1. **MBID equivocado.** `name_match = false` o `not_found`: no se aplica nada y la entidad aparece en la lista de revisión (tareas 5 y 7).
2. **Catálogo caído o lento a mitad de un barrido.** Lo ya aplicado se mantiene, la entidad queda `pending` y se reintenta; no se retira ningún valor por no haber recibido respuesta (tareas 5 y 6).
3. **Valor rechazado en la revisión.** Ningún barrido, refresco ni enriquecimiento lo repone hasta que se deshaga el rechazo (tareas 2, 5 y 8).
4. **Curación intacta.** Un valor manual o de IA aprobada no se duplica ni se retira; un valor que el catálogo deja de dar solo se retira si es de origen catálogo (tarea 5).
5. **Más de 12 valores y fusión de artistas.** El tope respeta la preferencia indicada, y fusionar dos artistas no pierde ni rompe sus valores del catálogo (tareas 5 y 10).

---

### Task 1: Migraciones 179 y 180 y tablas

**Files:**
- Create: `app/crate/db/schema_sections/catalog_facets_v179.py`, `app/crate/db/schema_sections/artist_facet_assignments_v180.py`
- Create: `app/crate/db/migrations/versions/179_catalog_facets.py`, `180_artist_facet_assignments_catalog.py`
- Modify: `app/crate/db/schema_bootstrap.py` (llamadas junto a las líneas 223-251)
- Test: `app/tests/test_catalog_facets_migration.py`, `app/tests/test_crate_schema_definition.py` (cabeza `180`)

**Interfaces:**
- Produces, tablas:
  - `library_artist_catalog_facets(artist_id BIGINT REFERENCES library_artists(id) ON DELETE CASCADE, dimension, slug, name, confidence, sources JSONB, role TEXT NULL, label_mbid TEXT NULL, active BOOLEAN NOT NULL, catalog_version TEXT NOT NULL, batch_id BIGINT NULL, updated_at TIMESTAMPTZ, PRIMARY KEY (artist_id, dimension, slug))`, con los mismos CHECK de `library_artist_facets` para `dimension`, `slug` y `confidence`, e índice `(dimension, slug, artist_id) WHERE active`.
  - `library_artist_catalog_rejections(artist_id, dimension, slug, rejected_at, PRIMARY KEY (artist_id, dimension, slug))`.
  - `library_artist_catalog_state(artist_id BIGINT PRIMARY KEY, status` en `found|not_found|mismatch|pending|error`, `name_match BOOLEAN NULL, catalog_version TEXT NULL, checked_at TIMESTAMPTZ, error_code TEXT NULL)`.
  - `catalog_facet_batches(id BIGSERIAL, kind` en `sweep|refresh|enrichment|policy`, `mode` en `auto|review`, `status` en `previewed|applied|undone|failed`, `catalog_version, created_at, applied_at, undone_at, summary JSONB)`.
  - `catalog_facet_batch_changes(batch_id REFERENCES catalog_facet_batches ON DELETE CASCADE, artist_id, dimension, slug, action` en `add|update|remove`, `before JSONB NULL, after JSONB NULL, PRIMARY KEY (batch_id, artist_id, dimension, slug))`.
- Produce, vista: `artist_facet_assignments` (`CREATE OR REPLACE`) igual que la v176 más `UNION SELECT artist_id, dimension, slug, name FROM library_artist_catalog_facets WHERE active`. La v176 no se edita.

- [ ] **Step 1: tests que fallan.** `test_catalog_facets_migration_matches_bootstrap`: con `RecordingExecutor` (`tests/test_agent_access_migration.py:13`), `migration.upgrade()` emite las sentencias de la sección, y estas aparecen en `create_schema(bootstrap)`; ídem la 180. `test_revisions`: `(revision, down_revision)` son `("179", "178")` y `("180", "179")`. `test_schema_head`: `get_heads() == ["180"]`.
- [ ] **Step 2:** `cd app && ../.venv/bin/python -m pytest tests/test_catalog_facets_migration.py tests/test_crate_schema_definition.py -q`. Esperado: FALLA.
- [ ] **Step 3:** implementar las secciones (`create_…_schema(cur)` y `drop_…_schema(cur)`, idempotentes) y los envoltorios `upgrade`/`downgrade` según el patrón de la 175.
- [ ] **Step 4:** con `pg_db`, `test_view_includes_only_active_catalog_rows`: tres filas del catálogo (una `active`, una no, una de otro artista); la vista devuelve solo la activa y mantiene las filas de `library_artist_facets` y las derivadas de tags.
- [ ] **Step 5:** misma orden de tests. Esperado: PASA. Commit `feat(db): add catalog facet tables and widen artist facet assignments`.

### Task 2: Repositorio y consultas de facetas del catálogo

**Files:**
- Create: `app/crate/db/repositories/catalog_facets.py`, `app/crate/db/queries/catalog_facets.py`
- Test: `app/tests/test_catalog_facets_repository.py`

**Interfaces:**
- Produces (repositorio, todas con `session: Session | None = None`):
  - `create_batch(kind: str, mode: str, catalog_version: str) -> int`
  - `record_changes(batch_id: int, changes: Sequence[dict]) -> None` (cada cambio: `artist_id, dimension, slug, action, before, after`)
  - `apply_batch(batch_id: int, *, active_by_dimension: Mapping[str, set[str]]) -> dict` (escribe en `library_artist_catalog_facets` con `batch_id`, fija `active` según la confianza permitida por dimensión, estado `applied`, devuelve el resumen)
  - `undo_batch(batch_id: int) -> dict` (restaura `before`; solo si el lote está `applied`)
  - `reject(artist_id: int, values: Sequence[tuple[str, str]]) -> None`, `clear_rejection(artist_id: int, dimension: str, slug: str) -> None`
  - `set_state(artist_id: int, status: str, *, catalog_version: str | None, name_match: bool | None, error_code: str | None = None) -> None`
  - `reevaluate_active(active_by_dimension: Mapping[str, set[str]]) -> int` (tras cambiar la política)
- Produces (consultas, solo lectura): `artists_for_sweep(after_id: int, limit: int) -> list[dict]` (`id, name, mbid`), `catalog_rows(artist_ids: Sequence[int]) -> dict[int, list[dict]]`, `curated_values(artist_ids) -> dict[int, set[tuple[str, str]]]` (de `library_artist_facets`), `rejected_values(artist_ids) -> dict[int, set[tuple[str, str]]]`, `states(status: str, limit: int, offset: int) -> list[dict]`, `batch(batch_id: int) -> dict`, `batches(limit: int) -> list[dict]`, `batch_changes(batch_id: int, limit: int, offset: int) -> list[dict]`, `status_counts() -> dict`.

- [ ] **Step 1: tests con `pg_db`.** `test_apply_then_undo_restores_previous_state` (aplicar un lote con un `add`, un `update` y un `remove`, deshacer, y las filas vuelven al estado anterior); `test_undo_refused_unless_applied`; `test_low_confidence_is_stored_inactive`; `test_reevaluate_active_changes_view_membership`; `test_rejection_survives_apply`; `test_curated_values_ignore_catalog_rows`.
- [ ] **Step 2:** ejecutar los tests; esperado FALLA. **Step 3:** implementar con SQL en `crate/db/`. **Step 4:** PASA y `tests/test_db_access_boundaries.py` y `tests/test_db_facade_exports.py` siguen verdes. Commit `feat(db): catalog facet repository and queries`.

### Task 3: Cliente HTTP del catálogo y mapeo

**Files:**
- Create: `app/crate/catalog_brain/__init__.py`, `client.py`, `mapping.py`
- Modify: `app/crate/secret_files.py` (si hay token, `CRATE_BRAIN_TOKEN`; el servicio hoy no tiene autenticación, así que es opcional)
- Test: `app/tests/test_catalog_brain_client.py`

**Interfaces:**
- Produces:
  - `class BrainError(Exception)` con `code: str`, `status: int | None`; sin cuerpo ni excepción encadenada en el mensaje.
  - `class FacetValue(NamedTuple)`: `dimension, slug, name, confidence, sources: tuple[str, ...], role: str | None, label_mbid: str | None`.
  - `class ArtistResult(NamedTuple)`: `id: str, found: bool, name_match: bool | None, facet_values: tuple[FacetValue, ...]`.
  - `class BatchResult(NamedTuple)`: `catalog_version: str, results: tuple[ArtistResult, ...]`.
  - `class BrainClient`: `__init__(base_url: str, *, timeout: float = 15.0, token: str | None = None, transport: httpx.BaseTransport | None = None)`, `health() -> str` (versión), `artists_batch(items: Sequence[tuple[str, str]]) -> BatchResult` (más de 200 elementos lanzan `ValueError`).
  - `brain_client() -> BrainClient | None`: lee `CRATE_BRAIN_URL` o el ajuste `catalog_brain_url`, y `CRATE_BRAIN_TIMEOUT_SECONDS`; `None` si no hay URL.
  - `mapping.artist_facets(values: Sequence[FacetValue]) -> list[dict]`: se queda con `origin`, `era`, `scene` y `label`; pone el nombre en minúsculas, el slug con `slugify_facet` y descarta `version`.
- Copiar el patrón de `error_inbox/factory_client.py` (cliente síncrono, `follow_redirects=False`, `trust_env=False`, respuesta en streaming con tope, `httpx.MockTransport` en pruebas).

- [ ] **Step 1: tests con `MockTransport`.** `test_batch_parses_found_and_not_found`; `test_name_mismatch_is_reported`; `test_batch_over_200_is_refused`; `test_timeout_and_5xx_raise_brain_error_without_body`; `test_response_over_cap_is_refused`; `test_old_catalog_without_facet_values_gives_empty_values`; `test_client_is_none_without_url`; `test_mapping_lowercases_and_slugifies` (con `Soñua` → slug `sonua`); `test_mapping_drops_version_and_unknown_dimensions`.
- [ ] **Step 2:** FALLA. **Step 3:** implementar. **Step 4:** PASA, ruff y pyright limpios. Commit `feat(catalog): client and mapping for crate-brain`.

### Task 4: Política y ajustes

**Files:**
- Create: `app/crate/catalog_brain/policy.py`
- Test: `app/tests/test_catalog_facets_policy.py`

**Interfaces:**
- Produces: `class Policy(NamedTuple)` con `min_confidence: Mapping[str, str]` (por dimensión, por defecto `medium`) y `modes: Mapping[str, str]` (`sweep`, `refresh`, `enrichment`, por defecto `auto`); `load_policy() -> Policy`, `save_policy(policy: Policy) -> None` (tabla `settings`, claves `catalog_facets.min_confidence.<dimension>` y `catalog_facets.mode.<trigger>`; valores no válidos lanzan `ValueError`); `allowed(policy: Policy) -> dict[str, set[str]]` (dimensión → confianzas activas, para `apply_batch` y `reevaluate_active`).

- [ ] **Step 1: tests.** `test_defaults_are_medium_and_auto`; `test_allowed_expands_levels` (`medium` → `{high, medium}`; `high` → `{high}`; `low` → los tres); `test_invalid_values_are_rejected`; `test_round_trip`.
- [ ] **Step 2 a 4:** FALLA, implementar, PASA. Commit `feat(catalog): catalog facet policy settings`.

### Task 5: Motor de cambios

**Files:**
- Create: `app/crate/catalog_brain/engine.py`
- Test: `app/tests/test_catalog_brain_engine.py`

**Interfaces:**
- Produces: `plan_changes(artist_id: int, current: Sequence[dict], result: ArtistResult, *, curated: set[tuple[str, str]], rejected: set[tuple[str, str]], room: int) -> list[dict]`, una función pura que devuelve cambios `add|update|remove`.
  - `add`: valor del catálogo que no está curado ni rechazado y que cabe (`room` = 12 menos los curados, con la preferencia del apartado de restricciones).
  - `update`: cambia confianza, fuentes, rol o nombre.
  - `remove`: fila de origen catálogo que el catálogo ya no da, solo si la respuesta es `found`; con `not_found` o `name_match = false` no se hace nada.
- Produces: `run_sweep(artists: Sequence[dict], client: BrainClient, *, kind: str, mode: str) -> dict`, que procesa en bloques de 200, escribe el estado de cada artista (`found`, `not_found`, `mismatch`, `pending` o `error`), crea el lote con sus cambios y, en modo `auto`, lo aplica. Una excepción `BrainError` en un bloque marca sus artistas `pending` y sigue sin retirar nada.

- [ ] **Step 1: tests del motor puro.** `test_new_values_are_added`; `test_curated_value_is_not_added_or_removed`; `test_rejected_value_is_never_added`; `test_value_no_longer_given_is_removed_only_if_catalog_origin`; `test_not_found_or_name_mismatch_changes_nothing`; `test_cap_of_12_keeps_preferred_dimensions` (`origin` y `scene` antes que `era`); `test_low_confidence_is_added_inactive_flag_in_after`.
- [ ] **Step 2: tests de `run_sweep` con `pg_db` y `MockTransport`.** `test_sweep_blocks_of_200`; `test_error_in_one_block_leaves_applied_values_and_marks_pending`; `test_review_mode_creates_previewed_batch_without_writing_values`; `test_auto_mode_batch_is_undoable`; `test_second_sweep_with_same_version_is_empty`.
- [ ] **Step 3 a 5:** FALLA, implementar, PASA. Commit `feat(catalog): change planner and sweep`.

### Task 6: Tareas, programación y enriquecimiento

**Files:**
- Create: `app/crate/worker_handlers/catalog_facets.py`
- Modify: `app/crate/worker.py` (`_HANDLER_GROUPS`, cerca de `:855-975`), `app/crate/actors.py` (`TaskPoolConfig`, `:100` y `:229`), `app/crate/task_registry.py`, `app/crate/scheduler.py` (`DEFAULT_SCHEDULES`, `_scheduled_task_enabled`), `app/crate/worker_handlers/enrichment.py` (`_process_new_content_inner`, `:1614`)
- Test: `app/tests/test_catalog_facets_tasks.py`, `app/tests/test_actor_config.py`, `app/tests/test_task_queue_routing.py`

**Interfaces:**
- Produces tareas: `sync_catalog_artist_facets` (`params`: `mode` `preview|apply`, `artist_ids` opcional; cola `maintenance`, sin reintentos propios), `refresh_catalog_facets` (programada cada 86.400 s, solo si hay URL: pide `health()`, y si `catalog_version` difiere de `catalog_facets:last_version` o hay `pending` o `error`, lanza un barrido con el modo de la política `refresh`).
- Produce un paso en `_process_new_content_inner` que encola `sync_catalog_artist_facets` para el artista, con clave de deduplicación `catalog-facets:<artist_id>`, y modo de la política `enrichment`. Nunca llama inline.

- [ ] **Step 1: tests.** `test_refresh_skips_when_version_unchanged_and_nothing_pending`; `test_refresh_runs_when_version_changes`; `test_scheduled_only_with_url`; `test_enrichment_step_enqueues_deduplicated_task`; `test_handler_polls_cancellation`; `test_actor_config_and_routing_cover_new_tasks`.
- [ ] **Step 2 a 4:** FALLA, implementar (`run_again_later` en vez de dormir, `TaskProgress` y `emit_progress`), PASA. Commit `feat(catalog): sweep, refresh and enrichment tasks`.

### Task 7: API de administración

**Files:**
- Create: `app/crate/api/catalog_facets.py`, `app/crate/api/schemas/catalog_facets.py`
- Modify: `app/crate/api/` (registro del router), `app/crate/api/settings.py` solo si la política debe aparecer en `GET /api/settings`
- Test: `app/tests/test_catalog_facets_api.py`

**Interfaces:**
- Produces (todas bajo `/api/admin/catalog-facets`; las de lectura y lote con `library.metadata.write`, la política con `settings.manage`):
  - `GET /status`: `{configured, reachable, catalog_version, last_refresh, counts: {dimension: {confidence: n}}, pending, mismatches, not_found}`.
  - `GET` y `PUT /policy`.
  - `POST /sweeps` (`{mode: "preview"|"apply"}`) devuelve `TaskEnqueueResponse`; 409 si ya hay uno en curso (`create_task_dedup`).
  - `GET /batches`, `GET /batches/{id}` (resumen por dimensión de `add`, `update` y `remove`, y cambios paginados), `POST /batches/{id}/apply`, `POST /batches/{id}/undo`.
  - `GET /review?status=` (mismatch, not_found, pending, error) y `DELETE /rejections` con `{artist_id, dimension, slug}`.
- Cambiar la política reevalúa `active` (`reevaluate_active`) y registra un lote de tipo `policy`.

- [ ] **Step 1: tests con `test_app`.** `test_status_when_not_configured`; `test_policy_requires_settings_manage`; `test_policy_change_reevaluates_active`; `test_preview_does_not_change_assignments_and_apply_does`; `test_undo_batch_restores_assignments`; `test_review_lists_mismatches`; `test_clearing_a_rejection_allows_next_sweep_to_add_it`; `test_second_sweep_returns_409`.
- [ ] **Step 2 a 4:** FALLA, implementar, PASA. Commit `feat(api): catalog facets administration`.

### Task 8: «Infer facets» con catálogo y «Refinar con IA»

**Files:**
- Modify: `app/crate/worker_handlers/ai_proposals.py` (`_handle_infer_artist_facets`, `:235`), `app/crate/artist_facet_inference.py`, `app/crate/api/artist_research.py` (rutas `facets/infer` y `facets/approve`, `:170` a `:253`), `app/crate/api/schemas/artist_facets.py`
- Test: ampliar `app/tests/test_artist_facets.py`

**Interfaces:**
- Consumes: `brain_client()`, `catalog_rows`, `rejected_values`.
- La petición de `facets/infer` gana `refine: list[str] | None` (dimensiones). Comportamiento:
  - **Sin catálogo configurado o sin respuesta:** igual que hoy (llama al LLM de inmediato).
  - **Con catálogo y sin `refine`:** el resultado trae `catalog: {available, version, values[], covered[], missing[]}`, los valores del catálogo como candidatos con `origin: "catalog"`, y **no llama al LLM**. Una dimensión queda cubierta si el catálogo da un valor `high` o `medium`; un `low` se muestra marcado y no la cubre. `label` vacío no cuenta como hueco.
  - **Con `refine`:** llama al LLM solo para esas dimensiones, pasándole los valores del catálogo como datos de partida; sus propuestas llevan `origin: "ai"`, y un `label` de la IA que no esté entre los del catálogo lleva `unsupported: true` («sin respaldo»).
- `ArtistFacetApprovalRequest.facets[*]` gana `origin: Literal["catalog", "ai", "manual"]` (por defecto `manual`). Al aprobar:
  - los valores del catálogo mantenidos se guardan como `manual`, con `rationale` `catalog:<versión>`;
  - los que el catálogo propuso y se quitaron en la revisión se anotan como rechazos;
  - las filas del catálogo de los valores ya curados se retiran para no duplicar.
- El permiso y la acción siguen siendo `artists.facets.infer`: sin acción de IA nueva ni migración.

- [ ] **Step 1: tests.** `test_without_catalog_behaves_as_before`; `test_with_catalog_returns_values_and_does_not_call_llm`; `test_covered_and_missing_dimensions`; `test_refine_calls_llm_only_for_requested_dimensions_with_catalog_values_as_data`; `test_unsupported_label_is_flagged`; `test_approve_records_rejections_for_removed_catalog_values`; `test_approved_catalog_values_become_manual_and_replace_catalog_rows`; `test_nothing_saved_without_approval`.
- [ ] **Step 2 a 4:** FALLA, implementar, PASA. Commit `feat(artists): infer facets from the catalog first, refine with AI on request`.

### Task 9: Interfaz

**Files:**
- Modify: `app/ui/src/components/artist/ArtistFacetInferenceDialog.tsx`, `ArtistFacetInferenceAction.tsx`, `app/ui/src/pages/Artist.tsx` (`inferArtistFacets`, `approveArtistFacets`, `:1356-1530`), `app/ui/src/App.tsx`
- Create: `app/ui/src/pages/CatalogFacets.tsx`
- Test: `Artist.test.tsx`, `ArtistFacetInferenceAction.test.tsx`, `CatalogFacets.test.tsx`

**Interfaces:**
- El diálogo muestra el origen de cada valor (catálogo con confianza y fuentes, IA o manual), marca «sin respaldo», y ofrece «Refinar con IA» para las dimensiones que faltan solo si `useActionLLMStatus("artists.facets.infer")` está disponible. No llama a la IA sin pedirlo.
- `CatalogFacets.tsx`, ruta de administración con `RequireCapabilities`: estado, política por dimensión y por disparador, barrido con vista previa (cuántos valores añade, cambia y quita por dimensión), aplicar y deshacer, lista de revisión y rechazos con «Deshacer rechazo».

- [ ] **Step 1: tests de Vitest.** `shows catalog values with origin and confidence`; `offers refine only when the AI action is available and dimensions are missing`; `does not call the AI before the user asks`; `preview shows counts and apply is a second step`; `undo button restores previous batch`.
- [ ] **Step 2 a 4:** FALLA, implementar, PASA con `npm run --workspace=app/ui lint|typecheck|test|build`. Commit `feat(ui): catalog facets review and administration`.

### Task 10: Fusión de artistas, compose, documentación y prueba real

**Files:**
- Modify: `app/crate/db/jobs/repair_artist_jobs.py` (`:240`), `docker-compose.yaml` (servicio `crate-worker`, `:619`), `docker-compose.dev.yaml`, `docker-compose.home.yaml`; el documento donde se describa `CRATE_MEDIA_WORKER_URL`
- Test: `app/tests/test_catalog_facets_merge.py`

- [ ] **Step 1: tests.** `test_merge_moves_catalog_rows_state_and_rejections_to_the_target` (con `ON CONFLICT DO NOTHING`, y el destino conserva lo suyo); `test_deleting_source_artist_does_not_leave_orphans`.
- [ ] **Step 2 a 3:** FALLA, implementar la fusión y declarar `CRATE_BRAIN_URL` y `CRATE_BRAIN_TIMEOUT_SECONDS` solo en el servicio que ejecuta las tareas (no en la API) y en los de desarrollo, sin valor por defecto.
- [ ] **Step 4: prueba contra el catálogo real, solo en local.** Con la API de `crate-brain` en el puerto 8765 (sobre un catálogo de ensayo; sin tocar producción), apuntar el trabajador de desarrollo a esa URL y comprobar con 20 artistas de la biblioteca que:
  - el barrido en vista previa no escribe nada;
  - aplicarlo deja `origin`, `era`, `scene` y `label` con confianza;
  - deshacerlo restaura el estado anterior;
  - «Infer facets» enseña los valores del catálogo sin llamar al modelo.

  Enseña los resultados reales al usuario y espera su visto bueno antes de dar por buena la entrega.
- [ ] **Step 5:** suite completa (`make dev-test-backend` y las pruebas de la interfaz). Commit `feat(catalog): artist merge support, compose and docs`.

---

## Decisiones de este plan que conviene revisar

| # | Decisión | Motivo | Coste si no gusta |
|---|---|---|---|
| R1 | Tabla propia `library_artist_catalog_facets`, no una procedencia `catalog` en `library_artist_facets` | el diseño lo pide (§9.1); `replace_artist_facets` borraría el catálogo, y el `CHECK` de procedencia es de una migración ya enviada | una columna más y una vista que une dos tablas |
| R2 | La política se aplica al escribir (`active`) y la vista solo une las filas activas | la vista no puede leer ajustes; los consumidores no cambian | cambiar la política recalcula `active`, con un lote `policy` |
| R3 | «Infer facets» no llama al LLM si hay catálogo hasta que se pide «Refinar con IA» | decisión 5 del diseño | un paso más para el usuario |
| R4 | La clave es `library_artists.id` | `entity_uid` cambia al aprender un MBID | ninguno |
| R5 | «Sin respaldo» = sello de la IA que no está entre los sellos originales del artista en el catálogo | el artista solo lleva sellos originales; un sello de reedición saldría marcado | afinar con las facetas de álbum (entrega 3) |
| R6 | Un valor del catálogo que el usuario aprueba pasa a `manual` | lo revisó una persona, así que sobrevive a los refrescos | no se actualiza solo aunque el catálogo cambie |
| R7 | La política vive en la tabla `settings` | es el patrón actual de Crate | ninguno |

## Fuera de este plan

Álbumes y tracks, la vista efectiva por track, radios por sello y escena e «Infer facets» de álbum (entrega 3); el despliegue del contenedor, la clave de publicación y el temporizador (entrega 5); la exportación de la biblioteca (entrega 4); la gestión de sellos y escenas desde el admin y las sugerencias del LLM (segunda iteración, sin diseñar).
