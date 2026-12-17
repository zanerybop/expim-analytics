-- Selection is applied AFTER FIFO allocations have been built on the full ledger.
-- Aggregate allocation rows per sale first, so joins cannot multiply revenue or fees.
WITH selected_sales AS (
    SELECT id, product, marketplace, quantity, quantity * unit_price_cents AS revenue_cents,
           commission_cents, logistics_cents, ads_cents
    FROM sales
    WHERE (:start IS NULL OR date >= :start) AND (:end IS NULL OR date <= :end)
      AND (:product IS NULL OR product = :product)
      AND (:marketplace IS NULL OR marketplace = :marketplace)
),
cost_by_sale AS (
    SELECT a.sale_id, SUM(a.quantity * r.unit_cost_cents) AS cogs_cents
    FROM selected_sales s
    JOIN fifo_allocations a ON a.sale_id = s.id
    JOIN receipts r ON r.id = a.receipt_id
    GROUP BY a.sale_id
),
facts AS (
    SELECT s.*, COALESCE(c.cogs_cents, 0) AS cogs_cents
    FROM selected_sales s LEFT JOIN cost_by_sale c ON s.id = c.sale_id
),
dimensions AS (
    SELECT 'total' AS dimension, '' AS key, * FROM facts
    UNION ALL SELECT 'product', product, * FROM facts
    UNION ALL SELECT 'marketplace', marketplace, * FROM facts
)
SELECT dimension, key, SUM(quantity) AS quantity, SUM(revenue_cents) AS revenue_cents,
       SUM(cogs_cents) AS cogs_cents, SUM(commission_cents) AS commission_cents,
       SUM(logistics_cents) AS logistics_cents, SUM(ads_cents) AS ads_cents
FROM dimensions
GROUP BY dimension, key
ORDER BY dimension, key;
