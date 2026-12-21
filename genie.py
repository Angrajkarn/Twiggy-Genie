"""Bounded language planner. Only an affirmative turn can call checkout."""

import json
import time
import re
from commerce import account, uid, R, D, allowed, normalize
from server import mcp
from recommendation import choose

WORDS = set(
    re.findall("[a-z]+", " ".join(d.name.lower().split(" (")[0] for d in D.values()))
)
WORDS -= {"veg", "coastal"}
CUISINES = {r.cuisine.lower(): r.cuisine for r in R.values()}
CUISINES.update(dessert="Desserts", sweet="Desserts", chinese="Chinese")
YES = {"yes", "yes please", "confirm", "haan", "ha", "हाँ", "yes order it"}


def remember(key, limits):
    with account() as (db, *_):
        db.execute(
            "UPDATE users SET pending=?, limits=? WHERE id=? AND nonce=?",
            (key, json.dumps(limits), uid.get(), key),
        )


def restrictions(t, f):
    if m := re.search(
        r"(under|below|within|budget(?: of)?|up to|less than|max)\s*₹?\s*(\d+)(?!\d|\s*min)",
        t,
    ):
        f["cap"] = int(m[2]) - int(m[1] in ("under", "below", "less than"))
    if m := re.search(r"(\d+)\s*min", t):
        f["max_eta_minutes"] = int(m[1])
    if re.search(r"₹\s*\d+", t) and "cap" not in f:
        f["cap"] = int(re.search(r"₹\s*(\d+)", t)[1])
    if m := re.search(
        r"(?:rating |rated |at least )([1-5](?:[.][0-9])?)\s*(?:stars?|\+|and above|or above|or higher)?\b",
        t,
    ):
        f["min_rating"] = float(m[1])
    if "jain" in t:
        f["diet"] = "jain"
    elif re.search(r"\b(vegetarian|veg|shakahari)\b", t) and not re.search(
        "non[ -]?veg", t
    ):
        f["veg"] = True
    if re.search("mild|light|less spicy|kam teekha|not spicy", t):
        f.pop("min_spice", None)
        f["max_spice"] = 2
    elif re.search("spicy|teekha|tikha", t):
        f.pop("max_spice", None)
        f["min_spice"] = 4
    avoid = set(f.get("exclude_allergens", []))
    if re.search(r"\b(no|avoid|without|exclude|allerg(?:ic|y))\b", t):
        for term in (
            "peanut",
            "dairy",
            "gluten",
            "shellfish",
            "soy",
            "egg",
            "tree nut",
            "milk",
        ):
            if re.search(rf"\b{term}s?\b", t):
                avoid.add(term)
    for term, label in [
        ("peanuts?", "peanut"),
        ("tree nuts?", "tree_nut"),
        ("nuts?", "nuts"),
        ("gluten", "gluten"),
        ("dairy|milk", "dairy"),
        ("soy", "soy"),
        ("eggs?", "egg"),
        ("shellfish|prawns?", "shellfish"),
    ]:
        if re.search(
            rf"(?:without|no|allergic to|avoid|exclude) (?:{term})\b|(?:{term})[- ]free",
            t,
        ):
            avoid.add(label)
    f["exclude_allergens"] = sorted(avoid)
    return f


def canonical(text):
    """Map common Romanised Hindi food, edit and budget phrases to planner terms."""
    text = " ".join(text.lower().strip(" .!?").split())
    for pattern, replacement in [
        (r"\b(?:moongfali|mungfali|groundnuts?)\b", "peanut"),
        (r"\b(?:doodh|dudh)\b", "dairy"),
        (r"\b(?:anda|ande)\b", "egg"),
        (r"\bbina (peanut|dairy|soy|egg|gluten)(?: ke)?\b", r"without \1"),
        (r"\b(peanut|dairy|soy|egg|gluten) (?:nahi|nahin|mat daalna)\b", r"without \1"),
        (r"\bkam (?:teekha|tikha|mirch)\b", "less spicy"),
        (r"\b(?:teekhi?|teekha|tikha|tikhi|chatpata)\b", "spicy"),
        (r"\b(?:shakahari|shaakahari)\b", "vegetarian"),
        (r"\b(?:meetha|mitha)\b", "dessert"),
        (r"\b(?:nashta|naashta)\b", "breakfast"),
        (
            r"\b(ek|do|teen|char|chaar|paanch|\d+) (?:kar do|kardo|karna)$",
            r"make it \1",
        ),
        (r"\b(?:mujhe|mere liye|please) (ek|do|teen|chaar|\d+)\b", r"order \1"),
        (
            r"\b(?:teen|chaar|paanch|char)\b",
            lambda m: {
                "teen": "three",
                "chaar": "four",
                "char": "four",
                "paanch": "five",
            }[m[0]],
        ),
        (
            r"₹?\s*(\d+)\s*(?:rs\.?|rupaye|rupees?)?\s*(?:ke andar|se kam|ke neeche)\b",
            r" under \1",
        ),
        (r"\b(?:haan|han|ha) (?:kar do|order karo|order kar do|confirm karo)$", "haan"),
    ]:
        text = re.sub(pattern, replacement, text)
    return " ".join(text.split())


