"""End-to-end Kerberos test for the ap-pgbouncer-krb image.

docker-compose.yaml brings up a KDC, a Postgres that only accepts GSSAPI for the
`houston` role, and pgbouncers from the image under test, locked down the way the
platform chart runs them:

  - pgbouncer-gss: server_gssauth_negotiate on
  - pgbouncer-openshift: the same, as an arbitrary UID with GID 0
  - pgbouncer-nogss: negotiation off

Clients log in to pgbouncer with a password, as app_md5 (md5) or app_scram (SCRAM);
pgbouncer always logs in to Postgres as houston.

The operator-* services run the image the way airflow-operator runs it for an Airflow
deployment: its pgbouncer.ini (operator/initial/) with the Kerberos settings, a signaler
sidecar that reloads pgbouncer when the config secret changes, and a metrics exporter.

Build the image first, then run:

    ASTRO_IMAGE_NAME=ap-pgbouncer-krb uv run pytest -v pgbouncer-krb/integration-test/test.py
"""

import logging
import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from python_on_whales import DockerClient, DockerException

log = logging.getLogger("pgbouncer-krb-integration-test")

ASTRO_IMAGE_NAME = os.getenv("ASTRO_IMAGE_NAME", "ap-pgbouncer-krb")
ASTRO_IMAGE_TAG = os.getenv("ASTRO_IMAGE_TAG", os.getenv("CIRCLE_SHA1", "latest"))

# The password of both users in userlist.txt.
CLIENT_PASSWORD = "not-a-secret"  # noqa: S105
# Must match the maxlife in kdc-entrypoint.sh and the clockskew in krb5.conf.
TICKET_LIFETIME_SECONDS = 60
CLOCK_SKEW_SECONDS = 5

# Run on the Postgres side of the connection pgbouncer opened, so it reports how
# pgbouncer authenticated, not how the test client did.
GSS_STATUS_QUERY = "select gss_authenticated, principal, encrypted from pg_stat_gssapi where pid = pg_backend_pid()"
# GSSAPI-authenticated as houston, and not encrypted: the patch does auth only.
GSS_AUTHENTICATED = "t|houston@KRB.TEST|f"

# The server backend's pid, to tell whether two queries shared a server connection.
SEARCH_PATH_QUERY = "select pg_backend_pid() || '|' || current_setting('search_path')"
DEFAULT_SEARCH_PATH = '"$user", public'

# airflow-operator's pgbouncer pod. The database names are what the operator generates for a PgBouncer named test-pgbouncer.
OPERATOR_PGBOUNCER = "operator-pgbouncer"
OPERATOR_SIGNALER = "operator-signaler"
OPERATOR_EXPORTER = "operator-exporter"
OPERATOR_PORT = 6543
OPERATOR_METADATA_DB = "test-pgbouncer-metadata"
OPERATOR_RESULT_BACKEND_DB = "test-pgbouncer-result-backend"


@pytest.fixture(scope="module")
def stack():
    image = f"{ASTRO_IMAGE_NAME}:{ASTRO_IMAGE_TAG}"
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("PGBOUNCER_IMAGE", image)
        docker = DockerClient(
            compose_files=[Path(__file__).parent / "docker-compose.yaml"],
            compose_project_name=f"pgbouncer-krb-it-{uuid.uuid4().hex[:8]}",
        )
        try:
            log.info("Starting the KDC, Postgres and pgbouncers from %s", image)
            started = time.monotonic()
            try:
                docker.compose.up(detach=True, wait=True, quiet=True)
            except DockerException:
                # CI can't inspect the containers afterwards, so show why the stack didn't come up.
                log.error("The stack did not come up. Container logs:\n%s", docker.compose.logs())
                raise
            log.info("Stack is up after %.0fs", time.monotonic() - started)
            for line in docker.compose.execute("pgbouncer-gss", ["pgbouncer", "--version"], tty=False).splitlines():
                log.info("  %s", line)
            log.info("  %s", docker.compose.execute("pgbouncer-gss", ["klist", "-V"], tty=False).strip())
            # Both print their version to stderr; entr with no arguments also exits 1.
            for service, command in [(OPERATOR_SIGNALER, "entr"), (OPERATOR_EXPORTER, "pgbouncer_exporter --version")]:
                version = docker.compose.execute(service, ["/bin/sh", "-c", f"{command} 2>&1 | head -1"], tty=False)
                log.info("  %s", version.strip())
            yield docker
        finally:
            log.info("Tearing down the stack")
            docker.compose.down(volumes=True, quiet=True)


