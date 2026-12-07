# Catalog deployment and scheduled update

None of this installs itself. No addresses, keys or server names are written here: they
go in each machine's configuration.

## On the server

1. **Catalog directory**, with about **25 GB free** (estimate: the version in service,
   the previous one and the incoming one, at 8.45 GB each). The account that receives the
   files must be able to write it, and anyone must be able to read it. Create `incoming/`
   and `status/` inside it.
2. **Restricted key.** A dedicated SSH key for this task, restricted to that directory
   with `rrsync` in `authorized_keys`, in the form
   `command="rrsync <directory>",restrict <public key>`. It needs read and write: the
   workstation reads `status/status.json`. It only transfers files; it does not run
   commands.
3. **Image:** built by the CI (`.github/workflows/build-image.yml`) when it is merged
   into `main`, with a tag that is the full SHA and no `latest`. It is used by its
   digest, which the job prints in its summary:
   `CRATE_BRAIN_IMAGE=<repository>:<sha>@sha256:<digest>`. For a local test:
   `docker build -t crate-brain:local .` and `CRATE_BRAIN_IMAGE=crate-brain:local`. The
   image does not carry `data/`: the catalog always arrives by volume.
4. **Services:** `compose.example.yml` defines the API (`crate-brain`, catalog read-only,
   no published ports) and the activator (`crate-brain-activator`). They need
   `CRATE_BRAIN_IMAGE`, `CRATE_BRAIN_CATALOG_DIR`, and `CRATE_BRAIN_UID` and `CRATE_BRAIN_GID`
   of the receiving account. Integrate them into the stack that consumes them, on its
   private network: **the API has no authentication**.
5. **Metrics:** the image opens a second listener on port 9200 (`/metrics`), with no
   authentication and unpublished. It must be reachable only from the internal metrics
   network. It reads the activator's `status/status.json` to expose its last result.
6. **Miss log:** `/state/misses.jsonl` is rotated once to `misses.jsonl.1` when it
   exceeds 64 MiB (`--miss-log-max-bytes`). Its size is the metric
   `crate_brain_miss_log_bytes`.
7. **With Crate:** inside Crate this file is not used. Crate's production and home compose
   files define both services behind the `brain` profile, pinned by digest, and point
   Crate at them with `CRATE_BRAIN_URL`; its deploy creates the directories above. Turn
   it on with `COMPOSE_PROFILES=brain` and `CRATE_BRAIN_URL=http://crate-brain:8077` in
   Crate's `.env`.

Until the first catalog arrives the API responds 503.

## On the workstation

1. In `~/.config/crate-brain/update.env`, outside the repository:
   `CRATE_BRAIN_PUSH_TARGET=<user>@<server>:`. The key and the alias go in the SSH
   configuration. Without this variable the update publishes only locally.
2. First check what it would do: `.venv/bin/python -m src.update.run --check`.
3. Copy `systemd/crate-brain-update.service` and `.timer` to `~/.config/systemd/user/`,
   adjust the paths and enable the timer:
   `systemctl --user enable --now crate-brain-update.timer`.
   To make it run without an open session you need `loginctl enable-linger`.

**Enabling the timer authorizes its monthly runs and their deletions:** every replaced
dump, the automatic snapshots older than the last two, the local catalogs older than the
previous two and, on the server, everything except the new version and the previous one.
`systemd-inhibit` prevents suspension for inactivity, but closing a laptop lid may suspend
it anyway.

## If something fails

The run stops and is not retried; the catalog in service does not change. Look at
`data/processed/update/<date>/` and continue with
`.venv/bin/python -m src.update.run --resume <date>`. If the server rejects or rolls back a
catalog, `status/status.json` says why. To go back by hand to the previous version on
the server, point `catalog.sqlite` at it.