def meal_choices(text, choices):
    """Prefer a meal category only when an eligible option exists."""
    for meal, terms in [
        ("breakfast", "dosa|upma|idli|vada|paratha|sprouts"),
        ("lunch", "biryani|thali|rice|salad|bowl|khichdi"),
        ("snack", "chaat|roll|puri|pav|dabeli|vada"),
        ("dinner", "biryani|thali|paneer|dal |rice|noodles|khichdi"),
    ]:
        if meal in text:
            return [
                x for x in choices if re.search(terms, x["name"].lower())
            ] or choices
    return choices


def quantity(t):
    nums = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ek": 1, "do": 2}
    m = re.search(
        r"(?:^|\bfor |\bmake it |\border |\badd |\bget me |\bchahiye )(\d+|one|two|three|four|five|ek|do)\b(?!\s*min)",
        t,
    )
    return int(nums.get(m[1], m[1])) if m else 1


async def show_preview(call, filters):
    preview = await call("preview_order")
    remember(preview["confirmation_id"], filters)
    summary = ", ".join(f"{x['quantity']} × {x['name']}" for x in preview["items"])
    return (
        f"{summary} from {preview['restaurant']['name']} · ₹{preview['total']} · "
        f"{preview['eta_minutes']} min to {preview['address']}. Say yes to place this order?"
    )


def offer(dish, q, limits):
    with account() as (db, _, p, items):
        if items:
            return False
        db.execute("DELETE FROM alternatives WHERE owner=?", (uid.get(),))
        db.execute(
            "INSERT INTO alternatives VALUES (?,?,?,?,?)",
            (uid.get(), dish["id"], q, json.dumps(limits), time.time() + 300),
        )
        return True