def service_log_lines(stack: DockerClient, service: str) -> list[str]:
    return stack.compose.logs(service, no_log_prefix=True).splitlines()


def log_new_service_lines(stack: DockerClient, service: str, seen: int) -> None:
    for line in service_log_lines(stack, service)[seen:]:
        log.info("  %s | %s", service, line)


def query_through(
    stack: DockerClient,
    pgbouncer: str,
    user: str = "app_scram",
    password: str = CLIENT_PASSWORD,
    sql: str = GSS_STATUS_QUERY,
    pgoptions: str = "",
    dbname: str = "gssdb",
    port: int = 6432,
) -> str:
    """Run sql through the given pgbouncer service, using psql from the Postgres container.

    pgoptions goes to psql as PGOPTIONS, which sends it in the startup packet's `options`.
    Logs what pgbouncer logged while handling the query, then the outcome.
    """
    options = f" with PGOPTIONS={pgoptions}" if pgoptions else ""
    log.info("Querying %s through %s as %s%s: %s", dbname, pgbouncer, user, options, sql)
    seen = len(service_log_lines(stack, pgbouncer))
    try:
        result = stack.compose.execute(
            "postgres",
            ["psql", f"host={pgbouncer} port={port} dbname={dbname} user={user} connect_timeout=15", "-At", "-c", sql],
            envs={"PGPASSWORD": password, "PGOPTIONS": pgoptions},
            tty=False,
        ).strip()
    except DockerException as error:
        log_new_service_lines(stack, pgbouncer, seen)
        log.info("Query failed: %s", (error.stderr or "").strip())
        raise
    log_new_service_lines(stack, pgbouncer, seen)
    # One line per result, e.g. "SET / 145|houston" when sql has two statements.
    log.info("Result: %s", result.replace("\n", " / "))
    return result


def klist(stack: DockerClient) -> str:
    """pgbouncer-gss's Kerberos tickets, logged too, since the expiry test is about their times."""
    tickets = stack.compose.execute("pgbouncer-gss", ["klist"], tty=False).strip()
    for line in filter(None, tickets.splitlines()):
        log.info("  klist | %s", line)
    return tickets


@pytest.mark.parametrize("pgbouncer", ["pgbouncer-gss", "pgbouncer-openshift"])
def test_gssapi_login_through_pgbouncer(stack, pgbouncer):
    """pgbouncer's server connection must be GSSAPI-authenticated as houston, also when OpenShift assigns the UID."""
    assert query_through(stack, pgbouncer) == GSS_AUTHENTICATED, stack.compose.logs([pgbouncer, "postgres", "kdc"])


@pytest.mark.parametrize("user", ["app_md5", "app_scram"])
def test_client_password_login(stack, user):
    """Clients log in to pgbouncer with md5 or SCRAM, while pgbouncer still logs in to Postgres with GSSAPI."""
    assert query_through(stack, "pgbouncer-gss", user=user) == GSS_AUTHENTICATED, stack.compose.logs("pgbouncer-gss")


@pytest.mark.parametrize(
    ("user", "error"),
    [("app_md5", "password authentication failed"), ("app_scram", "SASL authentication failed")],
)
def test_client_wrong_password_is_rejected(stack, user, error):
    """A wrong password is refused, and the error shows which mechanism pgbouncer used (SASL means SCRAM)."""
    with pytest.raises(DockerException, match=error):
        query_through(stack, "pgbouncer-gss", user=user, password="wrong-password")  # noqa: S106


def test_login_refused_without_gssapi_negotiation(stack):
    """With negotiation off, pgbouncer must refuse Postgres's GSSAPI request rather than log in another way."""
    with pytest.raises(DockerException):
        query_through(stack, "pgbouncer-nogss")
    logs = stack.compose.logs("pgbouncer-nogss")
    assert "failed to answer authreq" in logs, logs


def test_search_path_set_in_session(stack):
    """Prisma with pgbouncer=true (what the Kerberos docs set for Houston) runs SET search_path after connecting.

    In session mode, the next client on that server connection gets the default back.
    """
    # psql prints the SET command tag first, so the query result is the last line.
    pid, search_path = (
        query_through(stack, "pgbouncer-gss", sql=f"SET search_path = houston; {SEARCH_PATH_QUERY}").splitlines()[-1].split("|", 1)
    )
    assert search_path == "houston"
    next_pid, next_search_path = query_through(stack, "pgbouncer-gss", sql=SEARCH_PATH_QUERY).split("|", 1)
    assert next_pid == pid, "pgbouncer opened a new server connection, so the reset between clients wasn't exercised"
    assert next_search_path == DEFAULT_SEARCH_PATH


