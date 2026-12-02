"""中英遊戲名詞對照表（台服官方譯名，與流亡編年史 poedb.tw 相同來源）。

來源：poe.ninja 繁體中文介面使用的翻譯檔（物品、技能、天賦、昇華職業…），
外加官方台服市集的通貨/碎片清單（中英以相同 ID 對應）。
每週自動重建一次，結果存在網站的 data/glossary.json，下次執行直接讀回來用。
"""
import re
import time

import requests

UA = "poe-trend-tracker/1.0 (personal dashboard; glossary sync weekly)"
NINJA_ASSETS = "https://assets.poe.ninja"
# 取用這些翻譯檔（其他像怪物、天賦叢等用不到）
WANTED = ("uniques", "gems", "bases-equipment", "bases-other", "keywords", "passives", "currency-labels")
REBUILD_DAYS = 7


def _get(url, **kw):
    r = requests.get(url, headers={"User-Agent": UA}, timeout=40, **kw)
    r.raise_for_status()
    return r


def _find_names_chunk(log, hint=None):
    """在 poe.ninja 的前端程式裡找到「版本 → 翻譯檔」對照表所在的檔案。"""
    if hint:
        try:
            t = _get(hint).text
            if "/names/zh-tw.ts" in t:
                return hint, t
        except Exception:
            pass
    html = _get("https://poe.ninja/zh-tw/poe1/economy").text
    queue = list(dict.fromkeys(re.findall(r'https://assets\.poe\.ninja/_astro/[\w.\-]+\.mjs', html)))
    queue += [NINJA_ASSETS + p for p in re.findall(r'"(/_astro/[\w.\-]+\.mjs)"', html)]
    seen = set()
    while queue and len(seen) < 220:
        u = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            t = _get(u).text
        except Exception:
            continue
        if "/names/zh-tw.ts" in t and '"bases-equipment"' in t:
            log(f"  詞庫對照表：{u}（檢查了 {len(seen)} 個檔案）")
            return u, t
        base = u.rsplit("/", 1)[0]
        for m in re.findall(r'["\'`](\./[\w.\-]+\.mjs)["\'`]', t):
            queue.append(base + "/" + m[2:])
        time.sleep(0.05)
    raise RuntimeError("找不到 poe.ninja 的翻譯對照表")


def _parse_name_maps(js):
    """回傳 {game: (version, {檔案種類: hash})}，每個遊戲取最新版本。"""
    paths = re.findall(r'"/src/generated/(poe[12])/game-data/([\d.]+)/names/zh-tw\.ts":(\w+)', js)
    best = {}
    for game, ver, var in paths:
        key = tuple(int(x) for x in ver.split("."))
        if game not in best or key > best[game][0]:
            best[game] = (key, ver, var)
    out = {}
    for game, (_, ver, var) in best.items():
        m = re.search(r'(?<![\w$])' + re.escape(var) + r'=\{([^{}]*)\}', js)
        if not m:
            continue
        files = dict(re.findall(r'"?([\w\-]+)"?:`([0-9a-f]{16})`', m.group(1)))
        out[game] = (ver, files)
    return out


def _flatten(d, out):
    for k, v in d.items():
        if isinstance(v, dict):
            _flatten(v, out)
        elif isinstance(v, str) and isinstance(k, str):
            k2, v2 = k.strip(), v.strip()
            if (2 < len(k2) < 60 and 0 < len(v2) <= 24 and k2 != v2 and "{" not in k2 + v2
                    and not re.search(r"[\[\]|。，]", v2) and re.search(r"[A-Za-z]", k2)):
                out.setdefault(k2, v2)


def _official_static(game, log):
    """官方台服市集的通貨清單：中英兩邊用相同 id，可以精準對應。"""
    path = "trade" if game == "poe1" else "trade2"
    out = {}
    try:
        en = _get(f"https://www.pathofexile.com/api/{path}/data/static").json()["result"]
        time.sleep(1)
        tw = _get(f"https://pathofexile.tw/api/{path}/data/static").json()["result"]
    except Exception as e:
        log("  官方通貨清單失敗：", e)
        return out
    tw_by_id = {e["id"]: e.get("text") for c in tw for e in c.get("entries", [])}
    for c in en:
        for e in c.get("entries", []):
            zh = tw_by_id.get(e["id"])
            if zh and e.get("text") and zh != e["text"]:
                out.setdefault(e["text"], zh)
    return out


