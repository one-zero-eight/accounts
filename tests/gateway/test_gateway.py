"""Real Angie boundary checks. Start tests/gateway/compose.yaml explicitly before this suite."""

import os
from uuid import uuid4

import httpx
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("GATEWAY_TESTS") != "1", reason="requires the explicit gateway test stack"
)


@pytest.fixture
def gateway():
    with httpx.Client(timeout=5, trust_env=False) as client:
        client.post("http://127.0.0.1:18982/test/reset").raise_for_status()
        yield client


def state(gateway):
    return gateway.get("http://127.0.0.1:18982/test/state").json()


def key_headers():
    return {"Authorization": "Bearer inh_svc_" + uuid4().hex}


@pytest.mark.parametrize("port", [18980, 18981])
def test_exchange_removes_external_credentials_and_forwards_path_query_body(gateway, port):
    headers = {
        **key_headers(),
        "Cookie": "__Host-inh-session=" + uuid4().hex,
        "X-Innohassle-User-Id": "507f1f77bcf86cd799439011",
        "Origin": "https://innohassle.ru",
    }
    response = gateway.post(f"http://127.0.0.1:{port}/clubs/v0/resource?q=value", headers=headers, content="payload")
    assert response.status_code == 200
    data = response.json()
    assert data["path"] == "/resource?q=value" and data["body"] == "payload"
    assert data["headers"]["Authorization"].startswith("Bearer internal-")
    for name in ("Cookie", "X-Innohassle-User-Id", "X-Telegram-User-Id", "X-Internal-Authorization"):
        assert name not in data["headers"]
    auth = state(gateway)["auth"]
    assert len(auth) == 1 and auth[0]["aud"] == "clubs"
    assert auth[0]["headers"]["X-Original-Method"] == "POST"
    assert auth[0]["headers"]["Authorization"] == headers["Authorization"]
    assert auth[0]["headers"]["Cookie"] == headers["Cookie"]
    assert not auth[0]["body"]


@pytest.mark.parametrize("port", [18980, 18981])
def test_accounts_preserves_cookie_and_key_without_exchange_but_internal_routes_are_closed(gateway, port):
    headers = {**key_headers(), "Cookie": "inh-session=" + uuid4().hex}
    response = gateway.get(f"http://127.0.0.1:{port}/accounts/v0/users/me", headers=headers)
    assert response.status_code == 200
    assert response.json()["headers"]["Cookie"] == headers["Cookie"]
    assert response.json()["headers"]["Authorization"] == headers["Authorization"]
    assert state(gateway)["auth"] == []
    for path in (
        "/accounts/v0/internal",
        "/accounts/v0/internal/token?aud=clubs",
        "/accounts/v0/internal/anything",
        "/_inh_auth?aud=clubs",
    ):
        assert gateway.get(f"http://127.0.0.1:{port}" + path, headers=headers).status_code == 404


def test_cache_isolates_every_security_relevant_input(gateway):
    headers = key_headers()
    url = "http://127.0.0.1:18980/clubs/v0/resource"
    first = gateway.get(url, headers=headers).json()["headers"]["Authorization"]
    assert gateway.get(url, headers=headers).json()["headers"]["Authorization"] == first
    assert len(state(gateway)["auth"]) == 1  # auth Cache-Control=no-store does not disable the private auth cache
    variants = [
        {**headers, "X-Innohassle-User-Id": "507f1f77bcf86cd799439011"},
        {**headers, "X-Innohassle-User-Id": "507f1f77bcf86cd799439012"},
        {**headers, "X-Telegram-User-Id": "1001"},
        {**headers, "X-Telegram-User-Id": "1002"},
        {**headers, "Origin": "https://innohassle.ru"},
        {**headers, "Origin": "https://local.innohassle.ru:3000"},
        {**headers, "Cookie": "inh-session=one"},
        {**headers, "Cookie": "inh-session=two"},
        key_headers(),
    ]
    for variant in variants:
        assert gateway.get(url, headers=variant).status_code == 200
    assert len(state(gateway)["auth"]) == 1 + len(variants)
    assert gateway.get("http://127.0.0.1:18980/maps/v0/resource", headers=headers).status_code == 200
    assert gateway.post(url, headers=headers).status_code == 200
    assert len(state(gateway)["auth"]) == 3 + len(variants)


def test_unsafe_cookie_method_requires_origin_and_does_not_reuse_get_cache(gateway):
    headers = {"Cookie": "inh-session=" + uuid4().hex}
    url = "http://127.0.0.1:18980/clubs/v0/resource"
    assert gateway.get(url, headers=headers).status_code == 200
    assert gateway.post(url, headers=headers).status_code == 403
    assert gateway.post(url, headers={**headers, "Origin": "https://innohassle.ru"}).status_code == 200


@pytest.mark.parametrize("credential, expected", [("invalid", 401), ("forbidden", 403), ("broken", 500)])
def test_authorization_failures_do_not_reach_service(gateway, credential, expected):
    response = gateway.get("http://127.0.0.1:18980/maps/v0/resource", headers={"Authorization": "Bearer " + credential})
    assert response.status_code == expected
    assert state(gateway)["service"] == []


def test_anonymous_preflight_passes_without_authorization(gateway):
    response = gateway.options(
        "http://127.0.0.1:18980/clubs/v0/resource",
        headers={"Origin": "https://innohassle.ru", "Access-Control-Request-Method": "POST"},
    )
    assert response.status_code == 200
    assert "Authorization" not in response.json()["headers"]
    assert "Cookie" not in response.json()["headers"]


def test_legacy_token_is_replaced_before_the_service(gateway):
    response = gateway.get(
        "http://127.0.0.1:18981/clubs/v0/resource",
        headers={"Authorization": "Bearer legacy-service", "X-Innohassle-User-Id": uuid4().hex[:24]},
    )
    assert response.status_code == 200
    assert response.json()["headers"]["Authorization"].startswith("Bearer internal-")
    assert "X-Innohassle-User-Id" not in response.json()["headers"]


def test_websocket_upgrade_uses_the_same_authentication_and_stripping(gateway):
    response = gateway.get(
        "http://127.0.0.1:18980/clubs/v0/socket",
        headers={
            **key_headers(),
            "Cookie": "inh-session=" + uuid4().hex,
            "Upgrade": "websocket",
            "Connection": "upgrade",
        },
    )
    assert response.status_code == 200
    headers = response.json()["headers"]
    assert headers["Upgrade"] == "websocket" and headers["Connection"] == "upgrade"
    assert "Cookie" not in headers
    assert len(state(gateway)["auth"]) == 1


@pytest.mark.parametrize("port", [18980, 18981])
def test_trusted_edge_scheme_is_preserved_and_direct_http_has_a_safe_default(gateway, port):
    for path in ("/accounts/v0/users/me", "/clubs/v0/resource"):
        for forwarded, expected in ((None, "http"), ("https", "https"), ("untrusted", "http")):
            headers = key_headers()
            if forwarded is not None:
                headers["X-Forwarded-Proto"] = forwarded
            response = gateway.get(f"http://127.0.0.1:{port}{path}", headers=headers)
            assert response.status_code == 200
            assert response.json()["headers"]["X-Forwarded-Proto"] == expected
            if path.startswith("/clubs/"):
                assert state(gateway)["auth"][-1]["headers"]["X-Forwarded-Proto"] == expected
