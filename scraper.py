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
    "marketplace": ["market place", "marketplace", "market_place", "3hreesixty", "oliver"],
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



def infer_category(cat1: str, cat2: str, name: str) -> str:
    text = f"{cat1} {cat2} {name}".lower()

    # 1. 急凍及冷藏食品（最優先攔截蒸餃、鍋貼、水餃、點心、雪糕，避免「青島蒸餃」誤入青島啤酒）
    if any(k in text for k in [
        "急凍", "冷凍", "冷藏", "雪藏", "水餃", "蒸餃", "鍋貼", "煎餃", "餃子", "雲吞", "燒賣", "蝦餃",
        "叉燒包", "小籠包", "點心", "湯圓", "魚蛋", "牛丸", "貢丸", "芝士腸", "香腸",
        "煙肉", "火腿", "午餐肉", "漢堡扒", "雞塊", "薯條", "薄餅", "雪糕", "雪條", "牛油", "芝士", "乳酪"
    ]):
        return "frozen"

    # 2. 酒類飲品（使用完整酒名如「青島啤酒」，避免地名誤傷）
    if any(k in text for k in [
        "啤酒", "生啤", "黑啤", "紅酒", "白酒", "葡萄酒", "清酒", "梅酒", "燒酒",
        "威士忌", "白蘭地", "伏特加", "香檳", "氣泡酒", "嘉士伯", "藍妹", "喜力", "青島啤酒", "朝日啤酒", "麒麟啤酒"
    ]):
        return "alcohol"

    # 3. 飲品及乳製品（優先於朱古力/果味零食，確保「朱古力牛奶飲品」歸入飲品）
    if any(k in text for k in [
        "飲品", "飲料", "礦泉水", "蒸餾水", "純淨水", "梳打水", "氣泡水", "檸檬茶", "綠茶", "烏龍茶",
        "紅茶", "奶茶", "解茶", "咖啡", "果汁", "橙汁", "蘋果汁", "汽水", "可樂", "雪碧", "芬達",
        "牛奶", "鮮奶", "高鈣奶", "低脂奶", "脫脂奶", "豆奶", "豆漿", "乳品", "益力多", "寶礦力", "菊花茶"
    ]):
        return "drinks"

    # 4. 零食餅乾及糖果（優先攔截「點心麵」、「脆麵」，避免誤入點心/生鮮）
    if any(k in text for k in [
        "點心麵", "童星", "薯片", "脆片", "蝦條", "蝦片", "粟一燒", "餅乾", "威化", "曲奇",
        "蛋卷", "蛋糕", "瑞士卷", "朱古力", "巧克力", "糖果", "軟糖", "香口膠", "果仁", "杏仁", "腰果", "開心果",
        "薯格", "爆谷", "零食", "小食", "肉乾", "魷魚絲", "話梅"
    ]):
        return "snacks"

    # 5. 家居清潔及紙品
    if any(k in text for k in [
        "紙巾", "面紙", "卷紙", "廁紙", "抹手紙", "廚房紙", "濕紙巾", "紙手帕", "清潔", "洗衣",
        "柔順劑", "洗潔精", "漂白", "消毒", "除菌", "潔廁", "殺蟲", "垃圾袋", "保鮮紙", "保鮮袋",
        "密實袋", "百潔布", "電池", "燈膽", "燈泡", "日用"
    ]):
        return "daily"

    # 6. 個人護理及母嬰
    if any(k in text for k in [
        "牙膏", "牙刷", "漱口水", "牙線", "沐浴", "洗髮", "洗頭水", "護髮", "潤膚", "洗面",
        "潔面", "潔手", "洗手液", "香皂", "番梘", "衛生巾", "護墊", "棉條", "紙尿片", "尿片",
        "奶粉", "嬰兒", "剃鬚", "止汗", "潤唇膏", "面膜", "防曬", "個人護理"
    ]):
        return "personal"

    # 7. 生鮮蔬果肉類
    if any(k in text for k in [
        "新鮮", "有機", "水耕", "生果", "水果", "蘋果", "奇異果", "香蕉", "提子", "葡萄",
        "士多啤梨", "藍莓", "芒果", "西瓜", "木瓜", "牛油果", "蔬菜", "菜心", "芥蘭", "白菜",
        "通菜", "菠菜", "生菜", "椰菜", "娃娃菜", "西蘭花", "西芹", "荷蘭豆", "青瓜", "涼瓜",
        "節瓜", "冬瓜", "茄子", "番茄", "薯仔", "紅蘿蔔", "白蘿蔔", "洋蔥", "蒜頭", "生薑",
        "青蔥", "蓮藕", "冬菇", "黑木耳", "三色椒", "銀芽", "肉類", "家禽", "豬肉", "五花腩",
        "排骨", "牛肉", "牛腩", "雞翼", "雞扒", "雞柳", "海鮮", "三文魚", "鯇魚", "蝦仁", "帶子",
        "花蛤", "魷魚", "雞蛋", "鹹蛋", "皮蛋", "豆腐"
    ]):
        return "fresh"

    # 8. 糧油雜貨及麵食
    return "food"