def build(log=print, hint=None):
    chunk_url, js = _find_names_chunk(log, hint)
    maps = _parse_name_maps(js)
    result = {"built_at": int(time.time()), "chunk": chunk_url, "games": {}}
    for game in ("poe1", "poe2"):
        terms = {}
        ver, files = maps.get(game, (None, {}))
        for kind in WANTED:
            h = files.get(kind)
            if not h:
                continue
            try:
                _flatten(_get(f"{NINJA_ASSETS}/d/{h}.json").json(), terms)
            except Exception as e:
                log(f"  詞庫 {game}/{kind} 失敗：{e}")
            time.sleep(0.3)
        for k, v in _official_static(game, log).items():
            terms.setdefault(k, v)
        result["games"][game] = {"version": ver, "terms": terms}
        log(f"  詞庫 {game} {ver}：{len(terms)} 個詞")
    return result


def load_or_build(prev, log=print):
    """prev 是上一次存下來的詞庫；太舊或不存在就重建。重建失敗就繼續用舊的。"""
    fresh = prev and prev.get("games") and time.time() - prev.get("built_at", 0) < REBUILD_DAYS * 86400
    if fresh:
        return prev, False
    try:
        return build(log, hint=(prev or {}).get("chunk")), True
    except Exception as e:
        log("  詞庫重建失敗，沿用舊的：", e)
        return prev or {"games": {}}, False


class Glossary:
    """在英文標題裡找出遊戲專有名詞，附上台服譯名。"""

    def __init__(self, terms):
        self.terms = terms
        # 只用比較有辨識度的詞（太短、太常見的英文字會誤判）
        self.index = {}
        for en, zh in terms.items():
            if len(en) < 4 or en.lower() in COMMON:
                continue
            self.index.setdefault(en.split()[0].lower(), []).append((en.lower(), en, zh))
        for v in self.index.values():
            v.sort(key=lambda x: -len(x[0]))

    def find(self, text):
        """回傳標題中出現的 [(英文, 中文)]，長詞優先、不重疊。"""
        low = text.lower()
        found, taken = [], []
        for m in re.finditer(r"[a-z0-9'\-]+", low):
            for el, en, zh in self.index.get(m.group(0), []):
                s = m.start()
                e = s + len(el)
                if low[s:e] != el or (e < len(low) and low[e].isalnum()):
                    continue
                if any(s < b and e > a for a, b in taken):
                    continue
                taken.append((s, e))
                if (en, zh) not in found:
                    found.append((en, zh))
                break
        return found

    def zh(self, en):
        return self.terms.get(en)


# 在英文標題中太常見、不適合當作專有名詞比對的字
COMMON = set("""
life mana energy shield armour armor evasion fire cold lightning chaos physical damage attack attacks
spell spells minion minions totem totems trap traps mine mines curse curses aura auras flask flasks
charm charms jewel jewels ring rings amulet amulets belt belts boots gloves helmet helmets body
quiver shield sword swords axe axes mace maces bow bows wand wands staff staves dagger daggers claw
claws sceptre sceptres spear spears crossbow crossbows quarterstaff focus buckler talisman
map maps boss bosses league update patch build builds guide skill skills gem gems support unique
uniques rare rares magic normal currency item items orb orbs stash trade price prices drop drops
loot run runs atlas tree passive passives ascendancy level levels act acts campaign endgame
character characters class classes speed duration area radius strength dexterity intelligence
block dodge leech regen recovery critical crit poison bleed ignite freeze shock chill burn
blind stun ward rage power frenzy endurance charge charges onslaught haste vaal corrupted
mirror divine exalted chaos regal alchemy jeweller fusing chromatic scouring annulment
storm frost flame blade strike slam cleave arrow arrows bolt bolts nova wave
massive gold silver iron stone glass bone blood soul death life fate fates grim dark light night
shadow ghost spirit void hunger rage pride hope fear greed wrath grace haste time world chance
""".split())
