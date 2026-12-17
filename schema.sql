PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS products (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS marketplaces (
    id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    product TEXT NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost_cents INTEGER NOT NULL CHECK (unit_cost_cents >= 0)
);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    product TEXT NOT NULL REFERENCES products(id),
    marketplace TEXT NOT NULL REFERENCES marketplaces(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    commission_cents INTEGER NOT NULL DEFAULT 0 CHECK (commission_cents >= 0),
    logistics_cents INTEGER NOT NULL DEFAULT 0 CHECK (logistics_cents >= 0),
    ads_cents INTEGER NOT NULL DEFAULT 0 CHECK (ads_cents >= 0)
);
-- Derived, reproducible from the two input ledgers.
CREATE TABLE IF NOT EXISTS fifo_allocations (
    sale_id INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (sale_id, receipt_id)
);
CREATE INDEX IF NOT EXISTS ix_receipts_product_date ON receipts(product, date);
CREATE INDEX IF NOT EXISTS ix_sales_product_date ON sales(product, date);
CREATE INDEX IF NOT EXISTS ix_sales_date_market ON sales(date, marketplace);
CREATE INDEX IF NOT EXISTS ix_allocations_receipt ON fifo_allocations(receipt_id);
