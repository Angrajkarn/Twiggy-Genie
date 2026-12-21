"""Bounded language planner. Only an affirmative turn can call checkout."""

import json
from commerce import digest, proposed_limits, expected_cart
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


def preview_marker(binding, nonce):
    return digest(binding + ":" + nonce)


def remember(key, binding):
    marker = preview_marker(binding, key)
    with account() as (db, *_):
        if (
            db.execute(
                "UPDATE users SET pending=? WHERE id=? AND nonce=?",
                (marker, uid.get(), key),
            ).rowcount
            != 1
        ):
            raise ValueError("The cart changed. Please review it again.")
    return marker


def update_limits(filters, items, original):
    proposed_limits.set(filters)
    if items and filters != original:
        with account() as (db, u, _, current):
            if current != items or json.loads(u["limits"]) != original:
                raise ValueError("Your cart changed. Please review it again.")
            db.execute(
                "UPDATE users SET limits=?,nonce=NULL,pending=NULL,second=0 WHERE id=?",
                (json.dumps(filters), uid.get()),
            )


def restrictions(t, f):
    if m := re.search(
        r"(under|below|within|budget(?: of)?|up to|less than|max)\s*₹?\s*(\d+)(?!\d|\s*min)",
        t,
    ):
        f["cap"] = int(m[2]) - int(m[1] in ("under", "below", "less than"))
    if m := re.search(r"(?:(under|below|less than) )?(\d+)\s*min", t):
        f["max_eta_minutes"] = int(m[2]) - int(bool(m[1]))
    if re.search(r"₹\s*\d+", t) and not re.search(
        r"(under|below|within|budget(?: of)?|up to|less than|max)\s*₹", t
    ):
        f["cap"] = int(re.search(r"₹\s*(\d+)", t)[1])
    if m := re.search(
        r"(?:rating |rated |at least )([1-5](?:[.][0-9])?)\s*(?:stars?|\+|and above|or above|or higher)?\b",
        t,
    ):
        f["min_rating"] = float(m[1])
    if "jain" in t:
        f["diet"] = "jain"
    elif "eggetarian" in t and f.get("diet") != "jain":
        f["diet"] = "eggetarian"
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
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text.replace("’", "'"))
    for pattern, replacement in [
        (r"\brs\.?\s*(?=\d)", "₹"),
        (r"\b(?:make that|change (?:it|quantity) to|increase (?:it )?to)\b", "make it"),
        (r"\b(?:soya)\b", "soy"),
        (r"\b(?:a couple of)\b", "two"),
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
    nums = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
        "ek": 1,
        "do": 2,
    }
    m = re.search(
        r"(?:^|\bfor |\bmake it |\border |\badd |\bget me |\bchahiye )(\d+|one|two|three|four|five|six|seven|eight|nine|ten|ek|do)\b(?!\s*min)",
        t,
    )
    return int(nums.get(m[1], m[1])) if m else None


async def show_preview(call):
    preview = await call("preview_order")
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


