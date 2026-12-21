import json
import os
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch
import httpx
from recommendation import choose, usage_event
import time


class Ranking(IsolatedAsyncioTestCase):
    def test_usage(self):
        data = {
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 100},
            }
        }
        self.assertAlmostEqual(
            usage_event("gemini-3.1-flash-lite", data, time.perf_counter())["usage"][
                "estimated_usd"
            ],
            0.0002425,
        )
        self.assertIsNone(
            usage_event("other", data, time.perf_counter())["usage"]["estimated_usd"]
        )
        self.assertIsNone(
            usage_event("gemini-3.1-flash-lite", {}, time.perf_counter())["usage"][
                "estimated_usd"
            ]
        )

    @patch.dict(os.environ, GENIE_LLM_KEY="mock", GENIE_LLM_MODEL="mock")
    async def test_transient_response(self):
        choices = [
            dict(
                id=str(n),
                name="Dosa",
                rating=5 - n,
                eta_minutes=10,
                price=100,
                spice_level=1,
            )
            for n in (1, 2)
        ]
        for status, expected in [(503, 2), (429, 1)]:
            requests = []

            def respond(req):
                requests.append(req)
                if len(requests) == 1:
                    return httpx.Response(status)
                fn = dict(name="select_dish", arguments=json.dumps({"dish_id": "2"}))
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"tool_calls": [{"function": fn}]}}]},
                )

            selected = await choose("dosa", choices, httpx.MockTransport(respond))
            self.assertEqual(len(requests), expected)
            self.assertEqual(selected["id"], str(expected))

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
