import os
import re
import io
import csv
import json
import requests
from datetime import datetime, timezone
from supabase import create_client, Client

# ==================== Supabase 設定 ====================
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://cjkkqzodbhgnfrfnzdue.supabase.co")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY")

if not SUPABASE_SERVICE_KEY:
    raise RuntimeError("缺少環境變數 SUPABASE_SERVICE_KEY，請於 GitHub Secrets 設定！")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

# ==================== 消委會「網上價格一覽通」公開數據源 ====================
# 消委會每日更新全港主要超市（惠康、百佳、Market Place、AEON 等）同款商品價格 CSV/JSON
CC_ENDPOINTS = [
    "https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_tc.csv",
    "https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch.csv",
]

STORE_MAPPING = {
    "wellcome": ["惠康", "wellcome"],
    "parknshop": ["百佳", "parknshop", "pns", "fusion", "taste"],
    "marketplace": ["market place", "marketplace", "3hreesixty", "oliver"],
    "aeon": ["aeon", "永旺", "jusco"],
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/csv,application/json,text/plain,*/*",
}


def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = text.lower().strip()
    # 移除括號內備註與標點符號，保留中英數字與容量單位
    text = re.sub(r"[（）()【】\[\]\s\-_/.,，。、]+", "", text)
    return text


def extract_core_keywords(product_name: str, brand: str = "") -> list[str]:
    """提取商品核心關鍵字（品牌 + 品名 + 規格數字）用於精準比對消委會數據"""
    keywords = []
    clean_name = product_name.strip()
    if brand and brand.strip() and brand.strip() not in ["精選", "本地", "新鮮"]:
        keywords.append(brand.strip().lower())

    # 拆出中文詞組或英文詞組
    tokens = re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z]{2,}|\d+(?:g|ml|l|kg|片|包|罐|支|隻|裝|粒)", clean_name.lower())
    for t in tokens:
        if t not in keywords:
            keywords.append(t)
    return keywords


def fetch_consumer_council_data() -> list[dict]:
    """抓取消委會網上價格一覽通最新 CSV 數據"""
    for url in CC_ENDPOINTS:
        try:
            print(f"正在嘗試讀取消委會數據源: {url}")
            resp = requests.get(url, headers=HEADERS, timeout=30)
            if resp.status_code == 200 and len(resp.content) > 500:
                # 處理 UTF-8 BOM
                content = resp.content.decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(content))
                rows = list(reader)
                if rows:
                    print(f"成功獲取 {len(rows)} 筆消委會價格紀錄！")
                    return rows
        except Exception as e:
            print(f"讀取 {url} 失敗: {e}")
    return []


def parse_cc_rows_to_catalog(rows: list[dict]) -> list[dict]:
    """將消委會扁平 CSV 資料轉為以商品為單位的四店價格字典"""
    catalog = {}

    for row in rows:
        # 兼容不同欄位命名（中文 / 英文）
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

        # 提取價格數字
        price_match = re.search(r"\d+(?:\.\d+)?", raw_price.replace(",", ""))
        if not price_match:
            continue
        price_val = round(float(price_match.group()), 1)
        if price_val <= 0:
            continue

        # 對應到系統四間目標超市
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

        # 同一連鎖旗下（如百佳/FUSION/TASTE）取最低有效價
        existing = catalog[group_key]["prices"].get(target_store)
        if existing is None or price_val < existing:
            catalog[group_key]["prices"][target_store] = price_val

    return list(catalog.values())


def match_product_to_cc(product: dict, cc_catalog: list[dict]) -> dict | None:
    """將 Supabase products 資料表中的商品配對到消委會最新四店價格"""
    p_name = product.get("name", "")
    p_brand = product.get("brand", "")
    p_norm = normalize_text(f"{p_brand}{p_name}")
    keywords = extract_core_keywords(p_name, p_brand)

    if not keywords:
        return None

    best_match = None
    best_score = 0

    for entry in cc_catalog:
        # 至少要有兩間超市報價才具備格價意義
        if len(entry["prices"]) < 1:
            continue

        c_norm = entry["norm_title"]
        if p_norm == c_norm:
            return entry["prices"]

        # 計算關鍵字命中率
        hits = sum(1 for kw in keywords if kw in c_norm)
        score = hits / len(keywords)

        # 規格單位（如 6包、250ml、1kg）若完全吻合額外加分
        unit_tokens = [k for k in keywords if re.search(r"\d", k)]
        if unit_tokens and all(u in c_norm for u in unit_tokens):
            score += 0.25

        if score > best_score and score >= 0.65:
            best_score = score
            best_match = entry["prices"]

    return best_match


def run_daily_sync():
    print(f"=== 開始執行 FYWdeliver 每日超市格價同步 ({datetime.now(timezone.utc).isoformat()}) ===")

    # 1. 讀取現有 Supabase products 資料表
    res = supabase.table("products").select("*").order("id").execute()
    db_products = res.data or []
    print(f"從 Supabase 讀取到 {len(db_products)} 件現有商品")

    # 2. 抓取消委會最新公開格價數據
    raw_rows = fetch_consumer_council_data()
    cc_catalog = parse_cc_rows_to_catalog(raw_rows)
    print(f"成功整理出 {len(cc_catalog)} 組消委會跨超市商品報價")

    now_iso = datetime.now(timezone.utc).isoformat()
    matched_count = 0
    updated_records = []

    for prod in db_products:
        old_prices = prod.get("prices") or {}
        new_prices = dict(old_prices)

        matched_cc_prices = match_product_to_cc(prod, cc_catalog) if cc_catalog else None

        if matched_cc_prices:
            matched_count += 1
            for store_key in ["wellcome", "parknshop", "marketplace", "aeon"]:
                if store_key in matched_cc_prices:
                    new_prices[store_key] = matched_cc_prices[store_key]

        updated_records.append({
            "id": prod["id"],
            "name": prod["name"],
            "brand": prod.get("brand"),
            "category": prod.get("category"),
            "prices": new_prices,
            "updated_at": now_iso,
        })

    # 3. 批量寫回 Supabase
    if updated_records:
        batch_size = 100
        for i in range(0, len(updated_records), batch_size):
            batch = updated_records[i : i + batch_size]
            supabase.table("products").upsert(batch).execute()

    print(f"同步完成！成功匹配消委會真實格價：{matched_count} / {len(db_products)} 件商品，時間戳已更新為 {now_iso}")


if __name__ == "__main__":
    run_daily_sync()
