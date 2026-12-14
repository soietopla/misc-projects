-- =====================================================================
--  Wholesale Order-to-Cash Database (generic template)
--  ---------------------------------------------------------------
--  A company makes products, sells them wholesale to retail customers
--  through sales reps, ships orders, and collects payment into bank
--  accounts. Generalized from a single-company Access starter file.
--
--  Written in portable ANSI SQL. Tested on SQLite; runs on PostgreSQL,
--  MySQL 8+, and SQL Server with at most minor type tweaks
--  (e.g. TEXT -> VARCHAR, DATE handling).
--
--  Money is stored as DECIMAL(12,2) in normal currency units.
--  (The original Access file stored currency x 10,000.)
-- =====================================================================

-- Drop in reverse dependency order so the script can be re-run.
DROP VIEW  IF EXISTS v_unpaid_orders;
DROP VIEW  IF EXISTS v_sales_by_rep;
DROP VIEW  IF EXISTS v_order_totals;
DROP VIEW  IF EXISTS v_order_line_detail;
DROP TABLE IF EXISTS sales_order_items;
DROP TABLE IF EXISTS sales_orders;
DROP TABLE IF EXISTS cash_receipts;
DROP TABLE IF EXISTS customers;
DROP TABLE IF EXISTS sales_reps;
DROP TABLE IF EXISTS employees;
DROP TABLE IF EXISTS departments;
DROP TABLE IF EXISTS bank_accounts;
DROP TABLE IF EXISTS products;
DROP TABLE IF EXISTS product_types;
DROP TABLE IF EXISTS materials;

-- ---------------------------------------------------------------------
-- 1. PRODUCT CATALOG
-- ---------------------------------------------------------------------

-- Raw materials a product is made from (was: Fabric_Colors)
CREATE TABLE materials (
    material_code      VARCHAR(10)    PRIMARY KEY,
    material_name      VARCHAR(100)   NOT NULL,
    unit_of_measure    VARCHAR(20)    NOT NULL DEFAULT 'unit',   -- yard, kg, sheet...
    cost_per_unit      DECIMAL(12,2)  NOT NULL CHECK (cost_per_unit >= 0)
);

-- Product styles / designs (was: Inv_Types)
CREATE TABLE product_types (
    type_code          VARCHAR(10)    PRIMARY KEY,
    category           VARCHAR(50)    NOT NULL,                  -- was "Use" (Top/Bottom)
    description        VARCHAR(200)   NOT NULL,
    material_qty_per_unit DECIMAL(10,3) NOT NULL DEFAULT 0
                       CHECK (material_qty_per_unit >= 0)        -- was "Yds Fabric Required"
);

-- Sellable items / SKUs (was: Inventory)
CREATE TABLE products (
    sku                VARCHAR(40)    PRIMARY KEY,               -- was Catalog#
    description        VARCHAR(200)   NOT NULL,
    variant            VARCHAR(20),                              -- size or other variant
    type_code          VARCHAR(10)    NOT NULL REFERENCES product_types(type_code),
    material_code      VARCHAR(10)    REFERENCES materials(material_code),
    retail_price       DECIMAL(12,2)  NOT NULL CHECK (retail_price    >= 0),
    wholesale_price    DECIMAL(12,2)  NOT NULL CHECK (wholesale_price >= 0),
    standard_cost      DECIMAL(12,2)  NOT NULL CHECK (standard_cost   >= 0),
    quantity_on_hand   INTEGER        NOT NULL DEFAULT 0
);

-- ---------------------------------------------------------------------
-- 2. PEOPLE
-- ---------------------------------------------------------------------

CREATE TABLE departments (
    department_id      INTEGER        PRIMARY KEY,
    department_name    VARCHAR(50)    NOT NULL UNIQUE
);

CREATE TABLE employees (
    employee_id        VARCHAR(10)    PRIMARY KEY,               -- was Emp#
    last_name          VARCHAR(50)    NOT NULL,
    first_name         VARCHAR(50)    NOT NULL,
    address            VARCHAR(200),
    city               VARCHAR(100),
    state              VARCHAR(50),
    postal_code        VARCHAR(20),
    phone              VARCHAR(30),
    hire_date          DATE           NOT NULL,
    department_id      INTEGER        NOT NULL REFERENCES departments(department_id),
    supervisor_id      VARCHAR(10)    REFERENCES employees(employee_id),
    pay_type           VARCHAR(10)    NOT NULL CHECK (pay_type IN ('Salary','Wage')),
    pay_rate           DECIMAL(12,2)  NOT NULL CHECK (pay_rate >= 0)  -- annual salary or hourly wage
);

-- Sales reps may be outside agents, so they are kept separate from employees
CREATE TABLE sales_reps (
    sales_rep_id       VARCHAR(10)    PRIMARY KEY,
    rep_name           VARCHAR(100)   NOT NULL,
    email              VARCHAR(150),
    phone              VARCHAR(30),
    territory          VARCHAR(200)                              -- e.g. 'WA, OR, ID'
);

