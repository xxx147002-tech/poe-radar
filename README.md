# POE 熱度雷達

自動追蹤 Path of Exile 1 / 2 在各平台的熱門話題和物價變化，每 2 小時更新一次，手機、任何電腦都能打開。

| 來源 | 抓什麼 | 方式 |
|---|---|---|
| Reddit | r/pathofexile、r/PathOfExile2 近 72 小時的文章 | Arctic Shift 公開鏡像（Reddit 官方擋掉未登入的程式） |
| 巴哈姆特 | 流亡黯道板、流亡黯道2 板前 3 頁 | 讀取看板列表（GP、互動、人氣） |
| YouTube | `config.json` 裡的頻道近 10 天影片 | 頻道 RSS（免金鑰）；可選擇加 API 金鑰做關鍵字搜尋 |
| B站 | 「流放之路」「流放之路2」等關鍵字的近 10 天影片 | B站公開的綜合搜尋介面（不需登入），標題自動轉繁體 |
| NGA | 選用，預設關閉 | NGA 必須登入才能看，要提供你自己的登入 cookie |
| poe.ninja | 通貨、碎片、傳奇物品等的價格與 7 日走勢 | 公開 JSON |
| 中英詞庫 | 約 2 萬個遊戲名詞的台服譯名 | poe.ninja 繁中介面的翻譯檔＋官方台服市集清單，每週自動更新 |

**額外功能**
- **中文譯名**：英文標題裡的遊戲名詞（物品、技能、昇華職業、機制）會標出台服譯名，和流亡編年史用的是同一套官方翻譯
- **分類**：流派、賺錢策略、攻略教學、做裝、物價交易、掉寶成果、新聞改版、問題求助、心得討論、工具、搞笑閒聊
- **整句翻譯（免費）**：英文標題（Reddit、YouTube）預設用 Google 翻譯整句翻成繁中，遊戲名詞會先換成台服譯名再翻
- **AI 翻譯（選用）**：設定 Claude API 金鑰後，改由 Claude 翻譯（更自然），分類也改由 AI 判斷（更準）
- **手動更新**：標題列的「手動更新」會開啟 GitHub Actions，按 **Run workflow** 就會立刻重抓資料（要登入你的 GitHub 帳號）
- **物價為什麼漲**：物價表點一下任一列，會展開交叉比對結果
  - 哪些討論／影片直接提到這件物品
  - 它詞綴裡的技能、輔助寶石、機制（例如 Hateforge → 盛怒輔助），以及這些機制是不是正在熱門
  - 流通量太少（⚠）、只在最近一天暴漲等警訊
  - 「看哪些流派在用」：直接開 poe.ninja 流派頁，篩出有穿這件裝備的角色（職業、技能一目了然）
  - 有 AI 金鑰時，Claude 會綜合以上線索寫一句「可能原因」

---

## 第一次設定（約 10 分鐘，不用寫程式）

### 1. 建立 GitHub 倉庫
1. 登入 GitHub，右上角 **＋ → New repository**
2. Repository name 填 `poe-radar`（其他名字也可以），選 **Public**，按 **Create repository**

### 2. 上傳檔案
1. 在新倉庫頁面點 **uploading an existing file**
2. 把 `poe-trend-tracker` 資料夾**裡面的所有東西**（`.github`、`collector`、`docs`、`config.json`、`requirements.txt`、`README.md`）一起拖進去
   - ⚠️ `.github` 資料夾一定要有，它是自動排程。Windows 檔案總管看不到的話：上方「檢視 → 顯示 → 隱藏的項目」
3. 下方按 **Commit changes**

### 3. 開啟網站
1. 倉庫上方 **Settings → 左側 Pages**
2. **Source** 選 **GitHub Actions**

### 4. 第一次執行
1. 倉庫上方 **Actions**，如果出現提示就按綠色按鈕啟用
2. 左側點 **更新熱度資料 → 右邊 Run workflow → Run workflow**
3. 等 3–5 分鐘變成綠色勾勾 ✅
4. 左側點 **自動排程（接力） → Run workflow → Run workflow**，啟動自動更新（它會一直顯示執行中，這是正常的）
5. 網址是：`https://你的帳號.github.io/poe-radar/`（加到手機主畫面就像 App 一樣）

之後每 2 小時會自動更新，什麼都不用做。

> 自動更新靠的是「自動排程（接力）」這個 workflow：它每一輪等 2 小時、觸發一次更新，再觸發自己接下一輪（GitHub 內建的 schedule 在這個 repo 不會觸發，所以改用這個方法）。
> 如果網站超過 3 小時沒更新，代表接力斷了：到 Actions 頁面點 **自動排程（接力） → Run workflow** 重新開始即可；想停止自動更新，就取消正在執行的那一輪。
> 這個方法會讓 GitHub 的主機在等待時一直被佔用；公開 repo 不會收費，但如果改成私人 repo，免費額度很快會用完。

