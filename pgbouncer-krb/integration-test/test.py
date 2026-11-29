"""End-to-end Kerberos test for the ap-pgbouncer-krb image.

docker-compose.yaml brings up a KDC, a Postgres that only accepts GSSAPI for the
`houston` role, and pgbouncers from the image under test, locked down the way the
platform chart runs them:

  - pgbouncer-gss: server_gssauth_negotiate on
  - pgbouncer-openshift: the same, as an arbitrary UID with GID 0
  - pgbouncer-nogss: negotiation off

Clients log in to pgbouncer with a password, as app_md5 (md5) or app_scram (SCRAM);
pgbouncer always logs in to Postgres as houston. Build the image first, then run:

    ASTRO_IMAGE_NAME=ap-pgbouncer-krb uv run pytest -v pgbouncer-krb/integration-test/test.py
"""

import logging
import os
import time
import uuid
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
) -> str:
    """Run sql through the given pgbouncer service, using psql from the Postgres container.

    pgoptions goes to psql as PGOPTIONS, which sends it in the startup packet's `options`.
    Logs what pgbouncer logged while handling the query, then the outcome.
    """
    log.info("Querying through %s as %s%s: %s", pgbouncer, user, f" with PGOPTIONS={pgoptions}" if pgoptions else "", sql)
    seen = len(service_log_lines(stack, pgbouncer))
    try:
        result = stack.compose.execute(
            "postgres",
            ["psql", f"host={pgbouncer} port=6432 dbname=gssdb user={user} connect_timeout=15", "-At", "-c", sql],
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
