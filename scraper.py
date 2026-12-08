import os
import re
import io
import csv
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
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

CATEGORY_LABELS = {
    "frozen": "精選急凍",
    "alcohol": "精選酒類",
    "drinks": "精選飲品",
    "snacks": "精選零食",
    "daily": "家居日用",
    "personal": "個人護理",
    "fresh": "新鮮食材",
    "food": "糧油雜貨",
}

GENERIC_BRANDS = {"", "精選", "本地", "新鮮", "超市", "自家品牌", "無牌子"}


def create_retry_session(retries: int = 3, backoff_factor: float = 1.0) -> requests.Session:
    """建立具備自動重試機制的 HTTP Session"""
    session = requests.Session()
    retry = Retry(
        total=retries,
        read=retries,
        connect=retries,
        backoff_factor=backoff_factor,
        status_forcelist=(429, 500, 502, 503, 504),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(HEADERS)
    return session


http_session = create_retry_session()


def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = text.lower().strip()
    text = re.sub(r"[（）()【】\[\]\s\-_/.,，。、]+", "", text)
    return text


def extract_core_keywords(product_name: str, brand: str = "") -> list[str]:
    keywords = []
    clean_name = product_name.strip()
    if brand and brand.strip() and brand.strip() not in GENERIC_BRANDS:
        keywords.append(brand.strip().lower())

    tokens = re.findall(
        r"[\u4e00-\u9fff]{2,}|[a-zA-Z]{2,}|\d+(?:\.\d+)?(?:g|ml|l|kg|片|包|罐|支|隻|裝|粒)",
        clean_name.lower(),
    )
    for t in tokens:
        if t not in keywords:
            keywords.append(t)
    return keywords


def extract_unit_price(raw_price: str, promo_text: str = "") -> float | None:
    """
    解析價格並自動拆解多件優惠（例如 '$100 / 3包'、'$99/3件'、'買2送1'），
    避免把多件組合總價誤當成單件價格。
    """
    clean_raw = raw_price.replace(",", "").strip()
    combined = f"{clean_raw} {promo_text.replace(',', '')}".strip()

    # 1. 檢查「總價 / N件」格式（如 $100/3包、100元3件）
    bundle_match = re.search(
        r"\$?\s*(\d+(?:\.\d+)?)\s*(?:/|每|元)?\s*(\d+)\s*(?:件|包|罐|支|盒|排|袋|瓶|粒|個)",
        combined,
    )
    if bundle_match:
        total_price = float(bundle_match.group(1))
        qty = int(bundle_match.group(2))
        if qty >= 2 and total_price > 0:
            return round(total_price / qty, 1)

    # 2. 擷取基本單價
    base_match = re.search(r"\d+(?:\.\d+)?", clean_raw)
    if not base_match:
        return None
    price_val = float(base_match.group())
    if price_val <= 0:
        return None

    # 3. 檢查「買X送Y」優惠（若價格欄顯示的是多件原價總和）
    bxgy_match = re.search(r"買\s*(\d+)\s*送\s*(\d+)", promo_text)
    if bxgy_match:
        buy_qty = int(bxgy_match.group(1))
        free_qty = int(bxgy_match.group(2))
        total_qty = buy_qty + free_qty
        # 僅當標價明顯高於單件常理（大於 buy_qty 倍數感）才除，否則保留原單價
        if total_qty > 1 and "共" in promo_text:
            price_val = price_val / total_qty

    return round(price_val, 1)


def sanitize_outlier_prices(prices: dict[str, float], max_ratio: float = 2.2) -> dict[str, float]:
    """
    過濾跨店異常離群高價：
    若某間超市價格高於其餘超市最低價的 max_ratio 倍（例如其他店賣 $33，某店卻出現 $100），
    視為多件組合誤植或錯誤匹配，自動剔除該異常值。
    """
    if len(prices) < 2:
        return dict(prices)

    valid_vals = [v for v in prices.values() if isinstance(v, (int, float)) and v > 0]
    if len(valid_vals) < 2:
        return dict(prices)

    min_price = min(valid_vals)
    cleaned = {}
    for store, val in prices.items():
        if val <= min_price * max_ratio:
            cleaned[store] = val
        else:
            print(f"  [過濾異常高價] {store}: ${val} (遠高於最低價 ${min_price}，已自動剔除)")
    return cleaned


def infer_category(cat1: str, cat2: str, name: str) -> str:
    text = f"{cat1} {cat2} {name}".lower()

    if any(k in text for k in [
        "急凍", "冷凍", "冷藏", "雪藏", "水餃", "蒸餃", "鍋貼", "煎餃", "餃子", "雲吞", "燒賣", "蝦餃",
        "叉燒包", "小籠包", "點心", "湯圓", "魚蛋", "牛丸", "貢丸", "芝士腸", "香腸",
        "煙肉", "火腿", "午餐肉", "漢堡扒", "雞塊", "薯條", "薄餅", "雪糕", "雪條", "牛油", "芝士", "乳酪"
    ]):
        return "frozen"

    if any(k in text for k in [
        "啤酒", "生啤", "黑啤", "紅酒", "白酒", "葡萄酒", "清酒", "梅酒", "燒酒",
        "威士忌", "白蘭地", "伏特加", "香檳", "氣泡酒", "嘉士伯", "藍妹", "喜力", "青島啤酒", "朝日啤酒", "麒麟啤酒"
    ]):
        return "alcohol"

    if any(k in text for k in [
        "飲品", "飲料", "礦泉水", "蒸餾水", "純淨水", "梳打水", "氣泡水", "檸檬茶", "綠茶", "烏龍茶",
        "紅茶", "奶茶", "解茶", "咖啡", "果汁", "橙汁", "蘋果汁", "汽水", "可樂", "雪碧", "芬達",
        "牛奶", "鮮奶", "高鈣奶", "低脂奶", "脫脂奶", "豆奶", "豆漿", "乳品", "益力多", "寶礦力", "菊花茶"
    ]):
        return "drinks"

    if any(k in text for k in [
        "點心麵", "童星", "薯片", "脆片", "蝦條", "蝦片", "粟一燒", "餅乾", "威化", "曲奇",
        "蛋卷", "蛋糕", "瑞士卷", "朱古力", "巧克力", "糖果", "軟糖", "香口膠", "果仁", "杏仁", "腰果", "開心果",
        "薯格", "爆谷", "零食", "小食", "肉乾", "魷魚絲", "話梅"
    ]):
        return "snacks"

    if any(k in text for k in [
        "紙巾", "面紙", "卷紙", "廁紙", "抹手紙", "廚房紙", "濕紙巾", "紙手帕", "清潔", "洗衣",
        "柔順劑", "洗潔精", "漂白", "消毒", "除菌", "潔廁", "殺蟲", "垃圾袋", "保鮮紙", "保鮮袋",
        "密實袋", "百潔布", "電池", "燈膽", "燈泡", "日用"
    ]):
        return "daily"

    if any(k in text for k in [
        "牙膏", "牙刷", "漱口水", "牙線", "沐浴", "洗髮", "洗頭水", "護髮", "潤膚", "洗面",
        "潔面", "潔手", "洗手液", "香皂", "番梘", "衛生巾", "護墊", "棉條", "紙尿片", "尿片",
        "奶粉", "嬰兒", "剃鬚", "止汗", "潤唇膏", "面膜", "防曬", "個人護理"
    ]):
        return "personal"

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
            resp = http_session.get(api_url, timeout=20)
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
            resp = http_session.get(url, timeout=30)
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
        item_code = (row.get("貨品編號") or row.get("Product Code") or row.get("商品編號") or "").strip()
        brand = (row.get("品牌") or row.get("Brand") or "").strip()
        name = (row.get("貨品名稱") or row.get("Product Name") or row.get("商品名稱") or "").strip()
        supermarket = (row.get("超市代號") or row.get("Supermarket Code") or row.get("超市") or "").strip().lower()
        raw_price = (row.get("價格") or row.get("Price") or "").strip()
        promo = (row.get("優惠") or row.get("Offer") or row.get("Promotion") or "").strip()

        if supermarket:
            seen_supermarkets.add(supermarket)

        if not name or not supermarket or not raw_price:
            continue

        # 使用智慧單價解析（自動拆解 $100/3件 等多件優惠）
        price_val = extract_unit_price(raw_price, promo)
        if not price_val or price_val <= 0:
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
            cat_key = infer_category(cat1, cat2, full_title)
            catalog[group_key] = {
                "title": full_title,
                "brand": brand or "精選",
                "raw_brand": brand,
                "category": cat_key,
                "sub_category": cat2 or CATEGORY_LABELS.get(cat_key, "精選貨品"),
                "norm_title": normalize_text(full_title),
                "keywords": extract_core_keywords(full_title, brand),
                "prices": {},
            }

        existing = catalog[group_key]["prices"].get(target_store)
        if existing is None or price_val < existing:
            catalog[group_key]["prices"][target_store] = price_val

    # 清洗每個商品在各超市間的異常離群高價
    for entry in catalog.values():
        entry["prices"] = sanitize_outlier_prices(entry["prices"])

    print(f"CSV 內出現的超市代號: {sorted(list(seen_supermarkets))}")
    for s in list(catalog.values())[:5]:
        print(f"樣本成功解析: {s['title']} -> {s['prices']}")

    return list(catalog.values())


def match_product_to_cc(product: dict, cc_catalog: list[dict]) -> dict | None:
    p_name = product.get("name", "")
    p_brand = (product.get("brand") or "").strip()
    p_norm = normalize_text(f"{p_brand}{p_name}")
    keywords = extract_core_keywords(p_name, p_brand)

    if not keywords:
        return None

    p_units = {k for k in keywords if re.search(r"\d", k)}
    p_has_brand = p_brand not in GENERIC_BRANDS
    best_match = None
    best_score = 0.0

    for entry in cc_catalog:
        if not entry["prices"]:
            continue

        c_norm = entry["norm_title"]
        if p_norm == c_norm:
            return entry["prices"]

        c_brand = (entry.get("raw_brand") or "").strip()
        c_has_brand = c_brand not in GENERIC_BRANDS

        # 品牌防錯配：若資料庫是通用商品（無品牌），但消委會是特定高價品牌，提高匹配門檻避免張冠李戴
        min_threshold = 0.60
        if not p_has_brand and c_has_brand:
            min_threshold = 0.78
        elif p_has_brand and c_has_brand and normalize_text(p_brand) != normalize_text(c_brand):
            # 雙方都有明確品牌但品牌不同，直接跳過
            continue

        # 規格防錯配：若商品有重量/容量標示（如 1kg），對方必須有完全一致的單位標示
        c_units = {k for k in entry["keywords"] if re.search(r"\d", k)}
        if p_units:
            if not c_units or not p_units.issubset(c_units):
                continue

        hits = sum(1 for kw in keywords if kw in c_norm)
        score = hits / len(keywords)

        if p_units and p_units.issubset(c_units):
            score += 0.20

        if score > best_score and score >= min_threshold:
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
    now_iso = datetime.now(timezone.utc).isoformat()
    print(f"=== 開始執行 FYWdeliver 每日超市格價同步 v5.4 ({now_iso}) ===")

    db_products = fetch_all_db_products()
    print(f"從 Supabase 讀取到 {len(db_products)} 件現有商品")

    raw_rows = fetch_consumer_council_data()
    if not raw_rows:
        print("警告：本次未獲取到任何消委會數據，終止同步以避免空跑。")
        return

    cc_catalog = parse_cc_rows_to_catalog(raw_rows)
    print(f"成功整理出 {len(cc_catalog)} 組消委會跨超市商品報價")

    cc_matched_count = 0
    updated_records = []

    for prod in db_products:
        old_prices = prod.get("prices") or {}
        # 先對現有資料庫裡的價格做一次離群值清洗（清掉歷史殘留如惠康 $100 雞翼）
        new_prices = sanitize_outlier_prices(dict(old_prices))

        matched_cc_prices = match_product_to_cc(prod, cc_catalog)

        if matched_cc_prices:
            cc_matched_count += 1
            for store_key in ["wellcome", "parknshop", "marketplace", "aeon"]:
                if store_key in matched_cc_prices:
                    new_prices[store_key] = matched_cc_prices[store_key]
            # 合併新舊價格後再檢查一次離群值
            new_prices = sanitize_outlier_prices(new_prices)

        refined_cat = infer_category("", "", f"{prod.get('brand', '')} {prod['name']}")

        if new_prices != old_prices or refined_cat != prod.get("category"):
            print(f"[更新] {prod['name']}: {old_prices} -> {new_prices}")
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

    # 自動把消委會中尚未收錄的新商品匯入 Supabase（不傳入 id，由資料庫 Identity 自動遞增）
    existing_norm_names = {normalize_text(p.get("name", "")) for p in db_products}
    new_cc_items = []
    for entry in cc_catalog:
        if len(entry["prices"]) >= 2 and entry["norm_title"] not in existing_norm_names:
            existing_norm_names.add(entry["norm_title"])
            new_cc_items.append({
                "name": entry["title"],
                "brand": entry["brand"],
                "category": entry["category"],
                "sub_category": entry["sub_category"],
                "image_url": None,
                "prices": entry["prices"],
                "updated_at": now_iso,
            })

    if new_cc_items:
        for i in range(0, len(new_cc_items), 100):
            supabase.table("products").insert(new_cc_items[i : i + 100]).execute()
        print(f"自動擴充商品庫：成功從消委會新增 {len(new_cc_items)} 件全新跨店商品！")

    print(
        f"同步完成！總匹配：{cc_matched_count} 件，實際價格/分類異動寫入：{len(updated_records)} 件，新增商品：{len(new_cc_items)} 件"
    )


if __name__ == "__main__":
    run_daily_sync()
