# Wholesale Order-to-Cash Database

A general-purpose SQL database for a company that makes products, sells them
wholesale to retail customers through sales reps, ships orders, and collects
payment into bank accounts. Includes a CSV loader that cleans and validates
data before loading it.

## Files

| File | What it is |
|---|---|
| `wholesale_order_to_cash.sql` | Schema: tables, keys, rules, indexes, reporting views, and a little placeholder sample data |
| `load_csv.py` | Loads a folder of CSVs (one per table), cleans and checks them, then loads all or nothing |
| `templates/` | Blank CSVs with the correct headers for each table |
| `examples/sample_data/` | A tiny example data set in "messy" real-world formats (`$`, `3/1/2025`, combined city/state/zip) |

## Tables

`materials`, `product_types`, `products`, `departments`, `employees`,
`sales_reps`, `customers`, `bank_accounts`, `cash_receipts`, `sales_orders`,
`sales_order_items`

Views: `v_order_line_detail`, `v_order_totals`, `v_sales_by_rep`, `v_unpaid_orders`

## Quick start

Requires Python 3 (standard library only).

```bash
# Check the example data without loading anything
python load_csv.py examples/sample_data --dry-run

# Load it into a SQLite database
python load_csv.py examples/sample_data --db company.db

# Produce INSERT statements for PostgreSQL / MySQL / SQL Server
python load_csv.py examples/sample_data --emit-sql load_data.sql
```

To use the schema directly, run `wholesale_order_to_cash.sql` in your database
(delete section 7, the sample data, if you don't want it).

## Loading your own data

1. Copy the files in `templates/` and fill them in, one CSV per table.
2. Run `python load_csv.py your_folder --dry-run` and fix anything it reports
   (details are written to `load_errors.csv`).
3. Run it again with `--db company.db` or `--emit-sql file.sql`.

The loader accepts most common formats: money like `$1,234.50`, dates like
`3/1/25` or `2025-03-01`, file and column names in any case, and combined
"City, ST 12345" fields. It checks required fields, duplicate IDs, references
to records that don't exist, and whether payments match order totals.

Options:

- `--access-currency`: money is raw Microsoft Access currency (x 10,000)
- `--skip-bad-rows`: load the good rows and skip the bad ones
- `--templates DIR`: write fresh blank templates

## Origin

Generalized from a Microsoft Access starter database used for an accounting
information systems case. The loader also accepts that file's original table
and column names.
