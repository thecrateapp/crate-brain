# Despliegue del catálogo y actualización programada

Nada de esto se instala solo. Aquí no se escriben direcciones, claves ni nombres de
servidores: van en la configuración de cada máquina.

## En el servidor

1. **Directorio del catálogo**, con unos **25 GB libres** (estimación: la versión en
   servicio, la anterior y la que llega, de 8,45 GB cada una). Debe poder escribirlo la
   cuenta que recibe los ficheros y leerlo cualquiera. Crea dentro `incoming/` y
   `status/`.
2. **Clave limitada.** Una clave SSH propia para esta tarea, restringida a ese directorio
   con `rrsync` en `authorized_keys`, con la forma
   `command="rrsync <directorio>",restrict <clave pública>`. Necesita leer y escribir: la
   estación lee `status/status.json`. Solo transfiere ficheros; no ejecuta órdenes.
3. **Imagen:** la construye el CI (`.github/workflows/build-image.yml`) cuando se
   fusiona en `main`, con una etiqueta que es el SHA completo y sin `latest`. Se usa por
   su digest, que el trabajo imprime en su resumen:
   `CRATE_BRAIN_IMAGE=<repositorio>:<sha>@sha256:<digest>`. Para una prueba local:
   `docker build -t crate-brain:local .` y `CRATE_BRAIN_IMAGE=crate-brain:local`. La
   imagen no lleva `data/`: el catálogo llega siempre por volumen.
4. **Servicios:** `compose.example.yml` define la API (`crate-brain`, catálogo en solo
   lectura, sin puertos publicados) y el activador (`crate-brain-activator`). Necesitan
   `CRATE_BRAIN_IMAGE`, `CRATE_BRAIN_CATALOG_DIR`, y `CRATE_BRAIN_UID` y `CRATE_BRAIN_GID`
   de la cuenta que recibe. Intégralos en la pila que los consume, en su red privada:
   **la API no tiene autenticación**.
5. **Métricas:** la imagen abre un segundo listener en el puerto 9200 (`/metrics`), sin
   autenticación y sin publicar. Hay que alcanzarlo solo desde la red interna de
   métricas. Lee `status/status.json` del activador para exponer su último resultado.
6. **Registro de fallos:** `/state/misses.jsonl` pasa una vez a `misses.jsonl.1` al
   superar 64 MiB (`--miss-log-max-bytes`). Su tamaño es la métrica
   `crate_brain_miss_log_bytes`.
7. **Con Crate:** dentro de Crate no se usa este fichero. Crate define su propio servicio
   (en su pila de desarrollo, tras el perfil `brain`) y se apunta a él con
   `CRATE_BRAIN_URL`.

Hasta que llegue el primer catálogo la API responde 503.

## En la estación de trabajo

1. En `~/.config/crate-brain/update.env`, fuera del repositorio:
   `CRATE_BRAIN_PUSH_TARGET=<usuario>@<servidor>:`. La clave y el alias, en la
   configuración de SSH. Sin esta variable la actualización publica solo en local.
2. Comprueba primero qué haría: `.venv/bin/python -m src.update.run --check`.
3. Copia `systemd/crate-brain-update.service` y `.timer` a `~/.config/systemd/user/`,
   ajusta las rutas y activa el temporizador:
   `systemctl --user enable --now crate-brain-update.timer`.
   Para que corra sin sesión abierta hace falta `loginctl enable-linger`.

**Activar el temporizador autoriza sus ejecuciones mensuales y sus borrados:** cada
volcado sustituido, los snapshots automáticos anteriores a los dos últimos, los catálogos
locales anteriores a los dos previos y, en el servidor, todo salvo la versión nueva y la
anterior. `systemd-inhibit` evita la suspensión por inactividad, pero cerrar la tapa de un
portátil puede suspenderlo igualmente.

## Si algo falla

La ejecución se detiene y no se reintenta; el catálogo en servicio no cambia. Mira
`data/processed/update/<fecha>/` y continúa con
`.venv/bin/python -m src.update.run --resume <fecha>`. Si el servidor rechaza o deshace un
catálogo, `status/status.json` dice por qué. Para volver a mano a la versión anterior en
el servidor, apunta `catalog.sqlite` a ella.
