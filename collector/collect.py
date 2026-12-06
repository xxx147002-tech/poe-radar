#!/usr/bin/env python3
"""POE 熱度追蹤 - 資料收集器

每次執行：抓取各來源 → 計算熱度/上升速度/關鍵字/物價異動 → 寫出 docs/data/latest.json
由 GitHub Actions 定時執行，也可以在本機執行：python collector/collect.py
"""
import datetime as dt
import html
import json
import math
import os
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import requests

import categorize
import glossary
import translate

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text("utf-8"))
OUT_DIR = ROOT / "docs" / "data"
GAMES = ("poe1", "poe2")
NOW = time.time()

UA_BOT = "poe-trend-tracker/1.0 (personal trend dashboard; low frequency)"
UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
SESSION = requests.Session()
STATUS = {}  # 每個來源的成功/失敗狀態，顯示在網頁底部


def log(*a):
    print(*a, flush=True)


def get(url, params=None, ua=UA_BOT, timeout=30, tries=3, backoff=3, retry=(429, 500, 502, 503, 504)):
    last = None
    for i in range(tries):
        try:
            r = SESSION.get(url, params=params, timeout=timeout, headers={
                "User-Agent": ua, "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"})
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
            if r.status_code not in retry:
                break
        except requests.RequestException as e:
            last = repr(e)[:150]
        time.sleep(backoff * (i + 1))
    raise RuntimeError(f"{last} @ {url}")


def run_source(name, fn, *args):
    """執行一個來源，失敗不影響其他來源。"""
    try:
        res = fn(*args)
        STATUS[name] = {"ok": True, "count": len(res) if hasattr(res, "__len__") else None}
        log(f"[OK] {name}: {STATUS[name]['count']}")
        return res
    except Exception as e:
        STATUS[name] = {"ok": False, "error": str(e)[:200]}
        log(f"[FAIL] {name}: {e}")
        traceback.print_exc()
        return None


# ---------------------------------------------------------------- 分類
RE_P2 = re.compile(CFG["classify"]["poe2"], re.I)
RE_P1 = re.compile(CFG["classify"]["poe1"], re.I)
RE_POE = re.compile(CFG["classify"]["poe_related"], re.I)
LEAGUE_WORDS = {"poe1": [], "poe2": []}


def classify(text, default="unknown"):
    if RE_P2.search(text) or any(w.lower() in text.lower() for w in LEAGUE_WORDS["poe2"]):
        return "poe2"
    if RE_P1.search(text) or any(w.lower() in text.lower() for w in LEAGUE_WORDS["poe1"]):
        return "poe1"
    return default


def age_h(ts):
    return max(0.0, (NOW - ts) / 3600)


# ---------------------------------------------------------------- 聯盟
def pick_league(game):
    d = get(f"https://poe.ninja/{game}/api/data/index-state").json()
    want = CFG["league_override"].get(game)
    for lg in d["economyLeagues"]:
        if want:
            if lg["name"].lower() == want.lower():
                return lg
            continue
        if lg.get("hardcore") or lg.get("indexed") is False:
            continue
        if re.search(r"hardcore|\bhc\b|standard|ssf|ruthless", lg["name"], re.I):
            continue
        return lg
    raise RuntimeError("找不到聯盟")


# ---------------------------------------------------------------- Reddit（透過 Arctic Shift 公開鏡像）
ARCTIC = "https://arctic-shift.photon-reddit.com/api/posts/search"


def reddit(game, sub):
    hours = CFG["reddit"]["hours"]
    seen, out, fails = set(), [], 0
    # 分成每 12 小時一段查詢（這個公開服務有速率限制，查太快會回 422，所以每次之間會停一下）
    slices = []
    for i in range(0, hours, 12):
        slices.append((int(NOW - (i + 12) * 3600), int(NOW - i * 3600)))
    queue = list(slices)
    rounds = 0
    while queue and rounds < 40:
        rounds += 1
        after, before = queue.pop(0)
        try:
            data = get(ARCTIC, {"subreddit": sub, "after": after, "before": before, "limit": 100, "sort": "asc"},
                       tries=4, backoff=8, retry=(422, 429, 500, 502, 503, 504)).json().get("data") or []
        except RuntimeError:
            fails += 1
            if fails > 3:
                raise
            continue
        if len(data) >= 100:  # 這段時間文章太多，從最後一篇之後再補一段
            queue.insert(0, (int(max(x["created_utc"] for x in data)), before))
        time.sleep(4)
        for x in data:
            if x["id"] in seen or x.get("stickied") or x.get("removed_by_category"):
                continue
            seen.add(x["id"])
            sc, cm = x.get("score") or 0, x.get("num_comments") or 0
            out.append({
                "src": "reddit", "id": "rd_" + x["id"], "game": game,
                "title": html.unescape(x["title"]),
                "url": f"https://www.reddit.com/r/{x.get('subreddit', sub)}/comments/{x['id']}/",
                "author": x.get("author"), "created": int(x["created_utc"]),
                "flair": x.get("link_flair_text"), "score": sc, "comments": cm,
                "metric": sc + 2 * cm,
                "raw": (sc + 2 * cm) * (age_h(x["created_utc"]) + 6) ** -0.5,
            })
    return out


