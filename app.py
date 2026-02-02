import json
import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd
import streamlit as st

APP_TITLE = "SKU BANK"
DB_PATH = "sku_bank.db"
DEFAULT_STALE_DAYS = 7
DEFAULT_WEEKS_BACK = 8


# ----------------------------
# Utilities
# ----------------------------
def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_iso() -> str:
    return date.today().isoformat()


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_registry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            retailer TEXT NOT NULL,
            sku_item TEXT NOT NULL,
            location TEXT NOT NULL,
            url TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            variant_group_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(retailer, sku_item, location, url)
        );
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS variant_groups (
            variant_group_id TEXT PRIMARY KEY,
            group_name TEXT NOT NULL,
            allocation_mode TEXT NOT NULL,
            primary_sku_item TEXT,
            manual_split_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS app_counts_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            retailer TEXT NOT NULL,
            sku_item TEXT NOT NULL,
            location TEXT NOT NULL,
            url TEXT NOT NULL,
            snapshot_date TEXT NOT NULL,
            app_reviews_2025 INTEGER,
            app_total_reviews INTEGER,
            app_rating REAL,
            source TEXT NOT NULL,
            synced_at TEXT NOT NULL
        );
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS website_counts_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            retailer TEXT NOT NULL,
            sku_item TEXT NOT NULL,
            location TEXT NOT NULL,
            url TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            website_reviews_2025 INTEGER,
            website_total_reviews INTEGER,
            website_rating REAL,
            method TEXT NOT NULL,
            status TEXT NOT NULL,
            error TEXT
        );
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS ingestion_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_type TEXT NOT NULL,
            source TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            rows_inserted INTEGER,
            error TEXT
        );
        """
    )

    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_registry_key ON sku_registry(retailer, sku_item, location, url);"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_app_snap_key ON app_counts_snapshot(retailer, sku_item, location, url, snapshot_date);"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_web_snap_key ON website_counts_snapshot(retailer, sku_item, location, url, fetched_at);"
    )

    conn.commit()
    conn.close()


def sql_df(query: str, params: Optional[tuple] = None) -> pd.DataFrame:
    conn = get_conn()
    df = pd.read_sql_query(query, conn, params=params or ())
    conn.close()
    return df


def sql_exec(query: str, params: Optional[tuple] = None):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(query, params or ())
    conn.commit()
    conn.close()


def sql_many(query: str, rows: list):
    conn = get_conn()
    cur = conn.cursor()
    cur.executemany(query, rows)
    conn.commit()
    conn.close()


def normalize_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    return df


def required_cols(df: pd.DataFrame, cols: list) -> bool:
    missing = [c for c in cols if c not in df.columns]
    if missing:
        st.error(f"Missing required columns: {missing}")
        return False
    return True


def validate_required_values(df: pd.DataFrame, cols: list) -> bool:
    if df.empty:
        st.error("No rows found in the uploaded file.")
        return False
    missing_mask = pd.Series(False, index=df.index)
    for col in cols:
        col_missing = df[col].isna() | df[col].astype(str).str.strip().eq("")
        missing_mask |= col_missing
    if missing_mask.any():
        st.error("Required values missing in the following rows.")
        st.dataframe(df.loc[missing_mask, cols].head(20), use_container_width=True)
        return False
    return True


def coerce_int_columns(df: pd.DataFrame, cols: list) -> Optional[pd.DataFrame]:
    df = df.copy()
    for col in cols:
        if col not in df.columns:
            continue
        raw = df[col]
        df[col] = pd.to_numeric(raw, errors="coerce")
        invalid_mask = df[col].isna() & raw.notna()
        if invalid_mask.any():
            st.error(f"Invalid numeric values found in {col}.")
            st.dataframe(df.loc[invalid_mask, [col]].head(20), use_container_width=True)
            return None
        fractional = df[col].dropna() % 1 != 0
        if fractional.any():
            st.error(f"Non-integer values found in {col}.")
            st.dataframe(df.loc[fractional, [col]].head(20), use_container_width=True)
            return None
        negative = df[col].dropna() < 0
        if negative.any():
            st.error(f"Negative values found in {col}.")
            st.dataframe(df.loc[negative, [col]].head(20), use_container_width=True)
            return None
    return df


def coerce_float_columns(df: pd.DataFrame, cols: list) -> Optional[pd.DataFrame]:
    df = df.copy()
    for col in cols:
        if col not in df.columns:
            continue
        raw = df[col]
        df[col] = pd.to_numeric(raw, errors="coerce")
        invalid_mask = df[col].isna() & raw.notna()
        if invalid_mask.any():
            st.error(f"Invalid numeric values found in {col}.")
            st.dataframe(df.loc[invalid_mask, [col]].head(20), use_container_width=True)
            return None
        negative = df[col].dropna() < 0
        if negative.any():
            st.error(f"Negative values found in {col}.")
            st.dataframe(df.loc[negative, [col]].head(20), use_container_width=True)
            return None
    return df


def clean_text(value) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def clean_optional_text(value) -> Optional[str]:
    text = clean_text(value)
    return text if text else None


def safe_int(value) -> Optional[int]:
    if pd.isna(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def log_ingestion_job(job_type: str, source: str, status: str, rows_inserted: int, error: Optional[str]):
    sql_exec(
        """
        INSERT INTO ingestion_jobs (job_type, source, started_at, finished_at, status, rows_inserted, error)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (job_type, source, now_iso(), now_iso(), status, rows_inserted, error),
    )


