import json
import os
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch
import httpx
from recommendation import choose


class Ranking(IsolatedAsyncioTestCase):
    @patch.dict(os.environ, GENIE_LLM_KEY="mock", GENIE_LLM_MODEL="mock")
    async def test_bounded_selection(self):
        choices = [
            dict(
                id=str(n),
                name="Dosa",
                spice_level=n,
                price=190,
                eta_minutes=22,
                rating=5 - n,
            )
            for n in (1, 2)
        ]
        for name, key, expected in [
            ("select_dish", "2", "2"),
            ("select_dish", "unlisted", "1"),
            ("place_order", "2", "1"),
        ]:

            def respond(req):
                body = json.loads(req.content)
                self.assertEqual(body["tools"][0]["function"]["name"], "select_dish")
                fn = dict(name=name, arguments=json.dumps({"dish_id": key}))
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"tool_calls": [{"function": fn}]}}]},
                )

            selected = await choose(
                "a bit spicy", choices, httpx.MockTransport(respond)
            )
            self.assertEqual(selected["id"], expected)


if __name__ == "__main__":
    main()
