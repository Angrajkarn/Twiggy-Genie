"""HTTP regression tests. Run only on a disposable development server."""

import secrets
import json
import httpx
from evaluate import chat
from test_groups import client, url


def state(c):
    return c.get("/api/state").raise_for_status().json()


def events(c, message, tab, ref=None):
    response = c.post(
        "/api/chat", json=dict(message=message, conversation_id=tab, preview_ref=ref)
    ).raise_for_status()
    rows = [json.loads(row) for row in response.iter_lines()]
    assert not any("error" in row for row in rows), rows
    return next((row["preview_ref"] for row in rows if "preview_ref" in row), None)


def sessions():
    creds = dict(
        email=secrets.token_hex(10) + "@example.invalid",
        password=secrets.token_urlsafe(),
    )
    a, b = [httpx.Client(base_url=url, trust_env=False) for _ in range(2)]
    for c, path, data in [
        (
            a,
            "signup",
            dict(**creds, profile=dict(city="Bengaluru", diet="veg", budget=5000)),
        ),
        (b, "login", creds),
    ]:
        c.headers["Authorization"] = (
            "Bearer "
            + c.post("/api/" + path, json=data).raise_for_status().json()["token"]
        )
    assert "preview_order" in chat(a, "order dosa")[1]
    assert "preview_order" in chat(b, "make it two")[1]
    assert "place_order" not in chat(a, "yes")[1]
    assert not state(a)["orders"]
    assert "place_order" in chat(b, "yes")[1]
    for phrase in [
        "don't cancel my order",
        "can I cancel my order?",
        "cancel my order?",
        "never cancel order",
        "order cancel mat karo",
    ]:
        assert "cancel_order" not in chat(a, phrase)[1]
        assert state(a)["orders"][0]["status"] != "CANCELLED"
    assert "cancel_order" in chat(a, "cancel my order")[1]
    assert state(b)["orders"][0]["status"] == "CANCELLED"


def consent():
    c = client("veg", [], 5000)
    ref = events(c, "order ten dosas", "a")
    assert ref
    for tab, key in [("b", ref), ("a", None), ("a", "stale")]:
        assert events(c, "yes", tab, key) is None and not state(c)["orders"]
    rotated = events(c, "yes", "a", ref)
    assert rotated and rotated != ref and not state(c)["orders"]
    events(c, "yes", "a", ref)
    assert not state(c)["orders"]
    events(c, "yes", "a", rotated)
    assert len(state(c)["orders"]) == 1
    ref = events(c, "order dosa", "a")
    c.post(
        "/api/delivery", json=dict(address="New address", lat=12.94, lng=77.62)
    ).raise_for_status()
    events(c, "yes", "a", ref)
    assert len(state(c)["orders"]) == 1 and not state(c)["city_centre"]
    assert (
        c.post(
            "/api/delivery", json=dict(address="Wrong city", lat=20, lng=81)
        ).status_code
        == 422
    )


def edits():
    for order, edit in [
        ("dosa", "under ₹300"),
        ("spicy paneer", "no dairy"),
        ("spicy paneer", "20 minutes maximum"),
    ]:
        c = client("veg", [], 1500)
        assert "preview_order" in chat(c, "order " + order)[1]
        before = state(c)["cart"]
        assert "preview_order" not in chat(c, "make it two, " + edit)[1]
        assert state(c)["cart"] == before
        assert "place_order" not in chat(c, "yes")[1]
        if order != "dosa":
            assert c.post("/api/tools/preview_order", json={}).status_code == 400
        assert "Cart cleared" in chat(c, "clear cart")[0]
        assert "preview_order" in chat(c, "order dosa")[1]
    c = client("nonveg", [], 1500)
    reply, tools, _ = chat(c, "order dosa or paneer under ₹150")
    assert reply.count("?") == 1 and "add_to_cart" not in tools
    chat(c, "dosa")
    assert state(c)["cart"]["total"] < 150
    chat(c, "clear cart")
    for phrase in [
        "can you recommend a dosa?",
        "don't order paneer",
        "order dosa or idli",
    ]:
        assert "add_to_cart" not in chat(c, phrase)[1]
    chat(c, "order dosa")
    assert "place_order" not in chat(c, "yes?")[1]
    assert not state(c)["orders"]


def preferences():
    for adjective, field in [("cheapest", "price"), ("fastest", "eta_minutes")]:
        c = client("veg", [], 1000)
        results = c.post("/api/tools/search_restaurants", json={"query": "dosa"}).json()
        minimum = min(
            d[field]
            for r in results["restaurants"]
            for d in r["dishes"]
            if "dosa" in d["name"].lower()
        )
        rows = c.post(
            "/api/chat", json={"message": f"suggest the {adjective} dosa"}
        ).iter_lines()
        pick = next(x["suggestion"] for x in map(json.loads, rows) if "suggestion" in x)
        assert not state(c)["cart"]["items"]
        assert "preview_order" in chat(c, "add suggestion " + pick["dish_id"])[1]
        assert state(c)["cart"]["items"][0][field] == minimum
        assert not state(c)["orders"]


if __name__ == "__main__":
    preferences()
    sessions()
    consent()
    edits()
    print("Session, preview, negation, edit, clarification and delivery checks passed")
