"""把討論/影片分類（流派、賺錢策略、做裝…）。

不需要任何金鑰：用巴哈的【標籤】、Reddit 的 flair、以及中英文關鍵字判斷。
有設定 Claude API 金鑰時，translate.py 會用 AI 的分類覆蓋這裡的結果（比較準）。
簡體字會先轉成繁體再比對，所以規則只要寫繁體。
"""
import re

CATEGORIES = [
    ("build", "流派"),
    ("farm", "賺錢策略"),
    ("guide", "攻略教學"),
    ("craft", "做裝"),
    ("trade", "物價交易"),
    ("loot", "掉寶成果"),
    ("news", "新聞改版"),
    ("question", "問題求助"),
    ("discuss", "心得討論"),
    ("tool", "工具"),
    ("meme", "搞笑閒聊"),
    ("other", "其他"),
]
CAT_IDS = [c for c, _ in CATEGORIES]

try:
    from opencc import OpenCC
    _s2t = OpenCC("s2tw").convert
except Exception:  # 沒裝 opencc 也能跑，只是簡體比對會差一點
    _s2t = lambda s: s


def to_trad(s):
    return _s2t(s or "")


# 巴哈的【標籤】→ 分類（強：直接決定；弱：其他規則都沒中才用）
BAHA_STRONG = {"情報": "news", "問題": "question", "工具": "tool", "創作": "meme", "公告": "news"}
BAHA_WEAK = {"心得": "discuss", "討論": "discuss", "閒聊": "discuss", "其他": "other", "密技": "farm", "攻略": "guide"}

# Reddit flair（轉小寫後比對）
FLAIR_RULES = [
    (r"build", "build"), (r"loot|drop", "loot"), (r"craft", "craft"), (r"meme|fluff|humou?r", "meme"),
    (r"\bggg\b|information|news|announce", "news"), (r"question|help", "question"), (r"tool", "tool"),
    (r"guide", "guide"), (r"discussion|feedback|bug|sanity|cast on death", "discuss"),
]

KEYWORD_RULES = [
    ("news", r"patch\s*notes?|hotfix|announce|reveal|teaser|trailer|exilecon|interview|livestream|改版|預告|公告|"
             r"發表會|實機|直播回顧|開季|上線日|釋出|平衡調整|新賽季|新聯盟|新版本|版本前瞻|更新說明|補丁"),
    ("build", r"\bbuild|\bbd\b|流派|機體|健檢|配裝|\bpob\b|起手|拓荒|開荒|showcase|league\s*start|starter|"
              r"昇華|升華|\buber\b|bossing|\bdps\b|傷害測試|天賦樹|技能連結|玩法"),
    ("farm", r"\bfarm|strateg|策略|profit|div(ine)?s?\s*(/|per)\s*h|\bd/h\b|賺|收益|刷圖|刷錢|速刷|"
             r"money\s*making|每小時|效率|輿圖|atlas"),
    ("craft", r"craft|做裝|工藝|製作|打造|metacraft|recomb|重鑄|洗裝|附魔"),
    ("guide", r"教學|攻略|教你|懶人包|指南|新手向|保姆|\bguide|tutorial|beginner|\btips\b|explained|how to"),
    ("trade", r"price|\btrade|econom|market|市集|價格|物價|行情|經濟|通膨|收購|\bsell|buying|暴漲|暴跌|崩盤|ninja"),
    ("loot", r"\bdrop(ped|s)?\b|\bloot|掉落|掉了|出了|爆了|噴出|魔鏡|鏡子|\bmirror|畢業|finally got|first ever|"
             r"after \d+ (hours|years|leagues)|打到|吃到"),
    ("tool", r"\btool|filter|過濾器|插件|overlay|網站|website|extension|擴充|filterblade|neversink"),
    ("question", r"[?？]|請問|想問|求助|求解|怎麼|如何|為什麼|有沒有|是不是|請益|新手|\bhelp\b|how (do|to|can|does)|"
                 r"\bwhy\b|anyone know|should i|is it worth"),
    ("meme", r"meme|\blol\b|lmao|笑死|哈哈|\bxd\b|迷因|\bfluff\b"),
]
KEYWORD_RULES = [(c, re.compile(p, re.I)) for c, p in KEYWORD_RULES]
FLAIR_RULES = [(re.compile(p, re.I), c) for p, c in FLAIR_RULES]


def categorize(item):
    title = to_trad(item.get("title", ""))
    tag = re.match(r"\s*【([^】]{1,4})】", title)
    tag = tag.group(1) if tag else None
    if tag in BAHA_STRONG:
        return BAHA_STRONG[tag]
    flair = (item.get("flair") or "").strip()
    if flair:
        for rx, c in FLAIR_RULES:
            if rx.search(flair) and c not in ("discuss",):
                return c
    text = re.sub(r"【[^】]*】", " ", title)
    if item.get("author") in OFFICIAL_AUTHORS:
        return "news"
    for c, rx in KEYWORD_RULES:
        if rx.search(text):
            return c
    if tag in BAHA_WEAK:
        return BAHA_WEAK[tag]
    if flair:
        for rx, c in FLAIR_RULES:
            if rx.search(flair):
                return c
    return "other"


OFFICIAL_AUTHORS = {"流亡黯道 官方(台)", "Path of Exile", "GGG"}