@pytest.mark.xfail(
    raises=AssertionError,
    strict=True,
    reason="pgbouncer/pgbouncer#1633: on PostgreSQL 17 and older, a search_path passed at startup is lost once the next client "
    "reuses the server connection. Houston avoids this when its URL has pgbouncer=true, so Prisma uses SET instead.",
)
def test_search_path_from_startup_options(stack):
    """Since 1.26, pgbouncer accepts search_path at startup (1.25 refused it), but on PostgreSQL 17 only the first client gets it.

    If this starts passing, which fails the run because the xfail is strict, upstream fixed the bug: remove the xfail marker.
    """
    for _ in range(2):
        result = query_through(stack, "pgbouncer-gss", sql=SEARCH_PATH_QUERY, pgoptions="-c search_path=houston")
        assert result.split("|", 1)[1] == "houston"


def test_gssapi_login_after_tickets_expire(stack):
    """pgbouncer outlives its Kerberos tickets; once they expire it must get new ones from its keytab."""
    assert query_through(stack, "pgbouncer-gss") == GSS_AUTHENTICATED
    tickets_before = klist(stack)
    # Long before this ends, server_idle_timeout has closed the server connection, so the
    # next query has to authenticate a new one.
    wait_seconds = TICKET_LIFETIME_SECONDS + CLOCK_SKEW_SECONDS + 10
    log.info("Waiting %ss for those tickets to expire", wait_seconds)
    time.sleep(wait_seconds)
    assert query_through(stack, "pgbouncer-gss") == GSS_AUTHENTICATED, stack.compose.logs(["pgbouncer-gss", "postgres", "kdc"])
    tickets_after = klist(stack)
    assert tickets_after != tickets_before, f"pgbouncer kept its first tickets, so expiry was never exercised:\n{tickets_after}"


def test_platform_prestop_shuts_pgbouncer_down(stack):
    """The platform chart's preStop runs `killall -INT pgbouncer && sleep 120`.

    busybox's killall must find pgbouncer, which then shuts down safely. Uses pgbouncer-nogss and starts it again afterwards.
    """
    service = "pgbouncer-nogss"
    try:
        stack.compose.execute(service, ["killall", "-INT", "pgbouncer"], tty=False)
    except DockerException as error:
        # The container can stop before docker exec reports killall's exit status.
        if error.return_code != 137:
            raise
    try:
        wait_for(f"{service} to shut down", lambda: "server connections dropped, exiting" in stack.compose.logs(service))
        logs = stack.compose.logs(service)
        assert "got SIGINT, shutting down" in logs, logs
    finally:
        stack.compose.up([service], detach=True, wait=True, quiet=True)


# airflow-operator's pgbouncer pod: the operator-* services.


def wait_for(description: str, check: Callable[[], object], timeout: float = 20, details: Callable[[], str] = str) -> None:
    """Poll check until it returns something truthy, or fail after timeout seconds with details()."""
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            pytest.fail(f"Timed out after {timeout}s waiting for {description}\n{details()}")
        time.sleep(0.5)


def operator_query(
    stack: DockerClient, dbname: str = OPERATOR_METADATA_DB, user: str = "airflow_user", sql: str = GSS_STATUS_QUERY
) -> str:
    return query_through(stack, OPERATOR_PGBOUNCER, user=user, sql=sql, dbname=dbname, port=OPERATOR_PORT)


def operator_config(stack: DockerClient, *keys: str) -> dict[str, str]:
    """The given settings from SHOW CONFIG in pgbouncer's admin console, as the operator's stats user."""
    rows = stack.compose.execute(
        "postgres",
        ["psql", f"host={OPERATOR_PGBOUNCER} port={OPERATOR_PORT} dbname=pgbouncer user=airflow_user", "-At", "-c", "SHOW CONFIG"],
        envs={"PGPASSWORD": CLIENT_PASSWORD},
        tty=False,
    )
    config = {key: value for key, value, *_ in (row.split("|") for row in rows.splitlines()) if key in keys}
    log.info("pgbouncer config: %s", config)
    return config


def scrape_exporter(stack: DockerClient) -> list[str]:
    return stack.compose.execute(OPERATOR_EXPORTER, ["wget", "-qO-", "http://127.0.0.1:9127/metrics"], tty=False).splitlines()


def sighup_count(stack: DockerClient) -> int:
    return sum("got SIGHUP, re-reading config" in line for line in service_log_lines(stack, OPERATOR_PGBOUNCER))


