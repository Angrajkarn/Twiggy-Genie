"""Run as a standalone process against a temporary database."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

if not os.getenv("TEST_POSTGRES"):
    os.environ.pop("DATABASE_URL", None)
    os.environ.pop("TWIGGY_DATABASE_URL", None)

temp = tempfile.TemporaryDirectory()
os.environ["TWIGGY_DB"] = os.path.join(temp.name, "policy.db")
from commerce import database, uid, Profile, D, allowed
from server import (
    add_to_cart,
    preview_order,
    place_order,
    track_order,
    cancel_order,
    STAGES,
    view_cart,
)


class Policy(unittest.TestCase):
    def setUp(self):
        p = Profile(city="Bengaluru", diet="veg", budget=500)
        with database() as db:
            self.owner = db.execute(
                "INSERT INTO users(profile) VALUES(?) RETURNING id",
                (p.model_dump_json(),),
            ).fetchone()["id"]
        uid.set(self.owner)
        add_to_cart("D0001")

    def test_atomic_limit(self):
        from storage import admit_batch

        key = "test-" + str(self.owner)
        with ThreadPoolExecutor(8) as executor:
            waits = list(executor.map(lambda _: admit_batch([(key, 3)], 121), range(8)))
        self.assertEqual(sorted(waits), [0] * 3 + [59] * 5)
        self.assertEqual(admit_batch([(key, 3)], 180), 0)

    def test_quota_retry(self):
        from storage import admit_batch, QuotaUnavailable
        import psycopg

        with patch(
            "storage.count_requests", side_effect=[psycopg.OperationalError(), 0]
        ) as calls:
            self.assertEqual(admit_batch([("a", 3)], 121), 0)
            self.assertEqual(calls.call_count, 2)
        with patch("storage.count_requests", side_effect=psycopg.OperationalError()):
            with self.assertRaises(QuotaUnavailable):
                admit_batch([("a", 3)], 121)

    def test_expiry_and_budget(self):
        with self.assertRaises(ValueError):
            add_to_cart("D0001")
        self.assertEqual(view_cart().total, 343)
        preview = preview_order()
        with patch("time.time", return_value=preview.expires_at):
            with self.assertRaises(ValueError):
                place_order(preview.confirmation_id)

    def test_race(self):
        key = preview_order().confirmation_id

        def buy(_):
            uid.set(self.owner)
            try:
                return place_order(key).status
            except ValueError:
                return "blocked"

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(buy, range(8))).count("PLACED"), 1)

    def test_clock(self):
        with patch("time.time", return_value=100):
            key = place_order(preview_order().confirmation_id).order_id
        for index, status in enumerate(STAGES):
            with patch("time.time", return_value=100 + index * 15):
                self.assertEqual(track_order(key).status, status)
                if index >= 2:
                    with self.assertRaises(ValueError):
                        cancel_order(key)

    def test_labels(self):
        for d in D.values():
            self.assertEqual(
                allowed(d, "jain", []), d.veg_type == "veg" and d.jain_friendly
            )
            self.assertEqual(allowed(d, "eggetarian", []), d.veg_type != "nonveg")
            for label in d.allergens:
                self.assertFalse(allowed(d, "nonveg", [label]))


if __name__ == "__main__":
    unittest.main()
