from __future__ import annotations


def test_index_page_is_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "DeepSeek Harness 体验" in response.text
    assert response.headers["content-type"].startswith("text/html")


def test_cors_preflight_allows_authorization_header(client):
    response = client.options(
        "/v1/travel-itinerary/turns",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"


def test_web_history_requests_carry_auth_headers(client):
    html = client.get("/").text
    assert "function authHeaders()" in html
    assert html.count("headers: authHeaders()") >= 2
    assert "Array.isArray(turn.warnings)" in html


def test_web_page_has_no_stale_journey_wording(client):
    html = client.get("/").text
    assert "journey" not in html


def test_web_history_requests_carry_auth_headers(client):
    html = client.get("/").text
    assert "function authHeaders()" in html
    assert html.count("headers: authHeaders()") >= 2
    assert "Array.isArray(turn.warnings)" in html


def test_web_page_has_no_stale_journey_wording(client):
    html = client.get("/").text
    assert "journey" not in html
