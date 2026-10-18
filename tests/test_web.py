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
