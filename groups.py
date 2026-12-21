"""Short-lived, add-only invitations. Never send the host's session or profile."""

import json
import secrets
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from commerce import (
    MENUS,
    Profile,
    account,
    allowed,
    basket,
    checked_cart,
    database,
    digest,
    normalize,
    travel,
    uid,
    R,
)
from storage import URL

router = APIRouter(prefix="/api/group")


@router.post("/invite")
def invite():
    with account() as (db, _, profile, items):
        cart = basket(profile, items)
        if not cart.restaurant:
            raise HTTPException(409, "Add a dish first to choose a restaurant.")
        token = secrets.token_urlsafe(32)
        expires = time.time() + 900
        db.execute("DELETE FROM invites WHERE owner=?", (uid.get(),))
        db.execute(
            "INSERT INTO invites VALUES(?,?,?,?)",
            (uid.get(), digest(token), cart.restaurant.id, expires),
        )
        return {"invite": token, "expires_at": expires}


@router.post("/close")
def close():
    with account() as (db, *_):
        db.execute("DELETE FROM invites WHERE owner=?", (uid.get(),))
    return {"ok": True}


class Link(BaseModel):
    invite: str = Field(min_length=32, max_length=80)


class Pick(Link):
    dish_id: str
    quantity: int = Field(default=1, strict=True, ge=1, le=10)


def visit(data: Link):
    with database() as db:
        # Lock the host before rechecking the link so revocation and checkout win races.
        key = digest(data.invite)
        link = db.execute("SELECT owner FROM invites WHERE digest=?", (key,)).fetchone()
        if not link:
            raise HTTPException(404, "This invite is no longer active.")
        owner = link["owner"]
        if owner == uid.get():
            raise HTTPException(
                409, "Share this link with a friend using a different account."
            )
        user = db.execute(
            "SELECT * FROM users WHERE id=?" + (" FOR UPDATE" if URL else ""), (owner,)
        ).fetchone()
        link = db.execute(
            "SELECT * FROM invites WHERE owner=? AND digest=? AND expires>?",
            (owner, key, time.time()),
        ).fetchone()
        if not link:
            raise HTTPException(404, "This invite is no longer active.")
        guest = db.execute(
            "SELECT profile FROM users WHERE id=?", (uid.get(),)
        ).fetchone()
        p = Profile.model_validate_json(user["profile"])
        friend = Profile.model_validate_json(guest["profile"])
        r = R[link["restaurant"]]
        if friend.city != p.city or not r.is_open:
            raise HTTPException(
                409, "Join from the same city while the restaurant is open."
            )
        items = json.loads(user["cart"])
        limits = json.loads(user["limits"])
        cart = basket(p, items)
        if cart.restaurant != r:
            raise HTTPException(409, "The host changed restaurants.")
        available = min(p.budget, limits.get("cap", p.budget)) - cart.total
        avoid = normalize(limits.get("exclude_allergens", []))
        options = [
            d
            for d in MENUS[r.id]
            if allowed(d, p.diet, p.allergens)
            and allowed(d, friend.diet, friend.allergens)
            and allowed(d, limits.get("diet", p.diet), avoid)
            and (not limits.get("veg") or d.veg_type == "veg")
            and d.price <= min(available, friend.budget)
            and limits.get("min_spice", 1)
            <= d.spice_level
            <= limits.get("max_spice", 5)
            and d.prep_minutes + travel(p, r) <= limits.get("max_eta_minutes", 10000)
        ]
        if isinstance(data, Pick):
            dish = next((d for d in options if d.id == data.dish_id), None)
            if not dish or dish.price * data.quantity > min(available, friend.budget):
                raise HTTPException(
                    409, "Not eligible or over budget. Refresh the shared menu."
                )
            items[dish.id] = items.get(dish.id, 0) + data.quantity
            try:
                checked_cart(p, items, limits)
            except ValueError as exc:
                raise HTTPException(409, str(exc))
            db.execute(
                "UPDATE users SET cart=?,nonce=NULL,pending=NULL,second=0 WHERE id=?",
                (json.dumps(items), owner),
            )
            return {"added": dish.name, "quantity": data.quantity}
        return {"restaurant": r.name, "dishes": options}


@router.post("/menu")
def menu(data: Link):
    return visit(data)


@router.post("/add")
def add(data: Pick):
    return visit(data)
