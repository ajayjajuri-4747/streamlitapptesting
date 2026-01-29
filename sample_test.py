import streamlit as st
import pandas as pd
import sqlite3
import json
from datetime import datetime, date
from typing import Optional

APP_TITLE = "SKU BANK 🏦"

DB_PATH = "sku_bank.db"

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

    # Registry table: System of Record
    cur.execute("""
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
    """)

    # Variant groups table
    cur.execute("""
    CREATE TABLE IF NOT EXISTS variant_groups (
        variant_group_id TEXT PRIMARY KEY,
        group_name TEXT NOT NULL,
        allocation_mode TEXT NOT NULL, -- all_to_primary | manual_split | equal_split
        primary_sku_item TEXT,         -- used for all_to_primary
        manual_split_json TEXT,        -- used for manual_split: {"SKU1":30,"SKU2":26}
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """)

    # App counts snapshot (Mongo/app "bank balance")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS app_counts_snapshot (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        retailer TEXT NOT NULL,
        sku_item TEXT NOT NULL,
        location TEXT NOT NULL,
        url TEXT NOT NULL,
        snapshot_date TEXT NOT NULL,           -- e.g., 2026-01-29
        app_reviews_2025 INTEGER,              -- bank money for 2025+
        app_total_reviews INTEGER,             -- optional
        app_rating REAL,                       -- optional
        source TEXT NOT NULL,                  -- mongo_sync | csv_upload
        synced_at TEXT NOT NULL
    );
    """)

    # Website counts snapshot (actual deposits)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS website_counts_snapshot (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        retailer TEXT NOT NULL,
        sku_item TEXT NOT NULL,
        location TEXT NOT NULL,
        url TEXT NOT NULL,
        fetched_at TEXT NOT NULL,              -- datetime
        website_reviews_2025 INTEGER,          -- deposits for 2025+
        website_total_reviews INTEGER,         -- optional
        website_rating REAL,                   -- optional
        method TEXT NOT NULL,                  -- dom | api | manual_csv | script
        status TEXT NOT NULL,                  -- success | failed
        error TEXT
    );
    """)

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
    df.columns = [c.strip() for c in df.columns]
    return df

def required_cols(df: pd.DataFrame, cols: list) -> bool:
    missing = [c for c in cols if c not in df.columns]
    if missing:
        st.error(f"Missing required columns: {missing}")
        return False
    return True