def warn_unregistered_rows(df: pd.DataFrame, key_cols: list):
    registry = sql_df("SELECT retailer, sku_item, location, url FROM sku_registry")
    if registry.empty:
        return
    key_df = df[key_cols].copy()
    for col in key_cols:
        key_df[col] = key_df[col].apply(clean_text)
    merged = key_df.merge(registry, on=key_cols, how="left", indicator=True)
    missing = merged[merged["_merge"] == "left_only"]
    if not missing.empty:
        st.warning("Some rows were not found in the registry.")
        st.dataframe(missing[key_cols].head(20), use_container_width=True)


# ----------------------------
# Data ingestion
# ----------------------------
def prepare_registry_df(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    df = normalize_cols(df)
    if not required_cols(df, ["retailer", "sku_item", "location", "url"]):
        return None
    df["url"] = df["url"].fillna("").astype(str).str.strip()
    if not validate_required_values(df, ["retailer", "sku_item", "location"]):
        return None
    if "active" not in df.columns:
        df["active"] = 1
    if "variant_group_id" not in df.columns:
        df["variant_group_id"] = None
    df["active"] = pd.to_numeric(df["active"], errors="coerce").fillna(1).astype(int)
    invalid_active = ~df["active"].isin([0, 1])
    if invalid_active.any():
        st.error("Active column must be 0 or 1.")
        st.dataframe(df.loc[invalid_active, ["active"]].head(20), use_container_width=True)
        return None
    return df


def upsert_registry(df: pd.DataFrame):
    df = prepare_registry_df(df)
    if df is None:
        return

    df = df.copy()
    df["created_at"] = now_iso()
    df["updated_at"] = now_iso()

    rows = []
    for _, r in df.iterrows():
        rows.append(
            (
                clean_text(r["retailer"]),
                clean_text(r["sku_item"]),
                clean_text(r["location"]),
                clean_text(r["url"]),
                int(r["active"]) if pd.notna(r["active"]) else 1,
                clean_optional_text(r.get("variant_group_id")),
                r["created_at"],
                r["updated_at"],
            )
        )

    conn = get_conn()
    cur = conn.cursor()
    inserted = 0
    for row in rows:
        try:
            cur.execute(
                """
                INSERT INTO sku_registry
                (retailer, sku_item, location, url, active, variant_group_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )
            inserted += 1
        except sqlite3.IntegrityError:
            cur.execute(
                """
                UPDATE sku_registry
                SET active = ?,
                    variant_group_id = ?,
                    updated_at = ?
                WHERE retailer = ? AND sku_item = ? AND location = ? AND url = ?
                """,
                (row[4], row[5], now_iso(), row[0], row[1], row[2], row[3]),
            )
    conn.commit()
    conn.close()
    st.success(f"Registry updated. Inserted {inserted} new rows; updated duplicates if any.")
    log_ingestion_job("registry_upload", "csv_or_form", "success", inserted, None)


def prepare_app_snapshot_df(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    df = normalize_cols(df)
    required = ["retailer", "sku_item", "location", "url", "app_reviews_2025"]
    if not required_cols(df, required):
        return None
    df["url"] = df["url"].fillna("").astype(str).str.strip()
    if not validate_required_values(df, ["retailer", "sku_item", "location", "app_reviews_2025"]):
        return None
    df = coerce_int_columns(df, ["app_reviews_2025", "app_total_reviews"])
    if df is None:
        return None
    df = coerce_float_columns(df, ["app_rating"])
    return df


def insert_app_snapshot(df: pd.DataFrame, snapshot_date: str, source: str):
    df = prepare_app_snapshot_df(df)
    if df is None:
        return
    df = df.copy()
    df["snapshot_date"] = snapshot_date
    df["source"] = source
    df["synced_at"] = now_iso()

    if "app_total_reviews" not in df.columns:
        df["app_total_reviews"] = None
    if "app_rating" not in df.columns:
        df["app_rating"] = None

    rows = []
    for _, r in df.iterrows():
        rows.append(
            (
                clean_text(r["retailer"]),
                clean_text(r["sku_item"]),
                clean_text(r["location"]),
                clean_text(r["url"]),
                str(r["snapshot_date"]),
                int(r["app_reviews_2025"]) if pd.notna(r["app_reviews_2025"]) else None,
                int(r["app_total_reviews"]) if pd.notna(r["app_total_reviews"]) else None,
                float(r["app_rating"]) if pd.notna(r["app_rating"]) else None,
                str(r["source"]),
                str(r["synced_at"]),
            )
        )

    sql_many(
        """
        INSERT INTO app_counts_snapshot
        (retailer, sku_item, location, url, snapshot_date, app_reviews_2025, app_total_reviews, app_rating, source, synced_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    st.success(f"Inserted {len(rows)} rows into app counts snapshot ({snapshot_date}).")
    warn_unregistered_rows(df, ["retailer", "sku_item", "location", "url"])
    log_ingestion_job("app_snapshot", source, "success", len(rows), None)


def normalize_status(value) -> str:
    if pd.isna(value):
        return "success"
    text = str(value).strip().lower()
    if text in {"success", "ok", "passed"}:
        return "success"
    if text in {"failed", "fail", "error", "err"}:
        return "failed"
    return "success"


def prepare_website_snapshot_df(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    df = normalize_cols(df)
    required = ["retailer", "sku_item", "location", "url", "website_reviews_2025"]
    if not required_cols(df, required):
        return None
    df["url"] = df["url"].fillna("").astype(str).str.strip()
    if not validate_required_values(df, ["retailer", "sku_item", "location", "website_reviews_2025"]):
        return None
    df = coerce_int_columns(df, ["website_reviews_2025", "website_total_reviews"])
    if df is None:
        return None
    df = coerce_float_columns(df, ["website_rating"])
    return df


def insert_website_snapshot(df: pd.DataFrame, method: str):
    df = prepare_website_snapshot_df(df)
    if df is None:
        return
    df = df.copy()
    df["fetched_at"] = now_iso()
    df["method"] = method
    if "status" in df.columns:
        df["status"] = df["status"].apply(normalize_status)
    else:
        df["status"] = "success"
    if "error" not in df.columns:
        df["error"] = None

    if "website_total_reviews" not in df.columns:
        df["website_total_reviews"] = None
    if "website_rating" not in df.columns:
        df["website_rating"] = None

    rows = []
    for _, r in df.iterrows():
        rows.append(
            (
                clean_text(r["retailer"]),
                clean_text(r["sku_item"]),
                clean_text(r["location"]),
                clean_text(r["url"]),
                str(r["fetched_at"]),
                int(r["website_reviews_2025"]) if pd.notna(r["website_reviews_2025"]) else None,
                int(r["website_total_reviews"]) if pd.notna(r["website_total_reviews"]) else None,
                float(r["website_rating"]) if pd.notna(r["website_rating"]) else None,
                str(r["method"]),
                str(r["status"]),
                str(r["error"]) if pd.notna(r["error"]) else None,
            )
        )

    sql_many(
        """
        INSERT INTO website_counts_snapshot
        (retailer, sku_item, location, url, fetched_at, website_reviews_2025, website_total_reviews, website_rating, method, status, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    st.success(f"Inserted {len(rows)} rows into website counts snapshot (method={method}).")
    warn_unregistered_rows(df, ["retailer", "sku_item", "location", "url"])
    log_ingestion_job("website_snapshot", method, "success", len(rows), None)


def upsert_variant_group(
    variant_group_id: str,
    group_name: str,
    allocation_mode: str,
    primary_sku_item: Optional[str],
    manual_split_json: Optional[str],
):
    exists = sql_df(
        "SELECT variant_group_id FROM variant_groups WHERE variant_group_id = ?",
        (variant_group_id,),
    )
    ts = now_iso()
    if exists.empty:
        sql_exec(
            """
            INSERT INTO variant_groups
            (variant_group_id, group_name, allocation_mode, primary_sku_item, manual_split_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (variant_group_id, group_name, allocation_mode, primary_sku_item, manual_split_json, ts, ts),
        )
    else:
        sql_exec(
            """
            UPDATE variant_groups
            SET group_name = ?, allocation_mode = ?, primary_sku_item = ?, manual_split_json = ?, updated_at = ?
            WHERE variant_group_id = ?
            """,
            (group_name, allocation_mode, primary_sku_item, manual_split_json, ts, variant_group_id),
        )


def seed_sample_data():
    registry = pd.DataFrame(
        [
            {
                "retailer": "Amazon",
                "sku_item": "BN125",
                "location": "US",
                "url": "https://amazon.com/dp/BN125",
                "variant_group_id": "VG-1",
            },
            {
                "retailer": "Amazon",
                "sku_item": "BN124",
                "location": "US",
                "url": "https://amazon.com/dp/BN124",
                "variant_group_id": "VG-1",
            },
            {
                "retailer": "BestBuy",
                "sku_item": "BN777",
                "location": "US",
                "url": "https://bestbuy.com/site/BN777",
                "variant_group_id": None,
            },
            {
                "retailer": "Walmart",
                "sku_item": "BN999",
                "location": "CA",
                "url": "https://walmart.ca/ip/BN999",
                "variant_group_id": None,
            },
            {
                "retailer": "Target",
                "sku_item": "BN333",
                "location": "US",
                "url": "https://target.com/p/BN333",
                "variant_group_id": None,
            },
        ]
    )
    upsert_registry(registry)

    upsert_variant_group(
        variant_group_id="VG-1",
        group_name="BN124/BN125 Color Variant",
        allocation_mode="all_to_primary",
        primary_sku_item="BN125",
        manual_split_json=None,
    )

    app_counts = pd.DataFrame(
        [
            {
                "retailer": "Amazon",
                "sku_item": "BN125",
                "location": "US",
                "url": "https://amazon.com/dp/BN125",
                "app_reviews_2025": 56,
                "app_total_reviews": 220,
                "app_rating": 4.6,
            },
            {
                "retailer": "Amazon",
                "sku_item": "BN124",
                "location": "US",
                "url": "https://amazon.com/dp/BN124",
                "app_reviews_2025": 0,
                "app_total_reviews": 220,
                "app_rating": 4.6,
            },
            {
                "retailer": "BestBuy",
                "sku_item": "BN777",
                "location": "US",
                "url": "https://bestbuy.com/site/BN777",
                "app_reviews_2025": 12,
                "app_total_reviews": 50,
                "app_rating": 4.2,
            },
            {
                "retailer": "Walmart",
                "sku_item": "BN999",
                "location": "CA",
                "url": "https://walmart.ca/ip/BN999",
                "app_reviews_2025": 5,
                "app_total_reviews": 18,
                "app_rating": 4.1,
            },
        ]
    )
    insert_app_snapshot(app_counts, snapshot_date=today_iso(), source="csv_upload")

    web_counts = pd.DataFrame(
        [
            {
                "retailer": "Amazon",
                "sku_item": "BN125",
                "location": "US",
                "url": "https://amazon.com/dp/BN125",
                "website_reviews_2025": 56,
                "website_total_reviews": 220,
                "website_rating": 4.6,
            },
            {
                "retailer": "Amazon",
                "sku_item": "BN124",
                "location": "US",
                "url": "https://amazon.com/dp/BN124",
                "website_reviews_2025": 56,
                "website_total_reviews": 220,
                "website_rating": 4.6,
            },
            {
                "retailer": "BestBuy",
                "sku_item": "BN777",
                "location": "US",
                "url": "https://bestbuy.com/site/BN777",
                "website_reviews_2025": 14,
                "website_total_reviews": 52,
                "website_rating": 4.3,
            },
            {
                "retailer": "Target",
                "sku_item": "BN333",
                "location": "US",
                "url": "https://target.com/p/BN333",
                "website_reviews_2025": 9,
                "website_total_reviews": 30,
                "website_rating": 4.4,
            },
        ]
    )
    insert_website_snapshot(web_counts, method="manual_csv")


# ----------------------------
# Query helpers
# ----------------------------
def latest_app_snapshot() -> pd.DataFrame:
    q = """
    WITH ranked AS (
      SELECT *,
             ROW_NUMBER() OVER (
               PARTITION BY retailer, sku_item, location, url
               ORDER BY snapshot_date DESC, synced_at DESC
             ) as rn
      FROM app_counts_snapshot
    )
    SELECT * FROM ranked WHERE rn = 1;
    """
    return sql_df(q)


def latest_web_snapshot() -> pd.DataFrame:
    q = """
    WITH ranked AS (
      SELECT *,
             ROW_NUMBER() OVER (
               PARTITION BY retailer, sku_item, location, url
               ORDER BY fetched_at DESC
             ) as rn
      FROM website_counts_snapshot
      WHERE status = 'success'
    )
    SELECT * FROM ranked WHERE rn = 1;
    """
    return sql_df(q)


def apply_variant_allocation(mismatch_df: pd.DataFrame) -> pd.DataFrame:
    if mismatch_df.empty:
        mismatch_df["expected_app_reviews_2025"] = []
        mismatch_df["variant_rule_note"] = []
        mismatch_df["variant_group_total"] = []
        return mismatch_df

    vg = sql_df("SELECT * FROM variant_groups")
    if vg.empty:
        mismatch_df["expected_app_reviews_2025"] = mismatch_df["website_reviews_2025"]
        mismatch_df["variant_rule_note"] = ""
        mismatch_df["variant_group_total"] = mismatch_df["website_reviews_2025"]
        return mismatch_df

    df = mismatch_df.merge(vg, on="variant_group_id", how="left")
    df["expected_app_reviews_2025"] = df["website_reviews_2025"]
    df["variant_rule_note"] = ""
    df["variant_group_total"] = df["website_reviews_2025"]

    grouped = df[df["variant_group_id"].notna()].groupby("variant_group_id")
    for group_id, group_df in grouped:
        mode = group_df["allocation_mode"].iloc[0]
        group_total = group_df["website_reviews_2025"].max()
        skus = [str(s) for s in group_df["sku_item"].tolist()]

        expected_map = {sku: None for sku in skus}
        note = "variant group missing rule"

        if pd.isna(group_total):
            note = "variant group missing website count"
        else:
            total_int = int(group_total)
            if mode == "all_to_primary":
                primary = group_df["primary_sku_item"].iloc[0]
                primary = str(primary).strip() if pd.notna(primary) else ""
                expected_map = {sku: (total_int if sku == primary else 0) for sku in skus}
                note = f"all_to_primary (primary={primary})"
            elif mode == "equal_split":
                count = max(len(skus), 1)
                base = total_int // count
                remainder = total_int % count
                for idx, sku in enumerate(sorted(skus)):
                    expected_map[sku] = base + (1 if idx < remainder else 0)
                note = "equal_split"
            elif mode == "manual_split":
                manual_json = group_df["manual_split_json"].iloc[0]
                manual_map = {}
                if pd.notna(manual_json) and str(manual_json).strip():
                    try:
                        manual_map = json.loads(manual_json)
                    except json.JSONDecodeError:
                        manual_map = {}
                if manual_map:
                    expected_map = {sku: safe_int(manual_map.get(sku)) for sku in skus}
                    note = "manual_split"
                else:
                    note = "manual_split (missing or invalid json)"

        mask = df["variant_group_id"] == group_id
        df.loc[mask, "expected_app_reviews_2025"] = df.loc[mask, "sku_item"].map(expected_map)
        df.loc[mask, "variant_rule_note"] = note
        df.loc[mask, "variant_group_total"] = group_total

    return df


def build_mismatch_view(only_active: bool, stale_days: int) -> pd.DataFrame:
    registry = sql_df("SELECT * FROM sku_registry" + (" WHERE active = 1" if only_active else ""))
    if registry.empty:
        return registry
    app_latest = latest_app_snapshot()
    web_latest = latest_web_snapshot()

    key_cols = ["retailer", "sku_item", "location", "url"]
    merged = registry.merge(
        app_latest[
            key_cols
            + [
                "snapshot_date",
                "app_reviews_2025",
                "app_total_reviews",
                "app_rating",
                "source",
                "synced_at",
            ]
        ],
        on=key_cols,
        how="left",
    ).merge(
        web_latest[
            key_cols
            + [
                "fetched_at",
                "website_reviews_2025",
                "website_total_reviews",
                "website_rating",
                "method",
            ]
        ],
        on=key_cols,
        how="left",
    )

    merged = apply_variant_allocation(merged)
    merged["diff_2025"] = merged["website_reviews_2025"] - merged["app_reviews_2025"]
    merged["diff_expected"] = merged["expected_app_reviews_2025"] - merged["app_reviews_2025"]

    def status_row(r):
        a = r["app_reviews_2025"]
        w = r["website_reviews_2025"]
        expected = r["expected_app_reviews_2025"]
        if pd.isna(a) and pd.isna(w):
            return "NO_DATA_BOTH"
        if pd.isna(a) and pd.notna(w):
            return "MISSING_APP"
        if pd.notna(a) and pd.isna(w):
            return "MISSING_WEBSITE"
        if pd.isna(expected) and pd.notna(r.get("variant_group_id")):
            return "VARIANT_RULE_MISSING"
        if pd.notna(expected) and int(a) == int(expected):
            return "OK"
        return "MISMATCH"

    merged["status"] = merged.apply(status_row, axis=1)

    now_ts = pd.Timestamp.now()
    merged["app_last_sync"] = merged["synced_at"]
    merged["web_last_fetch"] = merged["fetched_at"]
    merged["app_days_since"] = (now_ts - pd.to_datetime(merged["synced_at"], errors="coerce")).dt.days
    merged["web_days_since"] = (now_ts - pd.to_datetime(merged["fetched_at"], errors="coerce")).dt.days
    merged["stale_app"] = merged["app_days_since"].notna() & (merged["app_days_since"] > stale_days)
    merged["stale_web"] = merged["web_days_since"].notna() & (merged["web_days_since"] > stale_days)
    merged["stale_any"] = merged["stale_app"] | merged["stale_web"]

    return merged


def week_starts(weeks_back: int):
    weeks_back = max(int(weeks_back), 1)
    end_week = pd.Timestamp.today().to_period("W-MON").start_time.date()
    return [end_week - timedelta(weeks=i) for i in reversed(range(weeks_back))]


def to_week_start(series: pd.Series) -> pd.Series:
    dates = pd.to_datetime(series, errors="coerce")
    return dates.dt.to_period("W-MON").apply(lambda p: p.start_time.date() if pd.notna(p) else pd.NaT)


def weekly_coverage(weeks_back: int, only_active: bool) -> pd.DataFrame:
    registry = sql_df("SELECT retailer, sku_item, location, url FROM sku_registry" + (" WHERE active = 1" if only_active else ""))
    registry_count = len(registry)
    if registry_count == 0:
        return pd.DataFrame()
    key_cols = ["retailer", "sku_item", "location", "url"]
    week_list = week_starts(weeks_back)
    start_week = week_list[0]

    app = sql_df("SELECT retailer, sku_item, location, url, snapshot_date FROM app_counts_snapshot")
    app = app.merge(registry[key_cols], on=key_cols, how="inner")
    app["week_start"] = to_week_start(app["snapshot_date"])
    app = app[app["week_start"] >= start_week]
    app = app.drop_duplicates(key_cols + ["week_start"])
    app_counts = app.groupby("week_start").size()

    web = sql_df(
        "SELECT retailer, sku_item, location, url, fetched_at FROM website_counts_snapshot WHERE status = 'success'"
    )
    web = web.merge(registry[key_cols], on=key_cols, how="inner")
    web["week_start"] = to_week_start(web["fetched_at"])
    web = web[web["week_start"] >= start_week]
    web = web.drop_duplicates(key_cols + ["week_start"])
    web_counts = web.groupby("week_start").size()

    out = pd.DataFrame({"week_start": week_list})
    out["app_count"] = out["week_start"].map(app_counts).fillna(0).astype(int)
    out["web_count"] = out["week_start"].map(web_counts).fillna(0).astype(int)
    out["registry_count"] = registry_count
    out["app_coverage_pct"] = out["app_count"] / registry_count
    out["web_coverage_pct"] = out["web_count"] / registry_count
    return out


def missing_week_counts(weeks_back: int, only_active: bool) -> pd.DataFrame:
    registry = sql_df("SELECT retailer, sku_item, location, url FROM sku_registry" + (" WHERE active = 1" if only_active else ""))
    if registry.empty:
        return registry
    key_cols = ["retailer", "sku_item", "location", "url"]
    week_list = week_starts(weeks_back)
    start_week = week_list[0]

    app = sql_df("SELECT retailer, sku_item, location, url, snapshot_date FROM app_counts_snapshot")
    app["week_start"] = to_week_start(app["snapshot_date"])
    app = app[app["week_start"] >= start_week]
    app = app.drop_duplicates(key_cols + ["week_start"])
    app_counts = app.groupby(key_cols)["week_start"].nunique().reset_index()
    app_counts = app_counts.rename(columns={"week_start": "app_weeks_present"})

    web = sql_df(
        "SELECT retailer, sku_item, location, url, fetched_at FROM website_counts_snapshot WHERE status = 'success'"
    )
    web["week_start"] = to_week_start(web["fetched_at"])
    web = web[web["week_start"] >= start_week]
    web = web.drop_duplicates(key_cols + ["week_start"])
    web_counts = web.groupby(key_cols)["week_start"].nunique().reset_index()
    web_counts = web_counts.rename(columns={"week_start": "web_weeks_present"})

    df = registry.merge(app_counts, on=key_cols, how="left").merge(web_counts, on=key_cols, how="left")
    df["app_weeks_present"] = df["app_weeks_present"].fillna(0).astype(int)
    df["web_weeks_present"] = df["web_weeks_present"].fillna(0).astype(int)
    df["missing_app_weeks"] = (weeks_back - df["app_weeks_present"]).clip(lower=0)
    df["missing_web_weeks"] = (weeks_back - df["web_weeks_present"]).clip(lower=0)
    return df


# ----------------------------
# Streamlit UI
# ----------------------------
st.set_page_config(page_title=APP_TITLE, layout="wide")
init_db()

st.title(APP_TITLE)
st.caption("Internal SKU coverage and review balance tracking.")

with st.sidebar:
    st.header("Navigation")
    page = st.radio(
        "Go to",
        [
            "Home / Dashboard",
            "Registry",
            "Upload App Counts (Mongo)",
            "Upload Website Counts",
            "Variants",
            "Mismatch Triage",
            "Coverage & Freshness",
            "Admin",
        ],
    )
    st.divider()
    only_active = st.checkbox("Only active registry items", value=True)
    stale_days = st.number_input(
        "Stale if last update over (days)", min_value=1, max_value=90, value=DEFAULT_STALE_DAYS
    )
    weeks_back = st.number_input(
        "Weeks back (coverage)", min_value=1, max_value=52, value=DEFAULT_WEEKS_BACK
    )


# ----------------------------
# Home / Dashboard
# ----------------------------
if page == "Home / Dashboard":
    mismatch = build_mismatch_view(only_active=only_active, stale_days=int(stale_days))

    registry_count = int(
        sql_df("SELECT COUNT(*) AS n FROM sku_registry" + (" WHERE active=1" if only_active else "")).iloc[0][
            "n"
        ]
    )
    app_latest_count = len(latest_app_snapshot())
    web_latest_count = len(latest_web_snapshot())
    mismatch_count = int((mismatch.get("status") == "MISMATCH").sum()) if not mismatch.empty else 0
    missing_app_count = int((mismatch.get("status") == "MISSING_APP").sum()) if not mismatch.empty else 0
    missing_web_count = int((mismatch.get("status") == "MISSING_WEBSITE").sum()) if not mismatch.empty else 0
    stale_app_count = int(mismatch.get("stale_app", pd.Series(dtype=bool)).sum()) if not mismatch.empty else 0
    stale_web_count = int(mismatch.get("stale_web", pd.Series(dtype=bool)).sum()) if not mismatch.empty else 0

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Registry rows", registry_count)
    col2.metric("Latest app snapshot rows", app_latest_count)
    col3.metric("Latest website snapshot rows", web_latest_count)
    col4.metric("Mismatches", mismatch_count)

    col5, col6, col7, col8 = st.columns(4)
    col5.metric("Missing app", missing_app_count)
    col6.metric("Missing website", missing_web_count)
    col7.metric("Stale app", stale_app_count)
    col8.metric("Stale website", stale_web_count)

    if mismatch.empty:
        st.info("No registry data yet. Upload a registry CSV to begin.")
    else:
        st.subheader("Status breakdown")
        status_counts = mismatch["status"].value_counts().reset_index()
        status_counts.columns = ["status", "count"]
        st.dataframe(status_counts, use_container_width=True)

        st.subheader("Status chart")
        chart1 = mismatch["status"].value_counts().reset_index()
        chart1.columns = ["status", "count"]
        st.bar_chart(chart1.set_index("status"))

        st.subheader("Retailers with highest non-OK counts")
        by_retailer = mismatch.groupby("retailer")["status"].apply(lambda s: (s != "OK").sum()).reset_index()
        by_retailer.columns = ["retailer", "non_ok_count"]
        st.bar_chart(by_retailer.set_index("retailer"))

        st.subheader("Retailers with highest staleness")
        stale_by_retailer = mismatch.groupby("retailer")["stale_any"].sum().reset_index()
        stale_by_retailer.columns = ["retailer", "stale_count"]
        st.bar_chart(stale_by_retailer.set_index("retailer"))

        st.subheader("Quick peek: latest issues")
        st.dataframe(
            mismatch[
                mismatch["status"].isin(
                    ["MISMATCH", "MISSING_APP", "MISSING_WEBSITE", "VARIANT_RULE_MISSING"]
                )
            ][
                [
                    "retailer",
                    "sku_item",
                    "location",
                    "url",
                    "variant_group_id",
                    "status",
                    "app_reviews_2025",
                    "website_reviews_2025",
                    "expected_app_reviews_2025",
                    "diff_expected",
                    "app_last_sync",
                    "web_last_fetch",
                    "stale_any",
                    "variant_rule_note",
                ]
            ].sort_values(["status", "retailer", "sku_item"]),
            use_container_width=True,
            height=420,
        )


# ----------------------------
# Registry
# ----------------------------
elif page == "Registry":
    st.subheader("SKU Registry (system of record)")

    st.markdown("### Add one row (manual)")
    with st.form("add_row"):
        c1, c2, c3, c4 = st.columns(4)
        retailer = c1.text_input("Retailer", value="Amazon")
        sku_item = c2.text_input("SKU Item", value="BN000")
        location = c3.text_input("Location", value="US")
        url = c4.text_input("URL", value="https://example.com/product/BN000")

        c5, c6 = st.columns(2)
        active = c5.selectbox("Active", [1, 0], index=0)
        variant_group_id = c6.text_input("Variant Group ID (optional)", value="")

        submitted = st.form_submit_button("Upsert into registry")
        if submitted:
            df = pd.DataFrame(
                [
                    {
                        "retailer": retailer,
                        "sku_item": sku_item,
                        "location": location,
                        "url": url,
                        "active": active,
                        "variant_group_id": variant_group_id.strip() or None,
                    }
                ]
            )
            upsert_registry(df)

    st.markdown("### Bulk upload registry CSV")
    st.info(
        "Required columns: retailer, sku_item, location, url (url may be blank). "
        "Optional: active, variant_group_id"
    )
    reg_file = st.file_uploader("Upload registry CSV", type=["csv"], key="reg_csv")
    if reg_file is not None:
        df = pd.read_csv(reg_file)
        df = normalize_cols(df)
        if required_cols(df, ["retailer", "sku_item", "location", "url"]):
            st.dataframe(df.head(20), use_container_width=True)
            if st.button("Import/Upsert registry"):
                upsert_registry(df)

    st.markdown("### Current registry")
    reg = sql_df(
        "SELECT retailer, sku_item, location, url, active, variant_group_id, updated_at FROM sku_registry ORDER BY updated_at DESC"
    )
    st.dataframe(reg, use_container_width=True, height=520)
    if not reg.empty:
        st.download_button("Download registry CSV", reg.to_csv(index=False), "sku_registry.csv")


# ----------------------------
# Upload App Counts
# ----------------------------
elif page == "Upload App Counts (Mongo)":
    st.subheader("Upload app counts snapshot (bank balance)")

    st.info(
        "CSV required columns: retailer, sku_item, location, url (url may be blank), app_reviews_2025\n"
        "Optional: app_total_reviews, app_rating"
    )

    snapshot_date = st.date_input("Snapshot date", value=date.today())
    source = st.selectbox("Source", ["csv_upload", "mongo_sync"], index=0)

    f = st.file_uploader("Upload app counts CSV", type=["csv"], key="app_csv")
    if f is not None:
        df = pd.read_csv(f)
        df = normalize_cols(df)
        prepared = prepare_app_snapshot_df(df)
        if prepared is not None:
            st.dataframe(prepared.head(30), use_container_width=True)
            if st.button("Insert app snapshot"):
                insert_app_snapshot(prepared, snapshot_date=snapshot_date.isoformat(), source=source)

    st.markdown("### Latest app snapshot rows")
    st.dataframe(latest_app_snapshot().sort_values("synced_at", ascending=False), use_container_width=True, height=520)


# ----------------------------
# Upload Website Counts
# ----------------------------
elif page == "Upload Website Counts":
    st.subheader("Upload website counts snapshot (deposits)")

    st.info(
        "CSV required columns: retailer, sku_item, location, url (url may be blank), website_reviews_2025\n"
        "Optional: website_total_reviews, website_rating, status, error"
    )

    method = st.selectbox("Method", ["manual_csv", "script", "dom", "api"], index=0)

    f = st.file_uploader("Upload website counts CSV", type=["csv"], key="web_csv")
    if f is not None:
        df = pd.read_csv(f)
        df = normalize_cols(df)
        prepared = prepare_website_snapshot_df(df)
        if prepared is not None:
            st.dataframe(prepared.head(30), use_container_width=True)
            if st.button("Insert website snapshot"):
                insert_website_snapshot(prepared, method=method)

    st.markdown("### Latest website snapshot rows")
    st.dataframe(latest_web_snapshot().sort_values("fetched_at", ascending=False), use_container_width=True, height=520)


# ----------------------------
# Variants
# ----------------------------
elif page == "Variants":
    st.subheader("Variant groups (dedup and allocation rules)")

    st.markdown("### Create or update variant group")
    with st.form("variant_form"):
        c1, c2, c3 = st.columns(3)
        variant_group_id = c1.text_input("variant_group_id", value="VG-TEST")
        group_name = c2.text_input("group_name", value="Example Variant Group")
        allocation_mode = c3.selectbox("allocation_mode", ["all_to_primary", "manual_split", "equal_split"], index=0)

        primary_sku_item = st.text_input("primary_sku_item (only for all_to_primary)", value="BN125")
        manual_split = st.text_area(
            "manual_split_json (only for manual_split) - example: {\"BN125\": 30, \"BN124\": 26}",
            value="",
        )

        submitted = st.form_submit_button("Save variant group")
        if submitted:
            manual_split_json = None
            if allocation_mode == "manual_split":
                try:
                    obj = json.loads(manual_split.strip() or "{}")
                    manual_split_json = json.dumps(obj)
                except json.JSONDecodeError as exc:
                    st.error(f"Invalid JSON for manual_split_json: {exc}")
                    manual_split_json = None

            if allocation_mode != "all_to_primary":
                primary_sku_item_val = None
            else:
                primary_sku_item_val = primary_sku_item.strip() or None

            upsert_variant_group(
                variant_group_id=variant_group_id.strip(),
                group_name=group_name.strip(),
                allocation_mode=allocation_mode,
                primary_sku_item=primary_sku_item_val,
                manual_split_json=manual_split_json,
            )
            st.success("Saved variant group.")

    st.markdown("### Current variant groups")
    vg = sql_df("SELECT * FROM variant_groups ORDER BY updated_at DESC")
    st.dataframe(vg, use_container_width=True, height=360)

    st.markdown("### Registry items with variants")
    reg = sql_df(
        "SELECT retailer, sku_item, location, url, variant_group_id, active FROM sku_registry WHERE variant_group_id IS NOT NULL ORDER BY updated_at DESC"
    )
    st.dataframe(reg, use_container_width=True, height=360)


# ----------------------------
# Mismatch Triage
# ----------------------------
elif page == "Mismatch Triage":
    st.subheader("Mismatch triage (website deposits vs app balance)")

    mismatch = build_mismatch_view(only_active=only_active, stale_days=int(stale_days))

    if mismatch.empty:
        st.info("No data available. Upload registry and snapshots first.")
    else:
        c1, c2, c3, c4, c5 = st.columns(5)
        retailer_filter = c1.multiselect("Retailer", sorted(mismatch["retailer"].dropna().unique().tolist()))
        location_filter = c2.multiselect("Location", sorted(mismatch["location"].dropna().unique().tolist()))
        status_filter = c3.multiselect(
            "Status",
            sorted(mismatch["status"].dropna().unique().tolist()),
            default=["MISMATCH", "MISSING_APP", "MISSING_WEBSITE", "VARIANT_RULE_MISSING"],
        )
        variant_filter = c4.selectbox("Variant filter", ["All", "Only variants", "Only non-variants"], index=0)
        sku_search = c5.text_input("SKU contains", value="")

        c6, c7 = st.columns(2)
        stale_only = c6.checkbox("Only stale rows", value=False)
        stale_type = c7.selectbox("Stale type", ["Any", "App", "Website"], index=0)

        df = mismatch.copy()
        if retailer_filter:
            df = df[df["retailer"].isin(retailer_filter)]
        if location_filter:
            df = df[df["location"].isin(location_filter)]
        if status_filter:
            df = df[df["status"].isin(status_filter)]
        if variant_filter == "Only variants":
            df = df[df["variant_group_id"].notna()]
        elif variant_filter == "Only non-variants":
            df = df[df["variant_group_id"].isna()]
        if sku_search.strip():
            df = df[df["sku_item"].str.contains(sku_search.strip(), case=False, na=False)]
        if stale_only:
            if stale_type == "App":
                df = df[df["stale_app"]]
            elif stale_type == "Website":
                df = df[df["stale_web"]]
            else:
                df = df[df["stale_any"]]

        df = df.sort_values(["status", "retailer", "sku_item"])

        st.dataframe(
            df[
                [
                    "retailer",
                    "sku_item",
                    "location",
                    "url",
                    "variant_group_id",
                    "status",
                    "app_reviews_2025",
                    "website_reviews_2025",
                    "expected_app_reviews_2025",
                    "diff_expected",
                    "app_last_sync",
                    "web_last_fetch",
                    "app_days_since",
                    "web_days_since",
                    "stale_app",
                    "stale_web",
                    "variant_rule_note",
                ]
            ],
            use_container_width=True,
            height=560,
        )
        st.download_button("Download triage CSV", df.to_csv(index=False), "sku_bank_mismatch.csv")


# ----------------------------
# Coverage & Freshness
# ----------------------------
elif page == "Coverage & Freshness":
    st.subheader("Coverage and freshness tracking")

    coverage = weekly_coverage(int(weeks_back), only_active=only_active)
    if coverage.empty:
        st.info("No data available for coverage.")
    else:
        st.markdown("### Weekly coverage (last weeks)")
        st.dataframe(coverage, use_container_width=True)
        chart = coverage.set_index("week_start")[["app_coverage_pct", "web_coverage_pct"]]
        st.line_chart(chart)

    st.markdown("### Missing weeks by SKU")
    missing = missing_week_counts(int(weeks_back), only_active=only_active)
    if missing.empty:
        st.info("No registry rows found.")
    else:
        missing_sorted = missing.sort_values(["missing_app_weeks", "missing_web_weeks"], ascending=False)
        st.dataframe(
            missing_sorted[
                [
                    "retailer",
                    "sku_item",
                    "location",
                    "url",
                    "missing_app_weeks",
                    "missing_web_weeks",
                ]
            ],
            use_container_width=True,
            height=420,
        )


# ----------------------------
# Admin
# ----------------------------
elif page == "Admin":
    st.subheader("Admin and utilities")
    st.warning("This section is for testing. Be careful with delete/reset.")
    c1, c2, c3 = st.columns(3)

    with c1:
        if st.button("Seed sample data (demo)"):
            seed_sample_data()
            st.success("Seeded sample data.")

    with c2:
        if st.button("Wipe snapshots only"):
            sql_exec("DELETE FROM app_counts_snapshot;")
            sql_exec("DELETE FROM website_counts_snapshot;")
            st.success("Deleted snapshot tables (registry kept).")

    with c3:
        if st.button("Full reset (wipe everything)"):
            sql_exec("DELETE FROM website_counts_snapshot;")
            sql_exec("DELETE FROM app_counts_snapshot;")
            sql_exec("DELETE FROM sku_registry;")
            sql_exec("DELETE FROM variant_groups;")
            sql_exec("DELETE FROM ingestion_jobs;")
            st.success("Everything wiped (tables still exist).")

    st.markdown("### Row counts")
    counts = pd.DataFrame(
        [
            {"table": "sku_registry", "rows": int(sql_df("SELECT COUNT(*) AS n FROM sku_registry").iloc[0]["n"])},
            {
                "table": "variant_groups",
                "rows": int(sql_df("SELECT COUNT(*) AS n FROM variant_groups").iloc[0]["n"]),
            },
            {
                "table": "app_counts_snapshot",
                "rows": int(sql_df("SELECT COUNT(*) AS n FROM app_counts_snapshot").iloc[0]["n"]),
            },
            {
                "table": "website_counts_snapshot",
                "rows": int(sql_df("SELECT COUNT(*) AS n FROM website_counts_snapshot").iloc[0]["n"]),
            },
            {
                "table": "ingestion_jobs",
                "rows": int(sql_df("SELECT COUNT(*) AS n FROM ingestion_jobs").iloc[0]["n"]),
            },
        ]
    )
    st.dataframe(counts, use_container_width=True)

    st.markdown("### Ingestion jobs")
    jobs = sql_df("SELECT * FROM ingestion_jobs ORDER BY started_at DESC LIMIT 200")
    st.dataframe(jobs, use_container_width=True, height=360)
