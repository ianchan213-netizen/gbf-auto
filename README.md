# GBF 自動刷本（Granblue Fantasy）

本整合分支保留原有入口，另收錄 gbf-cdp 的控制台與命令列。詳見[整合範圍與測試方法](INTEGRATION.md)。一次只執行一個入口。自動操作可能導致遊戲帳號受限。

| 啟動方式 | 功能 |
| --- | --- |
| `GBF.bat` | 預設開啟 Raid Desk |
| `GBF.bat web` | 網頁控制台 |
| `GBF.bat cdp` | CDP 命令列 |
| `GBF.bat desktop-cli` | 前台命令列 |
| `GBF.bat build` | 建置 Windows 目錄版 |

也可雙擊 `GBF控制台.vbs` 隱藏命令列開啟網頁控制台。詳見 [Raid Desk](RAID_DESK.md) 和 [CDP 說明](CDP_CONSOLE.md)。

### Raid Desk 後台模式

桌面版 5 直接跟隨目前面板。可在下一次選房前暫停或安全停止，並在「日志」搜尋和匯出最近的記錄。「设置」可保存桌面設定或匯入網頁控制台的相容選項。單房滿員確認一次彈窗，回原面板繼續。遇到三場上限會先等待，再檢查 Recent。仍有至少三場 Joined 時，每隔 30 秒更新一次，直到有空位才返回 Finder。後台定時休息預設會自動繼續原工作，可取消勾選。按 F8、手動休息、驗證和錯誤停機皆不會自動繼續。

先在工具內選「打开专用 Chrome」，手動登入，在英文 Finder 或日文救援検索選好一個面板。預設「跟随 Finder 当前面板」會從列表卡片讀取副本名稱和人數上限，無須再指定七劍或大巴。用「只读检查窗口」確認讀到的副本、容量和選房條件。只有按下開始並再次確認才會參戰。後台模式只連接專用 Chrome，請勿同時執行兩套腳本。

- 英文大巴可選沿用編成或核對水大巴。水大巴使用本機登記的 Set A，進場及召喚刷新後均要看到 READY 畫面的 Enabled。
- 後台七劍支援英文 Seofon (Impossible) 和日文 シエテＨＬ，沿用遊戲目前編成和 FULL。限定帕西瓦爾三技能動畫刷新可關閉。
- 後台大巴按人數和 HP 跨頁選房，優先 1/30 且 HP ≥ 90%。連續出錯只恢復一次，成功完成一場後重設。驗證提示一律停機。詳見 [Raid Desk 操作說明](RAID_DESK.md) 和 [CDP 模組](cdp_engine/README.md)。

## 命令列版流程

1. 在「救援依頼一覧」重新整理
2. 依 HP 門檻選擇卡片：`count ≤2 → HP ≥50`；`3–4 → HP ≥70`；`5 → HP ≥90`；`6/6` 滿員會跳過；`1/6` 且 `HP ≥90` 優先
   前 4 張都不正確就 PageDown 向下掃描其餘卡片（由 UIA 倒數文字 y 對應血條，不靠固定 4 格）
3. 點擊卡片 → 編成 OK → TURN 1 → F5 → FULL → 等回合自然轉到 TURN 2
4. 用書籤「本」返回「救援依頼一覧」→ 下一輪

## 檔案

| 檔案 | 用途 |
|---|---|
| `gbf_auto.py` | 主程式（ctypes 滑鼠鍵盤 + PIL 畫面比對 + PowerShell UIA 讀文字） |
| `uia.ps1` | UI Automation 輔助：讀 Chrome Document 文字、Invoke 書籤「本」、按同名 Button |
| `ref_turn1.png` | TURN 1 標籤的模板圖（normalized correlation） |
| `GBF.bat desktop-cli` | 桌面入口（以 `%~dp0` 定位所在資料夾） |
| `tests/test_logic.py` | 不開遊戲也能執行的離線回歸測試 |

## 需求

- Windows 10/11、Chrome 已登入 GBF
- Python 3 + `Pillow` + `numpy`
- Windows PowerShell 5（UIAutomationClient）
- Chrome 遊戲視窗 **598×1004**（座標／裁切依此版面調校；更改視窗大小要重新校）
- 高 DPI 縮放、Chrome 縮放或書籤列狀態改動會令 HP 條／TURN 模板裁切框失效，要重新校（`--dry` 會印 `turn_sim`）

## 用法

1. 雙擊 `GBF.bat desktop-cli`（會自動用 `.venv`、`py -3` 或 `python`；缺檔案／缺套件會提示）
2. 停止：console 按 `Ctrl+C`，或直接關閉視窗
3. 離線測試：`python -m unittest discover -s tests -v`

## 防護

