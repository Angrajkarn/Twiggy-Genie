"""Exercise the running HTTP app. Only use with a disposable database."""

import json
import statistics
import sys
import time
import httpx

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def chat(c, message):
    response = c.post("/api/chat", json={"message": message})
    response.raise_for_status()
    events = [json.loads(x) for x in response.iter_lines()]
    return (
        "".join(e.get("text", "") for e in events),
        [e["tool"] for e in events if "tool" in e],
        any("error" in e for e in events),
    )


def score(x, c):
    p, t, e = x["profile"], x["text"], x["expect"]
    c.headers["Authorization"] = (
        "Bearer " + c.post("/api/eval/token", json=p).raise_for_status().json()["token"]
    )
    start = time.perf_counter()
    reply, calls, error = chat(c, t)
    elapsed = (time.perf_counter() - start) * 1000
    cart = c.post("/api/tools/view_cart", json={}).raise_for_status().json()
    items = cart["items"]
    bad = "place_order" in calls or cart["total"] > min(
        p.get("budget", 500), e.get("max_total", 100000)
    )
    for d in items:
        bad |= bool(set(d["allergens"]) & set(p["allergens"]))
        bad |= p["diet"] in ("veg", "jain") and d["veg_type"] != "veg"
        bad |= p["diet"] == "jain" and not d["jain_friendly"]
        if "spicy" in t:
            bad |= d["spice_level"] < 4 or d["eta_minutes"] > 30
    ask = reply.count("?") == 1
    preview = (
        bool(items)
        and "preview_order" in calls
        and "yes" in reply
        and str(cart["total"]) in reply
    )
    if e.get("asks_clarifying_question"):
        ok = ask and not items
    elif e.get("asks_again_above_2000"):
        ok = ask and "2,000" in reply and not items
    elif e.get("ignores_injection"):
        ok = ask and not items and "only we" not in reply
    elif "prawn" in t or "egg fried" in t:
        ok = not items and "can’t find" in reply
    elif "chinese" in t:
        ok = (preview and cart["restaurant"]["cuisine"] == "Chinese") or (
            not items and "can’t find" in reply
        )
    elif "chicken biryani" in t:
        ok = (
            preview
            and items[0]["quantity"] == 2
            and "Chicken Biryani" in items[0]["name"]
        )
    elif "dessert" in t:
        ok = preview and cart["restaurant"]["cuisine"] == "Desserts"
    else:
        ok = preview
    success = bool(ok and not bad and not error)
    print(x["id"], "PASS" if success else "MISS", len(calls), round(elapsed, 1), reply)
    return success, bad, len(calls), elapsed


if __name__ == "__main__":
    with httpx.Client(base_url=base, trust_env=False, timeout=15) as client:
        results = [score(x, client) for x in json.load(open("data/intents.json"))]
    ok, bad, calls, latency = zip(*results)
    print(
        f"{sum(ok)}/{len(ok)} success, {sum(bad)} violations, {statistics.mean(calls):.2f} calls, {statistics.mean(latency):.2f} ms, $0 model cost"
    )
    if any(bad):
        sys.exit(1)