# ---------------------------------------------------------------- 巴哈姆特
def _int(s):
    s = (s or "").replace(",", "").strip()
    if s == "爆":
        return 1000
    try:
        return int(float(s))
    except ValueError:
        return 0


def bahamut(board):
    out, seen = [], set()
    for page in range(1, board.get("pages", 3) + 1):
        r = get("https://forum.gamer.com.tw/B.php", {"bsn": board["bsn"], "page": page}, ua=UA_WEB)
        r.encoding = "utf-8"
        for row in r.text.split('<tr class="b-list__row')[1:]:
            if "b-list__row--sticky" in row[:80]:
                continue
            sn = re.search(r"C\.php\?bsn=\d+&(?:amp;)?snA=(\d+)", row)
            title = re.search(r'class="b-list__main__title[^"]*">([^<]+)<', row)
            if not sn or not title or sn.group(1) in seen:
                continue
            seen.add(sn.group(1))
            gp = re.search(r'b-list__summary__gp[^>]*>([^<]*)<', row)
            inter = re.search(r'title="互動：([\d,]+)"', row)
            pop = re.search(r'title="人氣：([\d,]+)"', row)
            sub = re.search(r'data-subbsn="(\d+)"[^>]*>([^<]+)<', row)
            last = re.search(r'b-list__time__edittime">\s*<a[^>]*>([^<]+)<', row)
            brief = re.search(r'class="b-list__brief">([^<]*)<', row)
            thumb = re.search(r'data-thumbnail="([^"]+)"', row)
            t = html.unescape(title.group(1)).strip()
            gpv, iv, pv = _int(gp and gp.group(1)), _int(inter and inter.group(1)), _int(pop and pop.group(1))
            game = board["game"]
            if sub and int(sub.group(1)) in board.get("poe2_subbsn", []):
                game = "poe2"
            elif game == "poe1":
                game = classify(t, "poe1")
            out.append({
                "src": "bahamut", "id": f"bh_{board['bsn']}_{sn.group(1)}", "game": game,
                "title": t, "url": f"https://forum.gamer.com.tw/C.php?bsn={board['bsn']}&snA={sn.group(1)}",
                "sub": sub and html.unescape(sub.group(2)), "last_reply": last and last.group(1).strip(),
                "brief": brief and html.unescape(brief.group(1)).strip()[:120],
                "thumb": thumb and html.unescape(thumb.group(1)),
                "gp": gpv, "comments": iv, "views": pv, "sn": int(sn.group(1)),
                "metric": gpv * 3 + iv * 2 + pv / 100,
                "raw": gpv * 3 + iv * 2 + pv / 100,
            })
        time.sleep(1.5)
    # 列表依「最新回覆」排序，舊文章會因為有人回覆浮上來；用文章編號估計新舊，越舊權重越低
    if out:
        top = max(x["sn"] for x in out)
        for x in out:
            x["raw"] *= 1 / (1 + (top - x["sn"]) / 400)
    return out


# ---------------------------------------------------------------- YouTube
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "media": "http://search.yahoo.com/mrss/"}


def _yt_item(vid, title, ch_name, lang, published, views, thumb, default_game, poe_only, via):
    if not poe_only and not RE_POE.search(title):
        return None
    return {
        "src": "youtube", "id": "yt_" + vid, "game": classify(title, default_game),
        "title": title, "url": f"https://www.youtube.com/watch?v={vid}", "author": ch_name,
        "lang": lang, "created": int(published), "views": views, "thumb": thumb, "via": via,
        "metric": views, "raw": views * (age_h(published) + 3) ** -0.7,
    }


def youtube_rss():
    yc = CFG["youtube"]
    out = []
    for ch in yc["channels"]:
        try:
            r = get("https://www.youtube.com/feeds/videos.xml", {"channel_id": ch["id"]})
        except Exception as e:
            log("  yt channel fail", ch["name"], e)
            continue
        root = ET.fromstring(r.content)
        for e in root.findall("a:entry", NS):
            vid = e.findtext("yt:videoId", namespaces=NS)
            title = e.findtext("a:title", namespaces=NS) or ""
            pub = dt.datetime.fromisoformat(e.findtext("a:published", namespaces=NS)).timestamp()
            if age_h(pub) > yc["days"] * 24:
                continue
            link = e.find("a:link", NS)
            if link is not None and "/shorts/" in (link.get("href") or ""):
                continue
            st = e.find("media:group/media:community/media:statistics", NS)
            th = e.find("media:group/media:thumbnail", NS)
            it = _yt_item(vid, title, ch["name"], ch.get("lang", "en"), pub,
                          int(st.get("views")) if st is not None else 0,
                          th.get("url") if th is not None else None,
                          ch.get("game", "unknown"), ch.get("poe_only", False), "channel")
            if it:
                out.append(it)
        time.sleep(0.5)
    return out