def discover_cc_csv_urls() -> list[str]:
    """優先鎖定消委會繁體中文開放數據 CSV"""
    discovered = [
        "https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_zh-Hant.csv",
    ]
    search_apis = [
        "https://data.gov.hk/tc-data/api/3/action/package_show?id=consumer-council-online-price-watch",
        "https://data.gov.hk/tc-data/api/3/action/package_search?q=online-price-watch",
    ]

    for api_url in search_apis:
        try:
            resp = requests.get(api_url, headers=HEADERS, timeout=20)
            if resp.status_code != 200:
                continue
            payload = resp.json()
            result = payload.get("result", {})
            packages = result.get("results", [result]) if isinstance(result, dict) else []
            for pkg in packages:
                for res in pkg.get("resources", []):
                    fmt = str(res.get("format", "")).upper()
                    url = res.get("url", "")
                    if url and ("CSV" in fmt or url.lower().endswith(".csv")):
                        if url not in discovered and not url.lower().endswith(("_en.csv", "_sc.csv", "zh-hans.csv")):
                            discovered.append(url)
            if len(discovered) > 1:
                break
        except Exception as e:
            print(f"查詢 data.gov.hk API 失敗 ({api_url}): {e}")

    return discovered


def fetch_consumer_council_data() -> list[dict]:
    urls = discover_cc_csv_urls()
    for url in urls:
        try:
            print(f"正在讀取消委會繁體中文數據源: {url}")
            resp = requests.get(url, headers=HEADERS, timeout=30)
            if resp.status_code == 200 and len(resp.content) > 500:
                preview = resp.content[:200].decode("utf-8", errors="ignore").lower()
                if "<html" in preview or "<!doctype" in preview:
                    continue

                content = resp.content.decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(content))
                rows = list(reader)
                if rows:
                    print(f"成功獲取 {len(rows)} 筆消委會價格紀錄！表頭: {list(rows[0].keys())}")
                    return rows
        except Exception as e:
            print(f"讀取 {url} 失敗: {e}")
    return []


def parse_cc_rows_to_catalog(rows: list[dict]) -> list[dict]:
    catalog = {}
    seen_supermarkets = set()

    for row in rows:
        # 精準對應消委會 zh-Hant.csv 欄位：['貨品分類1', '貨品分類2', '貨品分類3', '貨品編號', '品牌', '貨品名稱', '超市代號', '價格', '優惠']
        item_code = (
            row.get("貨品編號")
            or row.get("Product Code")
            or row.get("商品編號")
            or ""
        ).strip()

        brand = (
            row.get("品牌")
            or row.get("Brand")
            or ""
        ).strip()

        name = (
            row.get("貨品名稱")
            or row.get("Product Name")
            or row.get("商品名稱")
            or ""
        ).strip()

        supermarket = (
            row.get("超市代號")
            or row.get("Supermarket Code")
            or row.get("超市")
            or ""
        ).strip().lower()

        raw_price = (
            row.get("價格")
            or row.get("Price")
            or ""
        ).strip()

        if supermarket:
            seen_supermarkets.add(supermarket)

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

        cat1 = (row.get("貨品分類1") or "").strip()
        cat2 = (row.get("貨品分類2") or "").strip()

        if group_key not in catalog:
            catalog[group_key] = {
                "title": full_title,
                "brand": brand or "精選",
                "category": infer_category(cat1, cat2, full_title),
                "norm_title": normalize_text(full_title),
                "prices": {},
            }

        existing = catalog[group_key]["prices"].get(target_store)
        if existing is None or price_val < existing:
            catalog[group_key]["prices"][target_store] = price_val

    print(f"CSV 內出現的超市代號: {sorted(list(seen_supermarkets))}")
    for s in list(catalog.values())[:5]:
        print(f"樣本成功解析: {s['title']} -> {s['prices']}")

    return list(catalog.values())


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

        if score > best_score and score >= 0.50:
            best_score = score
            best_match = entry["prices"]

    return best_match


