"""抓證交所、櫃買中心盤後資料，寫成 data.js。只用標準函式庫。"""
import csv, datetime as dt, io, json, pathlib, re, sys, time, urllib.request

TZ = dt.timezone(dt.timedelta(hours=8))
OUT = pathlib.Path(__file__).resolve().parent.parent / "data.js"
SAMPLE = OUT.with_name("sample.js")
# 試算表「公開代號」分頁（只有代號，沒有股數和成本）
SHEET = ("https://docs.google.com/spreadsheets/d/e/2PACX-1vTjqIKHlguHRqzPT8TH6mNatWasDxFt25bzHOlvVWqa8jwXer3t0uvKGy89laPSw4Ly2oXpOAO2udT5"
         "/pub?gid=771228&single=true&output=csv")
KEEP = 5  # 保留最近幾個交易日
TWSE = "https://www.twse.com.tw/rwd/zh"
TPEX = "https://www.tpex.org.tw/www/zh-tw"


def get(url):
    err = None
    for i in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as r:
                data = json.loads(r.read().decode("utf-8"))
            time.sleep(3)  # 交易所會擋太密集的請求
            return data
        except Exception as e:
            err = e
            time.sleep(8 * (i + 1))
    raise RuntimeError(f"讀取失敗 {url}: {err}")


def num(s):
    s = re.sub(r"<[^>]*>|[,\s+%]", "", str(s))
    try:
        return float(s)
    except ValueError:
        return None


def lots(x):
    return int(round((x or 0) / 1000))


def want(code):
    # 股票四碼、ETF 00 開頭；權證不收
    return bool(re.fullmatch(r"[1-9]\d{3}|00\d{2,4}[A-Z]?", code))


def twse_inst(day):
    j = get(f"{TWSE}/fund/T86?date={day:%Y%m%d}&selectType=ALLBUT0999&response=json")
    if j.get("stat") != "OK" or not j.get("data") or str(j.get("date")) != f"{day:%Y%m%d}":
        return None
    f = j["fields"]
    fo = [i for i, n in enumerate(f) if n.startswith("外") and "買賣超" in n]
    it, de, al = f.index("投信買賣超股數"), f.index("自營商買賣超股數"), f.index("三大法人買賣超股數")
    out = {}
    for r in j["data"]:
        c = r[0].strip()
        if want(c):
            v = [lots(sum(num(r[i]) or 0 for i in fo)), lots(num(r[it])), lots(num(r[de]))]
            out[c] = (r[1].strip(), v, lots(num(r[al])))
    return out


def tpex_inst(day):
    j = get(f"{TPEX}/insti/dailyTrade?type=Daily&sect=EW&date={day:%Y/%m/%d}&response=json")
    out = {}
    for t in j.get("tables", []):
        if t.get("date") != f"{day.year - 1911}/{day:%m/%d}":
            continue
        for r in t.get("data", []):
            c = str(r[0]).strip()
            # 欄位：10 外資合計、13 投信、22 自營商合計、23 三大法人合計
            if want(c) and len(r) >= 24:
                out[c] = (r[1].strip(), [lots(num(r[10])), lots(num(r[13])), lots(num(r[22]))], lots(num(r[23])))
    return out


def pct(close, diff):
    if close is None or diff is None or close - diff <= 0:
        return None
    return round(diff / (close - diff) * 100, 2)


def twse_price(day):
    """回傳 ({代號: 漲跌%}, 加權指數)；當天沒有資料回傳 None。"""
    j = get(f"{TWSE}/afterTrading/MI_INDEX?date={day:%Y%m%d}&type=ALLBUT0999&response=json")
    if j.get("stat") != "OK":
        return None
    chg, names, idx = {}, {}, None
    for t in j.get("tables", []):
        f, rows = t.get("fields") or [], t.get("data") or []
        if "證券代號" in f and "收盤價" in f:
            a, n, b, s, d = (f.index(x) for x in ("證券代號", "證券名稱", "收盤價", "漲跌(+/-)", "漲跌價差"))
            for r in rows:
                c = r[a].strip()
                if not want(c):
                    continue
                names[c] = r[n].strip()
                sign = re.sub(r"<[^>]*>", "", r[s]).strip()
                if "X" in sign:  # 除權息當天不能直接比較
                    continue
                diff = num(r[d])
                chg[c] = pct(num(r[b]), -diff if sign == "-" and diff is not None else diff)
        elif "收盤指數" in f:
            for r in rows:
                if r[0].strip() == "發行量加權股價指數":
                    sign = -1 if "-" in re.sub(r"<[^>]*>", "", r[2]) else 1
                    idx = {"close": num(r[1]), "diff": sign * abs(num(r[3]) or 0)}
    return (chg, names, idx) if chg and idx else None


def tpex_price(day):
    j = get(f"{TPEX}/afterTrading/dailyQuotes?date={day:%Y/%m/%d}&response=json")
    chg = {}
    for t in j.get("tables", []):
        f = [re.sub(r"\s", "", x) for x in t.get("fields") or []]
        if "代號" not in f or "收盤" not in f or "漲跌" not in f:
            continue
        a, b, d = f.index("代號"), f.index("收盤"), f.index("漲跌")
        for r in t.get("data") or []:
            c = str(r[a]).strip()
            if want(c):
                chg[c] = pct(num(r[b]), num(r[d]))
    return chg


