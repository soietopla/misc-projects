#!/usr/bin/env python3
"""
load_csv.py - Load CSV files into the wholesale order-to-cash database.

It reads a folder of CSVs (one file per table), works out which table and
column each file and header belongs to, cleans up the values, checks them,
and either loads everything or loads nothing and reports what's wrong.

Usage
-----
  # Make blank CSV templates with the right headers
  python load_csv.py --templates templates/

  # Check the data without loading anything
  python load_csv.py data/ --dry-run

  # Load into a SQLite database file
  python load_csv.py data/ --db company.db

  # Also write INSERT statements for PostgreSQL / MySQL / SQL Server
  python load_csv.py data/ --db company.db --emit-sql load_data.sql

Options
-------
  --schema FILE       schema script (default: wholesale_order_to_cash.sql
                      next to this file). Its sample data is skipped.
  --access-currency   money values are raw Access currency (x 10,000),
                      e.g. 250000 means $25.00
  --skip-bad-rows     load the good rows even if some rows have errors
  --errors FILE       where to write the problem report (default: load_errors.csv)

What it handles automatically
-----------------------------
  * File names in any case, with or without underscores, plus the original
    Access table names (Inventory.csv -> products, Retailer_Sales.csv ->
    sales_orders, ...).
  * Header names in any case/spacing, plus the original Access names
    (Catalog# -> sku, Emp# -> employee_id, Qty_Ordered -> quantity, ...).
  * Money like "$1,234.50", "(12.00)", "1234.5".
  * Dates like 2025-03-01, 3/1/2025, 3/1/25, 01-Mar-2025, with or without times.
  * Whole numbers written as "4.0"; zip codes written as "92647.0".
  * Combined "City, ST 12345" fields split into city / state / postal_code.
  * Department names on employees (creates departments as needed).
  * A "Balance_4/1/13" style header (balance + date in the header).
  * Checks: required fields, duplicate keys, references to customers /
    products / employees / etc. that don't exist, CHECK rules, and
    warnings when a receipt amount doesn't match the order it pays.
"""
import argparse
import csv
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SCHEMA = os.path.join(HERE, "wholesale_order_to_cash.sql")
SAMPLE_MARKER = "-- 7. SAMPLE DATA"


def norm(s):
    """Lower-case and drop everything but letters and digits."""
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


# ---------------------------------------------------------------------------
# Name mapping
# ---------------------------------------------------------------------------
FILE_ALIASES = {
    "fabriccolors": "materials", "material": "materials",
    "invtypes": "product_types", "producttype": "product_types",
    "inventory": "products", "product": "products",
    "department": "departments",
    "employee": "employees",
    "salesrep": "sales_reps",
    "retailercustomers": "customers", "customer": "customers",
    "cash": "bank_accounts", "bankaccount": "bank_accounts",
    "cashreceipt": "cash_receipts",
    "retailersales": "sales_orders", "salesorder": "sales_orders", "orders": "sales_orders",
    "retailersalesitems": "sales_order_items", "salesorderitem": "sales_order_items",
    "orderitems": "sales_order_items", "orderlines": "sales_order_items",
}

