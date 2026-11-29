## Pgbouncer with custom gss support

### Source

The image compiles pgbouncer from [astronomer/pgbouncer](https://github.com/astronomer/pgbouncer): branch `pgbouncer-1.26.1`, which is
upstream's 1.26.1 release plus our Kerberos patch. The Dockerfile pins the commit with `PGBOUNCER_KRB_COMMIT`. To pick up a change
in the fork, update that SHA and bump `version.txt`.

### Base image and build

The image is based on the Chainguard (Wolfi) image `quay.io/astronomer/ap-base`. Up to `1.26.1-1` it was based on Alpine. Building
on Wolfi needs a few things the Alpine build didn't:

- **entr from source.** Wolfi doesn't package `entr`, so the Dockerfile builds 5.7, pinned with `ENTR_COMMIT`. Don't move it to 5.8
  or later. From 5.8, entr watches the symlinks it's given instead of the files behind them. kubelet updates a secret volume by
  swapping its hidden `..data` symlink, so those symlinks never change, and the signaler never reloads pgbouncer. The integration
  test fails if this happens.
- **No man pages.** Wolfi has no `pandoc`, so `make` and `make install` run with `dist_man_MANS=` to skip them. The image never
  shipped them.
- **`pkgconf-dev`** for `pkg.m4`, which `autogen.sh` needs. Alpine's `pkgconf` includes it.
- **OpenSSL 4.** Wolfi's `openssl-dev` is OpenSSL 4, which pgbouncer compiles against from 1.26.0.

The build log's `Package 'gssapi_krb5' not found` is harmless and was there on Alpine too. MIT Kerberos ships `krb5-gssapi.pc`, not
`gssapi_krb5.pc`, so `CPPFLAGS` and `LDFLAGS` end up empty; `LIBS` carries the Kerberos link flags.

### What other components run in this image

Besides pgbouncer, these commands run in the image, so the runtime stage must keep them. `test.yaml` checks that they're there.

| Caller                                                   | Runs                                                                                                                                                                                 |
| -------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| airflow-operator, `pgbouncer` container                  | `/bin/sh -c "touch /tmp/healthy && pgbouncer /etc/pgbouncer/pgbouncer.ini"`; readiness probe `cat /tmp/healthy && nc -z localhost <port>`; preStop `rm -f /tmp/healthy && sleep <n>` |
| airflow-operator, `signaler` sidecar                     | `ps`, `grep`, `awk`, `find`, `kill` and `entr -dnps` to send pgbouncer SIGHUP when `/etc/pgbouncer` changes; liveness probe `ps -ef \| grep 'entr -dnps (kill -HUP' \| grep -v grep` |
| platform chart (`charts/pgbouncer`, in front of Houston) | `docker-entrypoint.sh`; preStop `killall -INT pgbouncer && sleep 120`                                                                                                                |

The signaler reads pgbouncer's pid from the first column of plain `ps`. That works with busybox's `ps`, which lists every process;
procps' `ps` lists only the current terminal's, so `/usr/bin/ps` must stay busybox. By default pgbouncer runs as `pgbouncer`, with
UID 1000 and GID 1001. airflow-operator runs the pod as UID 100 (the PgBouncer CRD default), which is the `astro` user in ap-base.

### Known issues

- **c-ares DNS stalls.** c-ares 1.34.7 and later can stall pgbouncer's DNS lookups
  ([pgbouncer/pgbouncer#1583](https://github.com/pgbouncer/pgbouncer/issues/1583)), and the fix isn't in 1.26.1. c-ares stays
  unpinned anyway (1.34.9 at `1.26.1-2`, as on Alpine): pinning 1.34.6, as `pgbouncer/Dockerfile` does, brings back CVE-2026-33630.
- **Exporter command.** `quay.io/astronomer/ap-pgbouncer-exporter:0.12.1-23` is prometheus-community's exporter. It rejects the
  command airflow-operator runs for its exporter, `exec pgbouncer_exporter server`, with `unexpected server`. Only the image's
  `/entrypoint.sh` handles `server` and `DATABASE_URL`, so the integration test runs it through that. This doesn't depend on the
  pgbouncer image; airflow-operator's own default exporter image is `ap-pgbouncer-exporter:0.20.0-6`.

### Moving from Alpine to Wolfi (1.26.1-2)

Runtime differences from the Alpine image `1.26.1-1`:

- pgbouncer links OpenSSL 4.0 instead of 3.5.
- Gone: `libressl` (pgbouncer linked OpenSSL, not LibreSSL), the `entr` package (now built from source), and Alpine's base packages
  (musl, `apk-tools` 3, `tini`, `scanelf`, `ssl_client`).
- The same packages, from Wolfi: `c-ares`, `krb5`, `krb5-libs`, `krb5-pkinit`, `libevent`.
- New from ap-base: glibc, coreutils (`cat`, `sleep`), `netcat-openbsd` (`nc`), git, nginx-mainline, curl, LDAP and Heimdal
  libraries, and OpenSSL 3.5 libraries next to 4.0. The image grew from about 32 MB to 107 MB, of which ap-base is 79 MB.

### Environment variables

```
# Manage to generate example of /etc/krb5
GENERATE_KRB5_CONFIG=true
```

Without specifying it:

```bash
docker run --env GENERATE_KRB5_CONFIG t
skipping generating /etc/krb5.conf
+ '[[' -z  ]]
+ echo 'skipping generating /etc/krb5.conf'
+ PG_CONFIG_DIR=/etc/pgbouncer
+ '[' -n  ]
+ _AUTH_FILE=/etc/pgbouncer/userlist.txt
+ '[' '!' -e /etc/pgbouncer/userlist.txt ]
+ '[' -n  -a -n  -a -e /etc/pgbouncer/userlist.txt ]
+ '[' '!' -f /etc/pgbouncer/pgbouncer.ini ]
+ exec pgbouncer -u pgbouncer /etc/pgbouncer/pgbouncer.ini
2022-07-28 14:59:38.484 UTC [1] LOG kernel file descriptor limit: 1048576 (hard: 1048576); max_client_conn: 100, max expected fd use: 112
2022-07-28 14:59:38.484 UTC [1] LOG listening on 0.0.0.0:6432
2022-07-28 14:59:38.484 UTC [1] LOG listening on unix:/tmp/.s.PGSQL.6432
2022-07-28 14:59:38.484 UTC [1] LOG process up: PgBouncer 1.17.0, libevent 2.1.12-stable (epoll), adns: c-ares 1.18.1, tls: OpenSSL 1.1.1q  5 Jul 2022
^C2022-07-28 14:59:43.161 UTC [1] LOG got SIGINT, shutting down
2022-07-28 14:59:43.185 UTC [1] LOG got SIGINT, shutting down
2022-07-28 14:59:43.485 UTC [1] LOG server connections dropped, exiting
```

### Integration test

`integration-test/` checks the Kerberos path end to end. It starts a throwaway KDC that issues one-minute tickets, a Postgres that
only accepts GSSAPI logins for the `houston` role, and pgbouncers from the image under test, set up two ways.

The `pgbouncer-*` services run the way the platform chart runs pgbouncer in front of Houston: read-only root filesystem with a
writable `/tmp`, all capabilities dropped. The tests check that:

- With `server_gssauth_negotiate = allow`, a query through pgbouncer lands on a server connection that Postgres reports as
  GSSAPI-authenticated as `houston@KRB.TEST`. This also holds as an arbitrary UID with GID 0, the way OpenShift runs it.
- Clients log in to pgbouncer with `md5` or SCRAM passwords, and a wrong password is refused.
- With `server_gssauth_negotiate = disable`, the login is refused.
- A `search_path` set with `SET` after connecting (what Houston's Prisma client does when its URL has `pgbouncer=true`, as the
  Kerberos setup docs require) applies to that client, and the next client on
  the same server connection gets the default back. A `search_path` passed at startup is marked as an expected failure: on
  PostgreSQL 17 and older, pgbouncer 1.26 drops it once a server connection is reused
  ([pgbouncer/pgbouncer#1633](https://github.com/pgbouncer/pgbouncer/issues/1633)). When upstream fixes that, the test passes,
  which fails the run so the marker gets removed.
- After its tickets expire, pgbouncer gets new ones from its keytab and still logs in. This test waits about 75 seconds.
- The chart's preStop, `killall -INT pgbouncer`, shuts pgbouncer down safely.

The `operator-*` services run the way airflow-operator runs an Airflow deployment's pgbouncer pod: pgbouncer, the signaler sidecar
and a metrics exporter sharing a process namespace, as UID 100 with a read-only root filesystem, with the config in a volume laid
out like a Kubernetes secret. `operator/initial/` is airflow-operator's `PgBouncerConfigTemplate` (in
`controllers/airflow/pgbouncer_controller.go`) rendered with the PgBouncer CRD defaults and the Kerberos settings: `user=houston`
for both databases and `server_gssauth_negotiate = allow`. `operator/updated/` raises `max_client_conn` and adds a user. The
exporter is `quay.io/astronomer/ap-pgbouncer-exporter:0.12.1-23`; set `EXPORTER_IMAGE` to test another. The tests check that:

- The metadata and result-backend databases both log in to Postgres with GSSAPI, in transaction mode.
- The operator's readiness and liveness probes pass, and the signaler's pid lookup finds pgbouncer and nothing else.
- The exporter scrapes pgbouncer as the operator's stats user.
- Updating the secret the way kubelet does (`operator/write-secret.sh`) makes the signaler send pgbouncer SIGHUP, and the new
  config shows in `SHOW CONFIG`, logins and metrics. So does restoring it. This fails with entr 5.8 or later.

When airflow-operator changes its pgbouncer template, signaler command or probes, update `operator/` and the `operator-*` services
to match.

CI runs it in the `integration-test` job, and releases wait for it. To run it locally, build the image and point the test at it:

```bash
make build image_name=pgbouncer-krb
ASTRO_IMAGE_NAME=ap-pgbouncer-krb uv run pytest -v pgbouncer-krb/integration-test/test.py
```

`ASTRO_IMAGE_TAG` defaults to `$CIRCLE_SHA1`, then `latest`. Set both variables to test a published image, for example
`ASTRO_IMAGE_NAME=quay.io/astronomer/ap-pgbouncer-krb ASTRO_IMAGE_TAG=1.25.0-6`.

The test logs what it's doing as it runs, locally and in CI. It shows the pgbouncer, OpenSSL, c-ares, Kerberos, entr and exporter
versions under test, each query with its result or error, the lines pgbouncer logged while handling it (including the Kerberos
handshake), the ticket times around the expiry wait, and what the signaler printed for each config update. If the stack doesn't
start, it prints every container's log. Pass `--log-cli-level=WARNING`
to quiet it.