def money(day):
    j = get(f"{TWSE}/fund/BFI82U?dayDate={day:%Y%m%d}&type=day&response=json")
    if j.get("stat") != "OK" or str(j.get("date")) != f"{day:%Y%m%d}":
        return None
    out = {}
    for r in j["data"]:
        v = round((num(r[3]) or 0) / 1e8, 1)
        if r[0].startswith("外資及陸資"):
            out["foreign"] = v
        elif r[0] == "投信":
            out["trust"] = v
    return out


def soft(fn, day, what):
    """上櫃資料抓不到時，不影響上市資料更新。"""
    try:
        return fn(day)
    except Exception as e:
        print(f"::warning::{what} {day} 沒抓到：{e}")
        return {}


def current():
    try:
        return json.loads(OUT.read_text("utf-8").split("=", 1)[1].rstrip().rstrip(";"))
    except Exception:
        return {}


def sync_sample():
    """範例庫存跟著試算表走；讀不到或內容不對時，保留上一次的清單。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(SHEET, headers={"User-Agent": "Mozilla/5.0"}), timeout=40) as r:
            rows = list(csv.reader(io.StringIO(r.read().decode("utf-8-sig"))))
        if not rows or rows[0][0].strip() != "代號":
            raise ValueError("分頁格式不對")
        codes = list(dict.fromkeys(x[0].strip().upper() for x in rows[1:] if x and want(x[0].strip().upper())))
        if not codes:
            raise ValueError("沒有讀到代號")
        at = rows[1][1].strip() if len(rows[1]) > 1 else ""
        SAMPLE.write_text("window.SAMPLE=" + json.dumps({"at": at, "codes": codes}, ensure_ascii=False) + ";\n", "utf-8")
        print("範例庫存", at, len(codes), "檔")
    except Exception as e:
        print(f"::warning::範例庫存沒有更新：{e}")


def main():
    now = dt.datetime.now(TZ)
    today = now.date()
    have = current().get("days", [None])[0]
    if have == today.isoformat() and "--force" not in sys.argv:
        print("今天的資料已經更新過了")
        return
    # 已經有最近一個交易日的資料，就不用再抓
    want_day = today if now.hour >= 15 else today - dt.timedelta(days=1)
    while want_day.weekday() > 4:
        want_day -= dt.timedelta(days=1)
    early = today.weekday() < 5 and (13, 30) <= (now.hour, now.minute) < (16, 3)
    if have and have >= want_day.isoformat() and not early and "--force" not in sys.argv:
        print("目前已是最近一個交易日的資料", have)
        return
    # GitHub 排程常晚好幾個小時，所以排滿整天；下午剛好被叫起來的那一次，等到 4 點再抓
    if early and "--now" not in sys.argv:
        target = now.replace(hour=16, minute=3, second=0, microsecond=0)
        print("等到下午 4 點再抓", flush=True)
        time.sleep((target - now).total_seconds())
        now = dt.datetime.now(TZ)
    # 開盤日下午：法人資料可能晚幾分鐘才公布，最多等一小時
    if today.weekday() < 5 and now.hour >= 15:
        for i in range(12):
            if twse_price(today) is None:
                print("今天沒有收盤資料（休市或尚未公布）")
                break
            if twse_inst(today):
                break
            print("法人資料還沒公布，5 分鐘後再試")
            time.sleep(300)
    days, d, otc_codes = [], today, set()
    while len(days) < KEEP and (today - d).days < 25:
        if d.weekday() < 5:
            t = twse_inst(d)
            if t:
                o = soft(tpex_inst, d, "上櫃法人")
                print(d, "上市", len(t), "上櫃", len(o))
                days.append((d, {**o, **t}, bool(o)))
                otc_codes |= o.keys() - t.keys()
        d -= dt.timedelta(days=1)
    if len(days) < 3:
        raise SystemExit("交易日資料不足 3 天，保留原本的資料")
    last = days[0][0]
    if have and last.isoformat() <= have and "--force" not in sys.argv:
        print("沒有新的交易日，不更新")
        return
    price = twse_price(last)
    if not price:
        sys.exit("沒有收盤價，保留原本的資料")
    chg, names, idx = price
    otc = soft(tpex_price, last, "上櫃收盤價")
    for x in days:
        for c, r in x[1].items():
            names.setdefault(c, r[0])
    codes = {}
    for c in sorted(names):
        rows = []
        for _, m, has_otc in days:
            # 官方表只列有買賣的標的；沒列出來就是當天買賣超 0
            r = m.get(c)
            # 上櫃資料那天沒抓到時留空，畫面會顯示資料不足
            blank = None if c in otc_codes and not has_otc else 0
            rows.append([*r[1], r[2]] if r else [blank] * 4)
        codes[c] = [names[c], chg.get(c, otc.get(c)), rows]
    data = {"days": [x[0].isoformat() for x in days], "at": now.strftime("%Y-%m-%d %H:%M"),
            "index": idx, "money": money(last), "codes": codes}
    OUT.write_text("window.DAILY=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n", "utf-8")
    print("已更新", last, len(codes), "檔", idx, data["money"])
    for c in ("0050", "00886", "2330", "6488"):
        print(c, codes.get(c))


if __name__ == "__main__":
    main()
    sync_sample()
