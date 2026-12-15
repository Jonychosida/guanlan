#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股票虚拟货币现价与大事件报道系统
只使用 Python 标准库。运行: python app.py  然后打开 http://127.0.0.1:5000
后端职责: 行情获取、大事件搜索、恐惧贪婪指数、自选存储(SQLite)、
数据缓存(SQLite)、翻页查询、搜索、随机推荐、大事件日历。
只报事实, 不提供投资建议。
"""
import json, math, os, random, re, sqlite3, threading, time
import urllib.parse, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import unescape

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = "/tmp/guanlan-data.db" if os.environ.get("VERCEL") else os.path.join(BASE, "data.db")
PORT = int(os.environ.get("PORT", "5000"))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
_lock = threading.Lock()

# ---------------- 数据库: 自选 + 缓存 ----------------
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with _lock, db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS watchlist(
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, code TEXT,
            symbol TEXT, name TEXT, UNIQUE(kind, code))""")
        c.execute("""CREATE TABLE IF NOT EXISTS cache(
            key TEXT PRIMARY KEY, value TEXT, ts REAL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS positions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, code TEXT,
            symbol TEXT, name TEXT, buy_price REAL, qty REAL)""")
        cols = [r[1] for r in c.execute("PRAGMA table_info(watchlist)")]
        for col in ("alert_pct REAL", "buy_price REAL", "qty REAL"):
            if col.split()[0] not in cols:
                c.execute(f"ALTER TABLE watchlist ADD COLUMN {col}")
        if c.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0] == 0:
            seed = [
                ("crypto", "bitcoin", "BTC", "Bitcoin"),
                ("crypto", "ethereum", "ETH", "Ethereum"),
                ("crypto", "solana", "SOL", "Solana"),
                ("a", "sh600519", "600519", "贵州茅台"),
                ("a", "sz000001", "000001", "平安银行"),
                ("hk", "hk00700", "00700", "腾讯控股"),
                ("us", "usAAPL", "AAPL", "苹果"),
                ("us", "usTSLA", "TSLA", "特斯拉"),
            ]
            c.executemany("INSERT OR IGNORE INTO watchlist(kind,code,symbol,name) VALUES(?,?,?,?)", seed)

def cache_get(key, ttl):
    try:
        with db() as c:
            row = c.execute("SELECT value,ts FROM cache WHERE key=?", (key,)).fetchone()
        if row and time.time() - row["ts"] < ttl:
            return json.loads(row["value"])
    except Exception:
        pass
    return None

def cache_set(key, value):
    try:
        with _lock, db() as c:
            c.execute("INSERT OR REPLACE INTO cache(key,value,ts) VALUES(?,?,?)",
                      (key, json.dumps(value, ensure_ascii=False), time.time()))
    except Exception:
        pass