CREATE TABLE customers (
    customer_id        VARCHAR(10)    PRIMARY KEY,
    customer_name      VARCHAR(150)   NOT NULL,
    address            VARCHAR(200),
    city               VARCHAR(100),                             -- original stored city/state/zip
    state              VARCHAR(50),                              -- in one field; split here
    postal_code        VARCHAR(20),
    phone              VARCHAR(30),
    sales_rep_id       VARCHAR(10)    REFERENCES sales_reps(sales_rep_id)
);

-- ---------------------------------------------------------------------
-- 3. CASH
-- ---------------------------------------------------------------------

CREATE TABLE bank_accounts (
    account_number     VARCHAR(30)    PRIMARY KEY,
    bank_name          VARCHAR(100)   NOT NULL,
    account_description VARCHAR(100),
    opening_balance    DECIMAL(14,2)  NOT NULL DEFAULT 0,
    opening_balance_date DATE         NOT NULL                   -- was hard-coded in column name
);

CREATE TABLE cash_receipts (
    receipt_id         VARCHAR(15)    PRIMARY KEY,
    receipt_date       DATE           NOT NULL,
    amount             DECIMAL(12,2)  NOT NULL CHECK (amount > 0),
    customer_id        VARCHAR(10)    NOT NULL REFERENCES customers(customer_id),
    received_by_emp_id VARCHAR(10)    REFERENCES employees(employee_id),
    account_number     VARCHAR(30)    NOT NULL REFERENCES bank_accounts(account_number)
);

-- ---------------------------------------------------------------------
-- 4. SALES
-- ---------------------------------------------------------------------

CREATE TABLE sales_orders (
    order_id           VARCHAR(15)    PRIMARY KEY,
    order_date         DATE           NOT NULL,
    requested_date     DATE,
    delivery_date      DATE,
    customer_id        VARCHAR(10)    NOT NULL REFERENCES customers(customer_id),
    order_emp_id       VARCHAR(10)    REFERENCES employees(employee_id),  -- who took the order
    ship_emp_id        VARCHAR(10)    REFERENCES employees(employee_id),  -- who shipped it
    shipping_cost      DECIMAL(12,2)  NOT NULL DEFAULT 0 CHECK (shipping_cost >= 0),
    receipt_id         VARCHAR(15)    REFERENCES cash_receipts(receipt_id), -- NULL = unpaid
    CHECK (requested_date IS NULL OR requested_date >= order_date),
    CHECK (delivery_date  IS NULL OR delivery_date  >= order_date)
);

CREATE TABLE sales_order_items (
    order_id           VARCHAR(15)    NOT NULL REFERENCES sales_orders(order_id) ON DELETE CASCADE,
    sku                VARCHAR(40)    NOT NULL REFERENCES products(sku),
    unit_price         DECIMAL(12,2)  NOT NULL CHECK (unit_price >= 0),  -- price at time of sale
    quantity           INTEGER        NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (order_id, sku)
);

-- ---------------------------------------------------------------------
-- 5. INDEXES on foreign keys used in joins
-- ---------------------------------------------------------------------
CREATE INDEX ix_products_type        ON products(type_code);
CREATE INDEX ix_products_material    ON products(material_code);
CREATE INDEX ix_employees_dept       ON employees(department_id);
CREATE INDEX ix_customers_rep        ON customers(sales_rep_id);
CREATE INDEX ix_receipts_customer    ON cash_receipts(customer_id);
CREATE INDEX ix_orders_customer      ON sales_orders(customer_id);
CREATE INDEX ix_orders_receipt       ON sales_orders(receipt_id);
CREATE INDEX ix_items_sku            ON sales_order_items(sku);

-- ---------------------------------------------------------------------
-- 6. REPORTING VIEWS
-- ---------------------------------------------------------------------

-- Each line with revenue, cost, and gross margin
CREATE VIEW v_order_line_detail AS
SELECT  i.order_id,
        i.sku,
        p.description,
        i.quantity,
        i.unit_price,
        i.quantity * i.unit_price                     AS line_revenue,
        i.quantity * p.standard_cost                  AS line_cost,
        i.quantity * (i.unit_price - p.standard_cost) AS line_gross_margin
FROM    sales_order_items i
JOIN    products p ON p.sku = i.sku;

-- One row per order with totals and payment status
CREATE VIEW v_order_totals AS
SELECT  o.order_id,
        o.order_date,
        o.customer_id,
        c.customer_name,
        SUM(d.line_revenue)                     AS merchandise_total,
        o.shipping_cost,
        SUM(d.line_revenue) + o.shipping_cost   AS invoice_total,
        SUM(d.line_gross_margin)                AS gross_margin,
        CASE WHEN o.receipt_id IS NULL THEN 'Unpaid' ELSE 'Paid' END AS payment_status
