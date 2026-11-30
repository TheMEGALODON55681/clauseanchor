from __future__ import annotations

import json
import random
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.main import create_app
from app.services.scope import SCOPE_NOTICE
from tests.synthetic import synthetic_catalogue

HEALTH = "/api/v1/health"
READY = "/api/v1/ready"
CAPABILITIES = "/api/v1/capabilities"
SESSIONS = "/api/v1/sessions"
CURRENT = "/api/v1/sessions/current"
OK_STORE = {"store": "ok", "database": "ok"}

MakeClient = Callable[..., TestClient]


def _error(response, status: int, code: str) -> dict:
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    return error


def test_openapi_is_served_under_api_v1_and_every_path_sits_there(client: TestClient) -> None:
    response = client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    paths = set(response.json()["paths"])
    assert {HEALTH, READY, CAPABILITIES, SESSIONS, CURRENT} <= paths
    assert all(path.startswith("/api/v1/") for path in paths)


def test_create_app_without_settings_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUSEANCHOR_ANALYZER", "bogus")
    with pytest.raises(ConfigError, match="CLAUSEANCHOR_ANALYZER"):
        create_app()


def test_health_is_ok(client: TestClient) -> None:
    response = client.get(HEALTH)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_checks_no_dependency(make_client: MakeClient, tmp_path: Path) -> None:
    client = make_client(
        catalogue_path=tmp_path / "absent.json", analyzer="real", artifacts_dir=tmp_path / "absent"
    )
    assert client.get(HEALTH).status_code == 200


def test_ready_when_analyzer_and_catalogue_are_fine(client: TestClient) -> None:
    response = client.get(READY)
    assert response.status_code == 200
    assert response.json() == {
        "ready": True,
        "checks": {"analyzer": "ok", "catalogue": "ok", **OK_STORE},
    }


def test_not_ready_without_a_catalogue(make_client: MakeClient, tmp_path: Path) -> None:
    response = make_client(catalogue_path=tmp_path / "absent.json").get(READY)
    error = _error(response, 503, "NOT_READY")
    assert error["details"] == {"checks": {"analyzer": "ok", "catalogue": "missing", **OK_STORE}}
    assert error["retryable"] is True


