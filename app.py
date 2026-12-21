import asyncio
import hashlib
import json
import logging
import os
import secrets
from storage import DEMO, URL, INTEGRITY_ERRORS
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from commerce import Profile, database, digest, uid, session
from server import mcp, track_order
from genie import turn

remote = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)
public = {"/", "/api/signup", "/api/login", "/api/eval/token", "/health"}


@app.middleware("http")
async def authenticate(request: Request, call_next):
    if request.url.path not in public:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        with database() as db:
            row = db.execute(
                "SELECT owner FROM sessions WHERE digest=? AND expires>?",
                (digest(token), time.time()),
            ).fetchone()
        if scheme.lower() != "bearer" or not row:
            return JSONResponse(
                {"detail": "Sign in again."},
                401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        uid.set(row["owner"])
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=os.getenv(
        "ALLOWED_HOSTS", "localhost,127.0.0.1,testserver,*.vercel.app"
    ).split(","),
)


@app.get("/")
def home():
    return FileResponse("index.html")


@app.get("/health")
def health():
    return {
        "ok": True,
        "storage": "postgres" if URL else "temporary" if DEMO else "sqlite",
    }


class Credentials(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: str = Field(min_length=10, max_length=128)


class Registration(Credentials):
    profile: Profile


def derive(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024**2
    )


@app.post("/api/eval/token")
def fresh(profile: Profile):
    with database() as db:
        user = db.execute(
            "INSERT INTO users(profile) VALUES(?) RETURNING id",
            (profile.model_dump_json(),),
        ).fetchone()["id"]
        return session(db, user)


@app.post("/api/signup")
def signup(data: Registration):
    if DEMO:
        raise HTTPException(503, "Temporary demo only. Select Start demo.")
    salt = secrets.token_bytes(16)
    password = salt + derive(data.password, salt)
    with database() as db:
        try:
            user = db.execute(
                "INSERT INTO users(email,password,profile) VALUES(?,?,?) RETURNING id",
                (data.email.lower(), password, data.profile.model_dump_json()),
            ).fetchone()["id"]
        except INTEGRITY_ERRORS:
            raise HTTPException(409, "Account exists. Log in.")
        return session(db, user)


@app.post("/api/login")
def login(data: Credentials):
    with database() as db:
        row = db.execute(
            "SELECT id,password FROM users WHERE email=?", (data.email.lower(),)
        ).fetchone()
    saved = row["password"] if row else bytes(80)
    if (
        not secrets.compare_digest(derive(data.password, saved[:16]), saved[16:])
        or not row
    ):
        raise HTTPException(401, "Check your email and password.")
    with database() as db:
        return session(db, row["id"])


@app.post("/api/logout")
def logout(request: Request):
    with database() as db:
        db.execute(
            "DELETE FROM sessions WHERE digest=?",
            (digest(request.headers["authorization"].split()[1]),),
        )
    return {"ok": True}


@app.get("/api/profile")
def profile():
    from commerce import account

    with account() as (_, u, p, items):
        return p


@app.post("/api/tools/{name}")
async def commerce(name: str, params: dict):
    try:
        _, result = await mcp.call_tool(name, params)
        return result
    except (ToolError, ValueError) as exc:
        raise HTTPException(400, str(exc))


class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=500)


locks = [asyncio.Lock() for i in range(128)]


@app.post("/api/chat")
async def chat(data: Chat):
    queue = asyncio.Queue()

    async def plan():
        try:
            async with locks[uid.get() % len(locks)]:
                reply = await turn(data.message, queue.put)
        except (ToolError, ValueError) as exc:
            reply = str(exc).split(": ", 1)[-1]
            await queue.put({"error": reply})
        except Exception:
            logging.exception("Planner failure")
            reply = "Unable to complete that request. Please check your cart."
            await queue.put({"error": reply})
        await queue.put({"reply": reply})

    async def stream():
        task = asyncio.create_task(plan())
        try:
            while True:
                event = await queue.get()
                if "reply" in event:
                    for word in event["reply"].split():
                        yield json.dumps({"text": word + " "}) + "\n"
                        await asyncio.sleep(0)
                    break
                yield json.dumps(event) + "\n"
        finally:
            await task

    return StreamingResponse(
        stream(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"}
    )


@app.get("/api/events/{key}")
async def events(key: str):
    async def changes():
        previous = None
        while True:
            try:
                status = track_order(key).status
            except ValueError:
                break
            if previous != status:
                yield f"data: {status}\n\n"
                previous = status
            if status in ("CANCELLED", "DELIVERED"):
                break
            await asyncio.sleep(1)

    return StreamingResponse(
        changes(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


app.mount("/", remote)
