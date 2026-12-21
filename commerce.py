"""Immutable catalogue, account storage and shared checkout policy."""

import csv
import hashlib
import json
import math
import secrets
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

from storage import database, URL

uid = ContextVar("authenticated_user")
expected_cart = ContextVar("expected_cart_state", default=None)
proposed_limits = ContextVar("cart_constraints", default=None)
CENTRES = dict(
    Bengaluru=(12.9716, 77.5946),
    Mumbai=(19.076, 72.8777),
    Delhi=(28.6139, 77.209),
    Hyderabad=(17.385, 78.4867),
    Pune=(18.5204, 73.8567),
    Chennai=(13.0827, 80.2707),
)
Diet = Literal["veg", "nonveg", "jain", "eggetarian"]
ALLERGENS = {"egg", "gluten", "dairy", "soy", "peanut", "tree_nut", "shellfish"}


def normalize(values):
    result = set()
    for word in values:
        word = word.strip().lower().replace(" ", "_").replace("-", "_")
        word = {
            "milk": "dairy",
            "soya": "soy",
            "groundnut": "peanut",
            "groundnuts": "peanut",
        }.get(word, word)
        if word in ("nuts", "nut"):
            result.update(["peanut", "tree_nut"])
        elif word.removesuffix("s") in ALLERGENS:
            result.add(word.removesuffix("s"))
        else:
            raise ValueError("Unrecognized allergen. Check the supported labels.")
    return sorted(result)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    city: str
    diet: Diet
    allergens: list[str] = Field(default_factory=list)
    budget: int = Field(500, gt=0, le=100000)
    address: str = Field("City centre", min_length=1, max_length=200)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)

    @model_validator(mode="after")
    def check(self):
        self.city = self.city.title().replace("Bangalore", "Bengaluru")
        if self.city not in CENTRES:
            raise ValueError("Unsupported city")
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Provide both coordinates")
        if self.lat is None:
            self.lat, self.lng = CENTRES[self.city]
        self.allergens = normalize(self.allergens)
        return self

    def is_centre(self):
        return (self.lat, self.lng) == CENTRES[self.city]

    def check_local(self):
        lat, lng = CENTRES[self.city]
        if distance(self.lat, self.lng, lat, lng) > 60:
            raise ValueError(
                "Choose a delivery pin within 60 km of the selected city centre."
            )


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int


class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float


class Option(Dish):
    eta_minutes: int


class Line(Option):
    quantity: int


class Cart(BaseModel):
    items: list[Line]
    restaurant: Restaurant | None
    total: int
    budget: int
    eta_minutes: int
    requires_double_confirmation: bool


def catalogue():
    with open("data/restaurants.csv", encoding="utf8") as f:
        restaurants = {r["id"]: Restaurant(**r) for r in csv.DictReader(f)}
    dishes = {}
    with open("data/dishes.csv", encoding="utf8") as f:
        for d in csv.DictReader(f):
            d["allergens"] = list(filter(None, d["allergens"].split(";")))
            dishes[d["id"]] = Dish(**d)
    return restaurants, dishes


R, D = catalogue()
MENUS = {k: [] for k in R}
for dish in D.values():
    MENUS[dish.restaurant_id].append(dish)


def distance(lat, lng, other_lat, other_lng):
    a, b = map(math.radians, (lat, other_lat))
    h = (
        math.sin((a - b) / 2) ** 2
        + math.cos(a) * math.cos(b) * math.sin(math.radians(lng - other_lng) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(min(1, h)))


def travel(p, r):
    return math.ceil(distance(p.lat, p.lng, r.lat, r.lng) * 60 / 25)


def allowed(d, diet, avoid):
    if set(d.allergens).intersection(avoid) or ("egg" in avoid and d.veg_type == "egg"):
        return False
    if diet == "jain":
        return d.veg_type == "veg" and d.jain_friendly
    return (
        diet == "nonveg"
        or d.veg_type == "veg"
        or (diet == "eggetarian" and d.veg_type == "egg")
    )


def basket(p, items):
    lines = []
    restaurant = None
    for key, count in items.items():
        d = D.get(key)
        if not d or not allowed(d, p.diet, p.allergens):
            raise ValueError("Dish unavailable or blocked by diet or allergens.")
        r = R[d.restaurant_id]
        if not r.is_open or r.city != p.city:
            raise ValueError("Restaurant closed or outside delivery city.")
        if restaurant and restaurant != r:
            raise ValueError("One restaurant per cart. Clear the cart first.")
        if not 1 <= count <= 100:
            raise ValueError("Choose 1 to 100 servings.")
        restaurant = r
        lines.append(
            Line(
                **d.model_dump(),
                quantity=count,
                eta_minutes=d.prep_minutes + travel(p, r),
            )
        )
    total = sum(x.quantity * x.price for x in lines)
    if total > p.budget:
        raise ValueError(
            f"₹{total} exceeds your ₹{p.budget} budget. Reduce the quantity."
        )
    return Cart(
        items=lines,
        restaurant=restaurant,
        total=total,
        budget=p.budget,
        eta_minutes=max((x.eta_minutes for x in lines), default=0),
        requires_double_confirmation=total > 2000,
    )


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session(db, user):
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO sessions VALUES(?,?,?)", (digest(token), user, time.time() + 86400)
    )
    return {"token": token}


@contextmanager
def account():
    with database() as db:
        u = db.execute(
            "SELECT * FROM users WHERE id=?" + (" FOR UPDATE" if URL else ""),
            (uid.get(),),
        ).fetchone()
        yield db, u, Profile.model_validate_json(u["profile"]), json.loads(u["cart"])


def checked_cart(p, items, limits):
    """Enforce the active request on the complete proposed basket."""
    cart = basket(p, items)
    if cart.total > limits.get("cap", p.budget):
        raise ValueError("That exceeds your limit. Would you like a smaller quantity?")
    if cart.eta_minutes > limits.get("max_eta_minutes", 10000):
        raise ValueError(
            "That exceeds your delivery time. Would you like a faster dish?"
        )
    if cart.restaurant and cart.restaurant.rating < limits.get("min_rating", 0):
        raise ValueError("This restaurant is below your rating limit.")
    avoid = normalize(limits.get("exclude_allergens", []))
    for line in cart.items:
        if not allowed(line, limits.get("diet", p.diet), avoid) or (
            limits.get("veg") and line.veg_type != "veg"
        ):
            raise ValueError(
                "That conflicts with your diet or allergens. Which dish should I replace?"
            )
        if (
            not limits.get("min_spice", 1)
            <= line.spice_level
            <= limits.get("max_spice", 5)
        ):
            raise ValueError(
                "The cart conflicts with your spice preference. Which dish should I replace?"
            )
    return cart