@pytest.mark.parametrize(("dbname", "user"), [(OPERATOR_METADATA_DB, "airflow_user"), (OPERATOR_RESULT_BACKEND_DB, "celery_user")])
def test_operator_gssapi_login(stack, dbname, user):
    """With the operator's pgbouncer.ini plus the Kerberos settings, both databases log in to Postgres with GSSAPI."""
    result = operator_query(stack, dbname=dbname, user=user)
    assert result == GSS_AUTHENTICATED, stack.compose.logs([OPERATOR_PGBOUNCER, "postgres"])


def test_operator_transaction_pooling(stack):
    """The operator pools in transaction mode, and a transaction keeps its server connection until it ends."""
    assert operator_config(stack, "pool_mode") == {"pool_mode": "transaction"}
    sql = "begin; create temp table t (x int); insert into t values (1), (2); select sum(x) from t; commit"
    assert operator_query(stack, sql=sql).splitlines()[-2:] == ["3", "COMMIT"]


def test_operator_probes(stack):
    """The operator's readiness probe for pgbouncer and liveness probe for the signaler pass.

    They run cat, nc, busybox ps and grep in the image; docker exec fails on a nonzero exit.
    """
    stack.compose.execute(OPERATOR_PGBOUNCER, ["/bin/sh", "-c", f"cat /tmp/healthy && nc -z localhost {OPERATOR_PORT}"], tty=False)
    stack.compose.execute(OPERATOR_SIGNALER, ["/bin/sh", "-c", "ps -ef | grep 'entr -dnps (kill -HUP' | grep -v grep"], tty=False)


def test_signaler_finds_pgbouncer(stack):
    """The signaler's lookup of the pid to signal, copied from its command, finds pgbouncer and only pgbouncer."""
    lookup = "ps | grep 'pgbouncer /etc/pgbouncer/pgbouncer.ini' | grep -v grep | awk '{ print $1 }'"
    found = stack.compose.execute(OPERATOR_SIGNALER, ["/bin/sh", "-c", lookup], tty=False).split()
    log.info("The signaler's ps:\n%s", stack.compose.execute(OPERATOR_SIGNALER, ["ps"], tty=False))
    # Not pidof: under emulation (amd64 images on an arm64 Mac) busybox's pidof can match its own process.
    by_comm = "grep -lx pgbouncer /proc/[0-9]*/comm 2>/dev/null | cut -d/ -f3"
    assert found == stack.compose.execute(OPERATOR_PGBOUNCER, ["/bin/sh", "-c", by_comm], tty=False).split()


def test_exporter_scrapes_pgbouncer(stack):
    """The pod's metrics exporter logs in to pgbouncer's admin console as the stats user and reports its databases."""
    wait_for("the exporter to report pgbouncer up", lambda: "pgbouncer_up 1" in scrape_exporter(stack))
    metrics = scrape_exporter(stack)
    assert any(f'database="{OPERATOR_METADATA_DB}"' in line for line in metrics), metrics
    assert "pgbouncer_config_max_client_connections 1000" in metrics, metrics


def test_signaler_reloads_pgbouncer_when_the_secret_changes(stack):
    """A config secret update must reach pgbouncer through the signaler's SIGHUP, and show in logins and metrics.

    kubelet updates a secret volume by swapping its hidden ..data symlink, so the files entr watches are symlinks that never
    change. entr 5.7 still notices; 5.8 and later don't. Updates the secret, then restores it.
    """
    for version, max_client_conn, added_user_allowed in [("updated", "1001", True), ("initial", "1000", False)]:
        sighups = sighup_count(stack)
        signaler_seen = len(service_log_lines(stack, OPERATOR_SIGNALER))
        log.info("Updating the config secret to operator/%s/", version)
        stack.compose.run("operator-secret", [f"/operator/{version}"], remove=True, tty=False, dependencies=False)
        wait_for(
            f"pgbouncer to get SIGHUP after the update to operator/{version}/",
            lambda: sighup_count(stack) > sighups,
            details=lambda: stack.compose.logs([OPERATOR_SIGNALER, OPERATOR_PGBOUNCER]),
        )
        log_new_service_lines(stack, OPERATOR_SIGNALER, signaler_seen)
        assert operator_config(stack, "max_client_conn") == {"max_client_conn": max_client_conn}
        if added_user_allowed:
            assert operator_query(stack, user="added_user") == GSS_AUTHENTICATED
        else:
            with pytest.raises(DockerException, match="password authentication failed"):
                operator_query(stack, user="added_user")
        wait_for(
            f"the exporter to report max_client_conn {max_client_conn}",
            lambda: f"pgbouncer_config_max_client_connections {max_client_conn}" in scrape_exporter(stack),
        )
