import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import add_operation, build_report, init_db, make_server, StockError


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.sqlite3"
        init_db(self.path)

    def test_seed_report_reconciles_fifo_allocations_and_channel_costs(self):
        r = build_report(self.path, {})
        t = r["totals"]
        self.assertEqual(
            [t[k] for k in ("quantity", "revenue_cents", "cogs_cents", "expenses_cents",
                             "profit_cents", "margin_pct")],
            [5, 690_000, 400_000, 129_000, 161_000, 23.33],
        )
        self.assertEqual([x["cost_cents"] for x in r["sales"][0]["allocations"]], [80_000, 100_000])
        self.assertEqual([s["profit_cents"] for s in r["sales"]], [65_000, 20_000, 76_000])
        self.assertEqual([(x["quantity"], x["value_cents"]) for x in r["stock"]],
                         [(1, 100_000), (3, 180_000)])
        self.assertEqual(sum(m["profit_cents"] for m in r["by_marketplace"]), t["profit_cents"])
        self.assertEqual(sum(p["profit_cents"] for p in r["by_product"]), t["profit_cents"])

    def test_date_and_channel_filters_do_not_reset_fifo_or_split_shared_stock(self):
        r = build_report(self.path, {
            "start": "2026-12-06", "end": "2026-12-06", "product": "A", "marketplace": "WB",
        })
        self.assertEqual(len(r["sales"]), 1)
        self.assertEqual(r["totals"]["cogs_cents"], 100_000)
        self.assertEqual(r["totals"]["profit_cents"], 20_000)
        self.assertEqual(r["stock"][0]["value_cents"], 100_000)
        historical = build_report(self.path, {"end": "2026-12-04"})
        self.assertEqual(historical["totals"]["cogs_cents"], 0)
        self.assertIsNone(historical["totals"]["margin_pct"])
        self.assertEqual(sum(x["value_cents"] for x in historical["stock"]), 680_000)

    def test_backdated_receipt_reallocates_and_insufficient_stock_rolls_back(self):
        receipt_id = add_operation(self.path, "receipts", {
            "date": "2026-12-02", "product": "A", "quantity": 1, "unit_cost_cents": 90_000,
        })
        r = build_report(self.path, {})
        self.assertEqual(r["sales"][0]["cogs_cents"], 170_000)
        self.assertEqual(r["sales"][0]["allocations"][1]["receipt_id"], receipt_id)
        self.assertEqual(r["totals"]["profit_cents"], 171_000)
        self.assertEqual(r["stock"][0]["quantity"], 2)
        # On the inserted date 5 units exist; the shortage appears in a later sale.
        with self.assertRaisesRegex(StockError, "2026-12-06"):
            add_operation(self.path, "sales", {
                "date": "2026-12-03", "product": "A", "marketplace": "WB",
                "quantity": 3, "unit_price_cents": 90_000,
            })
        self.assertEqual(build_report(self.path, {}), r)

    def test_http_write_conflict_reporting_and_persistence(self):
        with make_server(self.path, port=0) as srv:
            thread = Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{srv.server_port}"
            def post(data):
                req = Request(base + "/api/sales", data=json.dumps(data).encode(), method="POST",
                              headers={"Content-Type": "application/json"})
                return urlopen(req, timeout=5)

            try:
                sale = {"date": "2026-12-08", "product": "A", "marketplace": "WB",
                        "quantity": 1, "unit_price_cents": 130_000}
                with post(sale) as response:
                    self.assertEqual(response.status, 201)
                    self.assertIsInstance(json.load(response)["id"], int)
                with self.assertRaises(HTTPError) as err:
                    post(sale)
                self.assertEqual(err.exception.code, 409)
                err.exception.close()
                with self.assertRaises(HTTPError) as err:
                    post({**sale, "date": "2026-02-30"})
                self.assertEqual(err.exception.code, 400)
                err.exception.close()
                with urlopen(base + "/api/report?marketplace=WB", timeout=5) as response:
                    result = json.load(response)
                    self.assertEqual(len(result["sales"]), 2)
                    self.assertEqual(result["totals"]["profit_cents"], 50_000)
                    self.assertEqual(result["stock"][0]["quantity"], 0)
            finally:
                srv.shutdown()
                thread.join(timeout=5)
        init_db(self.path)
        self.assertEqual(len(build_report(self.path, {})["sales"]), 4)


if __name__ == "__main__":
    unittest.main()
