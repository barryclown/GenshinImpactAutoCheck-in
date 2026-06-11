# HoYoLAB 每日簽到（本機自動版）

在自己的 Windows 電腦上，每天自動到 HoYoLAB 領每日簽到獎勵。
支援 **原神 / 崩壞：星穹鐵道 / 絕區零**（可複選，同帳號一起簽）。

跟其他 HoYoLAB 自動簽到專案（GitHub Actions / 伺服器腳本）最大的不同：

- **不用手動貼 Cookie** —— 自動讀取 Firefox 裡的 hoyolab 登入狀態，Cookie 過期也會自動抓最新的
- **不用伺服器、不用懂程式** —— 單一 EXE，雙擊開圖形設定視窗，全部用點的
- **免管理員權限** —— 排程用 Windows 工作排程器，以一般使用者身分安裝

## 使用方式（一般使用者）

1. 電腦要有 **Firefox**，並在 Firefox 登入過 https://www.hoyolab.com（保持登入即可，簽到時不用開著）
   - 平常用 **Chrome / Edge、不想裝 Firefox** 的玩家也能用：在設定視窗取消「主帳號」勾選，改用「手動貼 Cookie」（視窗內有取得教學），只是 Cookie 過期時要重貼一次
2. 把資料夾放到固定位置，雙擊 `GenshinSignin.exe` 開啟設定視窗
   （第一次會自動裝好預設排程：開機簽到 + 每天 18:00，只簽原神）
3. 在視窗裡按需求調整，按「儲存並套用排程」即可

> 僅適用海外版 / 國際服（hoyolab.com）帳號，國服（米游社）不適用。

### 設定視窗功能

| 區塊 | 內容 |
|------|------|
| 自動簽到時機 | 開機簽到開關、每天定點簽到開關＋時間（24 小時制） |
| 遊戲 | 原神／星穹鐵道／絕區零 勾選（同一帳號共用 Cookie，勾了就一起簽） |
| 帳號 | 主帳號自動抓 Firefox；Chrome/Edge 玩家或多帳號改用手動貼 Cookie（一行一個，內建取得教學與格式檢查） |
| Discord 通知 | 開關（預設關閉）、Webhook 網址、「只在失敗時通知」 |
| 其他 | 立即簽到按鈕、排程狀態顯示、最近一次簽到結果 |

設定存在同資料夾的 `settings.json`；執行紀錄寫進 `signin.log`。

### 停用 / 移除

設定視窗按「移除排程」，或執行 `GenshinSignin.exe --uninstall`。
直接刪資料夾而不先移除，排程會殘留在系統裡。

## 運作方式

- 用 `browser_cookie3` 直接讀取 **Firefox** 的 hoyolab 登入 Cookie，呼叫各遊戲簽到 API。
  - 為什麼是 Firefox？Chrome / Edge 新版有「App-Bound 加密」，外部程式（即使管理員權限）也無法解密其 Cookie；Firefox 沒有這層保護，可乾淨自動讀取。
- 排程拆成兩個獨立的 Windows 工作排程任務，可在設定視窗分開開關：
  - `GenshinSignin-Boot`（開機簽到）：登入時 + 網路一連上（NetworkProfile 事件）就簽，當天漏簽自動補
  - `GenshinSignin-Daily`（定點簽到）：每天指定時間簽一次
- 背景以 `--silent --source=boot/daily` 呼叫，Discord 通知標題會區分「🔌 開機簽到」「⏰ 定點簽到」「🖱️ 手動簽到」
- 網路韌性：開機觸發時若還沒連上網路，每 10 秒探測一次、最多等 5 分鐘
- 防呆：抓不到登入 Cookie 時會分辨「沒裝 Firefox」「Firefox 沒登入/過期」「缺套件」給對應提示；簽到冪等（已簽過回 -5003），多觸發無害
- 帳號沒有某遊戲角色時（retcode -10002）顯示「略過」、不算失敗

## 命令列參數

| 參數 | 行為 |
|------|------|
| （無） | 開設定視窗（首次自動裝預設排程） |
| `--silent --source=boot/daily` | 背景簽到（排程呼叫用） |
| `--install` | 依 settings.json 套用排程，不簽到 |
| `--uninstall` | 移除全部排程 |

## 從原始碼建置

```powershell
py -m pip install browser-cookie3 pyinstaller
python -m PyInstaller GenshinSignin.spec --noconfirm
# 產物在 dist\GenshinSignin.exe
```

直接跑原始碼也可以（`py sign.py` 開設定視窗），但排程安裝功能僅在打包成 EXE 後可用。

## 疑難排解

- **我用 Chrome / Edge，沒有 Firefox**：設定視窗取消「主帳號」勾選、把 Cookie 貼進手動欄位即可（為什麼不能像 Firefox 一樣自動讀？見上方 App-Bound 加密說明）。
- **「Cookie 失效」**：主帳號→Firefox 重新登入 hoyolab 即可；手動貼的→重貼 Cookie。
- **勾了某遊戲卻顯示「此帳號沒有角色，略過」**：該 HoYoLAB 帳號底下沒那個遊戲的角色，可能你是用別的帳號玩的——把那個帳號的 Cookie 加進「額外帳號」。
- **retcode=1034（風控驗證碼）**：需手動到簽到網頁點一次簽到解除。
- 電腦那天完全沒開機 = 那天不會簽（本機版的先天限制）。

## 隱私

只用 Python 標準函式庫 + `browser_cookie3`，不儲存帳號密碼；Cookie 只在本機讀取、只送往 HoYoLAB 官方 API。`settings.json`（含你的 Webhook 與貼上的 Cookie）與 `signin.log` 都只存在本機，且已被 `.gitignore` 排除。

## 免責聲明

本專案僅供程式語言學習與技術交流使用。使用此自動化工具可能違反官方服務條款，任何因使用本腳本而導致的帳號封禁、資料遺失或其他損失，均由使用者自行承擔，開發者概不負責。