# Special targets handled in code: "@dept_name", "@csz"
HEADER_ALIASES = {
    "materials": {"colorcode": "material_code", "colorname": "material_name",
                  "fabriccostperyard": "cost_per_unit", "cost": "cost_per_unit",
                  "unit": "unit_of_measure", "uom": "unit_of_measure"},
    "product_types": {"use": "category", "ydsfabricrequired": "material_qty_per_unit",
                      "materialqty": "material_qty_per_unit"},
    "products": {"catalog": "sku", "catalogno": "sku", "size": "variant",
                 "colorcode": "material_code", "qtyonhand": "quantity_on_hand",
                 "onhand": "quantity_on_hand"},
    "departments": {"department": "department_name", "name": "department_name",
                    "id": "department_id"},
    "employees": {"emp": "employee_id", "empid": "employee_id", "addr": "address",
                  "zip": "postal_code", "supvemp": "supervisor_id",
                  "supervisor": "supervisor_id", "salarywage": "pay_type",
                  "payamount": "pay_rate", "department": "@dept_name",
                  "departmentname": "@dept_name"},
    "sales_reps": {"salesrep": "sales_rep_id", "name": "rep_name",
                   "emailaddress": "email", "area": "territory"},
    "customers": {"customer": "customer_id", "customerno": "customer_id",
                  "customername": "customer_name", "name": "customer_name",
                  "customeraddress": "address", "customerphone": "phone",
                  "salesrep": "sales_rep_id", "zip": "postal_code",
                  "customercsz": "@csz", "csz": "@csz", "citystatezip": "@csz"},
    "bank_accounts": {"account": "account_number", "bank": "bank_name",
                      "description": "account_description", "balance": "opening_balance"},
    "cash_receipts": {"cashrcpt": "receipt_id", "receipt": "receipt_id",
                      "rcptdate": "receipt_date", "date": "receipt_date",
                      "rcptamount": "amount", "customer": "customer_id",
                      "emp": "received_by_emp_id", "account": "account_number"},
    "sales_orders": {"order": "order_id", "customer": "customer_id",
                     "orderemp": "order_emp_id", "shipemp": "ship_emp_id",
                     "cashrcpt": "receipt_id", "receipt": "receipt_id"},
    "sales_order_items": {"order": "order_id", "catalog": "sku",
                          "wholesaleprice": "unit_price", "price": "unit_price",
                          "qtyordered": "quantity", "qty": "quantity"},
}

# ---------------------------------------------------------------------------
# Value cleaning
# ---------------------------------------------------------------------------
DATE_FORMATS = ["%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y",
                "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M",
                "%m/%d/%y", "%m/%d/%y %H:%M:%S", "%d-%b-%Y", "%d-%b-%y",
                "%Y/%m/%d", "%m-%d-%Y", "%b %d, %Y", "%B %d, %Y"]


def clean_text(v):
    if v is None:
        return None
    v = str(v).replace("\xa0", " ").strip()
    return v or None