def test_not_ready_with_an_invalid_catalogue(make_client: MakeClient, tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    error = _error(make_client(catalogue_path=bad).get(READY), 503, "NOT_READY")
    assert error["details"]["checks"]["catalogue"] == "invalid"


@pytest.mark.parametrize("missing", ["no directory", "no setting"])
def test_real_analyzer_without_its_artifacts_is_not_ready(
    make_client: MakeClient, tmp_path: Path, missing: str
) -> None:
    artifacts = tmp_path / "absent" if missing == "no directory" else None
    client = make_client(analyzer="real", artifacts_dir=artifacts, artifacts_sha256="ab" * 32)
    response = client.get(READY)
    error = _error(response, 503, "NOT_READY")
    assert error["details"]["checks"] == {"analyzer": "failed", "catalogue": "ok", **OK_STORE}
    assert str(tmp_path) not in response.text


def test_not_ready_when_the_database_stops_answering(client: TestClient) -> None:
    client.app.state.store.close()
    error = _error(client.get(READY), 503, "NOT_READY")
    assert error["details"]["checks"]["database"] == "unavailable"
    assert error["details"]["checks"]["store"] == "ok"


def test_not_ready_when_the_expiry_sweep_has_stopped(client: TestClient) -> None:
    client.app.state.sweeper.cancel()
    # The cancel lands on the next turn of the app's loop, and a request runs on that loop
    client.get(HEALTH)
    error = _error(client.get(READY), 503, "NOT_READY")
    assert error["details"]["checks"]["store"] == "sweep_stopped"
    assert error["details"]["checks"]["database"] == "ok"


def test_health_stays_dependency_free_with_a_dead_store(client: TestClient) -> None:
    client.app.state.store.close()
    client.app.state.sweeper.cancel()
    assert client.get(HEALTH).status_code == 200


def test_real_analyzer_that_loaded_is_ready(
    make_client: MakeClient, tmp_path: Path, fake_core: object
) -> None:
    client = make_client(analyzer="real", artifacts_dir=tmp_path, artifacts_sha256="ab" * 32)
    response = client.get(READY)
    assert response.status_code == 200
    assert response.json()["checks"]["analyzer"] == "ok"


def test_capabilities_lists_the_scope_mode_version_and_categories(client: TestClient) -> None:
    response = client.get(CAPABILITIES)
    assert response.status_code == 200
    body = response.json()
    # An exact key set: a score, verdict or completeness field would fail here
    assert set(body) == {"scope_notice", "mode", "catalogue_version", "categories"}
    assert body["mode"] == "sample"
    assert body["catalogue_version"] == "synthetic-test-0"
    assert body["categories"] == synthetic_catalogue()["categories"]


def test_capabilities_mode_comes_from_the_analyzer(make_client: MakeClient, tmp_path: Path) -> None:
    client = make_client(analyzer="real", artifacts_dir=tmp_path)
    assert client.get(CAPABILITIES).json()["mode"] == "real"


def test_scope_notice_in_the_response_equals_the_constant_byte_for_byte(
    client: TestClient,
) -> None:
    notice = client.get(CAPABILITIES).json()["scope_notice"]
    assert notice.encode("utf-8") == SCOPE_NOTICE.encode("utf-8")


def test_capabilities_without_a_catalogue_is_a_503(make_client: MakeClient, tmp_path: Path) -> None:
    response = make_client(catalogue_path=tmp_path / "absent.json").get(CAPABILITIES)
    error = _error(response, 503, "CATALOGUE_UNAVAILABLE")
    assert error["retryable"] is False


def test_capabilities_with_an_invalid_catalogue_is_a_503(
    make_client: MakeClient, tmp_path: Path
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"catalogue_version": "x", "categories": []}', encoding="utf-8")
    _error(make_client(catalogue_path=bad).get(CAPABILITIES), 503, "CATALOGUE_UNAVAILABLE")


# The 15 malformed requests of the 27 November probe. "{token}" becomes a live session's token.
SESSION = {"Authorization": "Bearer {token}"}
AS_JSON = {**SESSION, "Content-Type": "application/json"}
MALFORMED = [
    ("GET", "/jobs/../../etc/passwd", None, SESSION),
    ("GET", "/documents/' OR 1=1 --", None, SESSION),
    ("GET", "/documents/" + "a" * 5000, None, SESSION),
    ("POST", "/documents", b"", SESSION),
    ("POST", "/documents", b"just text, not a pdf", SESSION),
    ("POST", "/documents", random.Random(20261127).randbytes(4096), SESSION),
    ("POST", "/documents/x/analyses", b"{not json", AS_JSON),
    ("POST", "/documents/x/analyses", json.dumps({"category_ids": ["a"] * 200}).encode(), AS_JSON),
    ("POST", "/documents/x/analyses", b"{" + b'"a":1,' * 20000 + b'"b":1}', AS_JSON),
    ("GET", "/capabilities", None, {"Authorization": "Bearer " + "x" * 10000}),
    ("GET", "/jobs/1", None, {"Authorization": "Basic Zm9vOmJhcg=="}),
    ("GET", "/jobs/1", None, {}),
    ("DELETE", "/sessions/current", None, {"Authorization": "Bearer not-a-token"}),
    ("PUT", "/sessions", None, {}),
    ("PATCH", "/documents/1", None, SESSION),
]
# A piece of each request that must not come back in any reply, the session's token included
SENT = (
    b"passwd",
    b"OR 1=1",
    b"aaaaaaaaaa",
    b"not a pdf",
    b"not json",
    b'"a":1',
    b"xxxxxxxxxx",
    b"Zm9vOmJhcg",
    b"not-a-token",
)


@pytest.mark.parametrize(
    ("method", "path", "body", "headers"),
    MALFORMED,
    ids=[
        "dot-segments",
        "sql-id",
        "long-id",
        "empty-upload",
        "text-upload",
        "noise-upload",
        "broken-json",
        "200-ids",
        "20000-keys",
        "long-token",
        "basic-auth",
        "no-auth",
        "bad-token",
        "put",
        "patch",
    ],
)
def test_a_malformed_request_never_gets_a_500_or_its_own_input_back(
    client: TestClient, method: str, path: str, body: bytes | None, headers: dict[str, str]
) -> None:
    token = client.post(SESSIONS).json()["token"]
    sent = {name: value.format(token=token) for name, value in headers.items()}
    reply = client.request(method, "/api/v1" + path, content=body, headers=sent)
    assert reply.status_code < 500
    assert [piece for piece in (*SENT, token.encode()) if piece in reply.content] == []
