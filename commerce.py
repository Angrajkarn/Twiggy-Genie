"""Immutable catalogue, account storage and shared checkout policy."""
import csv
import hashlib
import json
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager, closing
from contextvars import ContextVar
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

DB = os.getenv("TWIGGY_DB", "twiggy.db")
uid = ContextVar("authenticated_user")
CENTRES = dict(Bengaluru=(12.9716,77.5946), Mumbai=(19.076,72.8777),
               Delhi=(28.6139,77.209), Hyderabad=(17.385,78.4867),
               Pune=(18.5204,73.8567), Chennai=(13.0827,80.2707))
Diet = Literal["veg","nonveg","jain","eggetarian"]
ALLERGENS = {"egg","gluten","dairy","soy","peanut","tree_nut","shellfish"}


def normalize(values):
    result = set()
    for word in values:
        word = word.strip().lower().replace(" ","_").replace("-","_")
        word = {"milk":"dairy","soya":"soy","groundnut":"peanut","groundnuts":"peanut"}.get(word,word)
        if word in ("nuts","nut"):
            result.update(["peanut","tree_nut"])
        elif word.removesuffix("s") in ALLERGENS:
            result.add(word.removesuffix("s"))
        else:
            raise ValueError("Unrecognized allergen. Check the supported labels.")
    return sorted(result)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid",str_strip_whitespace=True)
    city: str
    diet: Diet
    allergens: list[str] = Field(default_factory=list)
    budget: int = Field(500,gt=0,le=100000)
    address: str = Field("City centre",min_length=1,max_length=200)
    lat: float | None = Field(None,ge=-90,le=90)
    lng: float | None = Field(None,ge=-180,le=180)

    @model_validator(mode="after")
    def check(self):
        self.city = self.city.title().replace("Bangalore","Bengaluru")
        if self.city not in CENTRES:
            raise ValueError("Unsupported city")
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Provide both coordinates")
        if self.lat is None:
            self.lat,self.lng = CENTRES[self.city]
        self.allergens = normalize(self.allergens)
        return self


class Restaurant(BaseModel):
    id:str
    name:str
    city:str
    cuisine:str
    lat:float
    lng:float
    rating:float
    open_hours:str
    is_open:bool
    price_band:int


class Dish(BaseModel):
    id:str
    restaurant_id:str
    name:str
    veg_type:Literal["veg","egg","nonveg"]
    jain_friendly:bool
    spice_level:int
    allergens:list[str]
    price:int
    prep_minutes:int
    rating:float


class Option(Dish):
    eta_minutes:int


class Line(Option):
    quantity:int


class Cart(BaseModel):
    items:list[Line]
    restaurant:Restaurant | None
    total:int
    budget:int
    eta_minutes:int
    requires_double_confirmation:bool


def catalogue():
    with open("data/restaurants.csv",encoding="utf8") as f:
        restaurants = {r["id"]:Restaurant(**r) for r in csv.DictReader(f)}
    dishes = {}
    with open("data/dishes.csv",encoding="utf8") as f:
        for d in csv.DictReader(f):
            d["allergens"] = list(filter(None,d["allergens"].split(";")))
            dishes[d["id"]] = Dish(**d)
    return restaurants,dishes


R,D = catalogue()
MENUS = {k:[] for k in R}
for dish in D.values():
    MENUS[dish.restaurant_id].append(dish)


def travel(p,r):
    a,b = map(math.radians,(p.lat,r.lat))
    h = math.sin((a-b)/2)**2 + math.cos(a)*math.cos(b)*math.sin(math.radians(p.lng-r.lng)/2)**2
    return math.ceil(2*6371*math.asin(math.sqrt(h))*60/25)


def allowed(d,diet,avoid):
    if set(d.allergens).intersection(avoid) or ("egg" in avoid and d.veg_type=="egg"):
        return False
    if diet=="jain":
        return d.veg_type=="veg" and d.jain_friendly
    return diet=="nonveg" or d.veg_type=="veg" or (diet=="eggetarian" and d.veg_type=="egg")


def basket(p,items):
    lines = []
    restaurant = None
    for key,count in items.items():
        d = D.get(key)
        if not d or not allowed(d,p.diet,p.allergens):
            raise ValueError("Dish unavailable or blocked by diet or allergens.")
        r = R[d.restaurant_id]
        if not r.is_open or r.city!=p.city:
            raise ValueError("Restaurant closed or outside delivery city.")
        if restaurant and restaurant!=r:
            raise ValueError("One restaurant per cart. Clear the cart first.")
        if not 1<=count<=100:
            raise ValueError("Choose 1 to 100 servings.")
        restaurant = r
        lines.append(Line(**d.model_dump(),quantity=count,eta_minutes=d.prep_minutes+travel(p,r)))
    total = sum(x.quantity*x.price for x in lines)
    if total>p.budget:
        raise ValueError(f"₹{total} exceeds your ₹{p.budget} budget. Reduce the quantity.")
    return Cart(items=lines,restaurant=restaurant,total=total,budget=p.budget,
                eta_minutes=max((x.eta_minutes for x in lines),default=0),
                requires_double_confirmation=total>2000)


@contextmanager
def database():
    with closing(sqlite3.connect(DB,timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db


with database() as db:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY, email TEXT UNIQUE, password BLOB, profile TEXT NOT NULL,
      cart TEXT DEFAULT '{}', nonce TEXT, deadline REAL, second INTEGER DEFAULT 0,
      pending TEXT, limits TEXT DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS sessions(
      digest TEXT PRIMARY KEY, owner INTEGER REFERENCES users(id), expires REAL);
    CREATE TABLE IF NOT EXISTS orders(
      id TEXT PRIMARY KEY, owner INTEGER REFERENCES users(id), snapshot TEXT,
      created REAL, cancelled INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS history ON orders(owner,created);
    """)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session(db,user):
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions VALUES(?,?,?)",(digest(token),user,time.time()+86400))
    return {"token":token}


@contextmanager
def account():
    with database() as db:
        u = db.execute("SELECT * FROM users WHERE id=?",(uid.get(),)).fetchone()
        yield db,u,Profile.model_validate_json(u["profile"]),json.loads(u["cart"])