- 滑鼠路徑、click 落點全程 clamp 在 Chrome **網頁內容區**（避開分頁列／網址列／書籤列／視窗邊緣）
- 點擊前確認目標在虛擬螢幕範圍內；視窗被移出螢幕就不點擊，不會勉強點擊邊緣
- 每次 click／按鍵前確認 GBF Chrome 是 foreground、標題仍然是 GBF 分頁；切換分頁、失焦或者游標被移走就不送 input
- **CAPTCHA 安全停止**：一看到「Access Verification」／「Enter the verification below」等字樣就立即停止所有輸入（`CaptchaDetected`），記錄停止事件，預設不儲存截圖；不會嘗試自動填寫，請人手完成驗證後再重新啟動
- 連續 click 有 ±4px 抖動、彎曲游標軌跡、按壓時長／間隔 0–2 秒隨機
- 遇到「参戦人数が上限」彈窗會自動 OK；勝利結算（獲得経験値 → QUEST RESULT → 救援依頼一覧へ）會自動執行完畢
- 遇到「救援できるマルチバトルは最大3つまでです。」（同時救援 3 件上限）會立即點擊 OK、休息 175–200 秒（`CFG['max3_rest']`）再用書籤「本」返回列表。首次讀取、更新中和編成確認後都會檢查這個提示
- 「回復」「奥義温存」等遊戲內按鈕不會主動點擊

## 設定與復原

- 主要可調設定集中在 `gbf_auto.py` 頂部的 `CFG`：Raid 名稱、HP 門檻、彈窗座標、未知畫面熔斷次數、turn 相似度門檻
- Chrome 重開／handle 失效會自動重新尋找視窗；連續 3 次搶不到 foreground 也會重新尋找視窗
- 連續 15 次 `unknown screen` 會停止所有輸入，等人工處理（`CFG['unknown_screen_limit']` 可調）；不自動儲存畫面
- `python gbf_auto.py --dry` 會印出 `turn_sim`；在 TURN1 畫面應該接近 1.0，低於 `CFG['turn_ready_sim']` 就要重新對模板／裁切框
- 書籤返回「救援検索」如果停在設定3，會自動點擊設定4（シエテＨＬ）再更新列表
- FULL 後 5 秒內沒有轉回合（技能用完停住／進場 boss 動畫後第一次 FULL 點擊失敗）就自動 F5 刷新，下一輪會再點擊 FULL；`CFG['full_idle_refresh']` 可調
- 入場 boss 動畫後第一次點擊 FULL 前會再等 3.5–5 秒（`CFG['first_full_wait']`），避免頁面未載入好而點不到
- 連續 3 次辨識到 My Page 或結算頁會用書籤「本」返回列表。空白或無法確認的起始頁會停止
- 掃清單時會掃到底才決定：有 1/6 HP90+ 就優先；沒有就返回第一個符合原規則的候選
- 列表更新後會確認文字真的變了才讀卡，避免用舊卡誤點擊已完結的 raid（看到「終了しているマルチバトル」會自動點擊 OK）
- 滿員（6/6）隊伍不會選擇；文字解析失敗會保留原本格子，不會將下一張卡的人數配到上一條血條
- 每次真正送 click／F5／Ctrl+Home／PageDown 前用零成本方式確認 GBF 標題、foreground、游標；CAPTCHA 頁標題會變成英文，所以會立即擋住 input；主流程每次 `read_text()` 仍會 raise `CaptchaDetected`（不再每次 input 都 spawn 一次 PowerShell）
- 減少重複動作：主流程 Ctrl+Home 後掃 list 不會再 Ctrl+Home 多一次；click 只取一次 window rect；回列表改為 poll 列表 tab，不再固定等一大段時間
- 書籤「本」會用 named `-Hwnd` 傳正確視窗，並確認列表頁的 `新着マルチ`／`救援検索` tab 才視為返回成功
- `uia.ps1` 用 UTF-8 BOM 儲存，Windows PowerShell 5.1 在非 UTF-8 代碼頁也能解析
- 清單會由頂掃到底：`find_candidate_on_list()` 每個 scroll step 用 UIA layout 對血條；`CFG['list_scroll_max']` 控制次數，`CFG['hp_bar_offset']` 是倒數文字到血條中心的 pixel 校正

## 備註

- 只供個人備份／研究用途；自動化可能違反遊戲條款，自行衡量風險。
- `gbf_auto.log` 是運行 log，不會提交到 Git。

### CDP 攻擊備援

Raid Desk 後台及 CDP 控制台在戰鬥頁找不到 FULL、且可確認攻擊按鈕時，會按一次攻擊，等待 5–10 秒，刷新一次後返回救援列表。若頁面切換、出現驗證或無法確認按鈕，會停止或交由既有流程處理。前台實體滑鼠模式不使用此備援。

### 單次／循環與四組救援設定

使用 `GBF.bat web` 或 `GBF控制台.vbs` 開啟網頁控制台。控制頁可輸入 supporter 目標網址，執行一輪或循環。設定頁的「救援設定 1–4」各自保存 Raid 名稱與人數／HP 門檻。第 1 組預設直接選第一張卡，可開啟篩選。第 2–4 組預設使用各自名稱與門檻。

單次／循環使用目標網址及 FULL → TURN 2 → 撤退 → Next 流程。安全停止會完成目前一輪，立即停止會中止輸入。此功能由網頁控制台提供，Raid Desk 的目前面板流程維持原樣。
