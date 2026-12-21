"""Shared registered operations for remote clients, REST and Genie."""

import json
import secrets
import time
from typing import Annotated, Literal
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field
from commerce import (
    R,
    MENUS,
    Cart,
    Diet,
    Restaurant,
    Option,
    account,
    allowed,
    basket,
    checked_cart,
    normalize,
    travel,
    uid,
    proposed_limits,
    expected_cart,
)

mcp = FastMCP(
    "Twiggy",
    host="0.0.0.0",
    stateless_http=True,
    json_response=True,
    instructions="Review the latest preview with the user. Ask for explicit consent before each place_order call.",
)


class Menu(BaseModel):
    restaurant: Restaurant
    dishes: list[Option]


class Results(BaseModel):
    restaurants: list[Menu]


@mcp.tool()
def search_restaurants(
    query: str = "",
    city: str | None = None,
    cuisine: str = "",
    veg: bool = False,
    diet: Diet | None = None,
    max_price: int | None = None,
    min_rating: float = 0,
    max_eta_minutes: int | None = None,
    min_spice: int = 1,
    max_spice: int = 5,
    exclude_allergens: list[str] | None = None,
    restaurant_id: str | None = None,
) -> Results:
    """Open local restaurants with matching dishes. Price in INR per dish, rating for restaurant, spice 1–5. Profile restrictions always apply."""
    with account() as (_, u, p, items):
        pass
    avoid = normalize(exclude_allergens or [])
    words = query.lower().split()
    hits = []
    for r in R.values():
        if (
            not r.is_open
            or r.city != p.city
            or (city and city.lower() != r.city.lower())
        ):
            continue
        if (
            r.rating < min_rating
            or cuisine.lower() not in r.cuisine.lower()
            or (restaurant_id and r.id != restaurant_id)
        ):
            continue
        minutes = travel(p, r)
        choices = []
        for d in MENUS[r.id]:
            eta = d.prep_minutes + minutes
            if d.price > p.budget or (max_price is not None and d.price > max_price):
                continue
            if (
                max_eta_minutes is not None and eta > max_eta_minutes
            ) or not min_spice <= d.spice_level <= max_spice:
                continue
            if veg and d.veg_type != "veg":
                continue
            if not allowed(d, p.diet, p.allergens) or not allowed(
                d, diet or p.diet, avoid
            ):
                continue
            if not all(w in f"{r.name} {r.cuisine} {d.name}".lower() for w in words):
                continue
            choices.append(Option(**d.model_dump(), eta_minutes=eta))
        if choices:
            hits.append(
                Menu(restaurant=r, dishes=sorted(choices, key=lambda x: -x.rating))
            )
    return Results(restaurants=sorted(hits, key=lambda x: -x.restaurant.rating))


@mcp.tool()
def get_menu(restaurant_id: str) -> Menu:
    """Local menu respecting diet and allergens. Check is_open and budget before adding."""
    with account() as (_, u, p, items):
        r = R.get(restaurant_id)
        if not r or r.city != p.city:
            raise ValueError("Restaurant outside catalogue or city.")
        return Menu(
            restaurant=r,
            dishes=[
                Option(**d.model_dump(), eta_minutes=d.prep_minutes + travel(p, r))
                for d in MENUS[r.id]
                if allowed(d, p.diet, p.allergens)
            ],
        )


@mcp.tool()
def add_to_cart(
    dish_id: str,
    quantity: Annotated[int, Field(ge=0, le=100, strict=True)] = 1,
    mode: Literal["add", "set", "swap", "clear", "alternative"] = "add",
    replace_id: str | None = None,
) -> Cart:
    """Add servings. Set quantity 0 with mode set to remove, swap replaces replace_id atomically, clear uses empty dish_id. Alternative accepts an explicitly chosen Genie suggestion for an empty cart."""
    with account() as (db, u, p, items):
        snapshot = expected_cart.get()
        if snapshot is not None and snapshot != (items, json.loads(u["limits"]), p):
            raise ValueError("Your cart or address changed. Please review it again.")
        if mode == "alternative":
            proposal = db.execute(
                "SELECT * FROM alternatives WHERE owner=? AND expires>?",
                (uid.get(), time.time()),
            ).fetchone()
            if (
                items
                or not proposal
                or proposal["dish"] != dish_id
                or proposal["servings"] != quantity
            ):
                raise ValueError(
                    "That suggestion is no longer available. Search again."
                )
        if mode == "clear":
            items.clear()
        elif mode == "set" and quantity == 0:
            if not items.pop(dish_id, None):
                raise ValueError("Item missing.")
        else:
            if quantity < 1:
                raise ValueError("Positive quantity required.")
            if mode == "swap" and not items.pop(replace_id, None):
                raise ValueError("Item to replace is missing.")
            items[dish_id] = quantity + (0 if mode == "set" else items.get(dish_id, 0))
        limits = json.loads(
            proposal["limits"] if mode == "alternative" else u["limits"]
        )
        if proposed_limits.get() is not None and mode != "alternative":
            limits = proposed_limits.get()
        if not items:
            limits = {}
        # Permit removal even when another line still needs repair.
        result = basket(p, items) if quantity == 0 else checked_cart(p, items, limits)
        db.execute("DELETE FROM alternatives WHERE owner=?", (uid.get(),))
        if not result.restaurant:
            db.execute("DELETE FROM invites WHERE owner=?", (uid.get(),))
        else:
            db.execute(
                "DELETE FROM invites WHERE owner=? AND restaurant<>?",
                (uid.get(), result.restaurant.id),
            )
        db.execute(
            "UPDATE users SET cart=?,limits=?,nonce=NULL,pending=NULL,second=0 WHERE id=?",
            (json.dumps(items), json.dumps(limits), uid.get()),
        )
        return result