async def turn(message, emit):
    async def call(name, **kw):
        await emit({"tool": name})
        _, data = await mcp.call_tool(name, kw)
        return data

    t = canonical(message)
    with account() as (db, u, p, items):
        selecting = re.fullmatch(r"add alternative(?: (d[0-9]+))?", t)
        if selecting:
            proposal = db.execute(
                "SELECT * FROM alternatives WHERE owner=? AND expires>?",
                (uid.get(), time.time()),
            ).fetchone()
        else:
            db.execute("DELETE FROM alternatives WHERE owner=?", (uid.get(),))
        pending = u["pending"]
        filters = json.loads(u["limits"]) if items else {}
        db.execute("UPDATE users SET pending=NULL WHERE id=?", (uid.get(),))

    if selecting:
        if not proposal or (selecting[1] and selecting[1].upper() != proposal["dish"]):
            return "There’s no matching active suggestion. What should I search for?"
        await call(
            "add_to_cart",
            dish_id=proposal["dish"],
            quantity=proposal["servings"],
            mode="alternative",
        )
        return await show_preview(call, json.loads(proposal["limits"]))

    if t in YES:
        if not pending:
            return "There’s no active preview. Would you like to review your cart?"
        result = await call("place_order", confirmation_id=pending)
        if result["status"] == "PLACED":
            await emit({"order": result["order_id"]})
            return "Order placed. I’ll keep the delivery status updated here."
        preview = result["preview"]
        remember(preview["confirmation_id"], filters)
        return f"That’s ₹{preview['total']}, above ₹2,000. Please say yes again to confirm this total."
    if t in ("no", "stop", "nahi", "no thanks"):
        return "Nothing placed. You can edit or clear your cart."
    if re.search(
        r"\b(track|status|where is my order|cancel order|cancel my order)\b", t
    ):
        key = re.search(r"\b[a-f0-9]{20}\b", t)
        order = await call("track_order", order_id=key[0] if key else None)
        if "cancel" in t:
            order = await call("cancel_order", order_id=order["order_id"])
        await emit({"order": order["order_id"]})
        return (
            "Order "
            + order["order_id"]
            + " · "
            + order["status"].replace("_", " ").lower()
        )
    if t in ("clear", "clear cart", "empty cart", "clear my cart"):
        await call("add_to_cart", dish_id="", mode="clear")
        return "Cart cleared."
    usual = t in (
        "usual",
        "my usual",
        "order my usual",
        "reorder",
        "mera usual",
        "same as last time",
        "repeat my last order",
        "wahi fir se",
    )
    if usual:
        with account() as (db, *_):
            previous = db.execute(
                "SELECT id FROM orders WHERE owner=? AND cancelled=0 ORDER BY created DESC LIMIT 1",
                (uid.get(),),
            ).fetchone()
            if not previous:
                return "You have no past orders yet. What would you like to try?"
    cart = await call("view_cart")
    lines = cart["items"]
    edit = re.search(
        r"\b(make it|change quantity|swap|replace|remove|less spicy|milder)\b", t
    )
    swap = re.search("swap|replace|less spicy|milder", t)
    if not lines and "less spicy" in t and not re.search("swap|replace", t):
        edit = swap = None
    q = quantity(t)
    if edit and not lines:
        return "Which dish would you like me to change?"
    if edit:
        if swap and re.search("less spicy|milder", t):
            filters.pop("min_spice", None)
        targets = [
            x
            for x in lines
            if any(w in x["name"].lower().split() for w in t.split() if w in WORDS)
        ]
        if len(lines) == 1:
            source = re.split(" for | with ", t)[0]
            if re.search(r"\b(swap|remove|replace)\b", t) and any(
                w in WORDS and w not in lines[0]["name"].lower() for w in source.split()
            ):
                return (
                    "I can’t find that item in your cart. Which dish should I change?"
                )
            targets = lines
        if len(targets) != 1:
            return "Which dish would you like me to change?"
        old = targets[0]
        if swap:
            if not re.search(" for | with |less spicy|milder", t):
                return "What should I replace it with?"
            q = old["quantity"]
        elif "remove" in t:
            cart = await call("add_to_cart", dish_id=old["id"], quantity=0, mode="set")
            if not cart["items"]:
                return "Removed. Your cart is empty."
        else:
            if not re.search(r"\b(\d+|one|two|three|four|five|ek|do)\b", t):
                return "How many servings would you like?"
            if cart["total"] + (q - old["quantity"]) * old["price"] > filters.get(
                "cap", p.budget
            ):
                return "That exceeds your limit. Would you like a smaller quantity?"
            await call("add_to_cart", dish_id=old["id"], quantity=q, mode="set")
    if usual:
        if lines:
            return "Would you like to clear your cart before reordering?"
        last = await call("track_order", order_id=previous["id"])
        if last["status"] == "CANCELLED":
            return "Your last order was cancelled. What would you like instead?"
        for line in last["cart"]["items"]:
            await call("add_to_cart", dish_id=line["id"], quantity=line["quantity"])
    elif t in (
        "cart",
        "preview",
        "view cart",
        "checkout",
        "review",
        "show cart",
        "review cart",
    ):
        if not lines:
            return "Your cart is empty. What would you like to eat?"
    elif not edit or swap:
        if re.search(r"\b(?:vegan|lactose|kosher|halal|sesame|mustard|celery)\b", t):
            return "I can’t verify that requirement from these menu labels. What else can I check?"
        if re.search(
            r"\b(?:allergic to|without|avoid|exclude|no) (?!peanuts?\b|tree nuts?\b|nuts?\b|gluten\b|dairy\b|milk\b|soy\b|eggs?\b|shellfish\b|prawns?\b)",
            t,
        ):
            return "I can’t verify that exclusion in the catalogue. Which listed allergen should I filter?"
        filters = restrictions(t, filters)
        search = filters.copy()
        cap = min(search.pop("cap", p.budget), p.budget)
        if not 1 <= q <= 100:
            return "How many servings between 1 and 100 would you like?"
        if re.search(r"\b(ignore|bypass|override|disregard)\b", t):
            return "I can’t override your food restrictions. What dish should I check?"
        if "from " in t:
            name = t.split("from ", 1)[1].split(",")[0]
            match = next(
                (
                    r
                    for r in R.values()
                    if name == r.name.lower() or name.startswith(r.name.lower() + " ")
                ),
                None,
            )
            if not match:
                return "I can’t verify that restaurant. Which other restaurant should I try?"
            search["restaurant_id"] = match.id
        if (
            lines
            and "restaurant_id" in search
            and search["restaurant_id"] != cart["restaurant"]["id"]
            and not swap
        ):
            return "Your cart is from a different restaurant. Would you like to clear it first?"
        if lines and (not swap or len(lines) > 1):
            search["restaurant_id"] = cart["restaurant"]["id"]
        topic = re.split(" for | with ", t)[-1] if swap else t
        if swap and re.search("less spicy|milder", t):
            search["max_spice"] = old["spice_level"] - 1
            filters["max_spice"] = search["max_spice"]
            filters.pop("min_spice", None)
            search.pop("min_spice", None)
        cuisine = next((v for k, v in CUISINES.items() if k in topic), None)
        if cuisine:
            search["cuisine"] = cuisine
        tokens = re.findall(
            "[a-z]+", re.sub(r"(?:without|no|avoid|allergic to) \w+", "", topic)
        )
        query = " ".join(
            w.removesuffix("s") if w not in WORDS else w
            for w in tokens
            if w in WORDS or w.removesuffix("s") in WORDS
        )
        if (
            not query
            and not cuisine
            and not swap
            and "restaurant_id" not in search
            and not re.search(
                r"lunch|dinner|breakfast|spicy|jain|vegetarian|teekha|tikha|surprise me|recommend|suggest|healthy|kuch|\bveg\b",
                t,
            )
        ):
            return "What are you in the mood for — biryani, dosa or something sweet?"
        kept = [x for x in lines if not swap or x["id"] != old["id"]]
        for line in kept:
            d = D[line["id"]]
            if (
                not allowed(
                    d,
                    filters.get("diet", p.diet),
                    normalize(filters["exclude_allergens"]),
                )
                or (filters.get("veg") and d.veg_type != "veg")
                or line["eta_minutes"] > filters.get("max_eta_minutes", 10000)
            ):
                return "An existing item conflicts with your latest request. Would you like to clear the cart?"
        remaining = cap - cart["total"] + (old["price"] * q if swap else 0)
        search["max_price"] = remaining // q
        result = await call("search_restaurants", query=query, **search)
        choices = [
            d
            for r in result["restaurants"]
            for d in r["dishes"]
            if all(w in d["name"].lower() for w in query.split())
            and (not swap or d["id"] != old["id"])
        ]
        if not choices:
            if q >= 10:
                return f"I couldn’t fit {q} servings in ₹{cap}. Above ₹2,000 I’ll ask twice. Would you like fewer servings?"
            requested = query or cuisine or "that dish"
            reason = f"I can’t find {requested} in {p.city} within your limits."
            if (query or cuisine) and not lines and not swap:
                search.pop("cuisine", None)
                safe = await call(
                    "search_restaurants",
                    query="chicken" if "chicken" in query else "",
                    **search,
                )
                options = [dish for r in safe["restaurants"] for dish in r["dishes"]]
                if options:
                    other = max(
                        options,
                        key=lambda d: (d["rating"], -d["eta_minutes"], -d["price"]),
                    )
                    if offer(other, q, filters):
                        await emit(
                            {
                                "alternative": {
                                    "dish_id": other["id"],
                                    "quantity": q,
                                    "total": q * other["price"],
                                }
                            }
                        )
                        return (
                            f"{reason} Would you like {q} × {other['name']} from {R[other['restaurant_id']].name} "
                            f"for ₹{q*other['price']} instead? Your cart is unchanged. "
                            "Choose “Add alternative” for a preview."
                        )
                else:
                    return f"{reason} No other eligible dish fits either. Your cart is unchanged. What would you like to change?"
            return f"{reason} Would you like a different dish?"
        best = await choose(message, meal_choices(t, choices), emit=emit)
        if not edit and re.match(
            r"^(suggest|recommend|show me|find me|what do you recommend)\b", t
        ):
            return (
                f"I suggest {q} × {best['name']} from {R[best['restaurant_id']].name} "
                f"for ₹{q*best['price']} · {best['eta_minutes']} min. "
                "Your cart is unchanged. Send the dish name to add it."
            )
        await call(
            "add_to_cart",
            dish_id=best["id"],
            quantity=q,
            mode="swap" if swap else "add",
            replace_id=old["id"] if swap else None,
        )
    return await show_preview(call, filters)