def upsert_registry(df: pd.DataFrame):
    # expected columns: retailer, sku_item, location, url, active(optional), variant_group_id(optional)
    df = df.copy()

    if "active" not in df.columns:
        df["active"] = 1
    if "variant_group_id" not in df.columns:
        df["variant_group_id"] = None

    df["created_at"] = now_iso()
    df["updated_at"] = now_iso()

    # insert rows; ignore duplicates
    rows = []
    for _, r in df.iterrows():
        rows.append((
            str(r["retailer"]).strip(),
            str(r["sku_item"]).strip(),
            str(r["location"]).strip(),
            str(r["url"]).strip(),
            int(r["active"]) if pd.notna(r["active"]) else 1,
            (str(r["variant_group_id"]).strip() if pd.notna(r["variant_group_id"]) and str(r["variant_group_id"]).strip() != "" else None),
            r["created_at"],
            r["updated_at"]
        ))

    conn = get_conn()
    cur = conn.cursor()
    inserted = 0
    for row in rows:
        try:
            cur.execute("""
                INSERT INTO sku_registry
                (retailer, sku_item, location, url, active, variant_group_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, row)
            inserted += 1
        except sqlite3.IntegrityError:
            # duplicate composite key -> update active/variant_group_id maybe
            cur.execute("""
                UPDATE sku_registry
                SET active = ?,
                    variant_group_id = ?,
                    updated_at = ?
                WHERE retailer = ? AND sku_item = ? AND location = ? AND url = ?
            """, (row[4], row[5], now_iso(), row[0], row[1], row[2], row[3]))
    conn.commit()
    conn.close()
    st.success(f"Registry updated. Inserted {inserted} new rows; updated duplicates if any.")

def insert_app_snapshot(df: pd.DataFrame, snapshot_date: str, source: str):
    # required: retailer, sku_item, location, url, app_reviews_2025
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
        rows.append((
            str(r["retailer"]).strip(),
            str(r["sku_item"]).strip(),
            str(r["location"]).strip(),
            str(r["url"]).strip(),
            str(r["snapshot_date"]),
            int(r["app_reviews_2025"]) if pd.notna(r["app_reviews_2025"]) else None,
            int(r["app_total_reviews"]) if pd.notna(r["app_total_reviews"]) else None,
            float(r["app_rating"]) if pd.notna(r["app_rating"]) else None,
            str(r["source"]),
            str(r["synced_at"])
        ))

    sql_many("""
        INSERT INTO app_counts_snapshot
        (retailer, sku_item, location, url, snapshot_date, app_reviews_2025, app_total_reviews, app_rating, source, synced_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, rows)
    st.success(f"Inserted {len(rows)} rows into App counts snapshot ({snapshot_date}).")

def insert_website_snapshot(df: pd.DataFrame, method: str):
    # required: retailer, sku_item, location, url, website_reviews_2025
    df = df.copy()
    df["fetched_at"] = now_iso()
    df["method"] = method
    df["status"] = df.get("status", "success")
    if "error" not in df.columns:
        df["error"] = None

    if "website_total_reviews" not in df.columns:
        df["website_total_reviews"] = None
    if "website_rating" not in df.columns:
        df["website_rating"] = None

    rows = []
    for _, r in df.iterrows():
        rows.append((
            str(r["retailer"]).strip(),
            str(r["sku_item"]).strip(),
            str(r["location"]).strip(),
            str(r["url"]).strip(),
            str(r["fetched_at"]),
            int(r["website_reviews_2025"]) if pd.notna(r["website_reviews_2025"]) else None,
            int(r["website_total_reviews"]) if pd.notna(r["website_total_reviews"]) else None,
            float(r["website_rating"]) if pd.notna(r["website_rating"]) else None,
            str(r["method"]),
            str(r["status"]),
            (str(r["error"]) if pd.notna(r["error"]) else None)
        ))

    sql_many("""
        INSERT INTO website_counts_snapshot
        (retailer, sku_item, location, url, fetched_at, website_reviews_2025, website_total_reviews, website_rating, method, status, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, rows)
    st.success(f"Inserted {len(rows)} rows into Website counts snapshot (method={method}).")

def upsert_variant_group(variant_group_id: str, group_name: str, allocation_mode: str,
                        primary_sku_item: Optional[str], manual_split_json: Optional[str]):
    exists = sql_df("SELECT variant_group_id FROM variant_groups WHERE variant_group_id = ?", (variant_group_id,))
    ts = now_iso()
    if exists.empty:
        sql_exec("""
            INSERT INTO variant_groups
            (variant_group_id, group_name, allocation_mode, primary_sku_item, manual_split_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (variant_group_id, group_name, allocation_mode, primary_sku_item, manual_split_json, ts, ts))
    else:
        sql_exec("""
            UPDATE variant_groups
            SET group_name = ?, allocation_mode = ?, primary_sku_item = ?, manual_split_json = ?, updated_at = ?
            WHERE variant_group_id = ?
        """, (group_name, allocation_mode, primary_sku_item, manual_split_json, ts, variant_group_id))

def seed_sample_data():
    # A small test dataset: some OK, some mismatch, some missing
    registry = pd.DataFrame([
        {"retailer":"Amazon", "sku_item":"BN125", "location":"US", "url":"https://amazon.com/dp/BN125", "variant_group_id":"VG-1"},
        {"retailer":"Amazon", "sku_item":"BN124", "location":"US", "url":"https://amazon.com/dp/BN124", "variant_group_id":"VG-1"},
        {"retailer":"BestBuy", "sku_item":"BN777", "location":"US", "url":"https://bestbuy.com/site/BN777", "variant_group_id":None},
        {"retailer":"Walmart", "sku_item":"BN999", "location":"CA", "url":"https://walmart.ca/ip/BN999", "variant_group_id":None},
        {"retailer":"Target", "sku_item":"BN333", "location":"US", "url":"https://target.com/p/BN333", "variant_group_id":None},
    ])
    upsert_registry(registry)

    upsert_variant_group(
        variant_group_id="VG-1",
        group_name="BN124/BN125 Color Variant",
        allocation_mode="all_to_primary",
        primary_sku_item="BN125",
        manual_split_json=None
    )

    app_counts = pd.DataFrame([
        {"retailer":"Amazon", "sku_item":"BN125", "location":"US", "url":"https://amazon.com/dp/BN125", "app_reviews_2025":56, "app_total_reviews":220, "app_rating":4.6},
        {"retailer":"Amazon", "sku_item":"BN124", "location":"US", "url":"https://amazon.com/dp/BN124", "app_reviews_2025":0,  "app_total_reviews":220, "app_rating":4.6},
        {"retailer":"BestBuy","sku_item":"BN777", "location":"US", "url":"https://bestbuy.com/site/BN777", "app_reviews_2025":12, "app_total_reviews":50,  "app_rating":4.2},
        {"retailer":"Walmart","sku_item":"BN999", "location":"CA", "url":"https://walmart.ca/ip/BN999",  "app_reviews_2025":5,  "app_total_reviews":18,  "app_rating":4.1},
        # Target BN333 missing in app snapshot on purpose
    ])
    insert_app_snapshot(app_counts, snapshot_date=today_iso(), source="csv_upload")

    web_counts = pd.DataFrame([
        {"retailer":"Amazon", "sku_item":"BN125", "location":"US", "url":"https://amazon.com/dp/BN125", "website_reviews_2025":56, "website_total_reviews":220, "website_rating":4.6},
        {"retailer":"Amazon", "sku_item":"BN124", "location":"US", "url":"https://amazon.com/dp/BN124", "website_reviews_2025":56, "website_total_reviews":220, "website_rating":4.6},  # shows shared pool on site
        {"retailer":"BestBuy","sku_item":"BN777", "location":"US", "url":"https://bestbuy.com/site/BN777", "website_reviews_2025":14, "website_total_reviews":52,  "website_rating":4.3},  # mismatch
        {"retailer":"Target","sku_item":"BN333", "location":"US", "url":"https://target.com/p/BN333",     "website_reviews_2025":9,  "website_total_reviews":30,  "website_rating":4.4},  # missing app
        # Walmart BN999 missing in web snapshot on purpose
    ])
    insert_website_snapshot(web_counts, method="manual_csv")

def latest_app_snapshot() -> pd.DataFrame:
    # Get latest by snapshot_date then synced_at per key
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

def build_mismatch_view(only_active: bool = True) -> pd.DataFrame:
    registry = sql_df("SELECT * FROM sku_registry" + (" WHERE active = 1" if only_active else ""))
    app_latest = latest_app_snapshot()
    web_latest = latest_web_snapshot()

    key_cols = ["retailer", "sku_item", "location", "url"]

    merged = registry.merge(
        app_latest[key_cols + ["snapshot_date", "app_reviews_2025", "app_total_reviews", "app_rating", "source", "synced_at"]],
        on=key_cols, how="left"
    ).merge(
        web_latest[key_cols + ["fetched_at", "website_reviews_2025", "website_total_reviews", "website_rating", "method"]],
        on=key_cols, how="left"
    )

    merged["diff_2025"] = merged["website_reviews_2025"] - merged["app_reviews_2025"]

    def status_row(r):
        a = r["app_reviews_2025"]
        w = r["website_reviews_2025"]
        if pd.isna(a) and pd.isna(w):
            return "NO_DATA_BOTH"
        if pd.isna(a) and pd.notna(w):
            return "MISSING_APP"
        if pd.notna(a) and pd.isna(w):
            return "MISSING_WEBSITE"
        if int(a) == int(w):
            return "OK"
        return "MISMATCH"

    merged["status"] = merged.apply(status_row, axis=1)

    # staleness flags
    merged["app_last_sync"] = merged["synced_at"]
    merged["web_last_fetch"] = merged["fetched_at"]

    return merged

def apply_variant_allocation(mismatch_df: pd.DataFrame) -> pd.DataFrame:
    """
    Optional helper: adjusts 'expected app count' under variant rules.
    For this MVP, we mainly expose variant group + rules; you can later
    apply these rules to comparisons more strictly.
    """
    vg = sql_df("SELECT * FROM variant_groups")
    if vg.empty:
        mismatch_df["variant_rule_note"] = ""
        return mismatch_df

    df = mismatch_df.copy()
    df = df.merge(vg, on="variant_group_id", how="left")

    notes = []
    for _, r in df.iterrows():
        if pd.isna(r.get("variant_group_id")):
            notes.append("")
            continue
        mode = r.get("allocation_mode")
        if mode == "all_to_primary":
            notes.append(f"Variant(all_to_primary): primary={r.get('primary_sku_item')}")
        elif mode == "manual_split":
            notes.append("Variant(manual_split): see split json")
        elif mode == "equal_split":
            notes.append("Variant(equal_split)")
        else:
            notes.append("Variant(unknown_mode)")
    df["variant_rule_note"] = notes
    return df

# ----------------------------
# Streamlit UI
# ----------------------------
st.set_page_config(page_title=APP_TITLE, layout="wide")
init_db()

st.title(APP_TITLE)
st.caption("MVP test app: registry + snapshots + mismatch detection + variants + dashboard (SQLite backend).")

with st.sidebar:
    st.header("Navigation")
    page = st.radio(
        "Go to",
        ["Home / Dashboard", "Registry", "Upload App Counts (Mongo)", "Upload Website Counts", "Variants", "Mismatch Triage", "Admin"]
    )
    st.divider()
    only_active = st.checkbox("Only active registry items", value=True)

# ----------------------------
# Home / Dashboard
# ----------------------------
if page == "Home / Dashboard":
    mismatch = build_mismatch_view(only_active=only_active)
    mismatch = apply_variant_allocation(mismatch)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Registry rows", int(sql_df("SELECT COUNT(*) AS n FROM sku_registry" + (" WHERE active=1" if only_active else "")).iloc[0]["n"]))
    col2.metric("Latest App snapshot rows", len(latest_app_snapshot()))
    col3.metric("Latest Website snapshot rows", len(latest_web_snapshot()))
    col4.metric("Mismatches", int((mismatch["status"] == "MISMATCH").sum()))

    st.subheader("Status breakdown")
    status_counts = mismatch["status"].value_counts().reset_index()
    status_counts.columns = ["status", "count"]
    st.dataframe(status_counts, use_container_width=True)

    st.subheader("Charts")
    # Simple charts (Streamlit auto colors)
    chart1 = mismatch["status"].value_counts().reset_index()
    chart1.columns = ["status", "count"]
    st.bar_chart(chart1.set_index("status"))

    by_retailer = mismatch.groupby("retailer")["status"].apply(lambda s: (s != "OK").sum()).reset_index()
    by_retailer.columns = ["retailer", "non_ok_count"]
    st.bar_chart(by_retailer.set_index("retailer"))

    st.subheader("Quick peek: latest mismatches")
    st.dataframe(
        mismatch[mismatch["status"].isin(["MISMATCH", "MISSING_APP", "MISSING_WEBSITE"])][
            ["retailer","sku_item","location","url","variant_group_id","status","app_reviews_2025","website_reviews_2025","diff_2025","app_last_sync","web_last_fetch","variant_rule_note"]
        ].sort_values(["status","retailer","sku_item"]),
        use_container_width=True,
        height=420
    )

# ----------------------------
# Registry
# ----------------------------
elif page == "Registry":
    st.subheader("SKU Registry (System of Record)")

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

        submitted = st.form_submit_button("Upsert into Registry")
        if submitted:
            df = pd.DataFrame([{
                "retailer": retailer, "sku_item": sku_item, "location": location, "url": url,
                "active": active,
                "variant_group_id": variant_group_id.strip() or None
            }])
            upsert_registry(df)

    st.markdown("### Bulk upload registry CSV")
    st.info("CSV columns required: retailer, sku_item, location, url. Optional: active, variant_group_id")
    reg_file = st.file_uploader("Upload Registry CSV", type=["csv"], key="reg_csv")
    if reg_file is not None:
        df = pd.read_csv(reg_file)
        df = normalize_cols(df)
        if required_cols(df, ["retailer","sku_item","location","url"]):
            st.dataframe(df.head(20), use_container_width=True)
            if st.button("Import/Upsert Registry"):
                upsert_registry(df)

    st.markdown("### Current Registry")
    reg = sql_df("SELECT retailer, sku_item, location, url, active, variant_group_id, updated_at FROM sku_registry ORDER BY updated_at DESC")
    st.dataframe(reg, use_container_width=True, height=520)

# ----------------------------
# Upload App Counts
# ----------------------------
elif page == "Upload App Counts (Mongo)":
    st.subheader("Upload App/Mongo counts snapshot (Bank balance)")

    st.info(
        "CSV required columns: retailer, sku_item, location, url, app_reviews_2025\n"
        "Optional: app_total_reviews, app_rating"
    )

    snapshot_date = st.date_input("Snapshot date", value=date.today())
    source = st.selectbox("Source", ["csv_upload", "mongo_sync"], index=0)

    f = st.file_uploader("Upload App Counts CSV", type=["csv"], key="app_csv")
    if f is not None:
        df = pd.read_csv(f)
        df = normalize_cols(df)
        if required_cols(df, ["retailer","sku_item","location","url","app_reviews_2025"]):
            st.dataframe(df.head(30), use_container_width=True)
            if st.button("Insert App Snapshot"):
                insert_app_snapshot(df, snapshot_date=snapshot_date.isoformat(), source=source)

    st.markdown("### Latest app snapshot rows")
    st.dataframe(latest_app_snapshot().sort_values("synced_at", ascending=False), use_container_width=True, height=520)

# ----------------------------
# Upload Website Counts
# ----------------------------
elif page == "Upload Website Counts":
    st.subheader("Upload Website counts snapshot (Deposits)")

    st.info(
        "CSV required columns: retailer, sku_item, location, url, website_reviews_2025\n"
        "Optional: website_total_reviews, website_rating, status, error"
    )

    method = st.selectbox("Method", ["manual_csv", "script", "dom", "api"], index=0)

    f = st.file_uploader("Upload Website Counts CSV", type=["csv"], key="web_csv")
    if f is not None:
        df = pd.read_csv(f)
        df = normalize_cols(df)
        if required_cols(df, ["retailer","sku_item","location","url","website_reviews_2025"]):
            st.dataframe(df.head(30), use_container_width=True)
            if st.button("Insert Website Snapshot"):
                insert_website_snapshot(df, method=method)

    st.markdown("### Latest website snapshot rows")
    st.dataframe(latest_web_snapshot().sort_values("fetched_at", ascending=False), use_container_width=True, height=520)

# ----------------------------
# Variants
# ----------------------------
elif page == "Variants":
    st.subheader("Variant Groups (Dedup / Allocation rules)")

    st.markdown("### Create/Update Variant Group")
    with st.form("variant_form"):
        c1, c2, c3 = st.columns(3)
        variant_group_id = c1.text_input("variant_group_id", value="VG-TEST")
        group_name = c2.text_input("group_name", value="Example Variant Group")
        allocation_mode = c3.selectbox("allocation_mode", ["all_to_primary", "manual_split", "equal_split"], index=0)

        primary_sku_item = st.text_input("primary_sku_item (only for all_to_primary)", value="BN125")
        manual_split = st.text_area(
            "manual_split_json (only for manual_split) — example: {\"BN125\": 30, \"BN124\": 26}",
            value=""
        )

        submitted = st.form_submit_button("Save Variant Group")
        if submitted:
            manual_split_json = None
            if allocation_mode == "manual_split":
                try:
                    obj = json.loads(manual_split.strip() or "{}")
                    manual_split_json = json.dumps(obj)
                except Exception as e:
                    st.error(f"Invalid JSON for manual_split_json: {e}")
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
                manual_split_json=manual_split_json
            )
            st.success("Saved variant group.")

    st.markdown("### Current Variant Groups")
    vg = sql_df("SELECT * FROM variant_groups ORDER BY updated_at DESC")
    st.dataframe(vg, use_container_width=True, height=360)

    st.markdown("### Assign variant_group_id to registry items")
    reg = sql_df("SELECT retailer, sku_item, location, url, variant_group_id, active FROM sku_registry ORDER BY updated_at DESC")
    st.dataframe(reg, use_container_width=True, height=360)

    st.caption("Tip: easiest is bulk import registry with variant_group_id set for variant SKUs/links.")

# ----------------------------
# Mismatch Triage
# ----------------------------
elif page == "Mismatch Triage":
    st.subheader("Mismatch Triage (Website deposits vs App bank balance)")

    mismatch = build_mismatch_view(only_active=only_active)
    mismatch = apply_variant_allocation(mismatch)

    # Filters
    c1, c2, c3, c4 = st.columns(4)
    retailer_filter = c1.multiselect("Retailer", sorted(mismatch["retailer"].dropna().unique().tolist()))
    location_filter = c2.multiselect("Location", sorted(mismatch["location"].dropna().unique().tolist()))
    status_filter = c3.multiselect("Status", sorted(mismatch["status"].dropna().unique().tolist()),
                                  default=["MISMATCH", "MISSING_APP", "MISSING_WEBSITE"])
    sku_search = c4.text_input("SKU contains", value="")

    df = mismatch.copy()
    if retailer_filter:
        df = df[df["retailer"].isin(retailer_filter)]
    if location_filter:
        df = df[df["location"].isin(location_filter)]
    if status_filter:
        df = df[df["status"].isin(status_filter)]
    if sku_search.strip():
        df = df[df["sku_item"].str.contains(sku_search.strip(), case=False, na=False)]

    df = df.sort_values(["status","retailer","sku_item"])

    st.dataframe(
        df[[
            "retailer","sku_item","location","url",
            "variant_group_id","status",
            "app_reviews_2025","website_reviews_2025","diff_2025",
            "app_last_sync","web_last_fetch","variant_rule_note"
        ]],
        use_container_width=True,
        height=560
    )

# ----------------------------
# Admin
# ----------------------------
elif page == "Admin":
    st.subheader("Admin / Utilities")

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
        if st.button("FULL RESET (wipe everything)"):
            sql_exec("DELETE FROM website_counts_snapshot;")
            sql_exec("DELETE FROM app_counts_snapshot;")
            sql_exec("DELETE FROM sku_registry;")
            sql_exec("DELETE FROM variant_groups;")
            st.success("Everything wiped (tables still exist).")

    st.markdown("### Row counts")
    counts = pd.DataFrame([
        {"table":"sku_registry", "rows": int(sql_df("SELECT COUNT(*) AS n FROM sku_registry").iloc[0]["n"])},
        {"table":"variant_groups", "rows": int(sql_df("SELECT COUNT(*) AS n FROM variant_groups").iloc[0]["n"])},
        {"table":"app_counts_snapshot", "rows": int(sql_df("SELECT COUNT(*) AS n FROM app_counts_snapshot").iloc[0]["n"])},
        {"table":"website_counts_snapshot", "rows": int(sql_df("SELECT COUNT(*) AS n FROM website_counts_snapshot").iloc[0]["n"])},
    ])
    st.dataframe(counts, use_container_width=True)