@mcp.tool()
def view_cart() -> Cart:
    """Current user's cart and full payable total in INR."""
    with account() as (_, u, p, items):
        return basket(p, items)


class Preview(Cart):
    confirmation_id: str
    expires_at: float
    address: str


def issue(db, p, cart, second=False):
    key = secrets.token_urlsafe(32)
    expiry = time.time() + 300
    db.execute(
        "UPDATE users SET nonce=?,deadline=?,second=?,pending=NULL WHERE id=?",
        (key, expiry, int(second), uid.get()),
    )
    return Preview(
        **cart.model_dump(), confirmation_id=key, expires_at=expiry, address=p.address
    )


@mcp.tool()
def preview_order() -> Preview:
    """Issue a five-minute single-use confirmation for this exact cart. Show it and ask before placing."""
    with account() as (db, u, p, items):
        if not items:
            raise ValueError("Your cart is empty.")
        return issue(db, p, checked_cart(p, items, json.loads(u["limits"])))


STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


class Order(BaseModel):
    order_id: str
    status: Literal[
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
    ]
    cart: Cart


class Checkout(BaseModel):
    status: Literal["PLACED", "CONFIRM_AGAIN"]
    order_id: str | None = None
    preview: Preview | None = None


@mcp.tool()
def place_order(confirmation_id: str) -> Checkout:
    """Only after user consent. If CONFIRM_AGAIN, ask again and use the new preview ID only after a second yes."""
    with account() as (db, u, p, items):
        if (
            not u["nonce"]
            or not secrets.compare_digest(u["nonce"].encode(), confirmation_id.encode())
            or time.time() >= u["deadline"]
        ):
            raise ValueError("Invalid or expired confirmation. Preview again.")
        cart = checked_cart(p, items, json.loads(u["limits"]))
        if cart.total > 2000 and not u["second"]:
            return Checkout(status="CONFIRM_AGAIN", preview=issue(db, p, cart, True))
        db.execute("DELETE FROM invites WHERE owner=?", (uid.get(),))
        key = secrets.token_hex(10)
        db.execute(
            "INSERT INTO orders VALUES(?,?,?,?,0)",
            (key, uid.get(), cart.model_dump_json(), time.time()),
        )
        db.execute(
            "UPDATE users SET cart='{}',nonce=NULL,pending=NULL,limits='{}',second=0 WHERE id=?",
            (uid.get(),),
        )
        return Checkout(order_id=key, status="PLACED")


def resolve(db, key):
    row = db.execute(
        """SELECT * FROM orders WHERE owner=? AND (CAST(? AS TEXT) IS NULL OR id=?)
                     ORDER BY created DESC LIMIT 1""",
        (uid.get(), key, key),
    ).fetchone()
    if not row:
        raise ValueError("No matching order.")
    step = max(0, min(4, int((time.time() - row["created"]) / 15)))
    return Order(
        order_id=row["id"],
        status="CANCELLED" if row["cancelled"] else STAGES[step],
        cart=Cart.model_validate_json(row["snapshot"]),
    )


@mcp.tool()
def track_order(order_id: str | None = None) -> Order:
    """Track your order. Omit ID for latest."""
    with account() as (db, *_):
        return resolve(db, order_id)


@mcp.tool()
def cancel_order(order_id: str) -> Order:
    """Cancel your order before preparation starts."""
    with account() as (db, *_):
        order = resolve(db, order_id)
        if order.status not in ("PLACED", "ACCEPTED"):
            raise ValueError("Cancellation window closed.")
        db.execute(
            "UPDATE orders SET cancelled=1 WHERE owner=? AND id=?",
            (uid.get(), order_id),
        )
        return resolve(db, order_id)