---

## 日常調整

全部都在 **`config.json`**：在 GitHub 上點檔案 → 右上角鉛筆圖示 → 修改 → Commit。存檔後會自動重新整理一次資料。

- **加 YouTube 頻道**：在 `channels` 加一行 `{ "name": "名稱", "id": "UC開頭的頻道ID", "lang": "zh" }`
  （頻道 ID：打開頻道頁 → 簡介 → 分享頻道 → 複製頻道 ID）
- **只放 POE 影片的頻道**：加上 `"poe_only": true`，否則只收標題看得出是 POE 的影片
- **加追蹤關鍵字**：加在 `keywords` 的 `poe1` / `poe2` 裡
- **新賽季**：會自動抓 poe.ninja 目前的聯盟，不用改

## 選用：YouTube 關鍵字搜尋
想抓到「不在清單裡」的熱門影片（尤其中文影片）：
1. 到 Google Cloud Console 建立專案，啟用 **YouTube Data API v3**，建立 **API 金鑰**（免費）
2. GitHub 倉庫 **Settings → Secrets and variables → Actions → New repository secret**
3. Name 填 `YT_API_KEY`，Secret 貼上金鑰
搜尋的關鍵字在 `config.json` 的 `api_search`。

## 免費整句翻譯（Google 翻譯）
不用設定，預設就會開啟：沒有 Claude 金鑰時，英文標題會用 Google 翻譯的公開網址翻成繁中。
- 這不是官方 API，Google 隨時可能限流或停用；翻不到時網站照常運作，英文標題只會標出遊戲名詞的台服譯名
- 每次最多翻 200 筆，翻過的會沿用；想關掉就把 `config.json` 的 `ai.free_translate` 改成 `false`

## 選用：AI 整句翻譯＋分類（Claude）
1. 到 console.anthropic.com 註冊、儲值，建立 **API Key**
2. GitHub 倉庫 **Settings → Secrets and variables → Actions → New repository secret**
3. Name 填 `ANTHROPIC_API_KEY`，Secret 貼上金鑰

- 每次只翻「新出現」的標題（每次最多 200 筆），翻過的會沿用，不會重複收費
- 預設模型是 `claude-opus-5-5`（品質最好）。想省錢可以把 `config.json` 裡 `ai.model` 改成 `claude-haiku-5-5`（便宜很多，翻譯品質稍差）
- 遊戲名詞會先用台服官方譯名對照表提示 AI，避免亂翻

## 選用：NGA
NGA 一定要登入才能看，所以需要你自己的登入狀態（建議用小帳，有被封的風險）：
1. 用電腦瀏覽器登入 NGA，打開流放之路板塊，網址列 `fid=` 後面的數字就是板塊編號
2. 在 `config.json` 的 `nga.boards` 加上 `{ "fid": 數字, "game": "poe1" }`
3. 瀏覽器按 F12 → Network → 重新整理 → 點任一個請求 → 複製 Request Headers 裡的 **Cookie** 整串
4. GitHub Secrets 新增 `NGA_COOKIE`，貼上那串 Cookie
- Cookie 過期後網頁底部的「NGA」會顯示失敗，重新複製一次即可
- ⚠️ 這部分我沒辦法替你測試（需要你的帳號），第一次啟用後請看網頁底部的狀態

## 熱度怎麼算
- **熱度 0–100**：在同一個來源裡排名的百分位數（Reddit 的 500 讚和巴哈的 50 GP 不能直接比，所以各自排名）
- **🔺 上升中**：和上一次更新比，互動數成長最快的前 15%
- **趨勢關鍵字**：英文比對 poe.ninja 的物品／技能名稱，加上設定檔的職業名；中文用斷詞統計巴哈標題。框線上色＝跨平台同時出現
- **物價異動**：過濾掉成交量太少的物品，避免被少數人操縱的價格洗版

## 已知限制
- Reddit 透過公開鏡像取得，**24 小時內的新文章分數可能偏低**（鏡像約一天後才會更新分數）
- 巴哈列表依「最新回覆」排序，舊文被回覆也會浮上來，程式會用文章編號降低舊文權重
- 某個來源暫時失敗不會影響其他來源，網頁最下方會顯示各來源狀態
- B站搜尋若被 B站風控擋下（從 GitHub 的國外主機連線有可能發生），會顯示失敗並跳過，不會嘗試繞過
- 沒有 AI 時的分類是規則判斷，大約七八成準；標了「·AI」的分類是 AI 判斷的
- 國服（B站）和台服的譯名不同，中文熱門詞會分開計算
