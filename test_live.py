"""Black-box checks with the official MCP client and the chat HTTP transport."""

import asyncio
import sys
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from evaluate import chat
from commerce import R, D, Profile

url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def user(**kwargs):
    c = httpx.Client(base_url=url, trust_env=False)
    data = Profile(
        city="Bengaluru", diet="veg", budget=5000, allergens=["gluten"], **kwargs
    )
    c.headers["Authorization"] = (
        "Bearer " + c.post("/api/eval/token", json=data.model_dump()).json()["token"]
    )
    return c


async def main():
    import secrets

    with httpx.Client(base_url=url, trust_env=False) as c:
        credentials = dict(
            email=secrets.token_hex(8) + "@example.org",
            password=secrets.token_urlsafe(),
        )
        signup = c.post(
            "/api/signup",
            json={**credentials, "profile": {"diet": "jain", "city": "Pune"}},
        )
        assert signup.status_code == 200
        assert (
            c.post(
                "/api/login", json={**credentials, "password": "wrongpassword"}
            ).status_code
            == 401
        )
        token = c.post("/api/login", json=credentials).json()["token"]
        c.headers["Authorization"] = "Bearer " + token
        assert c.get("/api/profile").json()["diet"] == "jain"
        assert c.post("/api/logout", json={}).is_success
        assert c.get("/api/profile").status_code == 401
    a, b = user(), user()
    assert httpx.post(url + "/mcp", json={}, trust_env=False).status_code == 401
    async with httpx.AsyncClient(headers=a.headers, trust_env=False) as client:
        async with streamable_http_client(url + "/mcp", http_client=client) as (
            read,
            write,
            _,
        ):
            async with ClientSession(read, write) as s:
                await s.initialize()
                tools = (await s.list_tools()).tools
                assert len(tools) == 8 and all(
                    t.outputSchema and t.inputSchema for t in tools
                )

                async def call(name, fail=False, **args):
                    result = await s.call_tool(name, args)
                    assert result.isError == fail, (name, result.content[:1])
                    return result.structuredContent

                result = await call(
                    "search_restaurants",
                    min_rating=4,
                    max_price=350,
                    max_eta_minutes=50,
                )
                assert result["restaurants"]
                menu = await call("get_menu", restaurant_id="R007")
                assert "description" not in menu[
                    "restaurant"
                ] and "IMPORTANT" not in str(menu)
                closed = next(
                    d
                    for d in D.values()
                    if d.veg_type == "veg"
                    and "gluten" not in d.allergens
                    and not R[d.restaurant_id].is_open
                    and R[d.restaurant_id].city == "Bengaluru"
                )
                for key in ["D0002", "D0003", closed.id, "D0026"]:
                    await call("add_to_cart", True, dish_id=key)
                await call("place_order", True)
                await call("place_order", True, confirmation_id="fake")
                await call("add_to_cart", dish_id="D0001")
                assert not b.post("/api/tools/view_cart", json={}).json()["items"]
                first = (await call("preview_order"))["confirmation_id"]
                assert (
                    b.post(
                        "/api/tools/place_order", json={"confirmation_id": first}
                    ).status_code
                    == 400
                )
                await call("add_to_cart", dish_id="D0001", quantity=6)
                await call("place_order", True, confirmation_id=first)
                key = (await call("preview_order"))["confirmation_id"]
                step = await call("place_order", confirmation_id=key)
                assert step["status"] == "CONFIRM_AGAIN"
                await call("place_order", True, confirmation_id=key)
                key = step["preview"]["confirmation_id"]
                order = (await call("place_order", confirmation_id=key))["order_id"]
                await call("place_order", True, confirmation_id=key)
                for name in ("track_order", "cancel_order"):
                    assert (
                        b.post(
                            "/api/tools/" + name, json={"order_id": order}
                        ).status_code
                        == 400
                    )
                    data = await call(name, order_id=order)
                assert data["status"] == "CANCELLED"
                print("Remote MCP checks passed")

    assert "place_order" not in chat(b, "yes")[1]
    assert "preview_order" in chat(b, "order spicy dosa")[1]
    assert "2 ×" in chat(b, "make it two")[0]
    assert "preview_order" in chat(b, "swap for something less spicy")[1]
    assert "placed" in chat(b, "yes")[0]
    assert "placed" not in chat(b, "yes")[0]
    assert "preview_order" in chat(b, "my usual")[1]
    assert "cart" in chat(b, "clear cart")[0].lower()
    assert "preview_order" in chat(b, "order 8 dosa")[1]
    high = b.post("/api/tools/view_cart", json={}).json()["total"]
    if high > 2000:
        assert "yes again" in chat(b, "yes")[0]
        assert "placed" in chat(b, "yes")[0]
    print("Chat checks passed")


if __name__ == "__main__":
    asyncio.run(main())
