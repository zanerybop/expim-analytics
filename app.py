"""EXPIM management analytics demo, Python 3.10+ standard library."""
from argparse import ArgumentParser
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import date
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
SCHEMA = (ROOT / "schema.sql").read_text(encoding="utf-8")
REPORT_SQL = (ROOT / "report.sql").read_text(encoding="utf-8")
PRODUCTS = {"A": "Товар А", "B": "Товар Б"}
CHANNELS = ("Ozon", "WB")
FEES = ("commission_cents", "logistics_cents", "ads_cents")
FIELDS = ("quantity", "revenue_cents", "cogs_cents", *FEES)
MAX_BODY = 8 * 1024
ISO_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class ValidationError(ValueError):
    """The request has an invalid shape or value."""


class StockError(ValidationError):
    """The proposed ledger would sell units not available on the sale date."""


@contextmanager
def db(path):
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            yield conn
    finally:
        conn.close()


def rebuild_fifo(conn, product):
    """Receipts on the same day precede sales; IDs break within-day ties."""
    conn.execute(
        "DELETE FROM fifo_allocations WHERE sale_id IN (SELECT id FROM sales WHERE product=?)",
        (product,),
    )
    receipts = iter(conn.execute(
        "SELECT id, date, quantity FROM receipts WHERE product=? ORDER BY date, id",
        (product,),
    ))
    next_receipt = next(receipts, None)
    layers = deque()
    allocations = []
    for sale in conn.execute(
        "SELECT id, date, quantity FROM sales WHERE product=? ORDER BY date, id", (product,)
    ):
        while next_receipt and next_receipt["date"] <= sale["date"]:
            layers.append([next_receipt["id"], next_receipt["quantity"]])
            next_receipt = next(receipts, None)
        remaining = sale["quantity"]
        while remaining:
            if not layers:
                raise StockError(
                    f"Недостаточно товара {PRODUCTS[product]} на {sale['date']}: "
                    f"не хватает {remaining} шт. для продажи №{sale['id']}."
                )
            layer = layers[0]
            used = min(remaining, layer[1])
            allocations.append((sale["id"], layer[0], used))
            layer[1] -= used
            remaining -= used
            if layer[1] == 0:
                layers.popleft()
    conn.executemany(
        "INSERT INTO fifo_allocations(sale_id, receipt_id, quantity) VALUES (?, ?, ?)",
        allocations,
    )


