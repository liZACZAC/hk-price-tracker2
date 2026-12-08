import os
import re
import io
import csv
import time
import requests
from datetime import datetime, timezone
from supabase import create_client, Client

# ==================== Supabase 設定 ====================
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://cjkkqzodbhgnfrfnzdue.supabase.co")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY")

if not SUPABASE_SERVICE_KEY:
    raise RuntimeError("缺少環境變數 SUPABASE_SERVICE_KEY，請於 GitHub Secrets 設定！")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json,text/csv,text/plain,*/*",
}

STORE_MAPPING = {
    "wellcome": ["惠康", "wellcome"],
    "parknshop": ["百佳", "parknshop", "pns", "fusion", "taste"],
    "marketplace": ["market place", "marketplace", "3hreesixty", "oliver"],
    "aeon": ["aeon", "永旺", "jusco"],
}


def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = text.lower().strip()
    text = re.sub(r"[（）()【】\[\]\s\-_/.,，。、]+", "", text)
    return text


def extract_core_keywords(product_name: str, brand: str = "") -> list[str]:
    keywords = []
    clean_name = product_name.strip()
    if brand and brand.strip() and brand.strip() not in ["精選", "本地", "新鮮"]:
        keywords.append(brand.strip().lower())

    tokens = re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z]{2,}|\d+(?:g|ml|l|kg|片|包|罐|支|隻|裝|粒)", clean_name.lower())
    for t in tokens:
        if t not in keywords:
            keywords.append(t)
    return keywords


def discover_cc_csv_urls() -> list[str]:
    """透過香港政府資料一線通 (data.gov.hk) API 動態獲取消委會網上價格一覽通最新 CSV 網址"""
    discovered = []
    search_apis = [
        "https://data.gov.hk/tc-data/api/3/action/package_show?id=consumer-council-online-price-watch",
        "https://data.gov.hk/en-data/api/3/action/package_show?id=consumer-council-online-price-watch",
        "https://data.gov.hk/tc-data/api/3/action/package_search?q=online-price-watch",
    ]

    for api_url in search_apis:
        try:
            resp = requests.get(api_url, headers=HEADERS, timeout=20)
            if resp.status_code != 200:
                continue
            payload = resp.json()
            result = payload.get("result", {})

            # 兼容 package_show 與 package_search 結構
            packages = result.get("results", [result]) if isinstance(result, dict) else []
            for pkg in packages:
                for res in pkg.get("resources", []):
                    fmt = str(res.get("format", "")).upper()
                    url = res.get("url", "")
                    if url and ("CSV" in fmt or url.lower().endswith(".csv")):
                        if url not in discovered:
                            discovered.append(url)
            if discovered:
                break
        except Exception as e:
            print(f"查詢 data.gov.hk API 失敗 ({api_url}): {e}")

    # 補充消委會網站常見開放數據路徑作為備援
    fallback_urls = [
        "https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_tc.csv",
        "https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch.csv",
    ]
    for u in fallback_urls:
        if u not in discovered:
            discovered.append(u)

    return discovered


def fetch_consumer_council_data() -> list[dict]:
    urls = discover_cc_csv_urls()
    print(f"共取得 {len(urls)} 個候選數據連結")

    for url in urls:
        try:
            print(f"正在嘗試讀取消委會數據源: {url}")
            resp = requests.get(url, headers=HEADERS, timeout=30)
            print(f"HTTP 狀態碼: {resp.status_code}, 內容大小: {len(resp.content)} bytes")
            if resp.status_code == 200 and len(resp.content) > 500:
                # 確認不是 HTML 錯誤頁面
                preview = resp.content[:200].decode("utf-8", errors="ignore").lower()
                if "<html" in preview or "<!doctype" in preview:
                    print("回傳內容為 HTML 網頁而非 CSV，跳過")
                    continue

                content = resp.content.decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(content))
                rows = list(reader)
                if rows:
                    print(f"成功獲取 {len(rows)} 筆消委會價格紀錄！欄位: {list(rows[0].keys())}")
                    return rows
        except Exception as e:
            print(f"讀取 {url} 失敗: {e}")
    return []


def parse_cc_rows_to_catalog(rows: list[dict]) -> list[dict]:
    catalog = {}

    for row in rows:
        item_code = (
            row.get("商品編號")
            or row.get("Product Code")
            or row.get("Item Code")
            or row.get("code")
            or ""
        ).strip()

        brand = (
            row.get("品牌")
            or row.get("Brand")
            or row.get("brand")
            or ""
        ).strip()

        name = (
            row.get("商品名稱")
            or row.get("Product Name")
            or row.get("Item Name")
            or row.get("name")
            or ""
        ).strip()

        supermarket = (
            row.get("超市")
            or row.get("Supermarket")
            or row.get("Store")
            or row.get("supermarket")
            or ""
        ).strip().lower()

        raw_price = (
            row.get("價格")
            or row.get("Price")
            or row.get("售價")
            or row.get("price")
            or ""
        ).strip()

        if not name or not supermarket or not raw_price:
            continue

        price_match = re.search(r"\d+(?:\.\d+)?", raw_price.replace(",", ""))
        if not price_match:
            continue
        price_val = round(float(price_match.group()), 1)
        if price_val <= 0:
            continue

        target_store = None
        for store_key, aliases in STORE_MAPPING.items():
            if any(alias in supermarket for alias in aliases):
                target_store = store_key
                break

        if not target_store:
            continue

        full_title = f"{brand} {name}".strip() if brand and brand not in name else name
        group_key = item_code if item_code else normalize_text(full_title)

        if group_key not in catalog:
            catalog[group_key] = {
                "title": full_title,
                "norm_title": normalize_text(full_title),
                "prices": {},
            }

        existing = catalog[group_key]["prices"].get(target_store)
        if existing is None or price_val < existing:
            catalog[group_key]["prices"][target_store] = price_val

    return list(catalog.values())


def fetch_pns_live_price(keyword: str) -> float | None:
    """百佳 PNS 公開搜尋 API 實時抓價備援（針對生鮮或消委會未涵蓋商品）"""
    try:
        url = "https://api.pns.hk/api/v2/pnshk/products/search"
        params = {"query": keyword, "pageSize": 3, "lang": "zt", "curr": "HKD"}
        resp = requests.get(url, params=params, headers=HEADERS, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            products = data.get("products", [])
            for p in products:
                price_info = p.get("price", {})
                val = price_info.get("value")
                if val and float(val) > 0:
                    return round(float(val), 1)
    except Exception:
        pass
    return None


def match_product_to_cc(product: dict, cc_catalog: list[dict]) -> dict | None:
    p_name = product.get("name", "")
    p_brand = product.get("brand", "")
    p_norm = normalize_text(f"{p_brand}{p_name}")
    keywords = extract_core_keywords(p_name, p_brand)

    if not keywords:
        return None

    best_match = None
    best_score = 0

    for entry in cc_catalog:
        if len(entry["prices"]) < 1:
            continue

        c_norm = entry["norm_title"]
        if p_norm == c_norm:
            return entry["prices"]

        hits = sum(1 for kw in keywords if kw in c_norm)
        score = hits / len(keywords)

        unit_tokens = [k for k in keywords if re.search(r"\d", k)]
        if unit_tokens and all(u in c_norm for u in unit_tokens):
            score += 0.25

        if score > best_score and score >= 0.60:
            best_score = score
            best_match = entry["prices"]

    return best_match


def run_daily_sync():
    print(f"=== 開始執行 FYWdeliver 每日超市格價同步 ({datetime.now(timezone.utc).isoformat()}) ===")

    res = supabase.table("products").select("*").order("id").execute()
    db_products = res.data or []
    print(f"從 Supabase 讀取到 {len(db_products)} 件現有商品")

    raw_rows = fetch_consumer_council_data()
    cc_catalog = parse_cc_rows_to_catalog(raw_rows)
    print(f"成功整理出 {len(cc_catalog)} 組消委會跨超市商品報價")

    now_iso = datetime.now(timezone.utc).isoformat()
    cc_matched_count = 0
    pns_matched_count = 0
    updated_records = []

    for prod in db_products:
        old_prices = prod.get("prices") or {}
        new_prices = dict(old_prices)

        matched_cc_prices = match_product_to_cc(prod, cc_catalog) if cc_catalog else None

        if matched_cc_prices:
            cc_matched_count += 1
            for store_key in ["wellcome", "parknshop", "marketplace", "aeon"]:
                if store_key in matched_cc_prices:
                    new_prices[store_key] = matched_cc_prices[store_key]
        else:
            # 若消委會未涵蓋（例如新鮮豬扒、雞翼、蔬菜），嘗試向百佳 PNS API 抓取實時價格
            pns_price = fetch_pns_live_price(prod["name"])
            if pns_price:
                pns_matched_count += 1
                new_prices["parknshop"] = pns_price
            time.sleep(0.15)

        updated_records.append({
            "id": prod["id"],
            "name": prod["name"],
            "brand": prod.get("brand"),
            "category": prod.get("category"),
            "prices": new_prices,
            "updated_at": now_iso,
        })

    if updated_records:
        batch_size = 100
        for i in range(0, len(updated_records), batch_size):
            batch = updated_records[i : i + batch_size]
            supabase.table("products").upsert(batch).execute()

    print(
        f"同步完成！消委會匹配：{cc_matched_count} 件，百佳 API 補充：{pns_matched_count} 件（共 {len(db_products)} 件），時間戳：{now_iso}"
    )


if __name__ == "__main__":
    run_daily_sync()