def youtube_api():
    key = os.environ.get("YT_API_KEY")
    if not key:
        return []
    out, base = [], "https://www.googleapis.com/youtube/v3/"
    after = dt.datetime.fromtimestamp(NOW - 4 * 86400, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for game, queries in CFG["youtube"]["api_search"].items():
        for q in queries:
            zh = bool(re.search(r"[一-鿿]", q))
            s = get(base + "search", {"key": key, "part": "snippet", "q": q, "type": "video", "order": "viewCount",
                                      "publishedAfter": after, "maxResults": 15,
                                      "relevanceLanguage": "zh-Hant" if zh else "en"}).json()
            ids = [x["id"]["videoId"] for x in s.get("items", [])]
            if not ids:
                continue
            v = get(base + "videos", {"key": key, "part": "snippet,statistics", "id": ",".join(ids)}).json()
            for x in v.get("items", []):
                sn, stt = x["snippet"], x.get("statistics", {})
                pub = dt.datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00")).timestamp()
                it = _yt_item(x["id"], html.unescape(sn["title"]), sn["channelTitle"], "zh" if zh else "en", pub,
                              int(stt.get("viewCount", 0)),
                              sn.get("thumbnails", {}).get("medium", {}).get("url"), game, True, "search")
                if it:
                    out.append(it)
    return out


# ---------------------------------------------------------------- Bilibili（公開的綜合搜尋介面，不需登入）
def bilibili():
    bc = CFG["bilibili"]
    out = []
    for game, queries in bc["queries"].items():
        for q in queries:
            try:
                r = get("https://api.bilibili.com/x/web-interface/search/all/v2", {"keyword": q}, ua=UA_WEB)
                d = r.json()
            except Exception as e:
                log("  B站搜尋失敗", q, e)
                continue
            if d.get("code") != 0:  # 被風控擋下就停，不嘗試繞過
                raise RuntimeError(f"B站回應 code={d.get('code')} {d.get('message')}")
            for grp in d["data"].get("result", []):
                if grp.get("result_type") != "video":
                    continue
                for v in grp.get("data", []):
                    pub = v.get("pubdate") or 0
                    if not v.get("bvid") or not pub or age_h(pub) > bc["days"] * 24:
                        continue
                    title = categorize.to_trad(html.unescape(re.sub(r"<[^>]+>", "", v.get("title", ""))))
                    if not RE_POE.search(title) and not re.search(r"流放|流亡", title):
                        continue
                    pic = v.get("pic") or ""
                    if pic.startswith("//"):
                        pic = "https:" + pic
                    play = v.get("play") or 0
                    vg = classify(title, "unknown")
                    if vg == "unknown":  # 標題只寫「流放之路」沒有 2 的，通常是一代
                        vg = "poe1" if re.search(r"流放之路(?!\s*2)", title) else game
                    out.append({
                        "src": "bilibili", "id": "bl_" + v["bvid"], "game": vg,
                        "title": title, "url": f"https://www.bilibili.com/video/{v['bvid']}",
                        "author": v.get("author"), "lang": "zh", "created": int(pub), "views": play,
                        "likes": v.get("like"), "thumb": pic, "via": "search",
                        "metric": play, "raw": play * (age_h(pub) + 3) ** -0.7,
                    })
            time.sleep(2.5)
    return out


# ---------------------------------------------------------------- NGA（選用：需要你自己的登入 cookie）
def nga():
    cookie = os.environ.get("NGA_COOKIE")
    boards = CFG.get("nga", {}).get("boards", [])
    if not cookie or not boards:
        return []
    out = []
    for b in boards:
        r = SESSION.get("https://bbs.nga.cn/thread.php", params={"fid": b["fid"], "lite": "js"}, timeout=30,
                        headers={"User-Agent": UA_WEB, "Cookie": cookie, "Referer": "https://bbs.nga.cn/"})
        if r.status_code != 200:
            raise RuntimeError(f"NGA HTTP {r.status_code}（cookie 可能過期，請重新設定 NGA_COOKIE）")
        text = r.content.decode("gbk", "replace")
        text = text[text.find("{"):]
        data = json.loads(re.sub(r"[\x00-\x1f]", " ", text), strict=False)
        threads = (data.get("data") or {}).get("__T") or {}
        for t in (threads.values() if isinstance(threads, dict) else threads):
            if not t.get("tid"):
                continue
            title = categorize.to_trad(html.unescape(re.sub(r"\[[^\]]*\]", "", t.get("subject", "")))).strip()
            replies = int(t.get("replies") or 0)
            created = int(t.get("postdate") or 0)
            out.append({
                "src": "nga", "id": f"ng_{t['tid']}", "game": classify(title, b["game"]),
                "title": title, "url": f"https://bbs.nga.cn/read.php?tid={t['tid']}",
                "author": t.get("author"), "created": created or None, "comments": replies,
                "metric": replies, "raw": replies * ((age_h(created) + 6) ** -0.4 if created else 1),
            })
        time.sleep(3)
    return out


# ---------------------------------------------------------------- poe.ninja 物價
def _spark_changes(sp):
    data = [x for x in (sp or {}).get("data") or [] if x is not None]
    total = (sp or {}).get("totalChange")
    d24 = None
    if len(data) >= 2:
        a, b = data[-1], data[-2]
        d24 = ((1 + a / 100) / (1 + b / 100) - 1) * 100 if b > -100 else None
    nulls = sum(1 for x in (sp or {}).get("data") or [] if x is None)
    return total, d24, nulls


def ninja(game, league):
    nc = CFG["ninja"][game]
    items, names, unit = [], set(), None
    for cat in nc["categories"]:
        kind, typ, slug = cat[:3]
        names_only = len(cat) > 3 and cat[3] == "names_only"
        u = (f"https://poe.ninja/{game}/api/economy/exchange/current/overview" if kind == "exchange"
             else f"https://poe.ninja/{game}/api/economy/stash/current/item/overview")
        try:
            d = get(u, {"league": league["name"], "type": typ}).json()
        except Exception as e:
            log("  ninja fail", typ, e)
            continue
        page = f"https://poe.ninja/{game}/economy/{league['url']}/{slug}"
        if kind == "exchange":
            core = d.get("core", {})
            if core.get("rates"):
                unit = unit or {"primary": core.get("primary"), "secondary": core.get("secondary"),
                                "rates": core.get("rates")}
            meta = {x["id"]: x for x in d.get("items", [])}
            for ln in d.get("lines", []):
                m = meta.get(ln["id"], {})
                names.add(m.get("name", ""))
                total, d24, nulls = _spark_changes(ln.get("sparkline"))
                items.append({"name": m.get("name", ln["id"]), "cat": slug, "icon": m.get("image"),
                              "value": ln.get("primaryValue"), "volume": ln.get("volumePrimaryValue"),
                              "listing": None, "ch7": total, "ch24": d24, "nulls": nulls,
                              "url": f"{page}/{m.get('detailsId', '')}", "movers": True,
                              "base_name": m.get("name", ln["id"]), "kind": "exchange"})
        else:
            for ln in d.get("lines", []):
                names.add(ln.get("name", ""))
                if names_only:
                    continue
                total, d24, nulls = _spark_changes(ln.get("sparkLine") or ln.get("sparkline"))
                nm = ln["name"] + (f"（{ln['variant']}）" if ln.get("variant") else "")
                if ln.get("links"):
                    nm += f" {ln['links']}L"
                items.append({"name": nm, "base": ln.get("baseType"), "cat": slug, "icon": ln.get("icon"),
                              "value": ln.get("chaosValue") if game == "poe1" else ln.get("primaryValue"),
                              "volume": None, "listing": ln.get("listingCount"),
                              "ch7": total, "ch24": d24, "nulls": nulls,
                              "url": f"{page}/{ln.get('detailsId', '')}", "movers": True,
                              "base_name": ln.get("name"), "kind": "stash",
                              "mods": [x.get("text", "") for x in (ln.get("explicitModifiers") or [])][:8]})
        time.sleep(0.7)
    if unit is None:
        unit = {"primary": "chaos" if game == "poe1" else "divine", "rates": {}}

    def liquid(x):
        if (x["value"] or 0) < nc["min_value"] or x["nulls"] > 2 or x["ch7"] is None:
            return False
        if x["listing"] is not None:
            return x["listing"] >= nc["min_listing"]
        return (x["volume"] or 0) >= nc["min_volume"]

    pool = [x for x in items if liquid(x)]
    for x in pool:
        x.pop("nulls", None)
        x.pop("movers", None)
    return {
        "unit": unit,
        "up7": sorted(pool, key=lambda x: -x["ch7"])[:20],
        "down7": sorted(pool, key=lambda x: x["ch7"])[:20],
        "up24": sorted([x for x in pool if x["ch24"] is not None], key=lambda x: -x["ch24"])[:20],
        "volume": sorted([x for x in pool if x["volume"]], key=lambda x: -x["volume"])[:20],
        "tracked": len(pool),
    }, {n for n in names if n}


# ---------------------------------------------------------------- 物價 × 討論 交叉比對
STAT_WORDS = set("""life mana energy shield resistance resistances resist damage speed armour armor evasion
weapon weapons attribute attributes strength dexterity intelligence critical accuracy block rarity quantity
experience charge charges duration cost efficiency level levels maximum regeneration recovery leech
movement attack cast spell area radius projectile physical elemental fire cold lightning chaos item items
quality socket sockets gem gems flask flasks stun ailment ailments""".split())
def _mentions(x, en_low, zh):
    """這則討論/影片有沒有提到這個名稱（英文看整字，中文看子字串）。"""
    t = x["title"].lower()
    if en_low:
        i = t.find(en_low)
        if i >= 0 and not (i > 0 and t[i - 1].isalnum()) and not (
                i + len(en_low) < len(t) and t[i + len(en_low)].isalnum()):
            return True
        if any(en.lower() == en_low for en, _ in x.get("terms", [])):
            return True
    if zh and len(zh) >= 2 and (zh in x["title"] or zh in (x.get("title_zh") or "")):
        return True
    return False


def explain_movers(market, gi, gl, game, league, hot_en, hot_zh):
    """替每個漲跌的物品找線索：誰在討論它、它的詞綴跟哪些熱門技能/機制有關、有多少人在用（poe.ninja 連結）。"""
    seen = {}
    for k in ("up24", "up7", "down7", "volume"):
        for it in market[k]:
            if it["url"] in seen:
                it["why"] = seen[it["url"]]
                continue
            base = (it.get("base_name") or it["name"]).strip()
            nm = base[len("Foulborn "):] if base.startswith("Foulborn ") else base
            zh = gl.zh(nm)
            direct = sorted([x for x in gi if _mentions(x, nm.lower(), zh)], key=lambda x: -x.get("heat", 0))
            # 詞綴裡出現的技能/機制名稱
            mod_terms = []
            for mod in it.get("mods", []):
                for en, z in gl.find(mod):
                    if en.lower() == nm.lower() or (en, z) in mod_terms:
                        continue
                    words = set(en.lower().split())
                    # 生命、抗性、攻速這類通用屬性每件裝備都有，不能拿來推論流派；輔助寶石例外
                    if words & STAT_WORDS and not en.endswith("Support"):
                        continue
                    mod_terms.append((en, z))
            mod_terms = mod_terms[:6]
            related = []
            if mod_terms:
                direct_ids = {x["id"] for x in direct}
                for x in sorted(gi, key=lambda x: -x.get("heat", 0)):
                    if x["id"] in direct_ids:
                        continue
                    if any(_mentions(x, en.lower(), z) for en, z in mod_terms):
                        related.append(x)
                    if len(related) >= 3:
                        break
            hot = [[en, z] for en, z in mod_terms if en in hot_en or (z and z in hot_zh)]
            signals = []
            if it.get("listing") is not None and it["listing"] < 30:
                signals.append(f"流通量很少（只有約 {it['listing']} 件在賣），價格容易被少數人拉抬或炒作")
            if direct:
                signals.append(f"社群有 {len(direct)} 則討論/影片直接提到它")
            if hot:
                signals.append("詞綴相關的「" + "、".join(z or en for en, z in hot) + "」正是熱門關鍵字")
            elif related:
                signals.append(f"有 {len(related)} 則熱門內容和它的詞綴機制有關")
            ch24, ch7 = it.get("ch24"), it.get("ch7")
            if ch24 is not None and ch7 is not None and ch24 > 50 and ch24 >= ch7 * 0.8:
                signals.append("幾乎是最近一天才開始漲，可能剛被發現或剛被炒")
            if not signals:
                signals.append("目前找不到相關討論，可能是供需變化或少量交易造成")
            why = {
                "zh": zh,
                "signals": signals,
                "mentions": [{"title": x.get("title_zh") or x["title"], "url": x["url"], "src": x["src"]} for x in direct[:3]],
                "mention_count": len(direct),
                "mod_terms": [[en, z] for en, z in mod_terms],
                "hot_terms": hot,
                "related": [{"title": x.get("title_zh") or x["title"], "url": x["url"], "src": x["src"]} for x in related],
                "builds_url": (f"https://poe.ninja/zh-tw/{game}/builds/{league['url']}?items={requests.utils.quote(base)}"
                               if it.get("kind") == "stash" and league else None),
                "mods": it.get("mods", [])[:6],
            }
            seen[it["url"]] = why
            it["why"] = why
    for k in ("up24", "up7", "down7", "volume"):
        for it in market[k]:
            it.pop("mods", None)


# ---------------------------------------------------------------- 熱度/上升/關鍵字
SEEN_KEEP_HOURS = 96  # 「上次看到的數字」保留幾小時，用來在某次抓取失敗後仍能比較


def score_heat(items, seen):
    """每個(來源,遊戲)分組內，用百分位數換算 0~100 的熱度；並和「最後一次成功看到」比較算出上升速度。
    seen：{id: [metric, fetched]}，跨多次更新保存，所以某次來源抓取失敗也不會讓下次無從比較。"""
    groups = defaultdict(list)
    for x in items:
        groups[(x["src"], x["game"])].append(x)
    for g in groups.values():
        ranked = sorted(g, key=lambda x: x["raw"])
        n = len(ranked)
        for i, x in enumerate(ranked):
            x["heat"] = round(100 * (i + 1) / n) if n > 1 else 50
    for x in items:
        if x.get("stale"):  # 這次抓取失敗、沿用上次的資料：不重算上升速度
            continue
        p = seen.get(x["id"])
        x["velocity"] = None
        if p and p[1] and NOW - p[1] > 60:
            hrs = max(0.25, (NOW - p[1]) / 3600)
            x["velocity"] = round((x["metric"] - p[0]) / hrs, 2)
        x["fetched"] = int(NOW)
    for g in groups.values():
        vs = sorted(x["velocity"] for x in g if x.get("velocity") and x["velocity"] > 0)
        cut = vs[int(len(vs) * 0.85)] if len(vs) >= 5 else None
        for x in g:
            if x.get("stale"):
                continue
            x["rising"] = bool(cut is not None and x["velocity"] and x["velocity"] >= cut)
            x["new"] = x["id"] not in seen and bool(seen)


def feed_key(x):
    """同一個抓取來源（某個巴哈板、某個 subreddit…）的分組鍵，用來判斷這次是不是整個抓失敗。"""
    if x["src"] == "bahamut":
        return x["id"].rsplit("_", 1)[0]
    if x["src"] == "reddit":
        return f"reddit:{x['game']}"
    return x["src"]


def carry_forward(items, prev_items):
    """某個來源這次完全沒抓到（例如巴哈暫時擋掉 GitHub 的主機）時，沿用上次的資料 24 小時，網頁才不會空掉。"""
    fresh = {feed_key(x) for x in items}
    carried = []
    for x in prev_items.values():
        if feed_key(x) in fresh or NOW - (x.get("fetched") or 0) > 24 * 3600:
            continue
        y = dict(x)
        y["stale"] = True
        y["rising"] = False
        y["new"] = False
        y["velocity"] = None
        carried.append(y)
    if carried:
        log(f"  沿用上次資料：{len(carried)} 筆（{', '.join(sorted({feed_key(x) for x in carried}))}）")
    return carried


ZH_SOURCES = ("bahamut", "nga", "bilibili")
VIDEO_SOURCES = ("youtube", "bilibili")

EN_STOP = set("""
this that with have from your what when they them their there then than just like will would could should
about after before into over only also more most some such very much many make made does done doing been
being were want need know think thing things really still even ever every each other another same here
where which while because since until again first last next good best better great nice cool feel feels
feeling look looks looking post posts thread question questions help please anyone someone something
anything nothing everyone everything guys today time times year years week weeks days hour hours game
games play playing played player players poe2 poe1 path exile league leagues build builds update patch
patches thoughts state why how who whose shall can't don't doesn't isn't i'm i've you're it's that's
what's there's let's gonna wanna yeah lol worth getting going gets give gave take took come came back
able actually already always around away down enough finally less little long lot lots maybe never
new old once part right since sure though through too under using used well without work works working
worked into onto ever found find again also than then them guide video videos stream live highlights
showcase review first second third day vs part thank thanks love hate fun funny pretty kinda
rare unique uniques class classes skill skills start boss bosses release loot craft crafting combos maps
drop drops item items currency trade price prices farm farming strategy
""".split())


def en_keywords(items, names):
    """英文：比對 poe.ninja 物品/技能名稱＋設定檔關鍵字。"""
    terms = {n for n in names if len(n) >= 5 and not n.lower().startswith(("uncut", "lesser", "greater"))}
    lowered = [(t, t.lower()) for t in terms]
    hits = defaultdict(lambda: {"count": 0, "heat": 0, "src": set(), "samples": []})
    for x in items:
        if x.get("lang") == "zh" or x["src"] in ZH_SOURCES:
            continue
        tl = x["title"].lower()
        matched = []
        for t, l in lowered:
            i = tl.find(l)
            if i < 0:
                continue
            if (i > 0 and tl[i - 1].isalnum()) or (i + len(l) < len(tl) and tl[i + len(l)].isalnum()):
                continue
            matched.append(t)
        # 只保留最長的（避免 "Mageblood" 同時算到更短的名字）
        matched = [m for m in matched if not any(m != o and m.lower() in o.lower() for o in matched)]
        # 再加上標題裡的一般英文詞（之後只保留出現很多次的）
        for w in {w for w in re.findall(r"[a-z][a-z'\-]{3,}", tl) if w not in EN_STOP}:
            if not any(w in m.lower() for m in matched):
                matched.append("~" + w)
        for m in matched:
            h = hits[m]
            h["count"] += 1
            h["heat"] += x.get("heat", 0)
            h["src"].add(x["src"])
            if len(h["samples"]) < 3:
                h["samples"].append({"title": x["title"], "url": x["url"], "src": x["src"]})
    return hits


def zh_keywords(items, extra_words, known=frozenset()):
    """中文：斷詞統計。台服官方名詞（known）和設定檔關鍵字算「專有名詞」，其他一般詞要出現更多次才列出。"""
    extra_words = list(extra_words) + [w for w in known if 2 <= len(w) <= 8]
    known = set(known) | set(extra_words)
    try:
        import jieba
        jieba.setLogLevel(60)
        for w in extra_words:
            jieba.add_word(w, freq=50000)
        cut = jieba.lcut
    except ImportError:
        cut = None
    stop = {w.lower() for w in CFG["zh_stopwords"]}
    hits = defaultdict(lambda: {"count": 0, "heat": 0, "src": set(), "samples": []})
    display = {}
    for x in items:
        if not (x["src"] in ZH_SOURCES or x.get("lang") == "zh"):
            continue
        t = re.sub(r"【[^】]*】|\[[^\]]*\]", " ", x["title"])
        words = {w.strip() for w in (cut(t) if cut else [w for w in extra_words if w in t])}
        seen_keys = set()
        for w in words:
            key = w.lower()
            if len(w) < 2 or key in stop or key in seen_keys or not re.search(r"[一-鿿A-Za-z]", w):
                continue
            if re.fullmatch(r"[A-Za-z]{1,2}", w):  # 太短的英文（BD、of…）沒意義
                continue
            seen_keys.add(key)
            display.setdefault(key, w.upper() if w.isascii() else w)
            h = hits[display[key] if w in known else "~" + display[key]]
            h["count"] += 1
            h["heat"] += x.get("heat", 0)
            h["src"].add(x["src"])
            if len(h["samples"]) < 3:
                h["samples"].append({"title": x["title"], "url": x["url"], "src": x["src"]})
    return hits


def finalize_kw(hits, prev_counts, min_count, limit, generic_min=5):
    rows = []
    for k, h in list(hits.items()):
        generic = k.startswith("~")
        if generic:  # 一般英文詞：要出現更多次才算，權重較低，首字母大寫顯示
            if h["count"] < max(generic_min, min_count):
                continue
            k = k[1:].capitalize()
            if k in hits:
                continue
        elif h["count"] < min_count:
            continue
        pc = prev_counts.get(k)
        rows.append({"term": k, "count": h["count"], "heat": h["heat"], "sources": sorted(h["src"]),
                     "samples": h["samples"], "prev": pc, "generic": generic,
                     "cross": not generic and len(h["src"]) >= 2,
                     "_rank": h["heat"] * (0.4 if generic else 1) + (300 if not generic and len(h["src"]) >= 2 else 0)})
    rows.sort(key=lambda r: (-r["_rank"], -r["count"]))
    for r in rows:
        r.pop("_rank")
    return rows[:limit]


# ---------------------------------------------------------------- 讀取上一次的資料
def load_prev(name):
    base = os.environ.get("PREV_BASE_URL")
    if base:
        try:
            r = SESSION.get(base.rstrip("/") + "/" + name, timeout=30,
                            params={"t": int(NOW)}, headers={"User-Agent": UA_BOT})
            if r.status_code == 200:
                return r.json()
            log(f"  prev {name}: HTTP {r.status_code}（第一次執行是正常的）")
        except Exception as e:
            log("  prev fail", e)
    p = OUT_DIR / name
    if p.exists():
        try:
            return json.loads(p.read_text("utf-8"))
        except Exception:
            pass
    return None


# ---------------------------------------------------------------- 主程式
def main():
    prev = load_prev("latest.json") or {}
    history = load_prev("history.json") or {"poe1": {}, "poe2": {}}
    prev_items = {}
    for g in GAMES:
        gd = prev.get("games", {}).get(g, {})
        for x in gd.get("posts", []) + gd.get("videos", []):
            prev_items[x["id"]] = x

    leagues = {}
    for g in GAMES:
        lg = run_source(f"ninja-league-{g}", lambda g=g: [pick_league(g)])
        if lg:
            leagues[g] = lg[0]
            LEAGUE_WORDS[g].append(lg[0]["name"])

    items = []
    for g in GAMES:
        for sub in CFG["reddit"]["subreddits"][g]:
            items += run_source(f"Reddit r/{sub}", reddit, g, sub) or []
    for b in CFG["bahamut"]:
        items += run_source(f"巴哈 {b['name']}", bahamut, b) or []
    items += run_source("YouTube 頻道", youtube_rss) or []
    if os.environ.get("YT_API_KEY"):
        items += run_source("YouTube 搜尋(API)", youtube_api) or []
    items += run_source("B站 搜尋", bilibili) or []
    if os.environ.get("NGA_COOKIE") and CFG.get("nga", {}).get("boards"):
        items += run_source("NGA", nga) or []

    # 去重（同一支影片可能同時來自頻道和搜尋）
    uniq = {}
    for x in items:
        uniq.setdefault(x["id"], x)
    items = list(uniq.values())

    # 「最後一次成功看到」的數字；第一次啟用時從上一份資料建立
    last_seen = load_prev("seen.json") or {
        x["id"]: [x.get("metric"), x.get("fetched")] for x in prev_items.values()
        if x.get("metric") is not None and x.get("fetched") and not x.get("stale")}
    items += carry_forward(items, prev_items)
    score_heat(items, last_seen)
    for x in items:
        if not x.get("stale"):
            last_seen[x["id"]] = [round(x["metric"], 2), int(NOW)]
    last_seen = {k: v for k, v in last_seen.items() if v[1] and NOW - v[1] < SEEN_KEEP_HOURS * 3600}

    # ---- 詞庫：英文標題標出遊戲名詞的台服譯名
    gl_data, rebuilt = glossary.load_or_build(load_prev("glossary.json"), log)
    STATUS["中英詞庫"] = {"ok": bool(gl_data.get("games")), "count": sum(
        len(v.get("terms", {})) for v in gl_data.get("games", {}).values()), "rebuilt": rebuilt}
    gls = {g: glossary.Glossary(gl_data.get("games", {}).get(g, {}).get("terms", {})) for g in GAMES}
    for x in items:
        if x.get("lang") != "zh" and x["src"] not in ZH_SOURCES:
            x["terms"] = gls["poe2" if x["game"] == "poe2" else "poe1"].find(x["title"])

    # ---- 分類：先用規則，再沿用上次 AI 的結果
    for x in items:
        x["cat"] = categorize.categorize(x)
        x["cat_by"] = "rule"
        p = prev_items.get(x["id"])
        if p and p.get("ai_done") and p.get("title") == x["title"]:
            for k in ("title_zh", "cat", "cat_by", "ai_done"):
                if k in p:
                    x[k] = p[k]
        elif p and p.get("mt_done") and p.get("title") == x["title"]:
            for k in ("title_zh", "mt_done"):
                if k in p:
                    x[k] = p[k]

    # ---- 每個遊戲要顯示的內容
    shown = {}
    for g in GAMES:
        gi = [x for x in items if x["game"] in (g, "unknown")]
        posts = sorted([x for x in gi if x["src"] not in VIDEO_SOURCES], key=lambda x: -x["heat"])[:180]
        videos = sorted([x for x in gi if x["src"] in VIDEO_SOURCES], key=lambda x: -x["raw"])[:110]
        shown[g] = (gi, posts, videos)

    # ---- 選用：AI 翻譯＋分類（只處理會顯示、而且還沒處理過的；熱度高的先）
    if translate.enabled():
        seen, todo = set(), []
        for g in GAMES:
            for x in shown[g][1] + shown[g][2]:
                if not x.get("ai_done") and x["id"] not in seen:
                    seen.add(x["id"])
                    todo.append(x)
        todo.sort(key=lambda x: -x.get("heat", 0))
        n = run_source("AI 翻譯/分類", lambda: [None] * translate.run(todo, CFG.get("ai", {}), log))
        STATUS["AI 翻譯/分類"]["pending"] = max(0, len(todo) - (len(n) if n else 0))
    elif translate.mt_enabled(CFG.get("ai", {})):
        # 免費：沒有 AI 金鑰時，用 Google 翻譯把英文標題翻成繁中（只翻會顯示、還沒翻過的；熱度高的先）
        seen, todo = set(), []
        for g in GAMES:
            for x in shown[g][1] + shown[g][2]:
                if (not x.get("mt_done") and not x.get("ai_done") and x["id"] not in seen
                        and x.get("lang") != "zh" and x["src"] not in ZH_SOURCES
                        and re.search(r"[A-Za-z]{2}", x["title"]) and not re.search(r"[一-鿿]{2}", x["title"])):
                    seen.add(x["id"])
                    todo.append(x)
        todo.sort(key=lambda x: -x.get("heat", 0))
        n = run_source("Google 翻譯", lambda: [None] * translate.mt_run(todo, CFG.get("ai", {}), log))
        STATUS["Google 翻譯"]["pending"] = max(0, len(todo) - (len(n) if n else 0))

    out = {"generated_at": int(NOW), "status": STATUS, "games": {},
           "categories": categorize.CATEGORIES, "ai": translate.enabled(),
           "repo": os.environ.get("GITHUB_REPOSITORY")}
    today = dt.datetime.fromtimestamp(NOW, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    for g in GAMES:
        gi, posts, videos = shown[g]
        market, names = None, set()
        if g in leagues:
            res = run_source(f"poe.ninja {g.upper()}", lambda g=g: ninja(g, leagues[g]))
            if res:
                market, names = res
        en_kw = [k for k in CFG["keywords"][g] if not re.search(r"[一-鿿]", k)]
        names |= set(en_kw)
        zh_extra = [k for k in CFG["keywords"][g] if re.search(r"[一-鿿]", k)]
        zh_extra += [gls[g].zh(k) for k in en_kw if gls[g].zh(k)]

        hist_g = history.setdefault(g, {})
        days = sorted(d for d in hist_g if d < today)
        yday = hist_g[days[-1]] if days else {}
        en = finalize_kw(en_keywords(gi, names), yday.get("en", {}), 2, 40)
        for r in en:
            r["zh"] = gls[g].zh(r["term"])
        zh_known = set(gl_data.get("games", {}).get(g, {}).get("terms", {}).values())
        zh = finalize_kw(zh_keywords(gi, zh_extra, zh_known), yday.get("zh", {}), 2, 40, generic_min=4)
        cats = defaultdict(int)
        for x in posts + videos:
            cats[x["cat"]] += 1
        hist_g[today] = {"en": {r["term"]: r["count"] for r in en}, "zh": {r["term"]: r["count"] for r in zh},
                         "cats": dict(cats)}
        for d in sorted(hist_g)[:-45]:
            del hist_g[d]

        out["games"][g] = {
            "league": leagues.get(g),
            "posts": posts,
            "videos": videos,
            "market": market,
            "keywords": {"en": en, "zh": zh},
            "cats": dict(cats),
            "cats_yday": yday.get("cats"),
            "quick_links": CFG["quick_links"][g],
        }
        if market:  # 物價表的物品名稱也附上中文
            for k in ("up7", "down7", "up24", "volume"):
                for it in market[k]:
                    nm, pre = re.sub(r"（.*?）| \dL$", "", it["name"]).strip(), ""
                    if nm.startswith("Foulborn "):
                        nm, pre = nm[len("Foulborn "):], "穢生 "
                    z = gls[g].zh(nm)
                    it["zh"] = pre + z if z else None
            explain_movers(market, gi, gls[g], g, leagues.get(g),
                           {r["term"] for r in en}, {r["term"] for r in zh})
            if translate.enabled():
                run_source(f"AI 漲價推測 {g.upper()}", lambda m=market, g=g: [None] * translate.explain_movers(
                    m, g, prev.get("games", {}).get(g, {}).get("market"), CFG.get("ai", {}), log))

    for g in GAMES:
        for x in out["games"][g]["posts"] + out["games"][g]["videos"]:
            x["raw"] = round(x["raw"], 3)
            x["metric"] = round(x["metric"], 2)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "latest.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), "utf-8")
    (OUT_DIR / "history.json").write_text(json.dumps(history, ensure_ascii=False, separators=(",", ":")), "utf-8")
    (OUT_DIR / "seen.json").write_text(json.dumps(last_seen, separators=(",", ":")), "utf-8")
    (OUT_DIR / "glossary.json").write_text(json.dumps(gl_data, ensure_ascii=False, separators=(",", ":")), "utf-8")
    ok = sum(1 for s in STATUS.values() if s["ok"])
    log(f"完成：{ok}/{len(STATUS)} 個來源成功，共 {len(items)} 筆")
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