def fetch_all_db_products() -> list[dict]:
    all_rows = []
    page_size = 1000
    start = 0
    while True:
        res = (
            supabase.table("products")
            .select("*")
            .order("id")
            .range(start, start + page_size - 1)
            .execute()
        )
        batch = res.data or []
        all_rows.extend(batch)
        if len(batch) < page_size:
            break
        start += page_size
    return all_rows


def run_daily_sync():
    print(f"=== 開始執行 FYWdeliver 每日超市格價同步 ({datetime.now(timezone.utc).isoformat()}) ===")

    db_products = fetch_all_db_products()
    print(f"從 Supabase 讀取到 {len(db_products)} 件現有商品")

    raw_rows = fetch_consumer_council_data()
    cc_catalog = parse_cc_rows_to_catalog(raw_rows)
    print(f"成功整理出 {len(cc_catalog)} 組消委會跨超市商品報價")

    now_iso = datetime.now(timezone.utc).isoformat()
    cc_matched_count = 0
    updated_records = []

    for prod in db_products:
        old_prices = prod.get("prices") or {}
        new_prices = dict(old_prices)

        matched_cc_prices = match_product_to_cc(prod, cc_catalog) if cc_catalog else None

        if matched_cc_prices:
            cc_matched_count += 1
            print(f"[匹配] {prod['name']} -> {matched_cc_prices}")
            for store_key in ["wellcome", "parknshop", "marketplace", "aeon"]:
                if store_key in matched_cc_prices:
                    new_prices[store_key] = matched_cc_prices[store_key]

        refined_cat = infer_category("", "", f"{prod.get('brand', '')} {prod['name']}")
        updated_records.append({
            "id": prod["id"],
            "name": prod["name"],
            "brand": prod.get("brand"),
            "category": refined_cat,
            "prices": new_prices,
            "updated_at": now_iso,
        })

    if updated_records:
        batch_size = 100
        for i in range(0, len(updated_records), batch_size):
            batch = updated_records[i : i + batch_size]
            supabase.table("products").upsert(batch).execute()

    # 自動把消委會「網上價格一覽通」中尚未收錄的新商品匯入 Supabase（每日自動擴充商品庫！）
    existing_norm_names = {normalize_text(p.get("name", "")) for p in db_products}
    next_id = max([int(p["id"]) for p in db_products if p.get("id") is not None] or [0]) + 1
    new_cc_items = []
    for entry in cc_catalog:
        if len(entry["prices"]) >= 2 and entry["norm_title"] not in existing_norm_names:
            existing_norm_names.add(entry["norm_title"])
            new_cc_items.append({
                "id": next_id,
                "name": entry["title"],
                "brand": entry.get("brand", "精選"),
                "category": entry.get("category", "food"),
                "prices": entry["prices"],
                "updated_at": now_iso,
            })
            next_id += 1

    if new_cc_items:
        for i in range(0, len(new_cc_items), 100):
            supabase.table("products").upsert(new_cc_items[i : i + 100]).execute()
        print(f"自動擴充商品庫：成功從消委會新增 {len(new_cc_items)} 件全新跨店商品！")

    print(
        f"同步完成！匹配現有商品：{cc_matched_count} 件，新增商品：{len(new_cc_items)} 件，時間戳已更新為 {now_iso}"
    )


if __name__ == "__main__":
    run_daily_sync()

