# Raid Desk 後台連線

目前桌面版和 [gbf-cdp 控制台](../CDP_CONSOLE.md) 共用 `transport.py`、`policy.py`、`targets.js` 和 `verification.py`。各自的輸入、戰鬥和異常恢復流程仍分開維護。參考[整合說明](../INTEGRATION.md)和 [Raid Desk 說明](../RAID_DESK.md)。

- `browser.py` 只在使用者按下按鈕時啟動專用 Chrome。除本機連線位址外，還會核對 Chrome 記錄的連線路徑及遊戲分頁。關閉工具時保留瀏覽器，使用完畢請自行關閉專用 Chrome。
- `page.py` 在輸入前檢查遊戲網域、使用者停止狀態、驗證及頁面是否變更。唯讀工作禁止輸入、捲動與跳轉。重新整理使用 Page.reload，返回救援列表使用 Page.navigate。連線中斷時不會對其他視窗送出 F5。
- `panel.py` 記錄所選的 Finder 副本、語言、容量和可用的面板編號。以 `finder.py` 選房。`limits.py` 處理英日文三場上限提示，`notice.py` 可搭配本機提示特徵作為備援。等待後由 `recent.py` 核對 Joined 標記，滿三場每 30 秒重查。
- `siete.py` 沿用前台版的血量及人數規則。後台版從遊戲頁面讀取回合，無需更換前台版的 TURN 1 樣本。
- `entry.py` 在跟隨目前面板時優先使用參戰頁的網頁 OK，不核對隊伍。只有無法取得按鈕時才使用圖像備援。
- `water.py` 提供 READY、左側召喚圖示及灰色 Call 的畫面比對。錯過 READY 時，`battle.py` 改為檢查目前戰鬥的 FULL 狀態。
- `battle.py` 將水大巴的召喚流程與一般 FULL 的動畫流程分開。`session.py` 共用計時、場數上限及單次異常恢復。兩者均不會自動回覆存取驗證。

首次使用請先執行離線測試和唯讀檢查。Chrome 版本、遊戲版面、畫面縮放和網路狀態都可能影響判斷。請勿提交個人配置、截圖或 Chrome 設定資料。