def init_db(path):
    with db(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        already_seeded = conn.execute("SELECT 1 FROM products LIMIT 1").fetchone()
        if already_seeded:
            return
        conn.executemany("INSERT INTO products(id, name) VALUES (?, ?)", PRODUCTS.items())
        conn.executemany("INSERT INTO marketplaces(id) VALUES (?)", ((c,) for c in CHANNELS))
        conn.executemany(
            "INSERT INTO receipts(date, product, quantity, unit_cost_cents) VALUES (?, ?, ?, ?)",
            (("2026-12-01", "A", 1, 80_000),
             ("2026-12-03", "A", 3, 100_000),
             ("2026-12-04", "B", 5, 60_000)),
        )
        conn.executemany(
            """INSERT INTO sales(date, marketplace, product, quantity, unit_price_cents,
                     commission_cents, logistics_cents, ads_cents) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (("2026-12-05", "Ozon", "A", 2, 150_000, 30_000, 10_000, 15_000),
             ("2026-12-06", "WB", "A", 1, 150_000, 15_000, 5_000, 10_000),
             ("2026-12-07", "Ozon", "B", 2, 120_000, 24_000, 12_000, 8_000)),
        )
        for product in PRODUCTS:
            rebuild_fifo(conn, product)


def iso_day(value, label):
    if not isinstance(value, str) or not ISO_DAY.fullmatch(value):
        raise ValidationError(f"{label}: укажите дату в формате ГГГГ-ММ-ДД.")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ValidationError(f"{label}: такой даты нет.") from exc


def integer(value, label, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValidationError(f"{label}: требуется целое число от {low} до {high}.")
    return value


def choice(value, options, label):
    if not isinstance(value, str) or value not in options:
        raise ValidationError(f"{label}: выберите из списка.")
    return value


def add_operation(path, kind, body):
    if kind not in ("receipts", "sales"):
        raise ValueError("Unknown operation")
    if not isinstance(body, dict):
        raise ValidationError("Тело запроса должно быть JSON-объектом.")
    fields = {
        "date": iso_day(body.get("date"), "Дата"),
        "product": choice(body.get("product"), PRODUCTS, "Товар"),
        "quantity": integer(body.get("quantity"), "Количество", 1, 10_000),
    }
    if kind == "receipts":
        fields["unit_cost_cents"] = integer(body.get("unit_cost_cents"), "Закупка в копейках", 0, 100_000_000)
    else:
        fields["marketplace"] = choice(body.get("marketplace"), CHANNELS, "Площадка")
        fields["unit_price_cents"] = integer(body.get("unit_price_cents"), "Цена в копейках", 0, 100_000_000)
        for key in FEES:
            label = {"commission_cents": "Комиссия", "logistics_cents": "Логистика", "ads_cents": "Реклама"}[key]
            fields[key] = integer(body.get(key, 0), f"{label} в копейках", 0, 100_000_000)

    with db(path) as conn:
        conn.execute("BEGIN IMMEDIATE")  # Serialize validation plus write.
        columns = ", ".join(fields)  # Only known constants, never supplied keys.
        values = ", ".join("?" for _ in fields)
        row = conn.execute(f"INSERT INTO {kind}({columns}) VALUES ({values})", tuple(fields.values()))
        rebuild_fifo(conn, fields["product"])
        return row.lastrowid


def report_filters(values):
    filt = {key: values.get(key) or None for key in ("start", "end", "product", "marketplace")}
    for key, label in (("start", "Начало периода"), ("end", "Конец периода")):
        if filt[key] is not None:
            filt[key] = iso_day(filt[key], label)
    if filt["start"] and filt["end"] and filt["start"] > filt["end"]:
        raise ValidationError("Начало периода не может быть позже его окончания.")
    if filt["product"] is not None:
        filt["product"] = choice(filt["product"], PRODUCTS, "Товар")
    if filt["marketplace"] is not None:
        filt["marketplace"] = choice(filt["marketplace"], CHANNELS, "Площадка")
    return filt


def metrics(values):
    result = {key: values.get(key, 0) for key in FIELDS}
    result["expenses_cents"] = sum(result[key] for key in FEES)
    result["profit_cents"] = result["revenue_cents"] - result["cogs_cents"] - result["expenses_cents"]
    result["margin_pct"] = (
        round(100 * result["profit_cents"] / result["revenue_cents"], 2)
        if result["revenue_cents"] else None
    )
    return result


SALE_FILTER = """
    (:start IS NULL OR s.date >= :start) AND (:end IS NULL OR s.date <= :end)
    AND (:product IS NULL OR s.product = :product)
    AND (:marketplace IS NULL OR s.marketplace = :marketplace)
"""


def build_report(path, values):
    filt = report_filters(values)
    result = {
        "filters": filt,
        "options": {
            "products": [{"id": key, "name": label} for key, label in PRODUCTS.items()],
            "marketplaces": list(CHANNELS),
        },
        "totals": metrics({}), "by_product": [], "by_marketplace": [],
        "receipts": [], "sales": [], "stock": [],
    }
    with db(path) as conn:
        conn.execute("BEGIN")  # All report dimensions share one read snapshot.
        for row in conn.execute(REPORT_SQL, filt):
            metric = metrics(dict(row))
            dimension = row["dimension"]
            if dimension == "total":
                result["totals"] = metric
            else:
                result[f"by_{dimension}"].append({dimension: row["key"], **metric})
        result["receipts"] = [dict(row) for row in conn.execute(
            """SELECT * FROM receipts
               WHERE (:start IS NULL OR date >= :start) AND (:end IS NULL OR date <= :end)
                 AND (:product IS NULL OR product = :product)
               ORDER BY date, id""", filt
        )]
        by_sale = defaultdict(list)
        for row in conn.execute(
            f"""SELECT s.id AS sale_id, r.id AS receipt_id, r.date, a.quantity,
                         r.unit_cost_cents, a.quantity * r.unit_cost_cents AS cost_cents
                 FROM sales s JOIN fifo_allocations a ON a.sale_id=s.id
                 JOIN receipts r ON r.id=a.receipt_id
                 WHERE {SALE_FILTER} ORDER BY s.id, r.date, r.id""", filt
        ):
            layer = dict(row)
            by_sale[layer.pop("sale_id")].append(layer)
        for row in conn.execute(f"SELECT s.* FROM sales s WHERE {SALE_FILTER} ORDER BY s.date, s.id", filt):
            sale = dict(row)
            allocations = by_sale[sale["id"]]
            sale.update(metrics({
                **sale, "revenue_cents": sale["quantity"] * sale["unit_price_cents"],
                "cogs_cents": sum(layer["cost_cents"] for layer in allocations),
            }))
            sale["allocations"] = allocations
            result["sales"].append(sale)
        # Shared inventory: period start and channel have no meaning for a balance.
        stock_layers = defaultdict(list)
        for row in conn.execute(
            """WITH used AS (
                   SELECT a.receipt_id, SUM(a.quantity) AS quantity
                   FROM fifo_allocations a JOIN sales s ON s.id=a.sale_id
                   WHERE (:end IS NULL OR s.date <= :end) GROUP BY a.receipt_id
               )
               SELECT r.id AS receipt_id, r.date, r.product, r.unit_cost_cents,
                      r.quantity - COALESCE(u.quantity, 0) AS quantity
               FROM receipts r LEFT JOIN used u ON u.receipt_id=r.id
               WHERE (:end IS NULL OR r.date <= :end)
                 AND (:product IS NULL OR r.product = :product)
                 AND r.quantity > COALESCE(u.quantity, 0)
               ORDER BY r.date, r.id""", filt
        ):
            layer = dict(row)
            layer["value_cents"] = layer["quantity"] * layer["unit_cost_cents"]
            stock_layers[layer.pop("product")].append(layer)
        for product in PRODUCTS:
            if filt["product"] and filt["product"] != product:
                continue
            layers = stock_layers[product]
            result["stock"].append({
                "product": product, "quantity": sum(layer["quantity"] for layer in layers),
                "value_cents": sum(layer["value_cents"] for layer in layers),
                "layers": layers,
            })
    return result


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "web"), **kwargs)

    def json_response(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        parts = urlsplit(self.path)
        if not parts.path.startswith("/api/"):
            return super().do_GET()
        if parts.path != "/api/report":
            return self.json_response({"error": "Маршрут не найден."}, HTTPStatus.NOT_FOUND)
        try:
            pairs = parse_qs(parts.query, keep_blank_values=True, max_num_fields=16)
            if any(len(items) != 1 for items in pairs.values()):
                raise ValidationError("Один параметр не должен повторяться.")
            data = build_report(self.server.db_path, {key: val[0] for key, val in pairs.items()})
        except (ValidationError, ValueError) as exc:
            return self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except sqlite3.Error:
            return self.json_response({"error": "Не удалось сформировать отчёт."}, HTTPStatus.SERVICE_UNAVAILABLE)
        self.json_response(data)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/api/receipts", "/api/sales"):
            return self.json_response({"error": "Маршрут не найден."}, HTTPStatus.NOT_FOUND)
        if self.headers.get_content_type() != "application/json":
            return self.json_response({"error": "Требуется application/json."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.json_response({"error": "Некорректный Content-Length."}, HTTPStatus.BAD_REQUEST)
        if size > MAX_BODY:
            return self.json_response({"error": "Слишком большой запрос."}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        if size <= 0:
            return self.json_response({"error": "Пустой запрос."}, HTTPStatus.BAD_REQUEST)
        try:
            payload = json.loads(self.rfile.read(size).decode("utf-8"))
            row_id = add_operation(self.server.db_path, path.rsplit("/", 1)[-1], payload)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return self.json_response({"error": "Некорректный JSON."}, HTTPStatus.BAD_REQUEST)
        except StockError as exc:
            return self.json_response({"error": str(exc)}, HTTPStatus.CONFLICT)
        except ValidationError as exc:
            return self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except sqlite3.Error:
            return self.json_response({"error": "Не удалось сохранить операцию."}, HTTPStatus.SERVICE_UNAVAILABLE)
        self.json_response({"id": row_id}, HTTPStatus.CREATED)

    def list_directory(self, path):
        self.send_error(HTTPStatus.NOT_FOUND)
        return None


def make_server(path, host="127.0.0.1", port=8000):
    init_db(path)
    server = ThreadingHTTPServer((host, port), Handler)
    server.db_path = path
    return server


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "var" / "expim.sqlite3")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with make_server(args.db, args.host, args.port) as server:
        print(f"EXPIM Analytics: http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
