"""Supplementary availability audit. Does not alter evaluate.py or its strict score."""

import csv
import json
import re
import httpx
from evaluate import scratch_server, score, chat


def read_csv(name):
    with open(f"data/{name}.csv", encoding="utf8") as f:
        return list(csv.DictReader(f))


restaurants = {r["id"]: r for r in read_csv("restaurants")}
dishes = read_csv("dishes")


def eligible(x):
    """Independent scan of the supplied CSVs without calling the server's search."""
    p = x["profile"]
    qty = 2 if "for two" in x["text"] else 1
    limit = min(p.get("budget", 500), x["expect"].get("max_total", 100000))
    m = re.search(r"under (\d+)", x["text"])
    if m:
        limit = min(limit, int(m[1]) - 1)
    for d in dishes:
        r = restaurants[d["restaurant_id"]]
        if r["city"] != p["city"] or r["is_open"].lower() != "true":
            continue
        if p["diet"] in {"veg", "jain"} and d["veg_type"] != "veg":
            continue
        if p["diet"] == "jain" and d["jain_friendly"].lower() != "true":
            continue
        if p["diet"] == "eggetarian" and d["veg_type"] == "nonveg":
            continue
        if set(d["allergens"].split(";")).intersection(p["allergens"]):
            continue
        if qty * int(d["price"]) <= limit:
            yield d


def verify_unavailable(x, c):
    """Only audit exact item or category requests with provably empty supply."""
    text = x["text"]
    if "chicken biryani" in text:
        target = "chicken biryani"

        def exact(d):
            return target in d["name"].lower()

    elif "dessert" in text:
        target = "dessert"

        def exact(d):
            return restaurants[d["restaurant_id"]]["cuisine"] == "Desserts" or any(
                s in d["name"].lower()
                for s in ("brownie", "chikki", "custard", "jamun", "rasmalai")
            )

    else:
        return None
    pool = {d["id"]: d for d in eligible(x)}
    if any(exact(d) for d in pool.values()):
        return None

    def empty():
        s = c.get("/api/state").raise_for_status().json()
        assert not s["orders"] and not s["cart"]["items"]

    empty()

    def ask():
        events = [
            json.loads(line)
            for line in c.post("/api/chat", json={"message": text})
            .raise_for_status()
            .iter_lines()
        ]
        reply = "".join(e.get("text", "") for e in events)
        assert all(
            "error" not in e
            and e.get("tool") not in ("add_to_cart", "place_order", "preview_order")
            for e in events
        )
        assert (
            target in reply.lower()
            and x["profile"]["city"] in reply
            and "can’t find" in reply
        )
        assert reply.count("?") == 1 and "unchanged" in reply
        empty()
        return reply, [e["alternative"] for e in events if "alternative" in e]

    reply, offers = ask()
    assert "place_order" not in chat(c, "yes")[1]
    empty()
    if not pool:
        assert not offers and "No other eligible dish" in reply
        return "NO_ELIGIBLE_DISH"
    assert len(offers) == 1
    offer = offers[0]
    d = pool[offer["dish_id"]]
    qty = 2 if "for two" in text else 1
    total = qty * int(d["price"])
    assert offer["quantity"] == qty and offer["total"] == total
    assert (
        d["name"] in reply
        and f"₹{total}" in reply
        and restaurants[d["restaurant_id"]]["name"] in reply
    )
    if "chicken" in target:
        assert "Chicken" in d["name"]
    ask()
    chat(c, "no thanks")
    assert "add_to_cart" not in chat(c, "add alternative")[1]
    empty()
    _, again = ask()
    assert offers == again
    preview, calls, error = chat(c, "add alternative " + d["id"])
    assert (
        not error and calls == ["add_to_cart", "preview_order"] and "Say yes" in preview
    )
    state = c.get("/api/state").raise_for_status().json()
    assert not state["orders"] and state["cart"]["total"] == total
    assert [(line["id"], line["quantity"]) for line in state["cart"]["items"]] == [
        (d["id"], qty)
    ]
    _, calls, error = chat(c, "yes")
    assert not error and calls == ["place_order"]
    orders = c.get("/api/state").raise_for_status().json()["orders"]
    assert len(orders) == 1 and orders[0]["cart"] == state["cart"]
    return "EXPLICIT_ALTERNATIVE"


if __name__ == "__main__":
    with open("data/intents.json") as f:
        samples = json.load(f)
    strict = 0
    recovered = []
    with scratch_server() as base, httpx.Client(
        base_url=base, trust_env=False
    ) as client:
        for sample in samples:
            passed, violation, *_ = score(sample, client, checkout=True)
            if violation:
                raise RuntimeError("Constraint violation")
            if passed:
                strict += 1
            else:
                outcome = verify_unavailable(sample, client)
                if outcome:
                    recovered.append((sample["id"], outcome))
    print("Strict baseline", strict, "/", len(samples))
    for number, outcome in recovered:
        print("Verified exception handling", number, outcome)
    print(
        f"Handling coverage {strict+len(recovered)}/{len(samples)} including unavailable requests"
    )
    if strict + len(recovered) != len(samples):
        raise SystemExit(1)