# ---------------- 网络获取(带缓存与兜底) ----------------
def fetch(url, ttl=120, encoding="utf-8", headers=None, raw=False, timeout=15):
    """读取公开接口; 失败时返回过期缓存(若有), 再失败返回 None。"""
    key = "url:" + url
    hit = cache_get(key, ttl)
    if hit is not None:
        return hit
    try:
        req = urllib.request.Request(url, headers={**UA, **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        text = data.decode(encoding, errors="replace")
        value = text if raw else json.loads(text)
        cache_set(key, value)
        return value
    except Exception:
        stale = cache_get(key, 10 ** 9)
        return stale

CN_NAMES = {"BTC": "比特币", "ETH": "以太坊", "SOL": "索拉纳", "XRP": "瑞波币",
            "DOGE": "狗狗币", "ADA": "艾达币", "BNB": "币安币", "LTC": "莱特币",
            "LINK": "链环", "DOT": "波卡", "AVAX": "雪崩", "TRX": "波场",
            "SHIB": "柴犬币", "UNI": "优尼", "ATOM": "宇宙", "XLM": "恒星币",
            "NEAR": "近链", "APT": "阿普托斯", "ARB": "仲裁", "OP": "乐观",
            "FIL": "文件币", "ETC": "以太经典", "BCH": "比特币现金", "USDT": "泰达币",
            "USDC": "美元币", "TON": "电报币", "SUI": "水币", "PEPE": "佩佩蛙"}

def display_name(symbol, name):
    """缩写在前, 原名在后: BTC · 比特币 Bitcoin"""
    cn = CN_NAMES.get((symbol or "").upper())
    parts = [p for p in [cn, name] if p and p != symbol]
    return f"{symbol} · {' '.join(parts)}" if parts else str(symbol)

# ---------------- 虚拟币: CoinGecko 分页(不限前100) ----------------
def crypto_list(page, per=20):
    data = fetch("https://api.coinpaprika.com/v1/tickers?quotes=USD", ttl=300)
    if not isinstance(data, list) or not data:
        return {"items": [], "page": page, "has_next": False,
                "note": "行情接口暂时读不到, 请稍后刷新"}
    total = len(data)
    chunk = data[(page - 1) * per: page * per]
    items = []
    for d in chunk:
        q = (d.get("quotes") or {}).get("USD") or {}
        code = d["id"].split("-", 1)[1] if "-" in d["id"] else d["id"]
        items.append({"kind": "crypto", "code": code, "symbol": d["symbol"].upper(),
                      "name": d["name"], "title": display_name(d["symbol"].upper(), d["name"]),
                      "price": q.get("price"), "change_pct": q.get("percent_change_24h"),
                      "rank": d.get("rank"), "currency": "USD"})
    return {"items": items, "page": page, "total": total,
            "pages": math.ceil(total / per), "has_next": page * per < total,
            "note": f"按市值排序, 共 {total} 个虚拟币, 可翻页或搜索"}

def crypto_search(q):
    data = fetch("https://api.coingecko.com/api/v3/search?query=" + urllib.parse.quote(q), ttl=600)
    coins = (data or {}).get("coins", [])[:20] if isinstance(data, dict) else []
    if not coins:
        return []
    ids = ",".join(c["id"] for c in coins)
    prices = fetch("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids="
                   + urllib.parse.quote(ids) + "&price_change_percentage=24h", ttl=120) or []
    by_id = {p["id"]: p for p in prices if isinstance(p, dict)}
    out = []
    for c in coins:
        p = by_id.get(c["id"], {})
        out.append({"kind": "crypto", "code": c["id"], "symbol": c["symbol"].upper(),
                    "name": c["name"], "title": display_name(c["symbol"].upper(), c["name"]),
                    "price": p.get("current_price"),
                    "change_pct": p.get("price_change_percentage_24h"),
                    "rank": c.get("market_cap_rank"), "currency": "USD"})
    return out

# ---------------- 股票: 腾讯行情 + 新浪列表/搜索 ----------------
def tencent_quotes(codes):
    """codes 如 sh600519 / hk00700 / usAAPL, 返回 {code: {...}}"""
    if not codes:
        return {}
    text = fetch("https://qt.gtimg.cn/q=" + ",".join(codes), ttl=60,
                 encoding="gbk", raw=True, timeout=6)
    out = {}
    if text:
        for m in re.finditer(r'v_(\w+)="([^"]*)"', text):
            code, fields = m.group(1), m.group(2).split("~")
            if len(fields) < 35:
                continue
            def num(i, f=fields):
                try: return float(f[i])
                except Exception: return None
            out[code] = {"name": fields[1], "symbol": fields[2], "price": num(3),
                         "prev_close": num(4), "open": num(5), "change": num(31),
                         "change_pct": num(32), "high": num(33), "low": num(34),
                         "time": fields[30]}
    missing = [c for c in codes if c not in out]
    if missing:
        out.update(sina_quotes(missing))
    return out

def sina_quotes(codes):
    """腾讯行情读不到时的新浪兜底: A股/港股用原代码, 美股用 gb_小写代码。"""
    mapping = {}
    for c in codes:
        key = "gb_" + c[2:].lower() if c.startswith("us") else c
        mapping[key] = c
    text = fetch("https://hq.sinajs.cn/list=" + ",".join(mapping), ttl=60,
                 encoding="gbk", raw=True, timeout=8,
                 headers={"Referer": "https://finance.sina.com.cn"})
    out = {}
    if not text:
        return out
    for m in re.finditer(r'hq_str_(\w+)="([^"]*)"', text):
        key, raw = m.group(1), m.group(2)
        code = mapping.get(key)
        if not code or not raw:
            continue
        f = raw.split(",")
        def num(i):
            try: return float(f[i])
            except Exception: return None
        if code.startswith("hk") and len(f) > 8:
            out[code] = {"name": f[1], "symbol": code[2:], "price": num(6),
                         "prev_close": num(3), "open": num(2), "change": num(7),
                         "change_pct": num(8), "high": num(4), "low": num(5),
                         "time": f[17] if len(f) > 17 else ""}
        elif code.startswith("us") and len(f) > 7:
            out[code] = {"name": f[0], "symbol": code[2:], "price": num(1),
                         "prev_close": num(26) if len(f) > 26 else None,
                         "open": num(5), "change": num(4),
                         "change_pct": num(2), "high": num(6), "low": num(7),
                         "time": f[3]}
        elif len(f) > 5:
            price, prev = num(3), num(2)
            pct = (price - prev) / prev * 100 if price and prev else None
            out[code] = {"name": f[0], "symbol": code[2:], "price": price,
                         "prev_close": prev, "open": num(1),
                         "change": (price - prev) if price and prev else None,
                         "change_pct": pct, "high": num(4), "low": num(5),
                         "time": f[31] if len(f) > 31 else ""}
    return out

def stock_item(kind, code, q=None, name=None):
    q = q or {}
    symbol = q.get("symbol") or re.sub(r"^(sh|sz|bj|hk|us)", "", code)
    nm = name or q.get("name") or symbol
    cur = {"a": "CNY", "hk": "HKD", "us": "USD"}[kind]
    return {"kind": kind, "code": code, "symbol": symbol, "name": nm,
            "title": f"{symbol} · {nm}", "price": q.get("price"),
            "change_pct": q.get("change_pct"), "currency": cur}

def a_share_list(page, per=20):
    """新浪全A股列表(含北交所), 按市值排序翻页。"""
    count = fetch("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                  "Market_Center.getHQNodeStockCount?node=hs_a", ttl=3600, raw=True)
    total = int(re.sub(r"\D", "", str(count))) if count else None
    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"Market_Center.getHQNodeData?page={page}&num={per}&sort=mktcap&asc=0"
           "&node=hs_a&symbol=&_s_r_a=page")
    data = fetch(url, ttl=180, encoding="gbk")
    if not isinstance(data, list):
        return {"items": [], "page": page, "has_next": False, "total": total,
                "note": "行情接口暂时读不到, 请稍后刷新"}
    items = []
    for d in data:
        items.append({"kind": "a", "code": d["symbol"], "symbol": d["code"],
                      "name": d["name"], "title": f"{d['code']} · {d['name']}",
                      "price": float(d["trade"]) if d.get("trade") else None,
                      "change_pct": d.get("changepercent"), "currency": "CNY"})
    pages = math.ceil(total / per) if total else None
    return {"items": items, "page": page, "total": total, "pages": pages,
            "has_next": (page < pages) if pages else len(items) == per,
            "note": f"A股全部上市股票共 {total} 只" if total else "A股列表"}

# 港股: 公开全量名单接口不稳定, 使用代表性标的池翻页, 搜索可查其他港股
HK_CODES = """00700 09988 03690 01810 00941 01299 02318 00005 00001 00002 00003 00006
00011 00012 00016 00017 00019 00027 00066 00101 00175 00267 00288 00386 00489 00688
00762 00823 00857 00883 00939 00992 01038 01044 01093 01109 01113 01177 01209 01211
01398 01658 01772 01876 01918 01928 01997 02007 02018 02020 02269 02313 02319 02328
02333 02382 02628 02669 02883 02899 03323 03328 03692 03888 03968 03988 06060 06098
06618 06690 06862 06969 09618 09626 09633 09868 09888 09999 01024 00291 00322 00669
00960 01268 01548 01833 02202 02423 02601 02800 09961 09992""".split()

def hk_list(page, per=20):
    chunk = HK_CODES[(page - 1) * per: page * per]
    codes = ["hk" + c for c in chunk]
    quotes = tencent_quotes(codes)
    items = [stock_item("hk", c, quotes.get(c)) for c in codes]
    return {"items": items, "page": page, "total": len(HK_CODES),
            "pages": math.ceil(len(HK_CODES) / per),
            "has_next": page * per < len(HK_CODES),
            "note": "港股代表性标的列表; 其他港股可用搜索按代码或名称查找"}

def us_list(page, per=20):
    """Nasdaq 官方筛选器全量美股名单(缓存), 按市值排序翻页。"""
    data = fetch("https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=99999&offset=0",
                 ttl=3600)
    rows = []
    try:
        rows = data["data"]["table"]["rows"]
    except Exception:
        try: rows = data["data"]["rows"]
        except Exception: rows = []
    def mcap(r):
        try: return float(str(r.get("marketCap") or 0).replace(",", ""))
        except Exception: return 0
    rows = [r for r in rows if r.get("symbol") and "/" not in r["symbol"]]
    rows.sort(key=mcap, reverse=True)
    total = len(rows)
    chunk = rows[(page - 1) * per: page * per]
    items = []
    for r in chunk:
        def money(v):
            try: return float(str(v).replace("$", "").replace(",", "").replace("%", ""))
            except Exception: return None
        items.append({"kind": "us", "code": "us" + r["symbol"], "symbol": r["symbol"],
                      "name": r.get("name") or r["symbol"],
                      "title": f"{r['symbol']} · {r.get('name') or r['symbol']}",
                      "price": money(r.get("lastsale")),
                      "change_pct": money(r.get("pctchange")), "currency": "USD"})
    return {"items": items, "page": page, "total": total,
            "pages": math.ceil(total / per) if total else None,
            "has_next": page * per < total,
            "note": f"美股全部上市证券共 {total} 只" if total else "行情接口暂时读不到, 请稍后刷新"}

def stock_search(q):
    """新浪搜索源, 覆盖A股/港股/美股代码与名称。"""
    text = fetch("https://suggest3.sinajs.cn/suggest/type=&key=" + urllib.parse.quote(q),
                 ttl=600, encoding="gbk", raw=True,
                 headers={"Referer": "https://finance.sina.com.cn"})
    out, codes = [], []
    if text:
        m = re.search(r'suggestvalue="([^"]*)"', text)
        if m and m.group(1):
            for part in m.group(1).split(";"):
                f = part.split(",")
                if len(f) >= 4 and f[3]:
                    code = f[3].lower()
                    kind = "hk" if code.startswith("hk") else "us" if code.startswith("us") else "a"
                    codes.append((kind, code, f[0]))
    quotes = tencent_quotes([c for _, c, _ in codes[:20]])
    for kind, code, name in codes[:20]:
        out.append(stock_item(kind, code, quotes.get(code), name=name))
    return out

# ---------------- 详情与走势 ----------------
def detail(kind, code):
    if kind == "crypto":
        data = fetch("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids="
                     + urllib.parse.quote(code) + "&price_change_percentage=24h", ttl=60)
        if isinstance(data, list) and data:
            d = data[0]
            return {"kind": kind, "code": code, "symbol": d["symbol"].upper(),
                    "name": d["name"], "title": display_name(d["symbol"].upper(), d["name"]),
                    "price": d.get("current_price"),
                    "change_pct": d.get("price_change_percentage_24h"),
                    "high": d.get("high_24h"), "low": d.get("low_24h"),
                    "market_cap": d.get("market_cap"), "rank": d.get("market_cap_rank"),
                    "currency": "USD", "time": d.get("last_updated")}
        return None
    q = tencent_quotes([code]).get(code)
    if not q:
        return None
    item = stock_item(kind, code, q)
    item.update({"open": q.get("open"), "prev_close": q.get("prev_close"),
                 "high": q.get("high"), "low": q.get("low"), "time": q.get("time")})
    return item

def series(kind, code, symbol, interval):
    """interval: minute / hour / day, 返回 [[时间戳毫秒, 价格], ...]"""
    pts = []
    if kind == "crypto":
        pair = (symbol or "").upper() + "USDT"
        iv = {"minute": "1m", "hour": "1h", "day": "1d"}[interval]
        limit = {"minute": 240, "hour": 168, "day": 90}[interval]
        data = fetch(f"https://data-api.binance.vision/api/v3/klines?symbol={pair}"
                     f"&interval={iv}&limit={limit}", ttl=60)
        if isinstance(data, list) and data:
            pts = [[int(k[0]), float(k[4])] for k in data]
        if not pts:  # 兜底 CoinGecko
            days = {"minute": 1, "hour": 7, "day": 90}[interval]
            d = fetch(f"https://api.coingecko.com/api/v3/coins/{urllib.parse.quote(code)}"
                      f"/market_chart?vs_currency=usd&days={days}", ttl=120)
            if isinstance(d, dict):
                pts = [[int(t), float(p)] for t, p in d.get("prices", [])]
    elif kind == "a":
        if interval == "minute":
            d = fetch(f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={code}", ttl=60)
            try:
                rows = d["data"][code]["data"]["data"]
                date = d["data"][code]["data"].get("date", "")
                base = datetime.strptime(str(date), "%Y%m%d").replace(tzinfo=timezone.utc) \
                    if date else datetime.now(timezone.utc)
                for row in rows:
                    hhmm, price = row.split()[:2]
                    t = base.replace(hour=int(hhmm[:2]), minute=int(hhmm[2:]))
                    pts.append([int(t.timestamp() * 1000), float(price)])
            except Exception:
                pts = []
        elif interval == "hour":
            d = fetch("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                      f"CN_MarketData.getKLineData?symbol={code}&scale=60&ma=no&datalen=120",
                      ttl=180)
            if isinstance(d, list):
                for k in d:
                    t = datetime.strptime(k["day"], "%Y-%m-%d %H:%M:%S")
                    pts.append([int(t.replace(tzinfo=timezone.utc).timestamp() * 1000),
                                float(k["close"])])
        else:
            d = fetch("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param="
                      f"{code},day,,,90,qfq", ttl=300)
            try:
                node = d["data"][code]
                rows = node.get("qfqday") or node.get("day") or []
                for k in rows:
                    t = datetime.strptime(k[0], "%Y-%m-%d")
                    pts.append([int(t.replace(tzinfo=timezone.utc).timestamp() * 1000),
                                float(k[2])])
            except Exception:
                pts = []
            if not pts:  # 兜底新浪日K
                d = fetch("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                          f"CN_MarketData.getKLineData?symbol={code}&scale=240&ma=no&datalen=90",
                          ttl=300)
                if isinstance(d, list):
                    for k in d:
                        try:
                            t = datetime.strptime(k["day"], "%Y-%m-%d")
                            pts.append([int(t.replace(tzinfo=timezone.utc).timestamp() * 1000),
                                        float(k["close"])])
                        except Exception:
                            pass
    else:  # 港股/美股: Yahoo 图表接口
        ysym = (code[2:].lstrip("0").zfill(4) + ".HK") if kind == "hk" else code[2:]
        iv, rng = {"minute": ("1m", "1d"), "hour": ("60m", "1mo"),
                   "day": ("1d", "3mo")}[interval]
        d = fetch(f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}"
                  f"?interval={iv}&range={rng}", ttl=120)
        try:
            res = d["chart"]["result"][0]
            stamps, closes = res["timestamp"], res["indicators"]["quote"][0]["close"]
            pts = [[int(t) * 1000, float(p)] for t, p in zip(stamps, closes) if p]
        except Exception:
            pts = []
    return pts

# ---------------- 大事件: 新闻 RSS 搜索, 站内详情 ----------------
def news_events(query, limit=12):
    url = ("https://www.bing.com/news/search?q=" + urllib.parse.quote(query)
           + "&format=rss")
    text = fetch(url, ttl=900, raw=True)
    events = []
    if not text:
        return events
    try:
        root = ET.fromstring(text)
    except Exception:
        return events
    for item in root.iter("item"):
        title = unescape(item.findtext("title") or "")
        source_el = item.find("source")
        if source_el is None:
            source_el = item.find("{https://www.bing.com/news/search?q=&format=rss}Source")
        source = source_el.text if source_el is not None and source_el.text else ""
        if not source:
            for el in item:
                if el.tag.endswith("}Source") and el.text:
                    source = el.text; break
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        desc = re.sub(r"<[^>]+>", "", unescape(item.findtext("description") or "")).strip()
        pub = item.findtext("pubDate") or ""
        try:
            dt = parsedate_to_datetime(pub)
            date_str, ts = dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)
        except Exception:
            date_str, ts = "", None
        events.append({"title": title, "source": source, "date": date_str,
                       "ts": ts, "summary": desc[:800], "link": urllib.parse.parse_qs(urllib.parse.urlparse(item.findtext("link") or "").query).get("url", [item.findtext("link") or ""])[0]})
        if len(events) >= limit * 3:
            break
    events.sort(key=lambda e: e["ts"] or 0, reverse=True)
    return events[:limit]

def event_price_change(pts, ts, days=1):
    """事件后N天价格变化百分比(事实数据, 不代表因果)。"""
    if not pts or not ts:
        return None
    before = [p for t, p in pts if t <= ts]
    after = [p for t, p in pts if t >= ts + days * 24 * 3600 * 1000]
    if not before or not after or before[-1] == 0:
        return None
    return round((after[0] - before[-1]) / before[-1] * 100, 2)

def event_stats(kind, code, symbol, name):
    """大事件后1天/7天平均涨跌; 数据不足如实返回 None, 不编造。"""
    items = news_events(f"{name or symbol} 价格")
    pts = series(kind, code, symbol, "day")
    for e in items:
        e["change_1d"] = event_price_change(pts, e.get("ts"), 1)
        e["change_7d"] = event_price_change(pts, e.get("ts"), 7)
        e["change_after"] = e["change_1d"]
    def avg(key):
        vals = [e[key] for e in items if e.get(key) is not None]
        return {"avg": round(sum(vals) / len(vals), 2) if vals else None,
                "count": len(vals)}
    return {"items": items, "after_1d": avg("change_1d"),
            "after_7d": avg("change_7d"),
            "note": "只是时间先后统计, 不代表因果; 数据不足时显示暂无"}

def rankings():
    """今日涨跌榜: 虚拟币(市值前100内)与A股(全市场排序)。"""
    out = {"crypto": {"up": [], "down": []}, "a": {"up": [], "down": []}}
    items = [i for i in crypto_list(1, 100)["items"] if i.get("change_pct") is not None]
    items.sort(key=lambda i: i["change_pct"], reverse=True)
    out["crypto"] = {"up": items[:10], "down": items[-10:][::-1]}
    for key, asc in (("up", 0), ("down", 1)):
        url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"Market_Center.getHQNodeData?page=1&num=10&sort=changepercent&asc={asc}"
               "&node=hs_a&symbol=&_s_r_a=page")
        data = fetch(url, ttl=180, encoding="gbk")
        if isinstance(data, list):
            out["a"][key] = [{"kind": "a", "code": d["symbol"], "symbol": d["code"],
                              "name": d["name"], "title": f"{d['code']} · {d['name']}",
                              "price": float(d["trade"]) if d.get("trade") else None,
                              "change_pct": d.get("changepercent"),
                              "currency": "CNY"} for d in data]
    return out

