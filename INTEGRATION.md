# Raid Desk 與 gbf-cdp 試合併

`research/unify-gbf-cdp` 保留兩份 Git 歷史。合併提交 `0e1dfd9` 的兩個父提交是 `06ce460` 和 `9a63174`。後續提交逐項抽出共用程式，桌面版 4 再合併至 `37db49d`。兩套戰鬥主迴圈仍然獨立，請只啟動一個入口。

| 來源 | 這次使用的版本 |
| --- | --- |
| [gbf-auto](https://github.com/ianchan213-netizen/gbf-auto/tree/f1c0395f78072c5566ac320f66e5172e2bbf4f00) | `f1c0395`，包含 PR #4 |
| [英文七劍確認修復](https://github.com/cwang910/gbf-auto/tree/4709350c130a835ac423b5c12f00132ddd909725) | `4709350`，保留英語編成頁和按鈕位置交叉檢查 |
| [gbf-cdp](https://github.com/ianchan213-netizen/gbf-cdp/tree/37db49dfab68d63ee41db7fc1b0eb98347028097) | `37db49d`，含 24 個提交、新增驗證表單判斷和點擊前檢查 |

合併時保留兩份說明和兩張 TURN 圖。前台的 `ref_turn1.png` 為 85×32，控制台的 `cdp_engine/ref_turn1.png` 為 68×22。兩個倉庫的忽略清單與 Windows 換行設定已整合。

## 桌面版 5

GitHub 的 feature/finder-desktop-console 從 4709350 匯入桌面版 4 整合後的完整檔案，再分開提交提示處理及桌面控制台。兩個來源的原始提交關係保留在本機整合分支。下方祖先檢查僅適用於保留兩份歷史的本機分支。

桌面控制台直接使用 gbf_runtime.Runtime 的停止訊號、暫停旗標、統計及日誌查詢。桌面版和 CDP 命令列保留各自的流程。請勿同時操作同一個遊戲分頁。

## 入口和行為差異

Raid Desk 預設跟隨遊戲目前面板，也提供救援設定與單次／循環流程。CDP CLI 使用 `gbf_cdp.run_session` 及命令列參數。詳細設定見 [Raid Desk](RAID_DESK.md) 與 [CDP 命令列](CDP_CONSOLE.md)。

## 桌面版 4

- Raid Desk 只保留目前面板。三場上限後，`cdp_engine/recent.py` 先等候 Recent 載入，再按房間確認 Joined，沒有空位就每 30 秒復查。定時休息在列表階段進行，沿用原本的工作和副本。控制台的搜尋和休息設定仍分開。
- `87524c2` 和 `37db49d` 已合併。兩個入口使用同一份 `verification_form.js`，核對可見欄位和送出按鈕，不讀取輸入文字。偵測到驗證立即停止。桌面版送出滑鼠按下事件前重新檢查頁面及目標，驗證停機後不會自動繼續。

## 可以一起維護的程式

- `cdp_engine/verification.json` 和 `verification.py` 共用存取驗證的網址、文字、頁面特徵與提醒音。桌面版不會填寫或送出驗證。控制台仍可自訂提示文字。
- `cdp_engine/transport.py` 是兩個入口的本機分頁連線實作。保留控制台的立即停止與訊息檢查、桌面版的連線範圍限制、讀取逾時和遲到回覆處理。桌面版只取消等候中的讀取，已按下的滑鼠仍需放開。
- `cdp_engine/policy.py` 統一 HP 門檻、優先條件、英日三場上限、結算和動畫判斷。各入口仍決定何時讀取及如何操作。
- `cdp_engine/targets.js` 統一檢查按鈕可見性、所屬控制項和中心點是否被遮住。查不到目標或有另一個按鈕覆蓋時會取消。編成頁仍需桌面版額外的圖像檢查。
- 控制台下次執行會重新取得列表位置，清空前次動作紀錄。保留給使用者的 Chrome 也會解除程式對該進程的管理，後續停止不會關閉它。

## 驗證與後續工作

在倉庫根目錄執行。離線測試只使用本機模擬頁面和服務，不需要登入遊戲。私人圖片沒有加入版本庫，未提供時對應測試會略過。`tests/live_*.py` 不在 CI 的測試範圍。

```sh
python -m pip install "numpy>=1.26,<3" "Pillow>=10.4,<14"
python -m compileall -q .
python -m unittest discover -s tests -v
node tests/test_cdp_page.js
git merge-base --is-ancestor 4709350 HEAD
git merge-base --is-ancestor 37db49d HEAD
```

GitHub Actions 保留 `python-syntax`，另有 `offline-tests`。在這個本機試合併中尚未執行遠端工作流程，也未完成 Windows 實機或遊戲驗證。後續建議先把 `gbf_cdp.run` 的分頁、設定、停止訊號和計時器改成單次執行物件，再以相同的離線畫面序列比較兩個入口的決策。至少要核對七劍英文按鈕、回合切換、已開 FULL、三場上限、未確認入場及水隊 READY，再考慮替換桌面主迴圈。若要將來保留共同祖先，提交此分支時使用一般合併，避免壓成單一提交。

## 啟動與互斥

根目錄統一使用 `GBF.bat`，參數見 README。所有參戰入口在本機使用者目錄取得同一把檔案鎖。唯讀檢查與計時不取得鎖。程序結束時由作業系統釋放鎖。Windows CI 執行離線測試，實際 Chrome 與遊戲仍需人工驗證。