def parse_date(v):
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(v, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    raise ValueError(f"'{v}' is not a date I recognise (use YYYY-MM-DD)")


def parse_money(v, access_scale):
    s = v.replace("$", "").replace(",", "").replace(" ", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"'{v}' is not an amount")
    if neg:
        d = -d
    if access_scale:
        d = d / Decimal(10000)
    return float(d.quantize(Decimal("0.01"), ROUND_HALF_UP))


def parse_number(v):
    try:
        return float(Decimal(v.replace(",", "")))
    except InvalidOperation:
        raise ValueError(f"'{v}' is not a number")


def parse_int(v):
    try:
        d = Decimal(v.replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"'{v}' is not a whole number")
    if d != d.to_integral_value():
        raise ValueError(f"'{v}' is not a whole number")
    return int(d)


def parse_csz(v):
    m = re.match(r"^\s*(.*?),\s*([A-Za-z]{2})\.?\s+([0-9A-Za-z\- ]+?)\s*$", v)
    if not m:
        raise ValueError(f"couldn't split '{v}' into city, state, zip")
    return m.group(1).strip(), m.group(2).upper(), m.group(3).strip()


# ---------------------------------------------------------------------------
# Schema introspection
# ---------------------------------------------------------------------------
def build_schema(conn, schema_path):
    sql = open(schema_path, encoding="utf-8").read()
    if SAMPLE_MARKER in sql:
        sql = sql[: sql.index(SAMPLE_MARKER)]
    conn.executescript(sql)
    tables = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        cols = {}
        for cid, cname, ctype, notnull, default, pk in conn.execute(f"PRAGMA table_info({name})"):
            t = ctype.upper()
            kind = ("money" if t.startswith("DECIMAL(12,2)") or t.startswith("DECIMAL(14,2)")
                    else "number" if t.startswith("DECIMAL")
                    else "int" if t.startswith("INT")
                    else "date" if t.startswith("DATE") else "text")
            cols[cname] = dict(kind=kind, required=bool(notnull or pk) and default is None,
                               pk=pk, order=cid)
        fks = [(r[3], r[2], r[4]) for r in conn.execute(f"PRAGMA foreign_key_list({name})")]
        tables[name] = dict(cols=cols, fks=fks,
                            pk=[c for c, i in sorted(cols.items(), key=lambda x: x[1]["pk"]) if i["pk"]])
    return tables


def load_order(tables):
    order, seen = [], set()

    def visit(t):
        if t in seen:
            return
        seen.add(t)
        for _, parent, _ in tables[t]["fks"]:
            if parent != t:
                visit(parent)
        order.append(t)
    for t in sorted(tables):
        visit(t)
    return order


# ---------------------------------------------------------------------------
# Main work
# ---------------------------------------------------------------------------
class Report:
    def __init__(self):
        self.items = []

    def add(self, level, file, row, column, msg):
        self.items.append(dict(level=level, file=file, row=row, column=column or "", problem=msg))

    def errors(self):
        return [i for i in self.items if i["level"] == "ERROR"]


def find_files(csv_dir, tables):
    found = {}
    for fn in sorted(os.listdir(csv_dir)):
        if not fn.lower().endswith(".csv"):
            continue
        key = norm(os.path.splitext(fn)[0])
        table = next((t for t in tables if norm(t) == key), None)
        if not table:
            table = FILE_ALIASES.get(key) or FILE_ALIASES.get(key.rstrip("s"))
        if not table and key.endswith("s"):
            table = next((t for t in tables if norm(t) == key.rstrip("s") or norm(t).rstrip("s") == key.rstrip("s")), None)
        found.setdefault(table, []).append(os.path.join(csv_dir, fn))
    return found


def map_headers(table, headers, tables, report, fname):
    cols = tables[table]["cols"]
    by_norm = {norm(c): c for c in cols}
    aliases = HEADER_ALIASES.get(table, {})
    mapping, implied = {}, {}
    for h in headers:
        k = norm(h)
        target = by_norm.get(k) or aliases.get(k)
        if not target and k.endswith("id"):
            target = by_norm.get(k[:-2]) or aliases.get(k[:-2])
        if not target and table == "bank_accounts":
            m = re.match(r"^balance[_ ]*(?:as of )?(.+)$", h.strip(), re.I)
            if m:
                target = "opening_balance"
                try:
                    implied["opening_balance_date"] = parse_date(m.group(1).strip())
                except ValueError:
                    pass
        if target:
            if target in mapping.values():
                report.add("WARNING", fname, "", h, f"also maps to '{target}'; ignored")
                continue
            mapping[h] = target
        else:
            report.add("WARNING", fname, "", h, "column not recognised; ignored")
    return mapping, implied


def convert(value, kind, access_scale):
    if kind == "money":
        return parse_money(value, access_scale)
    if kind == "number":
        return parse_number(value)
    if kind == "int":
        return parse_int(value)
    if kind == "date":
        return parse_date(value)
    if re.fullmatch(r"\d+\.0", value):        # 92647.0 -> 92647
        value = value[:-2]
    return value


def read_table(table, paths, tables, report, access_scale, depts):
    cols = tables[table]["cols"]
    rows = []
    for path in paths:
        fname = os.path.basename(path)
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                report.add("ERROR", fname, "", "", "file is empty")
                continue
            mapping, implied = map_headers(table, reader.fieldnames, tables, report, fname)
            mapped = set(mapping.values()) | set(implied)
            if "@csz" in mapped:
                mapped |= {"city", "state", "postal_code"}
            if "@dept_name" in mapped:
                mapped.add("department_id")
            for c, info in cols.items():
                if info["required"] and c not in mapped:
                    report.add("ERROR", fname, "", c, "required column is missing from the file")
            for n, raw in enumerate(reader, start=2):     # row 1 is the header
                if not any(clean_text(v) for v in raw.values() if isinstance(v, str)):
                    continue                              # blank line
                rec, ok, bad_cols = dict(implied), True, set()
                for h, target in mapping.items():
                    v = clean_text(raw.get(h))
                    if v is None:
                        continue
                    try:
                        if target == "@csz":
                            city, state, zipc = parse_csz(v)
                            rec.setdefault("city", city)
                            rec.setdefault("state", state)
                            rec.setdefault("postal_code", zipc)
                        elif target == "@dept_name":
                            key = v.lower()
                            if key not in depts:
                                depts[key] = (max([d for d, _ in depts.values()], default=0) + 1, v)
                            rec["department_id"] = depts[key][0]
                        else:
                            rec[target] = convert(v, cols[target]["kind"], access_scale)
                    except ValueError as e:
                        report.add("ERROR", fname, n, h, str(e))
                        ok = False
                        bad_cols.add(target)
                for c, info in cols.items():
                    if info["required"] and rec.get(c) is None and c in mapped and c not in bad_cols:
                        report.add("ERROR", fname, n, c, "required value is blank")
                        ok = False
                rows.append((fname, n, rec, ok))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv_dir", nargs="?")
    ap.add_argument("--schema", default=DEFAULT_SCHEMA)
    ap.add_argument("--db", default=None, help="SQLite file to create/overwrite")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--emit-sql", metavar="FILE")
    ap.add_argument("--access-currency", action="store_true")
    ap.add_argument("--skip-bad-rows", action="store_true")
    ap.add_argument("--errors", default="load_errors.csv")
    ap.add_argument("--templates", metavar="DIR")
    a = ap.parse_args()

    mem = sqlite3.connect(":memory:")
    tables = build_schema(mem, a.schema)
    order = load_order(tables)

    if a.templates:
        os.makedirs(a.templates, exist_ok=True)
        for t in order:
            cols = sorted(tables[t]["cols"], key=lambda c: tables[t]["cols"][c]["order"])
            with open(os.path.join(a.templates, f"{t}.csv"), "w", newline="") as f:
                csv.writer(f).writerow(cols)
        print(f"Wrote {len(order)} blank templates to {a.templates}/ (load them in this order: "
              + ", ".join(order) + ")")
        if not a.csv_dir:
            return 0
    if not a.csv_dir:
        ap.error("give a folder of CSV files (or --templates DIR)")
    if not a.db and not a.dry_run and not a.emit_sql:
        a.db = "company.db"

    report = Report()
    files = find_files(a.csv_dir, tables)
    for p in files.pop(None, []):
        report.add("WARNING", os.path.basename(p), "", "", "file name doesn't match any table; ignored")

    depts = {}
    data = {}
    for t in order:
        if t in files:
            data[t] = read_table(t, files[t], tables, report, a.access_currency, depts)
            if t == "departments":
                for _, _, rec, ok in data[t]:
                    if ok and rec.get("department_name") and rec.get("department_id") is not None:
                        depts[rec["department_name"].lower()] = (rec["department_id"], rec["department_name"])
    # departments created from employee files
    existing = {r[2].get("department_id") for r in data.get("departments", [])}
    new_depts = [(i, n) for i, n in depts.values() if i not in existing]
    if new_depts:
        data.setdefault("departments", []).extend(
            ("(from employees)", "", {"department_id": i, "department_name": n}, True) for i, n in new_depts)

    # --- duplicate keys and missing references --------------------------------
    keys = defaultdict(set)
    for t in order:
        pk = tables[t]["pk"]
        rows = data.get(t, [])
        for i, (fname, n, rec, ok) in enumerate(rows):
            k = tuple(rec.get(c) for c in pk)
            if None in k:
                continue
            if k in keys[t]:
                report.add("ERROR", fname, n, ",".join(pk), f"duplicate key {', '.join(map(str, k))}")
                rows[i] = (fname, n, rec, False)
            else:
                keys[t].add(k)
    good = defaultdict(set)              # keys of rows that will actually load
    for t in order:
        pk = tables[t]["pk"]
        rows = data.get(t, [])
        # self-references (e.g. supervisor) may point to any row in the same file
        same_file = {tuple(r[2].get(c) for c in pk) for r in rows if r[3]}
        for i, (fname, n, rec, ok) in enumerate(rows):
            for col, parent, pcol in tables[t]["fks"]:
                v = rec.get(col)
                if v is None:
                    continue
                if parent == t:
                    found, loads = (v,) in keys[t], (v,) in same_file
                else:
                    found, loads = (v,) in keys[parent], (v,) in good[parent]
                if not found:
                    report.add("ERROR", fname, n, col, f"'{v}' not found in {parent}")
                    ok = False
                elif not loads:
                    report.add("ERROR", fname, n, col, f"'{v}' is in {parent}, but that row has errors")
                    ok = False
            rows[i] = (fname, n, rec, ok)
            if ok:
                good[t].add(tuple(rec.get(c) for c in pk))

    # --- insert ----------------------------------------------------------------
    conn = sqlite3.connect(":memory:")
    build_schema(conn, a.schema)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA defer_foreign_keys=ON")
    inserted = defaultdict(int)
    emitted = []
    for t in order:
        for fname, n, rec, ok in data.get(t, []):
            if not ok:
                continue
            rec = {k: v for k, v in rec.items() if v is not None}
            cols = list(rec)
            try:
                conn.execute(f"SAVEPOINT r")
                conn.execute(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                             [rec[c] for c in cols])
                conn.execute("RELEASE r")
                inserted[t] += 1
                emitted.append((t, cols, [rec[c] for c in cols]))
            except sqlite3.IntegrityError as e:
                conn.execute("ROLLBACK TO r")
                conn.execute("RELEASE r")
                report.add("ERROR", fname, n, "", f"rejected by database rule: {e}")

    # --- business-sense warnings -------------------------------------------------
    for oid, rid, total, amt in conn.execute("""
            SELECT t.order_id, o.receipt_id, t.invoice_total, r.amount
            FROM v_order_totals t JOIN sales_orders o ON o.order_id = t.order_id
            JOIN cash_receipts r ON r.receipt_id = o.receipt_id"""):
        if abs((total or 0) - (amt or 0)) > 0.005:
            report.add("WARNING", "sales_orders", "", "receipt_id",
                       f"order {oid} totals {total:,.2f} but receipt {rid} is {amt:,.2f}")

    # --- results -----------------------------------------------------------------
    errs = report.errors()
    warns = [i for i in report.items if i["level"] == "WARNING"]
    with open(a.errors, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["level", "file", "row", "column", "problem"])
        w.writeheader()
        w.writerows(report.items)

    print("Files matched:")
    for t in order:
        if t in files:
            print(f"  {t:<18} <- {', '.join(os.path.basename(p) for p in files[t])}")
    print("\nRows ready to load:")
    for t in order:
        if t in data or inserted[t]:
            print(f"  {t:<18} {inserted[t]:>6}")
    print(f"\n{len(errs)} error(s), {len(warns)} warning(s)  ->  details in {a.errors}")
    for i in report.items[:15]:
        loc = f"{i['file']}" + (f" row {i['row']}" if i["row"] != "" else "") + (f" [{i['column']}]" if i["column"] else "")
        print(f"  {i['level']:<7} {loc}: {i['problem']}")
    if len(report.items) > 15:
        print(f"  ... and {len(report.items) - 15} more")

    if errs and not a.skip_bad_rows:
        print("\nNothing was loaded. Fix the errors (or use --skip-bad-rows) and run again.")
        return 1
    if a.dry_run:
        print("\nDry run: nothing written.")
        return 0
    try:
        conn.commit()
    except sqlite3.IntegrityError as e:
        print(f"\nLoad failed on a cross-table check: {e}")
        return 1

    if a.db:
        if os.path.exists(a.db):
            os.remove(a.db)
        out = sqlite3.connect(a.db)
        conn.backup(out)
        out.close()
        print(f"\nLoaded into {a.db}")
    if a.emit_sql:
        def lit(v):
            if v is None:
                return "NULL"
            if isinstance(v, (int, float)):
                return repr(v)
            return "'" + str(v).replace("'", "''") + "'"
        with open(a.emit_sql, "w", encoding="utf-8") as f:
            f.write("-- Cleaned data generated by load_csv.py. Run after the schema script\n"
                    "-- (with its sample-data section removed).\n")
            for t, cols, vals in emitted:
                f.write(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join(map(lit, vals))});\n")
        print(f"Wrote INSERT statements to {a.emit_sql}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
