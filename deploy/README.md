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
3. **Imagen:** `docker build -t crate-brain:latest .` en el repositorio, o cárgala desde
   la estación.
4. **Servicios:** `compose.example.yml` define la API (`crate-brain`, catálogo en solo
   lectura, sin puertos publicados) y el activador (`crate-brain-activator`). Necesitan
   `CRATE_BRAIN_CATALOG_DIR`, y `CRATE_BRAIN_UID` y `CRATE_BRAIN_GID` de la cuenta que
   recibe. Intégralos en la pila que los consume, en su red privada: **la API no tiene
   autenticación**.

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