def watchlist_items(page=1, per=100):
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0]
        rows = c.execute("SELECT * FROM watchlist ORDER BY id LIMIT ? OFFSET ?",
                         (per, (page - 1) * per)).fetchall()
    quotes = tencent_quotes([r["code"] for r in rows if r["kind"] != "crypto"])
    items = []
    for r in rows:
        if r["kind"] == "crypto":
            d = detail(r["kind"], r["code"])
        elif r["code"] in quotes:
            d = stock_item(r["kind"], r["code"], quotes[r["code"]], name=r["name"])
        else:
            d = None
        item = d or {"kind": r["kind"], "code": r["code"], "symbol": r["symbol"],
                     "name": r["name"], "price": None, "change_pct": None,
                     "title": display_name(r["symbol"], r["name"]) if r["kind"] == "crypto"
                              else f"{r['symbol']} · {r['name']}",
                     "currency": {"a": "CNY", "hk": "HKD"}.get(r["kind"], "USD")}
        item.update({"alert_pct": r["alert_pct"], "buy_price": r["buy_price"],
                     "qty": r["qty"]})
        if item.get("price") and r["buy_price"] and r["qty"]:
            item["pnl"] = round((item["price"] - r["buy_price"]) * r["qty"], 2)
            item["pnl_pct"] = round((item["price"] / r["buy_price"] - 1) * 100, 2)
        else:
            item["pnl"] = item["pnl_pct"] = None
        item["alert_hit"] = bool(r["alert_pct"] and item.get("change_pct") is not None
                                 and abs(item["change_pct"]) >= r["alert_pct"])
        items.append(item)
    # 近7天小走势线: 并行取日线, 最多等4秒, 超时/失败留空不拖慢页面
    try:
        from concurrent.futures import ThreadPoolExecutor
        def _spark(it):
            pts = series(it["kind"], it["code"], it["symbol"], "day")
            return [[t, v] for t, v in pts[-7:]]
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(_spark, it) for it in items]
            for it, fu in zip(items, futs):
                try:
                    it["spark"] = fu.result(timeout=4)
                except Exception:
                    it["spark"] = []
    except Exception:
        for it in items:
            it.setdefault("spark", [])
    return {"items": items, "page": page, "total": total,
            "pages": math.ceil(total / per) if total else 1,
            "has_next": page * per < total}

def positions_items():
    """模拟持仓: 补现价算成本/市值/盈亏。只模拟, 不用真钱。"""
    init_db()
    with db() as c:
        rows = c.execute("SELECT * FROM positions ORDER BY id").fetchall()
    quotes = tencent_quotes([r["code"] for r in rows if r["kind"] != "crypto"])
    items = []
    for r in rows:
        if r["kind"] == "crypto":
            d = detail(r["kind"], r["code"])
        elif r["code"] in quotes:
            d = stock_item(r["kind"], r["code"], quotes[r["code"]], name=r["name"])
        else:
            d = None
        price = d.get("price") if d else None
        cost = round(r["buy_price"] * r["qty"], 2)
        item = {"id": r["id"], "kind": r["kind"], "code": r["code"],
                "symbol": r["symbol"], "name": r["name"],
                "title": (d or {}).get("title") or f"{r['symbol']} · {r['name']}",
                "buy_price": r["buy_price"], "qty": r["qty"],
                "price": price, "change_pct": (d or {}).get("change_pct"),
                "currency": (d or {}).get("currency") or
                            {"a": "CNY", "hk": "HKD"}.get(r["kind"], "USD"),
                "cost": cost,
                "value": round(price * r["qty"], 2) if price else None,
                "pnl": round((price - r["buy_price"]) * r["qty"], 2) if price else None,
                "pnl_pct": round((price / r["buy_price"] - 1) * 100, 2)
                           if price and r["buy_price"] else None}
        items.append(item)
    return {"items": items}

