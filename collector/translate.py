"""選用：用 Claude 把英文標題翻成繁體中文，並順便分類。

只有在 GitHub Secrets 設定了 ANTHROPIC_API_KEY 才會執行；沒設定時改用免費的 Google 翻譯（mt_run），
分類用規則（categorize.py）。兩種都失敗時，英文標題只會標出遊戲專有名詞的台服譯名（glossary.py）。

每次只處理「新出現」的標題，翻過的會從上一次的資料沿用，不會重複花錢。
"""
import json
import os

from categorize import CATEGORIES, CAT_IDS

SYSTEM = f"""你是《流亡黯道》(Path of Exile 1/2) 台灣玩家社群的編輯，負責整理 Reddit、YouTube、巴哈姆特、B站的標題。

對每一筆標題：
1. zh：如果標題不是中文，翻成自然、口語的台灣繁體中文（像巴哈玩家會寫的標題）。
   - 遊戲專有名詞一律使用台服官方譯名（與流亡編年史 poedb.tw 相同）。每筆資料的 terms 會提供標題中出現的名詞對照，必須照用。
   - terms 沒提供的專有名詞（新物品、新機制），沒把握就保留英文原文，不要自己發明譯名。
   - 玩家黑話照台灣慣用說法：build→流派/BD、league start→開季、SSF→自力、HC→專家、boss→王、juice→強化、div→神聖石、ex→崇高石、mirror→卡蘭德的魔鏡、T17→T17。
   - 標題已經是中文就回傳空字串。
2. cat：從下列分類選一個最符合的（只能用代號）：
{chr(10).join(f"   - {c}：{n}" for c, n in CATEGORIES)}
   判斷原則：介紹或展示某個職業/技能配法的是 build；講怎麼刷錢、輿圖策略的是 farm；講怎麼做裝備的是 craft；
   不限定流派的教學、新手指南、機制解說是 guide；
   講物價、市場、交易的是 trade；炫耀打到好東西的是 loot；官方公告、改版內容、預告、訪談是 news；
   發問求助是 question；感想、意見、抱怨是 discuss；過濾器、網站、外掛工具是 tool；梗圖、搞笑是 meme。

依照輸入的 i 逐筆回傳，不要漏掉任何一筆。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "i": {"type": "integer"},
                    "zh": {"type": "string"},
                    "cat": {"type": "string", "enum": CAT_IDS},
                },
                "required": ["i", "zh", "cat"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


MOVER_SYSTEM = """你是《流亡黯道》(Path of Exile) 的經濟分析師，替台灣玩家解釋 poe.ninja 上物價異動的可能原因。

每筆資料有：物品名稱（英文與台服譯名）、詞綴、價格變化、刊登數量、社群中直接提到它的標題、以及和它詞綴有關的熱門內容。
請用台灣繁體中文寫 1～2 句話推測漲跌原因，遊戲名詞使用台服譯名。

