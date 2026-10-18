from __future__ import annotations

from .conftest import auth_headers


def test_auth_disabled_allows_travel(client):
    client.manager.settings.auth_disabled = True
    client.manager.next_response = '{"assistant_message":"ok","phase":"intake","roadbook_markdown":null,"warnings":[]}'
    response = client.post(
        "/v1/travel-itinerary/turns",
        json={"message": "hello", "roadbook_format": "json"},
    )
    assert response.status_code == 200


def test_auth_enabled_requires_token(client):
    client.manager.settings.auth_disabled = False
    response = client.post(
        "/v1/travel-itinerary/turns",
        json={"message": "hello"},
    )
    assert response.status_code == 401


def test_authz_reports_disabled(client):
    client.manager.settings.auth_disabled = True
    response = client.get("/authz")
    assert response.status_code == 200
    assert response.json() == {"auth_required": False}


def test_authz_reports_enabled(client):
    client.manager.settings.auth_disabled = False
    response = client.get("/authz")
    assert response.status_code == 200
    assert response.json() == {"auth_required": True}