def daily_report_html():
    """一键导出日报: 自选行情 + 大事件 + 情绪, 一页可打印HTML。"""
    from html import escape as he
    watch = watchlist_items(1, 100)["items"]
    events = news_events("股市 虚拟货币 市场", limit=10)
    fng = fear_greed()
    cur = {"CNY": "¥", "HKD": "HK$", "USD": "$"}
    def pct(v):
        if v is None: return "—"
        return f'<span style="color:{"#0a8a4a" if v >= 0 else "#d43a2f"}">{v:+.2f}%</span>'
    rows = "".join(
        f"<tr><td>{he(i['title'])}</td><td>{cur.get(i['currency'],'$')}"
        f"{i['price'] if i['price'] is not None else '暂时读不到'}</td>"
        f"<td>{pct(i.get('change_pct'))}</td>"
        f"<td>{pct(i.get('pnl_pct')) if i.get('pnl_pct') is not None else '—'}</td></tr>"
        for i in watch) or '<tr><td colspan="4">暂无自选</td></tr>'
    ev = "".join(f"<li><b>{he(e['title'])}</b> <span style='color:#777'>"
                 f"{he(e['date'])} {he(e['source'])}</span></li>" for e in events) \
         or "<li>暂时读不到新闻</li>"
    today = datetime.now().strftime("%Y-%m-%d")
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>观澜日报 {today}</title><style>body{{font-family:sans-serif;max-width:820px;
margin:40px auto;padding:0 20px;color:#111}}table{{width:100%;border-collapse:collapse}}
td,th{{border-bottom:1px solid #eee;padding:10px 6px;text-align:left}}li{{margin:10px 0;
line-height:1.6}}footer{{color:#666;font-size:13px;margin-top:36px;line-height:1.7}}</style>
</head><body><h1>观澜日报</h1><p style="color:#666">{today} · 股票与虚拟货币现价及大事件报道</p>
<h2>自选行情</h2><table><tr><th>标的</th><th>现价</th><th>今日涨跌</th><th>模拟持仓盈亏</th></tr>{rows}</table>
<h2>市场情绪</h2><p>虚拟币恐惧 / 贪婪指数: {fng['value'] if fng['value'] is not None else '暂时读不到'} {he(fng['label'])}</p>
<h2>大事件</h2><ul>{ev}</ul>
<footer>只汇总公开事实, 不提供投资建议。价格可涨可跌, 可能损失本金, 请自行判断。</footer>
</body></html>"""

# ---------------- 恐惧贪婪 / 推荐 / 日历 ----------------
def fear_greed():
    d = fetch("https://api.alternative.me/fng/?limit=31", ttl=1800)
    rows = (d or {}).get("data", []) if isinstance(d, dict) else []
    cn = {"Extreme Fear": "极度恐惧", "Fear": "恐惧", "Neutral": "中性",
          "Greed": "贪婪", "Extreme Greed": "极度贪婪"}
    hist = [{"value": int(r["value"]), "ts": int(r["timestamp"]) * 1000}
            for r in reversed(rows)]
    if not rows:
        return {"value": None, "label": "暂时读不到", "history": []}
    return {"value": int(rows[0]["value"]),
            "label": cn.get(rows[0]["value_classification"], rows[0]["value_classification"]),
            "history": hist}

def recommendations():
    out = {"crypto": [], "a": [], "hk": [], "us": []}
    try:
        page = random.randint(1, 10)
        items = crypto_list(page, 20)["items"]
        out["crypto"] = random.sample(items, min(4, len(items)))
    except Exception:
        pass
    try:
        items = a_share_list(random.randint(1, 30), 20)["items"]
        out["a"] = random.sample(items, min(4, len(items)))
    except Exception:
        pass
    try:
        items = hk_list(random.randint(1, 5), 20)["items"]
        out["hk"] = random.sample(items, min(4, len(items)))
    except Exception:
        pass
    try:
        items = us_list(random.randint(1, 30), 20)["items"]
        out["us"] = random.sample(items, min(4, len(items)))
    except Exception:
        pass
    return out

def calendar_events():
    """宏观日程: 从报道标题提取未来日期, 只留将要发生的, 按日期排序。"""
    from datetime import date, timedelta
    today = date.today()
    out, seen = [], set()
    for q in ("CPI 美联储 议息 日程", "财报 发布 日程 本周", "经济数据 发布 日程"):
        for e in news_events(q, limit=15):
            if e["title"] in seen:
                continue
            seen.add(e["title"])
            m = re.search(r"(\d{1,2})月(\d{1,2})日", e["title"])
            d = None
            if m:
                try:
                    d = date(today.year, int(m.group(1)), int(m.group(2)))
                    if d < today - timedelta(days=180):
                        d = date(today.year + 1, d.month, d.day)
                except ValueError:
                    d = None
            if d and today <= d <= today + timedelta(days=180):
                e = dict(e, date=d.isoformat())
                out.append(e)
    # 官方已公布宏观日程(BLS/BEA/美联储), 日期为公布日
    sched = [
        ("2026-12-15", "美国11月PPI将于12月15日公布", "美国劳工统计局 bls.gov",
         "https://www.bls.gov/schedule/news_release/ppi.htm", "生产者价格指数, 衡量生产端通胀, 美东时间上午8:30公布。"),
        ("2026-12-23", "美国11月PCE物价指数与三季度GDP公布", "美国经济分析局 bea.gov",
         "https://www.bea.gov/news/schedule", "PCE是美联储偏好的通胀指标, 与GDP第三次估值同日公布。"),
        ("2026-12-30", "美联储12月议息会议纪要公布", "美联储 federalreserve.gov",
         "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", "会议纪要在决议后三周公布。"),
        ("2027-01-08", "美国12月非农就业报告公布", "美国劳工统计局 bls.gov",
         "https://www.bls.gov/schedule/news_release/empsit.htm", "就业形势报告, 含新增就业与失业率。"),
        ("2027-01-13", "美国12月CPI公布", "美国劳工统计局 bls.gov",
         "https://www.bls.gov/schedule/news_release/cpi.htm", "消费者价格指数, 衡量通胀。"),
        ("2027-01-14", "美国12月PPI公布", "美国劳工统计局 bls.gov",
         "https://www.bls.gov/schedule/news_release/ppi.htm", "生产者价格指数。"),
        ("2027-01-28", "美国12月PCE物价指数与四季度GDP公布", "美国经济分析局 bea.gov",
         "https://www.bea.gov/news/schedule", "PCE通胀与GDP初值同日公布。"),
        ("2027-02-05", "美国1月非农就业报告公布", "美国劳工统计局 bls.gov",
         "https://www.bls.gov/schedule/news_release/empsit.htm", "就业形势报告。"),
        ("2027-02-11", "美国1月CPI公布", "美国劳工统计局 bls.gov",
         "https://www.bls.gov/schedule/news_release/cpi.htm", "消费者价格指数。"),
        ("2027-02-12", "美国1月PPI公布", "美国劳工统计局 bls.gov",
         "https://www.bls.gov/schedule/news_release/ppi.htm", "生产者价格指数。"),
    ]
    for d, title, source, link, summary in sched:
        dd = date.fromisoformat(d)
        if today - timedelta(days=31) <= dd <= today + timedelta(days=180):
            out.append({"title": title, "source": source, "date": d,
                        "ts": None, "summary": summary, "link": link})
    # 美联储已公布的 FOMC 会议日程(决策公布日), 来源 federalreserve.gov
    for d in ("2027-01-27","2027-03-17","2027-04-28","2027-06-09",
              "2027-07-28","2027-09-15","2027-10-27","2027-11-17"):
        dd = date.fromisoformat(d)
        if today <= dd <= today + timedelta(days=180):
            out.append({"title": "美联储 FOMC 议息会议 · 利率决议公布",
                        "source": "美联储日程", "date": d, "ts": None,
                        "summary": "美联储公布利率决议, 可能影响股票与虚拟币价格。",
                        "link": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"})
    out.sort(key=lambda e: e["date"])
    return out[:20]

# ---------------- 前端页面(多页面, 简洁黑白灰, 涨跌红绿) ----------------
PAGE = r"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>观澜 · 股票与虚拟货币现价及大事件报道系统</title><style>
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#111;background:#fff}
a{color:#111;text-decoration:none}header{border-bottom:1px solid #ddd;padding:14px 20px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
header .name{font-size:18px;font-weight:700}header input{flex:1;min-width:180px;padding:8px 12px;border:1px solid #ccc;border-radius:6px;font-size:14px}
nav{display:flex;gap:6px;padding:10px 20px;border-bottom:1px solid #eee;flex-wrap:wrap;position:relative}
nav a,nav button{padding:7px 14px;border-radius:999px;font-size:15px;background:none;border:0;cursor:pointer;color:#111}
nav a.on{background:#111;color:#fff}.drop{position:absolute;top:48px;background:#fff;border:1px solid #ddd;border-radius:8px;padding:6px;z-index:9;box-shadow:0 8px 24px rgba(0,0,0,.08)}
.drop a{display:block;border-radius:6px}
.ticker{background:#111;color:#fff;overflow:hidden;white-space:nowrap;padding:7px 0;font-size:14px}
.ticker span{display:inline-block;padding:0 18px;animation:roll 40s linear infinite}
@keyframes roll{from{transform:translateX(0)}to{transform:translateX(-50%)}}
main{max-width:980px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:34px;margin:0 0 8px}h2{font-size:22px;margin:34px 0 12px}h3{font-size:17px;margin:24px 0 8px}
p{line-height:1.75;color:#333}.sub{color:#666}.up{color:#0a8a4a}.down{color:#d43a2f}
.row{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:13px 2px;border-bottom:1px solid #eee}
.row .t{font-weight:600}.row .p{text-align:right}.small{font-size:13px;color:#777}
.tabs{display:flex;gap:6px;margin:16px 0;flex-wrap:wrap}.tabs button{padding:7px 16px;border:1px solid #ccc;background:#fff;border-radius:999px;cursor:pointer;font-size:14px}
.tabs button.on{background:#111;color:#fff;border-color:#111}.tabs button.btn{background:#111;color:#fff}
.pager{display:flex;gap:10px;align-items:center;margin:18px 0}.pager button{padding:7px 16px;border:1px solid #ccc;background:#fff;border-radius:6px;cursor:pointer}
.pager button:disabled{opacity:.35;cursor:default}
table.cal{width:100%;border-collapse:collapse;table-layout:fixed}table.cal td,table.cal th{border:1px solid #eee;padding:6px;vertical-align:top;height:74px}table.cal th{height:auto;background:#fafafa;font-size:13px}
.btn{padding:8px 18px;border:1px solid #111;background:#111;color:#fff;border-radius:6px;cursor:pointer}
.btn.ghost{background:#fff;color:#111}
.price{font-size:42px;font-weight:700;margin:10px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:0 28px}
.stat{padding:12px 0;border-bottom:1px solid #eee}.stat b{display:block;font-size:18px;margin-top:4px}
canvas{width:100%;height:280px;display:block}.tip{position:absolute;background:#111;color:#fff;padding:6px 10px;border-radius:6px;font-size:13px;pointer-events:none;display:none;z-index:5}
footer{border-top:1px solid #ddd;padding:22px 20px;color:#666;font-size:13px;line-height:1.7;max-width:980px;margin:0 auto}
input[type=range]{width:100%}
.pos-card{border:1px solid #e5e5e5;border-radius:12px;padding:18px;margin:14px 0}
.pos-head{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap}
.pos-pnl{font-size:26px;font-weight:700;text-align:right}
.pos-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px 24px;margin-top:14px}
.pos-grid .stat{border-bottom:0;padding:4px 0}
.form{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:12px 0}
.form input,.form select{padding:8px 10px;border:1px solid #ccc;border-radius:6px;font-size:14px}
.spark-wrap{position:relative;width:140px;margin-top:8px}
canvas.spark{width:140px;height:40px}
.pay-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:0 28px}.ctl{display:flex;gap:6px;flex-wrap:wrap;align-items:center}.ctl input{width:86px;padding:6px 8px;border:1px solid #ccc;border-radius:6px;font-size:13px}.alert{color:#d43a2f;font-weight:700}.hit{border-left:3px solid #d43a2f;padding-left:10px}.tag{font-size:12px;border:1px solid #ccc;border-radius:999px;padding:2px 9px;color:#555}
</style></head><body>
<header><a class="name" href="/">观澜</a><span class="small">股票与虚拟货币现价及大事件报道系统</span>
<input id="q" placeholder="搜索代码或名称, 如 ETH / 600519 / 茅台 / AAPL" onkeydown="if(event.key==='Enter')location.href='/search?q='+encodeURIComponent(this.value)"></header>
<nav id="nav"></nav><div class="ticker" id="ticker"><span>行情加载中</span></div>
<main id="main">加载中</main>
<footer>风险警告: 资本面临风险, 价格可涨可跌, 可能损失本金。本系统只是信息报道工具, 不是金融服务公司, 未获金融监管授权, 不是投资顾问或经纪商; 内容是面向所有人的公开信息, 不是个人推荐, 不考虑个人情况。过去表现不代表未来, 请自行判断。数据来源为公开行情与新闻接口, 可能延迟或暂时读不到。</footer>
<script>
const $=s=>document.querySelector(s), main=$('#main');
const fmt=(v,c)=>v==null?'—':(c==='CNY'?'¥':c==='HKD'?'HK$':'$')+Number(v).toLocaleString('en-US',{maximumFractionDigits:v<1?6:2});
const pct=v=>v==null?'':`<span class="${v>=0?'up':'down'}">${v>=0?'+':''}${Number(v).toFixed(2)}%</span>`;
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const hostOf=u=>{try{return new URL(u).hostname}catch(e){return ''}};
const srcLabel=e=>[e.source,hostOf(e.link)].filter(Boolean).join(' · ');
async function api(u,opt){const r=await fetch(u,opt);return r.json()}
const NAV=[['市场新闻','/'],['市场','/market'],['我的市场','/watchlist'],['日历','/calendar'],['数据','/data']];
$('#nav').innerHTML=NAV.map(([t,u])=>`<a href="${u}" class="${location.pathname===u?'on':''}">${t}</a>`).join('')
 +`<button onclick="toggleLearn(event)">学习 ▾</button><div class="drop" id="learnDrop" style="display:none;left:340px">
 ${[['投资基础指南','basics'],['期权策略入门','options'],['回报可视化工具','payoff'],['我们如何核实数据','data'],['名词表','glossary'],['关于本系统','about']]
 .map(([t,u])=>`<a href="/learn/${u}">${t}</a>`).join('')}</div>`;
function toggleLearn(e){e.stopPropagation();const d=$('#learnDrop');d.style.display=d.style.display==='none'?'block':'none'}
document.addEventListener('click',()=>{const d=$('#learnDrop');if(d)d.style.display='none'});
api('/api/ticker').then(d=>{if(d.items&&d.items.length){const s=d.items.map(i=>`${esc(i.title)} ${fmt(i.price,i.currency)}&nbsp;${pct(i.change_pct)}`).join('&nbsp;&nbsp;·&nbsp;&nbsp;');
$('#ticker').innerHTML=`<span>${s}&nbsp;&nbsp;·&nbsp;&nbsp;${s}</span>`}});
function rowHtml(i,extra=''){return `<div class="row"><div><a class="t" href="/asset?kind=${i.kind}&code=${encodeURIComponent(i.code)}&symbol=${encodeURIComponent(i.symbol)}">${esc(i.title)}</a>
<div class="small">${{crypto:'虚拟币',a:'A股',hk:'港股',us:'美股'}[i.kind]||''}${i.rank?' · 市值排名 '+i.rank:''}</div></div>
<div class="p"><b>${fmt(i.price,i.currency)}</b><div>${pct(i.change_pct)}</div></div>
<button class="btn ghost" onclick="addWatchRow(this,'${i.kind}','${i.code}','${esc(i.symbol)}','${esc(i.name)}')">加入自选</button>${extra}</div>`}
window.addWatchRow=async(btn,kind,code,symbol,name)=>{btn.disabled=true;btn.textContent='添加中';
await api('/api/watchlist',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({kind,code,symbol,name})});btn.textContent='已加入'};
function pagerHtml(page,pages,hasNext,fn){return `<div class="pager"><button ${page<=1?'disabled':''} onclick="${fn}(${page-1})">上一页</button>
<span>第 ${page}${pages?' / '+pages:''} 页</span><button ${!hasNext?'disabled':''} onclick="${fn}(${page+1})">下一页</button></div>`}
let watchPage=1;
async function renderWatch(el,page=1){watchPage=page;const d=await api('/api/watchlist?page='+page);
el.innerHTML=(d.items.length?d.items.map(i=>rowHtml(i)).join(''):'<p class="sub">暂无自选, 去市场页添加。</p>')
+pagerHtml(d.page,d.pages,d.has_next,'renderWatchPage')}
window.renderWatchPage=p=>renderWatch($('#watch'),p);

async function home(){main.innerHTML=`<h1>市场新闻</h1><p class="sub">股票与虚拟币现价、近期大事件与市场情绪, 只汇总事实。</p>
<p><a class="btn" href="/api/report">一键导出日报</a> <a class="btn ghost" href="/rankings">今日涨跌榜</a></p><h2>关注</h2><div id="watch">加载中</div><h2>头条事件</h2><div id="head">加载中</div>
<h2>接下来</h2><div id="cal">加载中</div>`;
renderWatch($('#watch'));
const ev=await api('/api/events?q='+encodeURIComponent('股市 虚拟货币 市场'));
$('#head').innerHTML=ev.items.slice(0,6).map((e,i)=>eventRow(e,i)).join('')||'<p class="sub">暂时读不到新闻。</p>';
window._events=ev.items;
const cal=await api('/api/calendar');
$('#cal').innerHTML=cal.items.slice(0,6).map((e,i)=>eventRow(e,100+i)).join('')||'<p class="sub">暂时读不到日程报道。</p>';
window._cal=cal.items}
function eventRow(e,i){return `<div class="row"><div><a class="t" href="javascript:openEvent(${i})">${esc(e.title)}</a>
<div class="small">${esc(e.date)} ${esc(srcLabel(e))}</div></div>
<div>${e.change_1d!=null?`<span class="small">1天后</span> ${pct(e.change_1d)} `:''}${e.change_7d!=null?`<span class="small">7天后</span> ${pct(e.change_7d)}`:e.change_after!=null?`<span class="small">事件后</span> ${pct(e.change_after)}`:''}</div></div>`}
window.openEvent=i=>{const e=i>=100?window._cal[i-100]:window._events[i];sessionStorage.setItem('event',JSON.stringify(e));location.href='/event'};

let mKind='crypto',mPage=1;
async function market(){main.innerHTML=`<h1>市场</h1>
<p><input id="mq" placeholder="搜索代码或名称, 如 ETH / 600519 / 茅台 / AAPL" style="width:min(480px,80%);padding:9px 12px;border:1px solid #ccc;border-radius:6px" onkeydown="if(event.key==='Enter')location.href='/search?q='+encodeURIComponent(this.value)">
<button class="btn" onclick="location.href='/search?q='+encodeURIComponent(document.getElementById('mq').value)">搜索</button></p>
<div class="tabs">${[['crypto','虚拟币'],['a','A股'],['hk','港股'],['us','美股']].map(([k,t])=>
`<button class="${mKind===k?'on':''}" onclick="mKind='${k}';mPage=1;market()">${t}</button>`).join('')}</div>
<div id="list">加载中</div>`;loadList(mPage)}
window.loadList=async p=>{mPage=p;$('#list').innerHTML='加载中';
const d=await api(`/api/list?kind=${mKind}&page=${p}`);
$('#list').innerHTML=`<p class="small">${esc(d.note||'')}</p>`+(d.items.map(i=>rowHtml(i)).join('')||'<p class="sub">暂时读不到数据。</p>')
+pagerHtml(d.page,d.pages,d.has_next,'loadList')};

let watchTab='list';
function watchRow(i){const hit=i.alert_hit;
const head=`<a class="t" href="/asset?kind=${i.kind}&code=${encodeURIComponent(i.code)}&symbol=${encodeURIComponent(i.symbol)}">${esc(i.title)}</a>
${hit?'<span class="alert"> 提醒: 今日涨跌已达设定</span>':''}
<div class="small">${{crypto:'虚拟币',a:'A股',hk:'港股',us:'美股'}[i.kind]||''}</div>`;
let ctl='';
if(watchTab==='alert')ctl=`<div class="ctl" style="margin-top:8px"><span class="small">今日涨跌达到</span>
<input id="al-${i.kind}-${i.code}" type="number" step="0.1" min="0" value="${i.alert_pct??''}" placeholder="如 3"><span class="small">% 时标红提醒</span>
<button class="btn ghost" onclick="saveWatch('${i.kind}','${i.code}')">保存</button></div>`;
else if(watchTab==='pos')ctl='';
else ctl=`<div class="ctl" style="margin-top:8px"><button class="btn ghost" onclick="removeWatch('${i.kind}','${i.code}')">移除</button></div>`;
const spark=(i.spark&&i.spark.length>1)?`<div class="spark-wrap"><canvas class="spark" data-spark='${JSON.stringify(i.spark)}' data-cur="${i.currency}"></canvas><div class="small">近7天</div></div>`:'';
return `<div class="row ${hit?'hit':''}" style="align-items:flex-start"><div style="flex:1;min-width:200px">${head}${spark}${ctl}</div>
<div class="p"><b>${fmt(i.price,i.currency)}</b><div>${pct(i.change_pct)}</div></div></div>`}
function drawSparks(){document.querySelectorAll('canvas.spark').forEach(cv=>{
let pts;try{pts=JSON.parse(cv.dataset.spark)}catch(e){return}
if(!pts||pts.length<2)return;
const ctx=cv.getContext('2d'),W=cv.width=280,H=cv.height=80;
const vs=pts.map(x=>x[1]),min=Math.min(...vs),max=Math.max(...vs),rg=(max-min)||1;
const X=i=>6+(W-12)*i/(pts.length-1),Y=v=>8+(H-16)*(1-(v-min)/rg);
const up=vs[vs.length-1]>=vs[0];
ctx.beginPath();pts.forEach((x,i)=>i?ctx.lineTo(X(i),Y(x[1])):ctx.moveTo(X(i),Y(x[1])));
ctx.strokeStyle=up?'#0a8a4a':'#d43a2f';ctx.lineWidth=3;ctx.stroke();
cv.onmousemove=e=>{const r=cv.getBoundingClientRect();
let tip=cv.parentElement.querySelector('.tip');
if(!tip){tip=document.createElement('div');tip.className='tip';cv.parentElement.appendChild(tip)}
const i=Math.max(0,Math.min(pts.length-1,Math.round((e.clientX-r.left)/r.width*(pts.length-1))));
const d=new Date(pts[i][0]);
tip.textContent=(d.getMonth()+1)+'/'+d.getDate()+'  '+fmt(pts[i][1],cv.dataset.cur);
tip.style.display='block';tip.style.left=Math.min(r.width-110,e.clientX-r.left+10)+'px';
tip.style.top=(e.clientY-r.top-28)+'px'};
cv.onmouseleave=()=>{ctx.clearRect(0,0,W,H);ctx.drawImage(snap,0,0);const t=cv.parentElement.querySelector('.tip');if(t)t.style.display='none'}})}
async function watchlistPage(){main.innerHTML=`<h1>我的市场</h1>
<div class="tabs">${[['list','自选列表'],['alert','价格提醒'],['pos','持仓模拟']].map(([k,t])=>
`<button class="${watchTab===k?'on':''}" onclick="watchTab='${k}';watchlistPage()">${t}</button>`).join('')}</div>
${watchTab==='alert'?'<p class="sub">今日涨跌达到设定百分比时标红提醒。</p>':watchTab==='pos'?'<p class="sub">填买入价和数量自动算盈亏, 只是模拟, 不用真钱。</p>':'<p><a class="btn" href="/api/report">一键导出日报</a></p>'}
<div id="watch">加载中</div>`;
const d=await api('/api/watchlist?page=1&per=100');window._watchItems=d.items;
if(watchTab==='pos'){renderPositions();return}
$('#watch').innerHTML=d.items.length?d.items.map(watchRow).join(''):'<p class="sub">暂无自选。</p>';drawSparks()}
window.saveWatch=async(kind,code)=>{const cur=(window._watchItems||[]).find(i=>i.kind===kind&&i.code===code)||{};
const v=(id,old)=>{const el=document.getElementById(id);if(!el)return old??null;
const x=parseFloat(el.value);return isNaN(x)?null:x};
await api('/api/watchlist/update',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({kind,code,alert_pct:v(`al-${kind}-${code}`,cur.alert_pct),
buy_price:v(`bp-${kind}-${code}`,cur.buy_price),qty:v(`qt-${kind}-${code}`,cur.qty)})});watchlistPage()};
window.removeWatch=async(kind,code)=>{await api('/api/watchlist',{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind,code})});watchlistPage()};
const KIND={crypto:'虚拟币',a:'A股',hk:'港股',us:'美股'};
window._posPick=null;window._posEdit=null;
async function renderPositions(){
const d=await api('/api/positions');const items=d.items||[];window._positions=items;
const tot={};items.forEach(i=>{const t=tot[i.currency]=tot[i.currency]||{cost:0,value:0,pnl:0};
t.cost+=i.cost||0;t.value+=i.value||0;t.pnl+=i.pnl||0});
const totHtml=Object.entries(tot).map(([c,t])=>`<div class="stat"><span class="small">合计(${c}) 成本 ${fmt(t.cost,c)} · 市值 ${fmt(t.value,c)}</span>
<b class="${t.pnl>=0?'up':'down'}">盈亏 ${t.pnl>=0?'+':''}${fmt(t.pnl,c)}</b></div>`).join('');
const watchOpts=(window._watchItems||[]).map((i,idx)=>`<option value="${idx}">${esc(i.title)}</option>`).join('');
const form=`<h2>添加模拟持仓</h2>
<div class="form"><select id="posWatch" onchange="pickWatch(this.value)"><option value="">从自选选择…</option>${watchOpts}</select>
<input id="posQ" placeholder="或搜索代码/名称" style="min-width:180px">
<button class="btn ghost" onclick="searchPos()">搜索</button></div>
<div id="posRes"></div>
<div class="form"><span id="posPickName" class="small">${window._posPick?('已选: '+esc(window._posPick.title)):'还没选标的'}</span>
<input id="posBuy" type="number" step="any" min="0" placeholder="买入价">
<input id="posQty" type="number" step="any" min="0" placeholder="数量">
<button class="btn" onclick="addPos()">添加</button><span id="posMsg" class="small"></span></div>`;
const cards=items.map(i=>{
const editing=window._posEdit===i.id;
const grid=[['买入价',fmt(i.buy_price,i.currency)],['数量',i.qty],['现价',fmt(i.price,i.currency)],
['成本',fmt(i.cost,i.currency)],['市值',fmt(i.value,i.currency)],['今日涨跌',pct(i.change_pct)||'—']]
.map(([t,v])=>`<div class="stat"><span class="small">${t}</span><b>${v}</b></div>`).join('');
const edit=editing?`<div class="form"><input id="eb-${i.id}" type="number" step="any" min="0" value="${i.buy_price}">
<input id="eq-${i.id}" type="number" step="any" min="0" value="${i.qty}">
<button class="btn" onclick="savePos(${i.id})">保存</button>
<button class="btn ghost" onclick="window._posEdit=null;renderPositions()">取消</button></div>`:'';
return `<div class="pos-card"><div class="pos-head">
<div><a class="t" style="font-weight:600;font-size:18px" href="/asset?kind=${i.kind}&code=${encodeURIComponent(i.code)}&symbol=${encodeURIComponent(i.symbol)}">${esc(i.title)}</a>
 <span class="tag">${KIND[i.kind]||i.kind}</span></div>
<div class="pos-pnl ${i.pnl==null?'':(i.pnl>=0?'up':'down')}">${i.pnl==null?'—':((i.pnl>=0?'+':'')+fmt(i.pnl,i.currency))}
<div class="small" style="font-weight:400">${i.pnl_pct==null?'':((i.pnl_pct>=0?'+':'')+i.pnl_pct.toFixed(2)+'%')}</div></div></div>
<div class="pos-grid">${grid}</div>${edit}
<div class="form"><button class="btn ghost" onclick="window._posEdit=${i.id};renderPositions()">修改</button>
<button class="btn ghost" onclick="delPos(${i.id})">删除</button></div></div>`}).join('');
$('#watch').innerHTML=(totHtml?`<div class="grid">${totHtml}</div>`:'')+form
+(cards||'<p class="sub">暂无模拟持仓, 在上面添加一笔。</p>')}
window.pickWatch=idx=>{if(idx==='')return;const i=window._watchItems[+idx];
window._posPick={kind:i.kind,code:i.code,symbol:i.symbol,name:i.name,title:i.title};
$('#posPickName').textContent='已选: '+i.title;
if(i.price)$('#posBuy').value=i.price};
window.searchPos=async()=>{const q=$('#posQ').value.trim();if(!q)return;
$('#posRes').innerHTML='搜索中…';
const d=await api('/api/search?q='+encodeURIComponent(q));
const all=[...(d.crypto||[]),...(d.stocks||[])];window._posRes=all;
$('#posRes').innerHTML=all.length?all.slice(0,10).map((i,idx)=>
`<div class="row"><div><b>${esc(i.title)}</b> <span class="tag">${KIND[i.kind]||i.kind}</span></div>
<div>${fmt(i.price,i.currency)} <button class="btn ghost" onclick="pickRes(${idx})">选这个</button></div></div>`).join('')
:'<p class="sub">没有找到, 换个代码或名称。</p>'};
window.pickRes=idx=>{const i=window._posRes[idx];
window._posPick={kind:i.kind,code:i.code,symbol:i.symbol,name:i.name,title:i.title};
$('#posPickName').textContent='已选: '+i.title;
if(i.price)$('#posBuy').value=i.price};
window.addPos=async()=>{const bp=parseFloat($('#posBuy').value),qt=parseFloat($('#posQty').value);
if(!window._posPick){$('#posMsg').textContent='先选标的';return}
if(!(bp>0)||!(qt>0)){$('#posMsg').textContent='买入价和数量必须大于0';return}
const r=await api('/api/positions',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({...window._posPick,buy_price:bp,qty:qt})});
if(r.error){$('#posMsg').textContent=r.error;return}
window._posPick=null;renderPositions()};
window.savePos=async id=>{const bp=parseFloat(document.getElementById('eb-'+id).value);
const qt=parseFloat(document.getElementById('eq-'+id).value);
if(!(bp>0)||!(qt>0)){alert('买入价和数量必须大于0');return}
await api('/api/positions',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({id,buy_price:bp,qty:qt})});
window._posEdit=null;renderPositions()};
window.delPos=async id=>{await api('/api/positions',{method:'DELETE',
headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});renderPositions()};

let rankKind='crypto';
async function rankingsPage(){dataTab='rank';dataPage()}
async function renderRankings(){$('#dataBody').innerHTML=`<p class="sub">今日涨幅前十与跌幅前十, 只列事实。</p>
<div class="tabs">${[['crypto','虚拟币'],['a','A股']].map(([k,t])=>
`<button class="${rankKind===k?'on':''}" onclick="rankKind='${k}';dataPage()">${t}</button>`).join('')}</div>
<div id="rank">加载中</div>`;
const d=await api('/api/rankings');const r=d[rankKind];
if(!$('#rank'))return;
$('#rank').innerHTML='<h2>涨幅前十</h2>'+(r.up.map(i=>rowHtml(i)).join('')||'<p class="sub">暂时读不到。</p>')
+'<h2>跌幅前十</h2>'+(r.down.map(i=>rowHtml(i)).join('')||'<p class="sub">暂时读不到。</p>')}

let calMonth=null;
async function calendarPage(){if(!calMonth){const n=new Date();calMonth=new Date(n.getFullYear(),n.getMonth(),1)}
main.innerHTML=`<h1>日历</h1><p class="sub">宏观数据、议息与财报等日程，标注在对应日期上。点日期看当天事项。</p><div id="cal">加载中</div>`;
const cal=await api('/api/calendar');window._cal=cal.items;renderCal()}
function calShort(t){const m=t.match(/(PPI|PCE|CPI|GDP|非农|议息|纪要)/);return m?m[1]:t.slice(0,6)}
function calKind(t){return /议息|纪要|FOMC/.test(t)?['央行议息','#7c3aed']:['宏观数据','#2563eb']}
function renderCal(){const y=calMonth.getFullYear(),m=calMonth.getMonth();
const first=new Date(y,m,1),start=(first.getDay()+6)%7,days=new Date(y,m+1,0).getDate();
const prevDays=new Date(y,m,0).getDate(),today=new Date(),byDay={};
(window._cal||[]).forEach((e,i)=>{if(e.date){const d=new Date(e.date+'T00:00:00');if(d.getFullYear()===y&&d.getMonth()===m){(byDay[d.getDate()]=byDay[d.getDate()]||[]).push(i)}}});
let cells=[];
for(let k=0;k<start;k++)cells.push(`<td style="color:#bbb">${prevDays-start+1+k}</td>`);
for(let d=1;d<=days;d++){const evs=byDay[d]||[];
const isToday=today.getFullYear()===y&&today.getMonth()===m&&today.getDate()===d;
cells.push(`<td onclick="calDay(${d})" style="cursor:pointer;${window._calSel===d?'outline:2px solid #111;outline-offset:-2px':''}">`+
(isToday?`<span style="display:inline-block;background:#111;color:#fff;border-radius:50%;width:26px;height:26px;line-height:26px;text-align:center;font-weight:700">${d}</span>`
:`<b>${d}</b>`)+
evs.slice(0,2).map(i=>{const e=window._cal[i],c=calKind(e.title)[1];
return `<div onclick="event.stopPropagation();openEvent(${100+i})" style="margin-top:4px;background:#eef2ff;border-left:3px solid ${c};border-radius:4px;padding:2px 4px;font-size:11px;line-height:1.35;overflow:hidden">${esc(calShort(e.title))}…</div>`}).join('')+
(evs.length>2?`<div class="small">+${evs.length-2}</div>`:'')+'</td>')}
const total=start+days,trail=(7-total%7)%7;
for(let k=1;k<=trail;k++)cells.push(`<td style="color:#bbb">${k}</td>`);
$('#cal').innerHTML=`<div class="pager"><button onclick="calMove(-1)">‹ 上月</button><button onclick="calToday()">今天</button><button onclick="calMove(1)">下月 ›</button><b style="margin-left:8px">${y} 年 ${m+1} 月</b></div>
<table class="cal"><tr>${['周一','周二','周三','周四','周五','周六','周日'].map((w,i)=>`<th style="${i>4?'color:#999':''}">${w}</th>`).join('')}</tr>
${cells.reduce((a,c,i)=>a+(i%7===0?'<tr>':'')+c+(i%7===6?'</tr>':''),'')}</table>
<p class="small"><span style="color:#2563eb">●</span> 宏观数据&nbsp;&nbsp;<span style="color:#7c3aed">●</span> 央行议息</p>
<div id="calDay"></div>`;
const sel=window._calSel||((today.getFullYear()===y&&today.getMonth()===m)?today.getDate():1);
calDay(sel,true)}
window.calMove=n=>{calMonth=new Date(calMonth.getFullYear(),calMonth.getMonth()+n,1);window._calSel=null;renderCal()};
window.calToday=()=>{const n=new Date();calMonth=new Date(n.getFullYear(),n.getMonth(),1);window._calSel=n.getDate();renderCal()};
window.calDay=(d,keep)=>{window._calSel=d;const y=calMonth.getFullYear(),m=calMonth.getMonth();
if(!keep)renderCal();
const list=(window._cal||[]).map((e,i)=>[e,i]).filter(([e])=>{const t=new Date((e.date||'')+'T00:00:00');return t.getFullYear()===y&&t.getMonth()===m&&t.getDate()===d});
const wd=['日','一','二','三','四','五','六'][new Date(y,m,d).getDay()];
const today=new Date(),isToday=today.getFullYear()===y&&today.getMonth()===m&&today.getDate()===d;
$('#calDay').innerHTML=`<h2>${m+1}月${d}日星期${wd}${isToday?'（今天）':''}</h2>`+
(list.length?list.map(([e,i])=>{const[k,c]=calKind(e.title);
return `<div style="border-top:1px solid #eee;padding:12px 0"><p class="small"><span style="color:${c}">● ${k}</span> ${esc(srcLabel(e))}</p>
<p style="font-size:19px;font-weight:700;margin:4px 0"><a href="javascript:openEvent(${100+i})">${esc(e.title)}</a></p>
<p>${esc(e.summary||'')}</p></div>`}).join('')
:'<p class="sub">这天暂无标注事项。</p>')};

function drawLine(cv,pts,color){const ctx=cv.getContext('2d'),W=cv.width=cv.offsetWidth*2,H=cv.height=560;
if(!pts.length){ctx.font='28px sans-serif';ctx.fillStyle='#888';ctx.fillText('暂时读不到走势数据',20,60);return}
const vs=pts.map(p=>p[1]),min=Math.min(...vs),max=Math.max(...vs),pad=(max-min)*0.08||1;
const X=i=>30+(W-60)*i/(pts.length-1||1),Y=v=>30+(H-90)*(1-(v-min+pad)/(max-min+2*pad));
ctx.strokeStyle='#eee';ctx.beginPath();ctx.moveTo(30,Y(min));ctx.lineTo(W-30,Y(min));ctx.stroke();
ctx.beginPath();pts.forEach((p,i)=>i?ctx.lineTo(X(i),Y(p[1])):ctx.moveTo(X(i),Y(p[1])));
ctx.strokeStyle=color;ctx.lineWidth=3;ctx.stroke();
ctx.lineTo(X(pts.length-1),H-60);ctx.lineTo(X(0),H-60);ctx.closePath();
ctx.fillStyle=color+'22';ctx.fill();
ctx.fillStyle='#777';ctx.font='24px sans-serif';
const f=t=>{const d=new Date(t);return (d.getMonth()+1)+'/'+d.getDate()+' '+String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0')};
ctx.fillText(f(pts[0][0]),30,H-18);const last=f(pts[pts.length-1][0]);
ctx.fillText(last,W-30-ctx.measureText(last).width,H-18);
ctx.fillText(max.toLocaleString(),30,34);ctx.fillText(min.toLocaleString(),30,H-66);
cv._pts=pts;cv._X=X;const snap=document.createElement('canvas');
snap.width=W;snap.height=H;snap.getContext('2d').drawImage(cv,0,0);
const showTip=e=>{const r=cv.getBoundingClientRect();
const cx=(e.touches?e.touches[0].clientX:e.clientX),cy=(e.touches?e.touches[0].clientY:e.clientY);
let tip=cv.parentElement.querySelector('.tip');if(!tip){cv.parentElement.style.position='relative';
tip=document.createElement('div');tip.className='tip';cv.parentElement.appendChild(tip)}
const i=Math.max(0,Math.min(pts.length-1,Math.round((cx-r.left)/r.width*(pts.length-1))));
const p=pts[i],d=new Date(p[0]);
ctx.clearRect(0,0,W,H);ctx.drawImage(snap,0,0);
ctx.strokeStyle='#999';ctx.setLineDash([6,6]);ctx.beginPath();ctx.moveTo(X(i),20);ctx.lineTo(X(i),H-60);ctx.stroke();ctx.setLineDash([]);
ctx.fillStyle='#111';ctx.beginPath();ctx.arc(X(i),Y(p[1]),9,0,7);ctx.fill();
tip.textContent=(d.getMonth()+1)+'/'+d.getDate()+' '+String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0')+'  '+Number(p[1]).toLocaleString('en-US',{maximumFractionDigits:p[1]<1?6:2});
tip.style.display='block';tip.style.left=(cv.offsetLeft+Math.min(r.width-150,cx-r.left+12))+'px';
tip.style.top=(cv.offsetTop+cy-r.top-40)+'px'};
cv.onmousemove=showTip;cv.ontouchstart=showTip;cv.ontouchmove=e=>{e.preventDefault();showTip(e)};
cv.onmouseleave=()=>{const t=cv.parentElement.querySelector('.tip');if(t)t.style.display='none'}}

let dataTab='rank';
async function dataPage(){main.innerHTML=`<h1>数据</h1>
<div class="tabs">${[['rank','涨跌榜'],['fng','恐惧贪婪'],['cmp','走势对比'],['rec','猜你感兴趣']].map(([k,t])=>
`<button class="${dataTab===k?'on':''}" onclick="dataTab='${k}';dataPage()">${t}</button>`).join('')}</div>
<div id="dataBody">加载中</div>`;
if(dataTab==='rank'){renderRankings();return}
if(dataTab==='cmp'){$('#dataBody').innerHTML=`<p class="sub">选择两个虚拟币对比近90天走势(归一化)。</p>
<div class="tabs"><select id="c1"><option value="bitcoin|BTC">BTC · 比特币 Bitcoin</option><option value="ethereum|ETH">ETH · 以太坊 Ethereum</option><option value="solana|SOL">SOL · 索拉纳 Solana</option></select>
<select id="c2"><option value="ethereum|ETH">ETH · 以太坊 Ethereum</option><option value="bitcoin|BTC">BTC · 比特币 Bitcoin</option><option value="solana|SOL">SOL · 索拉纳 Solana</option></select>
<button class="btn" onclick="compare()">对比</button></div><canvas id="cmp"></canvas><div id="cmpNote" class="small"></div>`;return}
if(dataTab==='rec'){$('#dataBody').innerHTML=`<div id="rec">加载中</div><button class="btn ghost" onclick="loadRec()">换一批</button>`;loadRec();return}
$('#dataBody').innerHTML='<h2>虚拟币恐惧 / 贪婪指数</h2><div id="fng">加载中</div>';
const f=await api('/api/fng');
if(f.value==null)$('#fng').innerHTML='<p class="sub">暂时读不到指数。</p>';
else{const col=f.value<25?'#d43a2f':f.value<45?'#e08a00':f.value<55?'#888':f.value<75?'#5aa469':'#0a8a4a';
$('#fng').innerHTML=`<div style="display:flex;gap:40px;flex-wrap:wrap;align-items:center">
<div><div class="price" style="color:${col}">${f.value}</div><b>${esc(f.label)}</b>
<div class="small">0 极度恐惧 — 100 极度贪婪</div></div>
<div style="flex:1;min-width:260px"><div class="small">过去30天</div><canvas id="fngCv" style="height:160px"></canvas></div></div>`;
drawLine($('#fngCv'),f.history.map(h=>[h.ts,h.value]),col)}}
window.compare=async()=>{const[a,b]=[$('#c1').value.split('|'),$('#c2').value.split('|')];
const[sa,sb]=await Promise.all([api(`/api/series?kind=crypto&code=${a[0]}&symbol=${a[1]}&interval=day`),
api(`/api/series?kind=crypto&code=${b[0]}&symbol=${b[1]}&interval=day`)]);
const norm=s=>s.points.length?s.points.map(p=>[p[0],p[1]/s.points[0][1]*100]):[];
const cv=$('#cmp'),ctx=cv.getContext('2d');drawLine(cv,norm(sa),'#2456a6');
const pts=norm(sb);if(pts.length){const vs=[...norm(sa),...pts].map(p=>p[1]),min=Math.min(...vs),max=Math.max(...vs);
const W=cv.width,H=cv.height,X=i=>30+(W-60)*i/(pts.length-1||1),Y=v=>30+(H-90)*(1-(v-min)/((max-min)||1));
ctx.beginPath();pts.forEach((p,i)=>i?ctx.lineTo(X(i),Y(p[1])):ctx.moveTo(X(i),Y(p[1])));
ctx.strokeStyle='#e07b24';ctx.lineWidth=3;ctx.setLineDash([10,7]);ctx.stroke();ctx.setLineDash([])}
$('#cmpNote').textContent=`蓝线 ${a[1]} · 橙色虚线 ${b[1]}(起点=100)`};
window.loadRec=async()=>{const r=await api('/api/recommend');
const sec=(t,items)=>items.length?`<h3>${t}</h3>`+items.map(i=>rowHtml(i)).join(''):'';
$('#rec').innerHTML=sec('虚拟币',r.crypto)+sec('A股',r.a)+sec('港股',r.hk)+sec('美股',r.us)
||'<p class="sub">暂时读不到推荐。</p>'};

let asset=null,interval='day';
async function assetPage(){const q=new URLSearchParams(location.search);
const kind=q.get('kind'),code=q.get('code'),symbol=q.get('symbol');
main.innerHTML='加载中';const d=await api(`/api/detail?kind=${kind}&code=${encodeURIComponent(code)}`);
if(!d.item){main.innerHTML='<h1>暂时读不到该标的数据</h1><p class="sub">请稍后刷新,或检查代码。</p>';return}
asset=d.item;
main.innerHTML=`<p><a href="javascript:history.back()">← 返回</a></p><h1>${esc(asset.title)}</h1>
<div class="price">${fmt(asset.price,asset.currency)} <span style="font-size:20px">${pct(asset.change_pct)}</span></div>
<button class="btn" onclick="addWatch()">加入自选</button> <span id="addMsg" class="small"></span>
<div class="grid">
${[['今开',asset.open],['最高',asset.high],['最低',asset.low],['昨收',asset.prev_close],
['市值',asset.market_cap],['市值排名',asset.rank]].filter(x=>x[1]!=null)
.map(([t,v])=>`<div class="stat"><span class="small">${t}</span><b>${typeof v==='number'&&v>10000?v.toLocaleString():v}</b></div>`).join('')}
</div>
<div class="tabs">${[['minute','分钟线'],['hour','小时线'],['day','日线']].map(([k,t])=>
`<button class="${interval===k?'on':''}" onclick="interval='${k}';assetPage()">${t}</button>`).join('')}</div>
<canvas id="chart"></canvas><div class="small" id="chartNote"></div>
<h2>事件影响统计</h2><div id="evStat">加载中</div><h2>最近大事件</h2><div id="ev">加载中</div>`;
const s=await api(`/api/series?kind=${kind}&code=${encodeURIComponent(code)}&symbol=${encodeURIComponent(asset.symbol)}&interval=${interval}`);
const up=s.points.length>1&&s.points[s.points.length-1][1]>=s.points[0][1];
drawLine($('#chart'),s.points,up?'#0a8a4a':'#d43a2f');
$('#chartNote').textContent=s.points.length?`共 ${s.points.length} 个数据点`:'该粒度暂时读不到数据';
const ev=await api(`/api/event-stats?kind=${kind}&code=${encodeURIComponent(code)}&symbol=${encodeURIComponent(asset.symbol)}&name=${encodeURIComponent(asset.name)}`);
window._events=ev.items;
const avg=(a,t)=>a.avg==null?`<div class="stat"><span class="small">${t}</span><b>暂无</b></div>`
:`<div class="stat"><span class="small">${t}(共${a.count}件)</span><b>${pct(a.avg)}</b></div>`;
$('#evStat').innerHTML=`<div class="grid">${avg(ev.after_1d,'事件后1天平均涨跌')}${avg(ev.after_7d,'事件后7天平均涨跌')}</div>
<p class="small">${esc(ev.note)}</p>`;
$('#ev').innerHTML=ev.items.map((e,i)=>eventRow(e,i)).join('')||'<p class="sub">暂时读不到相关事件。</p>'}
window.addWatch=async()=>{$('#addMsg').textContent='已加入自选';
api('/api/watchlist',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({kind:asset.kind,code:asset.code,symbol:asset.symbol,name:asset.name})})
.catch(()=>{$('#addMsg').textContent='添加失败, 请重试'})};

function eventPage(){const e=JSON.parse(sessionStorage.getItem('event')||'{}');
main.innerHTML=`<p><a href="javascript:history.back()">← 返回</a></p><h1 style="font-size:28px;line-height:1.4">${esc(e.title||'事件详情')}</h1>
<p class="small">${esc(e.date||'')} 来源: ${esc(srcLabel(e)||'未标注')}</p>
${e.change_after!=null?`<p>事件后价格变化 ${pct(e.change_after)}<span class="small">(只是时间先后, 不代表因果)</span></p>`:''}
<p style="white-space:pre-line">${esc(e.summary||'暂无摘要。')}</p>
${e.link?`<p><a class="btn ghost" href="${esc(e.link)}" target="_blank" rel="noopener">查看原文报道（${esc(hostOf(e.link))}）</a></p>`:''}
<p class="sub">以上为新闻源提供的摘要, 完整报道见原文链接。</p>`}

async function searchPage(){const q=new URLSearchParams(location.search).get('q')||'';
main.innerHTML=`<h1>搜索</h1><p class="sub">${esc(q)}</p><div id="res">加载中</div>`;
const d=await api('/api/search?q='+encodeURIComponent(q));
$('#res').innerHTML=(d.crypto.length?'<h2>虚拟币</h2>'+d.crypto.map(i=>rowHtml(i)).join(''):'')
+(d.stocks.length?'<h2>股票</h2>'+d.stocks.map(i=>rowHtml(i)).join(''):'')
||'<p class="sub">没有找到, 换个代码或名称试试。</p>'}

const LEARN={
basics:['投资基础指南',`<p>股票是公司所有权的一部分, 价格随公司经营与市场预期变化。虚拟币是基于区块链的数字资产, 全天交易, 波动通常更大。</p>
<h3>走势线怎么看</h3><p>分钟线看短时间变化, 小时线看一天到一周的节奏, 日线看较长趋势。线条颜色只表示这一段涨跌, 不表示好坏。</p>
<h3>恐惧贪婪指数</h3><p>0到100的情绪指标, 越低越恐惧, 越高越贪婪。它描述市场情绪, 不是价格本身。</p>
<h3>大事件为什么影响价格</h3><p>CPI、议息、财报、升级等事件会改变市场对未来收入和资金成本的预期, 价格因此调整。本系统只列事件与事件后价格变化, 不判断因果。</p>`],
options:['期权策略入门',`<p>期权是约定在未来以约定价格买入或卖出的权利。买方支付权利金, 最大亏损通常限于权利金; 卖方收取权利金, 风险可能更大。</p>
<p>看涨期权在价格上涨时价值增加, 看跌期权在价格下跌时价值增加。跨式组合同时买入看涨与看跌, 赌的是大幅波动而不是方向。</p>
<p>理解期权先看三件事: 最大亏损、最大收益、收支平衡点。可用回报可视化工具拖动价格观察曲线形状。</p>`],
payoff:['回报可视化工具',`<p>行权价 K=100。拖动到期股价和权利金, 看四种策略每股盈亏曲线。纯演示, 数字为示例, 不构成投资建议。</p>
<div class="tabs" id="pTabs">${[['call','买入看涨'],['put','买入看跌'],['straddle','跨式组合'],['stock','直接持有股票']]
.map(([k,t])=>`<button data-k="${k}" class="${k==='call'?'on':''}" onclick="setPayoff('${k}')">${t}</button>`).join('')}</div>
<p>到期股价: <b id="pPrice">115</b></p>
<input type="range" id="pRange" min="50" max="150" step="1" value="115" oninput="drawPayoff()">
<div id="pPremWrap"><p>权利金(每股): <b id="pPremVal">5</b></p>
<input type="range" id="pPrem" min="1" max="15" step="0.5" value="5" oninput="drawPayoff()"></div>
<div style="position:relative"><canvas id="pCv"></canvas></div>
<div class="pay-stats" id="pStats"></div>
<p class="small" id="pFormula"></p>
<script>var payoffKind='call';
window.setPayoff=k=>{payoffKind=k;
document.querySelectorAll('#pTabs button').forEach(b=>b.classList.toggle('on',b.dataset.k===k));
document.getElementById('pPremWrap').style.display=k==='stock'?'none':'block';drawPayoff()};
window.drawPayoff=()=>{const K=100;
const S=+document.getElementById('pRange').value;
const prem=+document.getElementById('pPrem').value;
document.getElementById('pPrice').textContent=S;
document.getElementById('pPremVal').textContent=prem;
const f=x=>payoffKind==='call'?Math.max(x-K,0)-prem
:payoffKind==='put'?Math.max(K-x,0)-prem
:payoffKind==='straddle'?Math.abs(x-K)-2*prem:x-K;
const cv=document.getElementById('pCv'),ctx=cv.getContext('2d');
const W=cv.width=cv.offsetWidth*2,H=cv.height=560;
const L=90,R=40,T=40,B=70;
const X=x=>L+(W-L-R)*(x-50)/100;
const lo=Math.min(-55,f(50),f(150),f(K))-5,hi=Math.max(55,f(50),f(150),f(K))+5;
const Y=v=>T+(H-T-B)*(1-(v-lo)/(hi-lo));
ctx.clearRect(0,0,W,H);ctx.font='24px sans-serif';ctx.fillStyle='#777';
[50,75,100,125,150].forEach(x=>{ctx.strokeStyle='#f0f0f0';ctx.beginPath();
ctx.moveTo(X(x),T);ctx.lineTo(X(x),H-B);ctx.stroke();
ctx.fillText(String(x),X(x)-16,H-24)});
for(let v=Math.ceil(lo/25)*25;v<=hi;v+=25){ctx.strokeStyle='#f0f0f0';ctx.beginPath();
ctx.moveTo(L,Y(v));ctx.lineTo(W-R,Y(v));ctx.stroke();
ctx.fillText(String(v),L-58,Y(v)+8)}
ctx.strokeStyle='#999';ctx.setLineDash([8,6]);ctx.beginPath();
ctx.moveTo(L,Y(0));ctx.lineTo(W-R,Y(0));ctx.stroke();ctx.setLineDash([]);
const bes=payoffKind==='call'?[K+prem]:payoffKind==='put'?[K-prem]
:payoffKind==='straddle'?[K-2*prem,K+2*prem]:[K];
ctx.strokeStyle='#2456a6';ctx.setLineDash([6,6]);
bes.forEach(b=>{if(b>=50&&b<=150){ctx.beginPath();ctx.moveTo(X(b),T);ctx.lineTo(X(b),H-B);ctx.stroke()}});
ctx.setLineDash([]);
ctx.lineWidth=4;
for(let x=50;x<150;x+=0.5){const a=f(x),b=f(x+0.5);
ctx.strokeStyle=(a+b)/2>=0?'#0a8a4a':'#d43a2f';ctx.beginPath();
ctx.moveTo(X(x),Y(a));ctx.lineTo(X(x+0.5),Y(b));ctx.stroke()}
ctx.strokeStyle='#d43a2f';ctx.setLineDash([6,6]);ctx.lineWidth=2;ctx.beginPath();
ctx.moveTo(X(S),T);ctx.lineTo(X(S),H-B);ctx.stroke();ctx.setLineDash([]);
ctx.fillStyle='#d43a2f';ctx.beginPath();ctx.arc(X(S),Y(f(S)),9,0,7);ctx.fill();
cv.onmousemove=e=>{const r=cv.getBoundingClientRect();
let tip=cv.parentElement.querySelector('.tip');
if(!tip){tip=document.createElement('div');tip.className='tip';cv.parentElement.appendChild(tip)}
const x=Math.max(50,Math.min(150,50+((e.clientX-r.left)/r.width*W-L)/(W-L-R)*100));
tip.textContent='到期股价 '+x.toFixed(0)+' · 每股盈亏 '+(f(x)>=0?'+':'')+f(x).toFixed(2);
tip.style.display='block';tip.style.left=Math.min(r.width-190,e.clientX-r.left+12)+'px';
tip.style.top=(e.clientY-r.top-12)+'px'};
cv.onmouseleave=()=>{const t=cv.parentElement.querySelector('.tip');if(t)t.style.display='none'};
const maxLoss=payoffKind==='call'?-prem:payoffKind==='put'?-prem
:payoffKind==='straddle'?-2*prem:'股价跌到0时 -100';
const maxGain=payoffKind==='call'?'无上限(股价涨多少赚多少)'
:payoffKind==='put'?(K-prem)+' (股价跌到0时)'
:payoffKind==='straddle'?'无上限(偏离行权价越多赚越多)':'无上限(股价涨多少赚多少)';
const stat=(t,v,cls)=>'<div class="stat"><span class="small">'+t+'</span><b class="'+(cls||'')+'">'+v+'</b></div>';
document.getElementById('pStats').innerHTML=
stat('到期盈亏(每股)',(f(S)>=0?'+':'')+f(S).toFixed(2),f(S)>=0?'up':'down')
+stat('收支平衡价',bes.map(b=>b.toFixed(1)).join(' / '))
+stat('最大亏损',typeof maxLoss==='number'?maxLoss.toFixed(2):maxLoss,'down')
+stat('最大收益',maxGain,'up');
document.getElementById('pFormula').textContent=
payoffKind==='call'?'公式: max(到期股价-100, 0) - 权利金。最多亏掉权利金, 涨过收支平衡价开始赚钱。'
:payoffKind==='put'?'公式: max(100-到期股价, 0) - 权利金。最多亏掉权利金, 跌破收支平衡价开始赚钱。'
:payoffKind==='straddle'?'公式: |到期股价-100| - 2×权利金。同时买看涨和看跌, 赌大波动, 横盘最亏。'
:'公式: 到期股价 - 100(买入价)。涨跌都全额承担, 没有权利金成本。'};
drawPayoff();<\/script>`],
data:['我们如何核实数据',`<p>行情来自公开接口: 虚拟币价格与列表、股票行情与列表、恐惧贪婪指数、新闻搜索。每个数字都标注来源范围, 读不到时显示暂时读不到, 不编造。</p>
<p>后端对接口结果做短期缓存, 减少重复请求; 接口失败时优先返回最近一次缓存, 仍无数据则如实提示。事件后价格变化由日线价格计算, 只表示时间先后。</p>`],
glossary:['名词表',`<div class="row"><b>CPI</b><span>居民消费价格指数, 衡量通胀。</span></div>
<div class="row"><b>议息</b><span>央行决定政策利率的会议。</span></div>
<div class="row"><b>市值</b><span>价格乘以总股本或流通量。</span></div>
<div class="row"><b>K线</b><span>一段时间内开盘、最高、最低、收盘的记录。</span></div>
<div class="row"><b>恐惧贪婪指数</b><span>0到100的市场情绪指标。</span></div>
<div class="row"><b>权利金</b><span>买入期权支付的价格。</span></div>`],
about:['关于本系统',`<p>本系统汇总股票与虚拟币现价、走势、近期大事件、市场情绪与日程报道, 输入关注的代码或名称即可查看。</p>
<p>股票与虚拟币分开分类; 列表翻页浏览; 事件在站内查看详情。系统只根据事实分析现状, 不提供投资建议。</p>`]};
function learnPage(key){const [title,body]=LEARN[key]||LEARN.basics;
main.innerHTML=`<p><a href="/learn">← 学习目录</a></p><h1>${title}</h1>${body}`;
main.querySelectorAll('script').forEach(old=>{const s=document.createElement('script');s.textContent=old.textContent;old.replaceWith(s)})}
function learnIndex(){main.innerHTML=`<h1>学习</h1>`+Object.entries(LEARN).map(([k,[t]])=>
`<div class="row"><a class="t" href="/learn/${k}">${t}</a></div>`).join('')}

const path=location.pathname;
if(path==='/')home();else if(path==='/market')market();
else if(path==='/watchlist')watchlistPage();else if(path==='/rankings')rankingsPage();else if(path==='/calendar')calendarPage();
else if(path==='/data')dataPage();else if(path==='/asset')assetPage();
else if(path==='/event')eventPage();else if(path==='/search')searchPage();
else if(path==='/learn')learnIndex();else if(path.startsWith('/learn/'))learnPage(path.split('/')[2]);
else main.innerHTML='<h1>页面不存在</h1>';
</script></body></html>"""

# ---------------- HTTP 服务与接口 ----------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if u.path == "/api/list":
                kind, page = q.get("kind", "crypto"), max(1, int(q.get("page", 1)))
                fn = {"crypto": crypto_list, "a": a_share_list,
                      "hk": hk_list, "us": us_list}.get(kind, crypto_list)
                return self.send_json(fn(page))
            if u.path == "/api/search":
                query = q.get("q", "").strip()
                return self.send_json({"crypto": crypto_search(query) if query else [],
                                       "stocks": stock_search(query) if query else []})
            if u.path == "/api/detail":
                return self.send_json({"item": detail(q.get("kind", ""), q.get("code", ""))})
            if u.path == "/api/series":
                pts = series(q.get("kind", ""), q.get("code", ""),
                             q.get("symbol", ""), q.get("interval", "day"))
                return self.send_json({"points": pts})
            if u.path == "/api/events":
                if q.get("kind"):
                    query = f"{q.get('name') or q.get('symbol')} 价格"
                    items = news_events(query)
                    day_pts = series(q["kind"], q.get("code", ""),
                                     q.get("symbol", ""), "day")
                    for e in items:
                        e["change_after"] = event_price_change(day_pts, e.get("ts"))
                else:
                    seen, items = set(), []
                    for query in (q.get("q", "市场"), "股票 市场 大事件",
                                  "虚拟货币 比特币 以太坊", "美联储 CPI 议息", "A股 港股 美股 财报", "黄金 原油 汇率 市场"):
                        for e in news_events(query, limit=20):
                            if e["title"] not in seen:
                                seen.add(e["title"]); items.append(e)
                    items.sort(key=lambda e: e["ts"] or 0, reverse=True)
                    items = items[:60]
                return self.send_json({"items": items})
            if u.path == "/api/rankings":
                return self.send_json(rankings())
            if u.path == "/api/event-stats":
                return self.send_json(event_stats(q.get("kind", ""), q.get("code", ""),
                                                  q.get("symbol", ""), q.get("name", "")))
            if u.path == "/api/report":
                body = daily_report_html().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Disposition",
                                 "attachment; filename=guanlan-report.html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if u.path == "/api/calendar":
                return self.send_json({"items": calendar_events()})
            if u.path == "/api/fng":
                return self.send_json(fear_greed())
            if u.path == "/api/recommend":
                return self.send_json(recommendations())
            if u.path == "/api/ticker":
                items = crypto_list(1, 10)["items"]
                quotes = tencent_quotes(["sh600519", "hk00700", "usAAPL", "usTSLA"])
                for code, kind in [("sh600519", "a"), ("hk00700", "hk"),
                                   ("usAAPL", "us"), ("usTSLA", "us")]:
                    if code in quotes:
                        items.append(stock_item(kind, code, quotes[code]))
                return self.send_json({"items": items})
            if u.path == "/api/positions":
                return self.send_json(positions_items())
            if u.path == "/api/watchlist":
                return self.send_json(watchlist_items(
                    max(1, int(q.get("page", 1))), int(q.get("per", 12))))
            if u.path.startswith("/api/"):
                return self.send_json({"error": "not found"}, 404)
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_json({"error": str(e)}, 500)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path == "/api/positions":
            d = self._body()
            try:
                bp, qt = float(d.get("buy_price")), float(d.get("qty"))
            except (TypeError, ValueError):
                return self.send_json({"error": "买入价和数量必须是数字"}, 400)
            if bp <= 0 or qt <= 0:
                return self.send_json({"error": "买入价和数量必须大于0"}, 400)
            init_db()
            with _lock, db() as c:
                if d.get("id"):
                    c.execute("UPDATE positions SET buy_price=?,qty=? WHERE id=?",
                              (bp, qt, d["id"]))
                else:
                    if not d.get("kind") or not d.get("code"):
                        return self.send_json({"error": "先选择标的"}, 400)
                    c.execute("INSERT INTO positions(kind,code,symbol,name,buy_price,qty)"
                              " VALUES(?,?,?,?,?,?)",
                              (d.get("kind"), d.get("code"), d.get("symbol"),
                               d.get("name"), bp, qt))
            return self.send_json({"ok": True})
        if urllib.parse.urlparse(self.path).path == "/api/watchlist/update":
            d = self._body()
            def num(v):
                try: return float(v) if v not in (None, "") else None
                except Exception: return None
            with _lock, db() as c:
                c.execute("UPDATE watchlist SET alert_pct=?,buy_price=?,qty=? "
                          "WHERE kind=? AND code=?",
                          (num(d.get("alert_pct")), num(d.get("buy_price")),
                           num(d.get("qty")), d.get("kind"), d.get("code")))
            return self.send_json({"ok": True})
        if urllib.parse.urlparse(self.path).path == "/api/watchlist":
            d = self._body()
            with _lock, db() as c:
                c.execute("INSERT OR IGNORE INTO watchlist(kind,code,symbol,name) VALUES(?,?,?,?)",
                          (d.get("kind"), d.get("code"), d.get("symbol"), d.get("name")))
            return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)

    def do_DELETE(self):
        if urllib.parse.urlparse(self.path).path == "/api/positions":
            d = self._body()
            init_db()
            with _lock, db() as c:
                c.execute("DELETE FROM positions WHERE id=?", (d.get("id"),))
            return self.send_json({"ok": True})
        if urllib.parse.urlparse(self.path).path == "/api/watchlist":
            d = self._body()
            with _lock, db() as c:
                c.execute("DELETE FROM watchlist WHERE kind=? AND code=?",
                          (d.get("kind"), d.get("code")))
            return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)

if __name__ == "__main__":
    init_db()
    print(f"系统已启动: http://127.0.0.1:{PORT}  (Ctrl+C 停止)")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
