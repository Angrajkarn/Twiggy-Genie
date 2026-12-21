"""Probe ranking on an explicitly selected origin without adding or ordering food."""

import sys
import json
import httpx

with httpx.Client(base_url=sys.argv[1], timeout=60) as c:
    profile = dict(diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    token = c.post("/api/eval/token", json=profile).raise_for_status().json()["token"]
    c.headers["Authorization"] = "Bearer " + token
    try:
        response = c.post(
            "/api/chat",
            json={
                "message": "Suggest kuch teekha 300 rupaye ke andar, bina moongfali ke in 30 minutes"
            },
        ).raise_for_status()
        rows = list(map(json.loads, response.iter_lines()))
        assert not c.get("/api/state").raise_for_status().json()["cart"]["items"]
        assert all(
            row.get("tool") in (None, "view_cart", "search_restaurants") for row in rows
        )
        print("".join(row.get("text", "") for row in rows))
        print(
            [row for row in rows if "tool" in row or "usage" in row or "ranking" in row]
        )
        assert any("suggestion" in row for row in rows)
    finally:
        c.post("/api/logout", json={}).raise_for_status()
