"""Group links and language checks against a disposable server."""

import sys
import httpx
from evaluate import chat

url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def client(diet, allergens, budget):
    c = httpx.Client(base_url=url, trust_env=False)
    profile = dict(diet=diet, allergens=allergens, city="Bengaluru", budget=budget)
    c.headers["Authorization"] = (
        "Bearer "
        + c.post("/api/eval/token", json=profile).raise_for_status().json()["token"]
    )
    return c


def run():
    host = client("veg", [], 1000)
    friend = client("nonveg", ["gluten"], 500)
    assert host.post("/api/group/invite", json={}).status_code == 409
    host.post("/api/tools/add_to_cart", json=dict(dish_id="D0001")).raise_for_status()
    token = host.post("/api/group/invite", json={}).raise_for_status().json()["invite"]
    invite = dict(invite=token)
    assert host.post("/api/group/menu", json=invite).status_code == 409
    menu = friend.post("/api/group/menu", json=invite).raise_for_status().json()
    assert set(menu) == {"restaurant", "dishes"} and menu["dishes"]
    assert all(
        d["veg_type"] == "veg" and "gluten" not in d["allergens"]
        for d in menu["dishes"]
    )
    for key in ("D0002", "D0003", "D0026"):
        assert (
            friend.post("/api/group/add", json=dict(**invite, dish_id=key)).status_code
            == 409
        )
    pick = dict(**invite, dish_id="D0001")
    assert "preview_order" in chat(host, "Review cart")[1]
    friend.post("/api/group/add", json=pick).raise_for_status()
    assert "place_order" not in chat(host, "yes")[1]
    assert host.get("/api/state").json()["cart"]["total"] == 686
    assert friend.get("/api/state").json()["cart"]["total"] == 0
    assert friend.post("/api/group/add", json=pick).status_code == 409
    host.post("/api/group/close", json={}).raise_for_status()
    assert friend.post("/api/group/menu", json=invite).status_code == 404
    assert friend.post("/api/group/add", json=pick).status_code == 404
    chat(host, "clear cart")
    assert (
        "preview_order"
        in chat(
            host, "Mujhe ek teekha dosa chahiye, 300 rupaye ke andar, bina moongfali ke"
        )[1]
    )
    line = host.get("/api/state").json()["cart"]["items"][0]
    assert (
        line["price"] < 300
        and line["spice_level"] >= 4
        and "peanut" not in line["allergens"]
    )
    assert "place_order" not in chat(host, "do kar do")[1]
    assert host.get("/api/state").json()["cart"]["total"] < 300
    assert "place_order" not in chat(host, "yes")[1]
    print("Group restrictions, stale consent and Hinglish checks passed")


if __name__ == "__main__":
    run()