FROM    sales_orders o
JOIN    customers c            ON c.customer_id = o.customer_id
JOIN    v_order_line_detail d  ON d.order_id    = o.order_id
GROUP BY o.order_id, o.order_date, o.customer_id, c.customer_name,
         o.shipping_cost, o.receipt_id;

-- Revenue per sales rep (credited via the customer's assigned rep)
CREATE VIEW v_sales_by_rep AS
SELECT  r.sales_rep_id,
        r.rep_name,
        COUNT(DISTINCT t.order_id)      AS orders,
        COALESCE(SUM(t.merchandise_total), 0) AS merchandise_revenue
FROM    sales_reps r
LEFT JOIN customers c      ON c.sales_rep_id = r.sales_rep_id
LEFT JOIN v_order_totals t ON t.customer_id  = c.customer_id
GROUP BY r.sales_rep_id, r.rep_name;

-- Accounts receivable: orders with no payment linked
CREATE VIEW v_unpaid_orders AS
SELECT * FROM v_order_totals WHERE payment_status = 'Unpaid';

-- =====================================================================
-- 7. SAMPLE DATA (generic placeholders: delete or replace)
-- =====================================================================

INSERT INTO materials VALUES
  ('MAT-A', 'Material A', 'yard', 3.25),
  ('MAT-B', 'Material B', 'yard', 3.00);

INSERT INTO product_types VALUES
  ('T01', 'Category 1', 'Standard Style',  0.90),
  ('T02', 'Category 1', 'Deluxe Style',    1.10),
  ('T03', 'Category 2', 'Basic Style',     0.75);

INSERT INTO products VALUES
  ('T01-M-MAT-A', 'Standard Style', 'M', 'T01', 'MAT-A', 50.00, 25.00, 11.25, 100),
  ('T01-L-MAT-B', 'Standard Style', 'L', 'T01', 'MAT-B', 50.00, 25.00, 11.25,  80),
  ('T02-M-MAT-A', 'Deluxe Style',   'M', 'T02', 'MAT-A', 64.00, 32.00, 14.50,  60),
  ('T03-S-MAT-B', 'Basic Style',    'S', 'T03', 'MAT-B', 40.00, 20.00,  9.00, 120);

INSERT INTO departments VALUES
  (1, 'Management'), (2, 'Accounting'), (3, 'Sales'), (4, 'Shipping');

INSERT INTO employees VALUES
  ('E001', 'Owner',  'Olivia', '1 Main St', 'Anytown', 'CA', '90001', '555-0100', '2020-01-02', 1, NULL,   'Salary', 100000.00),
  ('E002', 'Clerk',  'Alex',   '2 Main St', 'Anytown', 'CA', '90001', '555-0101', '2020-02-01', 2, 'E001', 'Salary',  60000.00),
  ('E003', 'Seller', 'Sam',    '3 Main St', 'Anytown', 'CA', '90001', '555-0102', '2021-03-15', 3, 'E001', 'Wage',       22.50),
  ('E004', 'Packer', 'Pat',    '4 Main St', 'Anytown', 'CA', '90001', '555-0103', '2022-06-01', 4, 'E001', 'Wage',       19.25);

INSERT INTO sales_reps VALUES
  ('SR01', 'Rep One', 'rep1@example.com', '555-0200', 'West'),
  ('SR02', 'Rep Two', 'rep2@example.com', '555-0201', 'East');

INSERT INTO customers VALUES
  ('C001', 'Retailer Alpha', '10 Shop Rd', 'Westville', 'CA', '90010', '555-0300', 'SR01'),
  ('C002', 'Retailer Beta',  '20 Shop Rd', 'Eastburg',  'FL', '32001', '555-0301', 'SR02');

INSERT INTO bank_accounts VALUES
  ('ACCT-100', 'Example Bank', 'Main Account', 250000.00, '2025-01-01'),
  ('ACCT-200', 'Example Bank', 'Payroll',            0.00, '2025-01-01');

INSERT INTO cash_receipts VALUES
  ('CR-1001', '2025-03-10', 973.00, 'C001', 'E002', 'ACCT-100');

INSERT INTO sales_orders VALUES
  ('SO-1001', '2025-01-15', '2025-03-01', '2025-02-27', 'C001', 'E003', 'E004', 25.00, 'CR-1001'),
  ('SO-1002', '2025-01-20', '2025-03-05', NULL,         'C002', 'E003', NULL,   18.00, NULL);

INSERT INTO sales_order_items VALUES
  ('SO-1001', 'T01-M-MAT-A', 25.00, 20),
  ('SO-1001', 'T02-M-MAT-A', 32.00, 14),
  ('SO-1002', 'T03-S-MAT-B', 20.00, 30),
  ('SO-1002', 'T01-L-MAT-B', 25.00, 10);