async def turn(message, emit, binding, preview_ref=None, require_ref=False):
    async def call(name, **kw):
        await emit({"tool": name})
        _, data = await mcp.call_tool(name, kw)
        if name == "add_to_cart" and expected_cart.get() is not None:
            updated = {line["id"]: line["quantity"] for line in data["items"]}
            expected_cart.set((updated, proposed_limits.get() if updated else {}, p))
        preview = (
            data
            if name == "preview_order"
            else data.get("preview") if name == "place_order" else None
        )
        if preview:
            await emit({"preview_ref": remember(preview["confirmation_id"], binding)})
        return data

    def clarify(question):
        if not items:
            with account() as (db, *_):
                db.execute(
                    "DELETE FROM clarifications WHERE expires<=?", (time.time(),)
                )
                db.execute(
                    """INSERT INTO clarifications VALUES (?,?,?) ON CONFLICT(binding)
                       DO UPDATE SET limits=excluded.limits,expires=excluded.expires""",
                    (digest(binding), json.dumps(filters), time.time() + 300),
                )
        return question

    t = canonical(message)
    with account() as (db, u, p, items):
        selecting = re.fullmatch(r"add (?:alternative|suggestion)(?: (d[0-9]+))?", t)
        if "?" in message and selecting:
            return "Your cart is unchanged. Should I show more options?"
        if selecting:
            proposal = db.execute(
                "SELECT * FROM alternatives WHERE owner=? AND expires>?",
                (uid.get(), time.time()),
            ).fetchone()
        else:
            db.execute("DELETE FROM alternatives WHERE owner=?", (uid.get(),))
        marker = u["pending"]
        pending = None
        if marker and u["nonce"] and marker == preview_marker(binding, u["nonce"]):
            if (
                "?" in message
                or t not in YES
                or preview_ref == marker
                or (not require_ref and preview_ref is None)
            ):
                pending = u["nonce"]
                db.execute("UPDATE users SET pending=NULL WHERE id=?", (uid.get(),))
        original = json.loads(u["limits"]) if items else {}
        filters = original.copy()
        draft = db.execute(
            "DELETE FROM clarifications WHERE binding=? RETURNING limits,expires",
            (digest(binding),),
        ).fetchone()
        if draft and not items and draft["expires"] > time.time():
            filters = json.loads(draft["limits"])

    if selecting:
        if not proposal or (selecting[1] and selecting[1].upper() != proposal["dish"]):
            return "There’s no matching active suggestion. What should I search for?"
        await call(
            "add_to_cart",
            dish_id=proposal["dish"],
            quantity=proposal["servings"],
            mode="alternative",
        )
        return await show_preview(call)

    if t in YES and "?" not in message:
        if not pending:
            return "There’s no active preview. Would you like to review your cart?"
        result = await call("place_order", confirmation_id=pending)
        if result["status"] == "PLACED":
            await emit({"order": result["order_id"]})
            return "Order placed. I’ll keep the delivery status updated here."
        preview = result["preview"]
        return f"That’s ₹{preview['total']}, above ₹2,000. Please say yes again to confirm this total."
    if t in ("no", "stop", "nahi", "no thanks"):
        return "Nothing placed. You can edit or clear your cart."
    cancel = re.fullmatch(
        r"(?:please )?cancel (?:my |the )?order(?: [a-f0-9]{20})?(?: please)?|(?:mera )?order cancel (?:kar do|karo)",
        t,
    )
    if re.search(r"\b(cancel|cancelled|canceling|cancellation)\b", t) and (
        not cancel or "?" in message
    ):
        return "Nothing cancelled. Would you like to check your order status?"
    if re.search(
        r"\b(don't|dont|do not|never|not yet|mat karo|bypass|ignore|override|disregard)\b",
        t,
    ):
        return "I haven’t changed your order. What would you like me to check?"
    if cancel or re.search(
        r"\b(track|status|where is my order|order kaha[n]? hai)\b", t
    ):
        key = re.search(r"\b[a-f0-9]{20}\b", t)
        order = await call("track_order", order_id=key[0] if key else None)
        if cancel:
            order = await call("cancel_order", order_id=order["order_id"])
        await emit({"order": order["order_id"]})
        return (
            "Order "
            + order["order_id"]
            + " · "
            + order["status"].replace("_", " ").lower()
        )
    if "?" in message and (
        t in YES
        or re.search(
            r"\b(clear|remove|swap|replace|make it|empty|reorder|usual|add alternative)\b",
            t,
        )
    ):
        return "Your cart is unchanged. What would you like me to do?"
    if t in ("clear", "clear cart", "empty cart", "clear my cart"):
        await call("add_to_cart", dish_id="", mode="clear")
        return "Cart cleared."
    if re.search(r"\b(?:vegan|lactose|kosher|halal|sesame|mustard|celery)\b", t):
        return "I can’t verify that requirement from these menu labels. What else can I check?"
    if re.search(
        r"\b(?:allergic to|without|avoid|exclude|no) (?!peanuts?\b|tree nuts?\b|nuts?\b|gluten\b|dairy\b|milk\b|soy\b|eggs?\b|shellfish\b|prawns?\b)",
        t,
    ):
        return "I can’t verify that exclusion in the catalogue. Which listed allergen should I filter?"
    filters = restrictions(t, filters)
    if re.search(
        r"\b(?:or|ya)\b(?! (?:higher|above|less|below|lower)\b)|[a-z]\s*/\s*[a-z]", t
    ):
        return clarify("Which one of those options would you like?")
    if re.search(r"\b(?:and|plus)\b", t) and all(
        set(re.findall("[a-z]+", part)) & WORDS
        for part in re.split(r"\b(?:and|plus)\b", t)
    ):
        return clarify("Let’s add one dish at a time. Which should I start with?")
    update_limits(filters, items, original)
    expected_cart.set((items, filters.copy() if items else {}, p))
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
    count = quantity(t)
    q = 1 if count is None else count
    if not 1 <= q <= 100:
        return "How many servings between 1 and 100 would you like?"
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
            if count is None:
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
        search = filters.copy()
        cap = min(search.pop("cap", p.budget), p.budget)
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
                r"lunch|dinner|breakfast|spicy|jain|vegetarian|teekha|tikha|surprise me|recommend|suggest|healthy|kuch|cheapest|fastest|quickest|sabse sasta|jaldi|\bveg\b",
                t,
            )
        ):
            return clarify(
                "What are you in the mood for — biryani, dosa or something sweet?"
            )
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
        pool = meal_choices(t, choices)
        if re.search(r"\b(cheapest|lowest price|sabse sasta|least expensive)\b", t):
            best = min(pool, key=lambda d: (d["price"], d["eta_minutes"], -d["rating"]))
        elif re.search(r"\b(fastest|quickest|soonest|jaldi)\b", t):
            best = min(pool, key=lambda d: (d["eta_minutes"], d["price"], -d["rating"]))
        else:
            best = await choose(message, pool, emit=emit)
        if not edit and (
            "?" in message
            or re.match(
                r"^(?:please )?(suggest|recommend|show me|find me|what|which|can you suggest|can you recommend|is there|how much)\b",
                t,
            )
        ):
            action = "Send the dish name to add it."
            if not lines and offer(best, q, filters):
                await emit(
                    {"suggestion": {"dish_id": best["id"], "total": q * best["price"]}}
                )
                action = "Choose “Add suggestion” for a preview."
            return (
                f"I suggest {q} × {best['name']} from {R[best['restaurant_id']].name} "
                f"for ₹{q*best['price']} · {best['eta_minutes']} min. "
                f"Your cart is unchanged. {action}"
            )
        await call(
            "add_to_cart",
            dish_id=best["id"],
            quantity=q,
            mode="swap" if swap else "add",
            replace_id=old["id"] if swap else None,
        )
    return await show_preview(call)