原則：
- 只根據提供的資料推論。看得出是哪個流派/技能/機制帶動需求就直接說出來（例如「詞綴強化召喚物，和正熱門的XX流派需求有關」）。
- 刊登數很少（低於 30）時，要提醒可能是流通量少造成的價格波動或炒作。
- 證據不足就老實說「資料不足，可能是…」，不要編造不存在的改版或事件。
- confidence：有討論或熱門流派直接佐證給 high，只能從詞綴推論給 medium，幾乎沒有線索給 low。"""

MOVER_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "i": {"type": "integer"},
                    "reason": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                },
                "required": ["i", "reason", "confidence"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def explain_movers(market, game, prev_market, cfg, log=print):
    """替漲最多的物品寫一句「可能原因」。同一件物品 12 小時內沿用上次結果，不重複收費。"""
    import time
    import anthropic

    prev_ai = {}
    for k in ("up24", "up7", "down7"):
        for it in (prev_market or {}).get(k, []):
            ai = (it.get("why") or {}).get("ai")
            if ai:
                prev_ai[it["url"]] = ai
    picks, seen = [], set()
    for k, n in (("up24", 8), ("up7", 5), ("down7", 3)):
        for it in market[k][:n]:
            if it["url"] not in seen:
                seen.add(it["url"])
                picks.append(it)
    todo = []
    for it in picks:
        old = prev_ai.get(it["url"])
        if old and time.time() - old.get("at", 0) < 12 * 3600:
            it["why"]["ai"] = old
        else:
            todo.append(it)
    if not todo:
        return 0
    payload = []
    for i, it in enumerate(todo):
        w = it["why"]
        payload.append({
            "i": i, "name": it["name"], "zh": it.get("zh"), "category": it["cat"],
            "change_24h_pct": round(it["ch24"], 1) if it.get("ch24") is not None else None,
            "change_7d_pct": round(it["ch7"], 1) if it.get("ch7") is not None else None,
            "listing": it.get("listing"), "mods": w.get("mods", []),
            "mentions": [m["title"] for m in w["mentions"]],
            "related_to_mods": [m["title"] for m in w["related"]],
            "hot_terms": [z or en for en, z in w["hot_terms"]],
        })
    client = anthropic.Anthropic()
    try:
        resp = client.beta.messages.create(
            model=cfg.get("model", "claude-opus-5-5"),
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": cfg.get("effort", "low"),
                           "format": {"type": "json_schema", "schema": MOVER_SCHEMA}},
            system=[{"type": "text", "text": MOVER_SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": f"遊戲：{game.upper()}\n" + json.dumps(payload, ensure_ascii=False)}],
        )
    except anthropic.APIError as e:
        log(f"  AI 漲價推測失敗：{e.__class__.__name__}")
        return 0
    if resp.stop_reason in ("refusal", "max_tokens"):
        log(f"  AI 漲價推測未完成（{resp.stop_reason}）")
        return 0
    try:
        rows = json.loads(next(b.text for b in resp.content if b.type == "text"))["items"]
    except (StopIteration, ValueError, KeyError):
        log("  AI 漲價推測：回傳格式無法解析")
        return 0
    now = int(time.time())
    for r in rows:
        if 0 <= r["i"] < len(todo) and r.get("reason", "").strip():
            todo[r["i"]]["why"]["ai"] = {"reason": r["reason"].strip(), "confidence": r["confidence"], "at": now}
    return len(rows)


def enabled():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


# ---- 免費：Google 翻譯（非官方網址，不需要金鑰）----
# 沒有設定 ANTHROPIC_API_KEY 時使用。這不是官方 API，Google 隨時可能限流或停用；
# 失敗時網站照常運作，只是英文標題退回「標出遊戲名詞的台服譯名」。

MT_URL = "https://translate.googleapis.com/translate_a/single"
_SESSION = None


def mt_enabled(cfg):
    return not enabled() and cfg.get("free_translate", True)


# 詞庫沒有、但 Google 常翻錯的社群用語（和上面 SYSTEM 的玩家黑話一致）
MT_EXTRA = [("Path of Exile", "流亡黯道"), ("league start", "開季"), ("league starter", "開季流派"),
            ("campaign", "劇情"), ("endgame", "終局"), ("SSF", "自力"), ("ascendancy", "昇華")]


def _protect(title, terms):
    """送去翻譯前，先把標題裡的遊戲名詞換成台服譯名，避免被翻成奇怪的字。長詞優先。"""
    import re
    for en, zh in sorted(list(terms) + MT_EXTRA, key=lambda t: -len(t[0])):
        title = re.sub(r"(?<![A-Za-z0-9])" + re.escape(en) + r"(?![A-Za-z0-9])", lambda m: zh, title,
                       flags=re.IGNORECASE)
    return title


def _google(text, timeout=15):
    """回傳翻譯結果；被限流時丟出 PermissionError，其他錯誤丟出 RuntimeError。"""
    global _SESSION
    import requests
    if _SESSION is None:
        _SESSION = requests.Session()
    try:
        r = _SESSION.get(MT_URL, params={"client": "gtx", "sl": "en", "tl": "zh-TW", "dt": "t", "q": text},
                         timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
    except requests.RequestException as e:
        raise RuntimeError(e.__class__.__name__)
    if r.status_code in (403, 429):
        raise PermissionError(f"HTTP {r.status_code}")
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    try:
        return "".join(seg[0] for seg in r.json()[0] if seg and seg[0]).strip()
    except (ValueError, TypeError, IndexError, KeyError):
        raise RuntimeError("回傳格式無法解析")


def mt_run(items, cfg, log=print):
    """items：需要翻譯的英文標題（已經排除翻譯過的）。在每筆資料上寫入 title_zh / mt_done。"""
    import time

    todo = items[: cfg.get("max_per_run", 200)]
    delay = cfg.get("free_translate_delay", 0.4)
    done = fails = 0
    error = None
    for x in todo:
        try:
            zh = _google(_protect(x["title"], x.get("terms", [])))
        except PermissionError as e:
            error = f"被限流（{e}）"
            log(f"  Google 翻譯：{error}，剩下的下次再處理")
            break
        except RuntimeError as e:
            fails += 1
            if fails >= 3:
                error = f"連續失敗（{e}）"
                log(f"  Google 翻譯：{error}，剩下的下次再處理")
                break
            time.sleep(delay)
            continue
        fails = 0
        if zh and zh != x["title"]:
            x["title_zh"] = zh
        x["mt_done"] = True
        done += 1
        time.sleep(delay)
    log(f"  Google 翻譯：完成 {done} 筆")
    if error and done == 0:
        raise RuntimeError(f"Google 翻譯{error}，這次沒有翻到任何標題")  # 讓頁面底部的狀態顯示失敗
    return done


def run(items, cfg, log=print):
    """items：需要處理的資料（已經排除翻譯過的）。直接在每筆資料上寫入 title_zh / cat / cat_by。"""
    import anthropic

    client = anthropic.Anthropic()
    model = cfg.get("model", "claude-opus-5-5")
    batch_size = cfg.get("batch_size", 40)
    todo = items[: cfg.get("max_per_run", 200)]
    done = 0
    for start in range(0, len(todo), batch_size):
        batch = todo[start:start + batch_size]
        payload = [{"i": i, "src": x["src"], "t": x["title"],
                    "terms": [[en, zh] for en, zh in x.get("terms", [])][:8]}
                   for i, x in enumerate(batch)]
        try:
            resp = client.beta.messages.create(
                model=model,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": cfg.get("effort", "low"),
                               "format": {"type": "json_schema", "schema": SCHEMA}},
                system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            )
        except anthropic.RateLimitError:
            log("  AI 翻譯：達到速率限制，剩下的下次再處理")
            break
        except anthropic.AuthenticationError:
            log("  AI 翻譯：API 金鑰無效，請檢查 GitHub Secrets 的 ANTHROPIC_API_KEY")
            return done
        except anthropic.APIStatusError as e:
            log(f"  AI 翻譯：API 錯誤 {e.status_code}，略過這一批")
            continue
        except anthropic.APIConnectionError:
            log("  AI 翻譯：連線失敗，略過這一批")
            continue
        if resp.stop_reason in ("refusal", "max_tokens"):
            log(f"  AI 翻譯：這一批未完成（{resp.stop_reason}），略過")
            continue
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            rows = json.loads(text)["items"]
        except (ValueError, KeyError):
            log("  AI 翻譯：回傳格式無法解析，略過這一批")
            continue
        for r in rows:
            if not (0 <= r["i"] < len(batch)):
                continue
            x = batch[r["i"]]
            if r.get("zh", "").strip():
                x["title_zh"] = r["zh"].strip()
            elif x.get("mt_done"):
                x.pop("title_zh", None)  # 換成 AI 後，Claude 判斷不用翻的標題不保留舊的機器翻譯
            x.pop("mt_done", None)
            if r.get("cat") in CAT_IDS:
                x["cat"] = r["cat"]
                x["cat_by"] = "ai"
            x["ai_done"] = True
            done += 1
    log(f"  AI 翻譯/分類：完成 {done} 筆（模型 {model}）")
    return done
