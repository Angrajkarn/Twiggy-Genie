import asyncio
import hashlib
import json
import logging
import os
import secrets
from storage import admit_batch, QuotaUnavailable, HOSTED, DEMO, URL, INTEGRITY_ERRORS
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from commerce import Profile, database, digest, uid, session
from server import mcp, track_order, resolve
from commerce import account
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from genie import turn
from groups import router as group_router

remote = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)
public = {"/", "/api/signup", "/api/login", "/api/eval/token", "/health"}


COOKIE = "__Host-twiggy" if HOSTED else "twiggy_session"


@app.exception_handler(RequestValidationError)
async def safe_errors(request, exc):
    # Do not include password input or credentials in validation responses.
    errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
    return JSONResponse({"detail": errors}, 422)


def identify(token):
    with database() as db:
        row = db.execute(
            "SELECT owner FROM sessions WHERE digest=? AND expires>?",
            (digest(token), time.time()),
        ).fetchone()
        return row["owner"] if row else None


@app.middleware("http")
async def authenticate(request: Request, call_next):
    path = request.url.path
    web = request.headers.get("x-twiggy-client") == "web" and path.startswith("/api/")
    if web and request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return JSONResponse({"detail": "Use the same origin."}, 403)
    if path not in public:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if web:
            token = request.cookies.get(COOKIE, "")
        elif scheme.lower() != "bearer":
            token = ""
        owner = await run_in_threadpool(identify, token) if token else None
        if owner is None:
            return JSONResponse(
                {"detail": "Sign in again."},
                401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        uid.set(owner)
        request.state.digest = digest(token)
    request.state.web = web
    if path in ("/api/signup", "/api/login", "/api/eval/token", "/api/chat"):
        ip = request.client.host if request.client else "local"
        if HOSTED:
            ip = request.headers.get("x-vercel-forwarded-for", ip).split(",")[0].strip()
        quota = {
            "/api/signup": 30,
            "/api/login": 30,
            "/api/eval/token": 180,
            "/api/chat": 240,
        }
        buckets = [(ip, quota[path])]
        if path == "/api/chat":
            buckets.append(("user-" + str(owner), 60))
        try:
            retry = await run_in_threadpool(
                admit_batch,
                [(digest(path + "|" + identity), limit) for identity, limit in buckets],
                time.time(),
            )
        except QuotaUnavailable:
            return JSONResponse(
                {"detail": "Temporarily unavailable. Please retry in a moment."},
                503,
                headers={"Retry-After": "2"},
            )
        if retry:
            return JSONResponse(
                {"detail": f"Too many requests. Retry in {retry} seconds."},
                429,
                headers={"Retry-After": str(retry)},
            )
    response = await call_next(request)
    if path == "/api/logout" and web:
        response.delete_cookie(COOKIE, secure=HOSTED, httponly=True, samesite="strict")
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
        "model_enabled": bool(
            os.getenv("GENIE_LLM_KEY") and os.getenv("GENIE_LLM_MODEL")
        ),
        "storage": "postgres" if URL else "temporary" if DEMO else "sqlite",
    }


def authenticated(db, user, request):
    issued = session(db, user)
    if not request.state.web:
        return issued
    response = JSONResponse({"ok": True})
    response.set_cookie(
        COOKIE,
        issued["token"],
        max_age=86400,
        httponly=True,
        secure=HOSTED,
        samesite="strict",
    )
    return response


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
def fresh(profile: Profile, request: Request):
    if request.state.web:
        try:
            profile.check_local()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    with database() as db:
        user = db.execute(
            "INSERT INTO users(profile) VALUES(?) RETURNING id",
            (profile.model_dump_json(),),
        ).fetchone()["id"]
        return authenticated(db, user, request)


@app.post("/api/signup")
def signup(data: Registration, request: Request):
    if request.state.web:
        try:
            data.profile.check_local()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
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
        return authenticated(db, user, request)


@app.post("/api/login")
def login(data: Credentials, request: Request):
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
        return authenticated(db, row["id"], request)


@app.post("/api/logout")
def logout(request: Request):
    with database() as db:
        db.execute(
            "DELETE FROM sessions WHERE digest=?",
            (request.state.digest,),
        )
    return {"ok": True}


@app.get("/api/profile")
def profile():

    with account() as (_, u, p, items):
        return p


class Delivery(BaseModel):
    address: str = Field(min_length=1, max_length=200)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)


@app.post("/api/delivery")
def update_delivery(data: Delivery):
    with account() as (db, _, profile, _items):
        try:
            updated = Profile.model_validate(
                {**profile.model_dump(), **data.model_dump()}
            )
            updated.check_local()
        except ValueError as exc:
            raise HTTPException(
                422, "Check your address and both coordinates within the delivery area."
            ) from exc
        db.execute(
            "UPDATE users SET profile=?, pending=NULL,nonce=NULL,second=0 WHERE id=?",
            (updated.model_dump_json(), uid.get()),
        )
        db.execute("DELETE FROM alternatives WHERE owner=?", (uid.get(),))
        db.execute("DELETE FROM invites WHERE owner=?", (uid.get(),))
        return updated


@app.get("/api/state")
def state():
    from commerce import basket

    with account() as (db, u, p, items):
        orders = db.execute(
            "SELECT id FROM orders WHERE owner=? ORDER BY created DESC LIMIT 5",
            (uid.get(),),
        ).fetchall()
        return {
            "profile": p,
            "city_centre": p.is_centre(),
            "guest": u["email"] is None,
            "cart": basket(p, items),
            "orders": [resolve(db, row["id"]) for row in orders],
        }


@app.post("/api/tools/{name}")
async def commerce(name: str, params: dict):
    try:
        _, result = await mcp.call_tool(name, params)
        return result
    except (ToolError, ValueError) as exc:
        raise HTTPException(400, str(exc))


class Chat(BaseModel):
    conversation_id: str | None = Field(None, min_length=1, max_length=80)
    preview_ref: str | None = Field(None, max_length=64)
    message: str = Field(min_length=1, max_length=500)


locks = [asyncio.Lock() for i in range(128)]


@app.post("/api/chat")
async def chat(data: Chat, request: Request):
    queue = asyncio.Queue()

    async def plan():
        try:
            async with locks[uid.get() % len(locks)]:
                reply = await turn(
                    data.message,
                    queue.put,
                    request.state.digest + ":" + (data.conversation_id or ""),
                    data.preview_ref,
                    request.state.web or bool(data.conversation_id),
                )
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
async def events(key: str, request: Request):
    def check_session():
        with database() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM sessions WHERE digest=? AND expires>?",
                    (request.state.digest, time.time()),
                ).fetchone()
            )

    try:
        await run_in_threadpool(track_order, key)
    except ValueError:
        raise HTTPException(404, "Order not found.")

    async def changes():
        previous = None
        while True:
            try:
                if await run_in_threadpool(check_session) is False:
                    break
                status = (await run_in_threadpool(track_order, key)).status
            except ValueError:
                break
            if previous != status:
                yield f"data: {status}\n\n"
                previous = status
            if status in ("CANCELLED", "DELIVERED"):
                break
            await asyncio.sleep(2)

    return StreamingResponse(
        changes(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


app.include_router(group_router)
app.mount("/", remote)
