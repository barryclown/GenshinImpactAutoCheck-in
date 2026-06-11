# -*- coding: utf-8 -*-
"""
HoYoLAB 每日簽到自動程式（原神 / 崩壞：星穹鐵道 / 絕區零）
自動從瀏覽器（優先 Firefox）讀取 hoyolab 登入 Cookie，呼叫簽到 API 完成每日簽到，
可選擇把結果通知到 Discord，並寫入 signin.log。

雙擊（無參數）＝開啟設定視窗；排程背景呼叫用 --silent。
所有設定存在同資料夾的 settings.json（用設定視窗改即可，不必手動編輯）。

可選環境變數（一般不需要）：
  COOKIE          ── 直接指定 cookie 字串（換行或 "#" 分隔可多帳號），會蓋過設定
  DISCORD_WEBHOOK ── 指定 Discord webhook 網址，會蓋過設定
"""

import os
import sys
import io
import time

# 無主控台模式（--noconsole 的 EXE）下 stdout/stderr 可能是 None，先補上避免 print 出錯
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, io.StringIO())

# 確保在 Windows 主控台也能輸出中文與 emoji（避免 cp950 編碼錯誤）
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass
import json
import ctypes
import socket
import datetime
import tempfile
import threading
import subprocess
import urllib.request
import urllib.error

# === 工作排程任務名稱（拆成兩個，方便各自維修/控制）===
TASK_BOOT = "GenshinSignin-Boot"    # 開機簽到：登入時 + 網路一連上
TASK_DAILY = "GenshinSignin-Daily"  # 定點簽到：每天 daily_time
LEGACY_TASK = "GenshinSignin"       # 舊版單一任務（安裝/解除時順手清掉）

# 簽到來源標籤：由 --source= 參數決定，用於 Discord 與視窗標題
SOURCE_LABELS = {
    "boot": "🔌 開機簽到",
    "daily": "⏰ 定點簽到",
    "manual": "🖱️ 手動簽到",
}

# 找不到可用 Cookie 時的對應提示（防呆）
COOKIE_HINTS = {
    "no_lib": "程式缺少 browser_cookie3 套件，請改在設定視窗貼上 Cookie。",
    "no_firefox": "偵測不到 Firefox（未安裝或找不到設定檔）。請先安裝 Firefox 並登入 hoyolab，或在設定視窗貼上 Cookie（Chrome/Edge 玩家用這個方式）。",
    "not_logged_in": "Firefox 沒有 hoyolab 的登入資料（沒登入過或登入已過期）。請開啟 Firefox 登入 https://www.hoyolab.com 後再試一次。",
    "none_configured": "沒有勾選 Firefox 主帳號、也沒有貼任何 Cookie。請開設定視窗：有 Firefox 就勾主帳號，沒有就把 Cookie 貼進手動欄位。",
}

LANG = "zh-tw"

# === HoYoLAB 海外版（sea）各遊戲簽到設定 ===
# base 底下都有 /sign /info /home 三個端點；x-rpc-signgame 缺了部分時段會被擋
GAMES = {
    "genshin": {
        "name": "原神",
        "act_id": "e202102251931481",
        "base": "https://sg-hk4e-api.hoyolab.com/event/sol",
        "signgame": "hk4e",
        "game_biz": "hk4e_global",
    },
    "starrail": {
        "name": "星穹鐵道",
        "act_id": "e202303301540311",
        "base": "https://sg-public-api.hoyolab.com/event/luna/hkrpg/os",
        "signgame": "hkrpg",
        "game_biz": "hkrpg_global",
    },
    "zzz": {
        "name": "絕區零",
        "act_id": "e202406031448091",
        "base": "https://sg-public-api.hoyolab.com/event/luna/zzz/os",
        "signgame": "zzz",
        "game_biz": "nap_global",
    },
}
GAME_ORDER = ["genshin", "starrail", "zzz"]

# 角色伺服器代碼 → 中文（抓不到就退回 API 給的 region_name）
REGION_ZH = {
    # 原神
    "os_asia": "亞服", "os_usa": "美服", "os_euro": "歐服", "os_cht": "台港澳服",
    # 星穹鐵道
    "prod_official_asia": "亞服", "prod_official_usa": "美服",
    "prod_official_euro": "歐服", "prod_official_cht": "台港澳服",
    # 絕區零
    "prod_gf_jp": "亞服", "prod_gf_us": "美服",
    "prod_gf_eu": "歐服", "prod_gf_sg": "東南亞服",
}

# 用 Cookie 查綁定的遊戲角色（暱稱/UID/伺服器），當作簽到標籤
ROLE_URL = ("https://api-account-os.hoyolab.com/account/binding/api/"
            "getUserGameRolesByCookie?game_biz={biz}")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# === 設定檔 ===
SETTINGS_FILE = "settings.json"
DEFAULT_SETTINGS = {
    "boot_enabled": True,            # 開機（登入＋連上網路）簽到
    "daily_enabled": True,           # 每天定點簽到
    "daily_time": "18:00",           # 定點時間 HH:MM
    "games": {"genshin": True, "starrail": False, "zzz": False},
    "firefox_account": True,         # 主帳號：自動抓 Firefox 登入的 hoyolab
    "extra_cookies": [],             # 額外帳號：一項一個 cookie 字串
    "discord_enabled": False,        # 預設關閉（分享給別人時不會誤用原作者的頻道）
    "discord_webhook": "",
    "discord_only_fail": False,      # True = 只在簽到失敗時通知
}

# 收集所有輸出，最後一次寫進 log
_LOG = []


def base_dir():
    """程式所在資料夾。打包成 EXE 後用 EXE 的位置，原始碼則用本檔位置。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def log(msg):
    msg = str(msg)
    print(msg)
    _LOG.append(msg)


def write_log_file():
    try:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        path = os.path.join(base_dir(), "signin.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"===== {stamp} =====\n")
            f.write("\n".join(_LOG) + "\n\n")
    except Exception as e:  # noqa: BLE001
        print(f"寫入 log 失敗：{e}")
    _LOG.clear()


# ---------------------------------------------------------------- 設定檔

def _settings_path():
    return os.path.join(base_dir(), SETTINGS_FILE)


def _legacy_webhook_txt():
    """舊版的 discord_webhook.txt（settings.json 還不存在時的遷移來源）。"""
    path = os.path.join(base_dir(), "discord_webhook.txt")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                for ln in f.read().splitlines():
                    ln = ln.strip()
                    if ln and not ln.startswith("#"):
                        return ln
        except Exception:  # noqa: BLE001
            pass
    return ""


def load_settings():
    """讀取 settings.json；不存在時用預設值並沿用舊版 discord_webhook.txt。"""
    s = json.loads(json.dumps(DEFAULT_SETTINGS))  # deep copy
    path = _settings_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k, v in data.items():
                if k == "games" and isinstance(v, dict):
                    s["games"].update(v)
                elif k in s:
                    s[k] = v
        except Exception as e:  # noqa: BLE001
            log(f"⚠️ settings.json 讀取失敗，改用預設值：{e}")
    else:
        # 舊版遷移：discord_webhook.txt 有網址＝原本就在用通知，幫忙保持開啟
        s["discord_webhook"] = _legacy_webhook_txt()
        if s["discord_webhook"]:
            s["discord_enabled"] = True
    return s


def save_settings(s):
    with open(_settings_path(), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


def _valid_time(text):
    """驗證 HH:MM，回傳 (hh, mm) 或 None。"""
    parts = text.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hh, mm = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


# ---------------------------------------------------------------- HTTP

def _headers(cookie, signgame):
    return {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json;charset=UTF-8",
        "Cookie": cookie,
        "Origin": "https://act.hoyolab.com",
        "Referer": "https://act.hoyolab.com/",
        "User-Agent": UA,
        # 部分時段 HoYoLAB 要求帶上此 header 才能簽到
        "x-rpc-signgame": signgame,
    }


def _request(url, cookie, signgame="hk4e", method="GET", body=None):
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers=_headers(cookie, signgame), method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"retcode": e.code, "message": f"HTTP error: {e.read().decode('utf-8', 'ignore')}"}
    except Exception as e:  # noqa: BLE001
        return {"retcode": -999, "message": f"request failed: {e}"}


# 開機/登入觸發時網路常常還沒連上，等網路就緒再簽，避免「開機那次」白跑。
NET_WAIT_MAX = 300   # 最多等幾秒（< ExecutionTimeLimit 的 10 分鐘）
NET_WAIT_STEP = 10   # 每隔幾秒重試一次


def _net_ok(host="sg-hk4e-api.hoyolab.com", port=443, timeout=4):
    """能 DNS 解析並 TCP 連上簽到伺服器 = 網路就緒。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_network(max_wait=NET_WAIT_MAX, step=NET_WAIT_STEP):
    """等網路就緒；就緒回傳 True，逾時回傳 False。"""
    if _net_ok():
        return True
    log("⏳ 尚未連上網路，等待中…")
    waited = 0
    while waited < max_wait:
        time.sleep(step)
        waited += step
        if _net_ok():
            log(f"🌐 已連上網路（等待約 {waited} 秒），開始簽到")
            return True
    log(f"⚠️ 等待 {max_wait} 秒仍無網路，這次先放棄（排程會在稍後自動重試）")
    return False


# ---------------------------------------------------------------- 簽到

def _game_urls(game):
    act, base = game["act_id"], game["base"]
    return (f"{base}/sign?lang={LANG}",
            f"{base}/info?lang={LANG}&act_id={act}",
            f"{base}/home?lang={LANG}&act_id={act}")


def _reward_today(cookie, game):
    """取得今天簽到應得的獎勵名稱（純美觀用，失敗不影響簽到）。"""
    _, info_url, home_url = _game_urls(game)
    info = _request(info_url, cookie, game["signgame"])
    home = _request(home_url, cookie, game["signgame"])
    try:
        signed_days = info["data"]["total_sign_day"]
        award = home["data"]["awards"][signed_days - 1]
        return f"{award['name']} x{award['cnt']}"
    except Exception:  # noqa: BLE001
        return None


def _account_label(cookie, idx, game):
    """用 Cookie 查該遊戲的角色名稱當標籤；抓不到就退回 [帳號 idx]。"""
    try:
        res = _request(ROLE_URL.format(biz=game["game_biz"]), cookie, game["signgame"])
        roles = res.get("data", {}).get("list") or []
        if roles:
            r = roles[0]
            nick = (r.get("nickname") or "").strip()
            uid = (r.get("game_uid") or "").strip()
            region = REGION_ZH.get((r.get("region") or "").strip(),
                                   (r.get("region_name") or "").strip())
            if nick:
                detail = " · ".join(x for x in [f"UID {uid}" if uid else "", region] if x)
                return f"[{nick}（{detail}）]" if detail else f"[{nick}]"
    except Exception:  # noqa: BLE001
        pass
    return f"[帳號 {idx}]"


def sign_one(cookie, idx, game):
    label = _account_label(cookie, idx, game)
    sign_url, _, _ = _game_urls(game)
    res = _request(sign_url, cookie, game["signgame"],
                   method="POST", body={"act_id": game["act_id"]})
    code = res.get("retcode")
    msg = res.get("message", "")

    tag = f"【{game['name']}】{label}"
    if code == 0:
        reward = _reward_today(cookie, game)
        extra = f"，獲得 {reward}" if reward else ""
        line = f"{tag} ✅ 簽到成功{extra}"
    elif code == -5003:
        line = f"{tag} ☑️ 今天已經簽過了"
    elif code in (-100, 10001):
        line = f"{tag} ❌ Cookie 失效或未登入，請重新登入 hoyolab（retcode={code}）"
    elif code == 1034:
        line = f"{tag} ⚠️ 觸發風控驗證碼（retcode=1034），需手動到網頁簽一次"
    elif code == -10002:
        # 這個 Cookie 的帳號沒有該遊戲的角色
        line = f"{tag} ➖ 此帳號沒有{game['name']}角色，略過"
        return True, line  # 不算失敗
    else:
        line = f"{tag} ❌ 簽到失敗：retcode={code} message={msg}"

    log(line)
    return code in (0, -5003), line


# ---------------------------------------------------------------- Discord

def notify_discord(text, settings):
    if not settings.get("discord_enabled", True):
        return
    url = os.environ.get("DISCORD_WEBHOOK", "").strip() or \
        settings.get("discord_webhook", "").strip()
    if not url:
        return
    body = json.dumps({"content": text}).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "User-Agent": UA},
        method="POST")
    try:
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:  # noqa: BLE001
        log(f"Discord 通知失敗：{e}")


# ---------------------------------------------------------------- Cookie

def _cookie_from_browser():
    """直接從瀏覽器（已登入 hoyolab）讀取最新 Cookie。
    回傳 (cookie字串, 診斷碼)；診斷碼供「沒抓到」時給清楚提示：
      ok / no_lib / no_firefox / not_logged_in
    """
    try:
        import browser_cookie3 as bc
    except ImportError:
        log("（未安裝 browser_cookie3，略過瀏覽器自動抓取）")
        return "", "no_lib"

    # Firefox 沒有 App-Bound 加密、免管理員即可讀取，故優先。
    # （Chrome/Edge 新版的 Cookie 無法被外部程式解密，留著只是備用。）
    firefox_ok = False        # Firefox 設定檔讀得到（= 有裝 Firefox）
    loaders = [("firefox", bc.firefox), ("chrome", bc.chrome), ("edge", bc.edge)]
    for name, fn in loaders:
        try:
            jar = fn(domain_name="hoyolab.com")
            if name == "firefox":
                firefox_ok = True
            pairs = [f"{c.name}={c.value}" for c in jar if c.value]
            if any(p.startswith("ltoken_v2=") for p in pairs):
                log(f"🍪 已從 {name} 自動抓取 Cookie（{len(pairs)} 項）")
                return "; ".join(pairs), "ok"
        except Exception as e:  # noqa: BLE001
            log(f"（從 {name} 抓 Cookie 失敗：{e}）")

    # 走到這裡 = 沒拿到含登入 token 的 Cookie，判斷原因好給提示
    if not firefox_ok:
        return "", "no_firefox"          # Firefox 連設定檔都讀不到 → 多半沒安裝
    return "", "not_logged_in"           # 有 Firefox 但沒 ltoken_v2 → 沒登入或過期


def _collect_cookies(settings):
    """收集所有要簽的帳號 Cookie。
    回傳 (cookie清單, 警告清單, 提示清單, 診斷碼)；
    警告會讓本次結果算「有問題」，提示則不影響成敗。
    優先序：環境變數 COOKIE（蓋過全部）→ Firefox 自動抓 + 手動貼的 Cookie → cookie.txt 備援。
    """
    raw = os.environ.get("COOKIE", "").strip()
    if raw:
        cookies = [c.strip() for c in raw.replace("#", "\n").splitlines() if c.strip()]
        return cookies, [], [], "ok"

    cookies = []
    warns = []
    infos = []
    diag = "none_configured"
    ff_fail = None
    if settings.get("firefox_account", True):
        ck, diag = _cookie_from_browser()
        if ck:
            cookies.append(ck)
        else:
            ff_fail = diag

    for ck in settings.get("extra_cookies", []):
        ck = str(ck).strip()
        if ck:
            cookies.append(ck)

    if ff_fail:
        if cookies and ff_fail in ("no_firefox", "no_lib"):
            # Chrome/Edge 玩家的正常情況：沒有 Firefox 但有手動貼 Cookie，不算失敗
            infos.append("💡 沒偵測到 Firefox，改用貼上的 Cookie 簽到。"
                         "（沒有 Firefox 的玩家可在設定視窗取消「主帳號」勾選，此提示就不會再出現）")
        else:
            hint = COOKIE_HINTS.get(ff_fail, COOKIE_HINTS["not_logged_in"])
            warns.append(f"⚠️ Firefox 帳號未抓到 Cookie：{hint}")

    if not cookies:
        path = os.path.join(base_dir(), "cookie.txt")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines()
                         if not ln.strip().startswith("#")]
            text = "\n".join(lines).strip()
            if text:
                log("🍪 使用 cookie.txt 的 Cookie（其他來源都沒抓到）")
                cookies = [c.strip() for c in text.replace("#", "\n").splitlines()
                           if c.strip()]
    return cookies, warns, infos, diag


# ---------------------------------------------------------------- 視窗

def msgbox(text, title="HoYoLAB 自動簽到"):
    """跳出 Windows 訊息視窗。"""
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x40)  # MB_ICONINFORMATION
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- 工作排程

def _esc_xml(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _task_xml(description, triggers_xml, arguments):
    """產生單一任務的 Task XML。triggers_xml 是 <Triggers> 內容。"""
    exe = os.path.abspath(sys.executable)
    workdir = base_dir()
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".strip("\\")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{_esc_xml(description)}</Description>
  </RegistrationInfo>
  <Triggers>
{triggers_xml}
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{_esc_xml(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_esc_xml(exe)}</Command>
      <Arguments>{_esc_xml(arguments)}</Arguments>
      <WorkingDirectory>{_esc_xml(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""


def _install_one_task(name, xml):
    """用 schtasks 安裝單一任務，回傳 (成功?, 訊息)。"""
    xml_path = os.path.join(tempfile.gettempdir(), f"{name}.xml")
    with open(xml_path, "w", encoding="utf-16") as f:
        f.write(xml)
    try:
        p = subprocess.run(
            ["schtasks", "/create", "/tn", name, "/xml", xml_path, "/f"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore")
        if p.returncode == 0:
            return True, ""
        return False, (p.stderr or p.stdout).strip()
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    finally:
        try:
            os.remove(xml_path)
        except Exception:  # noqa: BLE001
            pass


def _delete_task(name):
    """刪除單一任務；回傳是否成功（找不到也算「沒殘留」）。"""
    try:
        p = subprocess.run(["schtasks", "/delete", "/tn", name, "/f"],
                           capture_output=True, text=True, encoding="utf-8", errors="ignore")
        return p.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _task_exists(name):
    try:
        p = subprocess.run(["schtasks", "/query", "/tn", name],
                           capture_output=True, text=True, encoding="utf-8", errors="ignore")
        return p.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def ensure_scheduled_task(settings):
    """依設定安裝/移除兩個排程：
    開機簽到（登入時 + 網路連上）與定點簽到（每天 daily_time）。
    各自獨立，背景以 --silent --source=xxx 呼叫本 EXE。僅在 EXE 模式有效。"""
    if not getattr(sys, "frozen", False):
        return False, "（非 EXE 模式，略過安裝排程）"

    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".strip("\\")

    # 安裝前先清掉舊版單一任務，避免重複簽到
    _delete_task(LEGACY_TASK)

    ok_all = True
    msgs = []

    # --- 開機簽到：登入時 + 任一網卡連上網路（NetworkProfile 事件 10000）
    if settings.get("boot_enabled", True):
        boot_triggers = f"""    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{_esc_xml(user)}</UserId>
    </LogonTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="Microsoft-Windows-NetworkProfile/Operational"&gt;&lt;Select Path="Microsoft-Windows-NetworkProfile/Operational"&gt;*[System[Provider[@Name='Microsoft-Windows-NetworkProfile'] and EventID=10000]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
      <Delay>PT15S</Delay>
    </EventTrigger>"""
        ok, err = _install_one_task(
            TASK_BOOT,
            _task_xml("HoYoLAB 簽到（開機：登入時 + 網路一連上）",
                      boot_triggers, "--silent --source=boot"))
        ok_all = ok_all and ok
        msgs.append("✅ 開機簽到：已啟用" if ok else f"⚠️ 開機簽到安裝失敗：{err}")
    else:
        _delete_task(TASK_BOOT)
        msgs.append("⏸ 開機簽到：已停用")

    # --- 定點簽到：每天 daily_time
    if settings.get("daily_enabled", True):
        t = _valid_time(settings.get("daily_time", "18:00")) or (18, 0)
        hh, mm = t
        daily_triggers = f"""    <CalendarTrigger>
      <StartBoundary>2024-01-01T{hh:02d}:{mm:02d}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>"""
        ok, err = _install_one_task(
            TASK_DAILY,
            _task_xml(f"HoYoLAB 簽到（定點：每天 {hh:02d}:{mm:02d}）",
                      daily_triggers, "--silent --source=daily"))
        ok_all = ok_all and ok
        msgs.append(f"✅ 定點簽到：每天 {hh:02d}:{mm:02d}" if ok
                    else f"⚠️ 定點簽到安裝失敗：{err}")
    else:
        _delete_task(TASK_DAILY)
        msgs.append("⏸ 定點簽到：已停用")

    return ok_all, "\n".join(msgs)


def remove_scheduled_task():
    """移除全部排程（開機 + 定點 + 舊版）。"""
    results = []
    any_removed = False
    for name in (TASK_BOOT, TASK_DAILY, LEGACY_TASK):
        if _delete_task(name):
            any_removed = True
            results.append(f"✅ 已移除 {name}")
    if any_removed:
        return True, "✅ 已移除排程，之後不會再自動簽到。\n" + "\n".join(results) + \
            "\n（可以直接刪掉這個資料夾了）"
    return False, "（找不到任何已安裝的排程，可能已移除過了）"


def schedule_status(settings):
    """目前排程狀態的一行描述（給設定視窗顯示）。"""
    if not getattr(sys, "frozen", False):
        return "非 EXE 模式（排程功能僅在打包後可用）"
    boot = "已安裝" if _task_exists(TASK_BOOT) else "未安裝"
    daily = "已安裝" if _task_exists(TASK_DAILY) else "未安裝"
    return f"排程狀態：開機簽到 {boot}｜定點簽到 {daily}"


# ---------------------------------------------------------------- 主流程

def do_signin(source="manual", settings=None):
    """執行簽到，回傳 (全部成功?, 摘要文字)。
    source 決定通知標題：boot=開機 / daily=定點 / manual=手動。"""
    if settings is None:
        settings = load_settings()
    label = SOURCE_LABELS.get(source, SOURCE_LABELS["manual"])

    enabled_games = [g for g in GAME_ORDER if settings.get("games", {}).get(g)]
    if not enabled_games:
        line = "⚠️ 沒有勾選任何遊戲，請開啟設定視窗勾選要簽到的遊戲"
        log(line)
        return False, line

    # 開機觸發時先確認網路就緒，沒網路就回報失敗（讓排程稍後自動重試）
    if not wait_for_network():
        notify_discord(f"{label}：⚠️ 無網路連線，這次未簽到（排程會稍後自動重試）", settings)
        return False, "⚠️ 無網路連線，這次未簽到（排程會稍後自動重試）"

    cookies, warns, infos, diag = _collect_cookies(settings)
    for w in warns + infos:
        log(w)
    if not cookies:
        hint = COOKIE_HINTS.get(diag, COOKIE_HINTS["not_logged_in"])
        log(f"❌ 找不到可用 Cookie：{hint}")
        notify_discord(f"{label}：❌ 找不到可用 Cookie\n{hint}", settings)
        return False, f"❌ 找不到可用 Cookie\n{hint}"

    all_ok = not warns  # Firefox 帳號該抓卻沒抓到（登入過期等）才算「有問題」
    results = warns + infos
    for i, ck in enumerate(cookies, 1):
        for gid in enabled_games:
            ok, line = sign_one(ck, i, GAMES[gid])
            all_ok = all_ok and ok
            results.append(line)
            time.sleep(2)

    summary = "\n".join(results)
    if not (settings.get("discord_only_fail", False) and all_ok):
        notify_discord(f"{label} 結果：\n{summary}", settings)
    return all_ok, summary


# ---------------------------------------------------------------- 設定視窗

def open_ui():
    import tkinter as tk
    from tkinter import ttk, messagebox

    try:  # 高 DPI 螢幕避免模糊
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass

    s = load_settings()
    root = tk.Tk()
    root.title("HoYoLAB 自動簽到 設定")
    root.resizable(False, False)

    pad = {"padx": 8, "pady": 4}
    body = ttk.Frame(root, padding=10)
    body.grid(sticky="nsew")

    # --- 排程 ---
    f_sch = ttk.LabelFrame(body, text="自動簽到時機", padding=8)
    f_sch.grid(row=0, column=0, sticky="ew", **pad)
    v_boot = tk.BooleanVar(value=s["boot_enabled"])
    v_daily = tk.BooleanVar(value=s["daily_enabled"])
    v_time = tk.StringVar(value=s["daily_time"])
    ttk.Checkbutton(f_sch, text="開機（登入）時簽到，當天漏簽會自動補",
                    variable=v_boot).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Checkbutton(f_sch, text="每天定點簽到，時間：",
                    variable=v_daily).grid(row=1, column=0, sticky="w")
    ttk.Entry(f_sch, textvariable=v_time, width=7).grid(row=1, column=1, sticky="w")
    ttk.Label(f_sch, text="（24 小時制，例如 18:00）").grid(row=1, column=2, sticky="w")

    # --- 遊戲 ---
    f_game = ttk.LabelFrame(body, text="要簽到的遊戲（同一帳號可複選）", padding=8)
    f_game.grid(row=1, column=0, sticky="ew", **pad)
    v_games = {}
    for col, gid in enumerate(GAME_ORDER):
        v = tk.BooleanVar(value=bool(s["games"].get(gid)))
        v_games[gid] = v
        ttk.Checkbutton(f_game, text=GAMES[gid]["name"], variable=v).grid(
            row=0, column=col, sticky="w", padx=(0, 16))

    # --- 帳號 ---
    f_acc = ttk.LabelFrame(body, text="帳號", padding=8)
    f_acc.grid(row=2, column=0, sticky="ew", **pad)
    v_ff = tk.BooleanVar(value=s["firefox_account"])
    ttk.Checkbutton(f_acc, text="主帳號：自動抓取 Firefox 登入的 HoYoLAB"
                               "（沒有用 Firefox 就取消勾選）",
                    variable=v_ff).grid(row=0, column=0, sticky="w")
    ttk.Label(f_acc, text="手動貼 Cookie（一行一個帳號；Chrome/Edge 玩家"
                          "或多帳號用這裡，過期要重貼）：").grid(row=1, column=0, sticky="w")

    def show_cookie_help():
        messagebox.showinfo(
            "怎麼取得 Cookie？",
            "什麼時候需要貼 Cookie？\n"
            "・你平常用 Chrome / Edge、沒有用 Firefox\n"
            "　→ 把你帳號的 Cookie 貼在下面，並取消上面\n"
            "　　「主帳號」的勾選\n"
            "・想多簽「另一個 HoYoLAB 帳號」→ 一行貼一個\n"
            "\n"
            "同一個帳號的原神／星穹鐵道／絕區零共用同一份，\n"
            "上面勾選遊戲就會一起簽，不用各貼一次。\n"
            "\n"
            "取得步驟（用任何瀏覽器都可以）：\n"
            "1. 開無痕視窗，登入要加的帳號 https://www.hoyolab.com\n"
            "2. 按 F12 開「開發者工具」，切到「網路 / Network」分頁\n"
            "3. 按 F5 重新整理網頁\n"
            "4. 點清單裡任一個 hoyolab 的請求，在右邊\n"
            "   「標頭 / Headers」找到「Cookie:」開頭的那一整串\n"
            "5. 複製整串，貼到下面欄位（一行＝一個帳號）\n"
            "\n"
            "有效的 Cookie 裡會包含「ltoken_v2=」這段文字。")

    ttk.Button(f_acc, text="❓ 怎麼取得 Cookie？", command=show_cookie_help).grid(
        row=1, column=1, sticky="e")
    t_extra = tk.Text(f_acc, width=64, height=4)
    t_extra.grid(row=2, column=0, columnspan=2, sticky="ew")
    t_extra.insert("1.0", "\n".join(s["extra_cookies"]))

    # --- Discord ---
    f_dc = ttk.LabelFrame(body, text="Discord 通知", padding=8)
    f_dc.grid(row=3, column=0, sticky="ew", **pad)
    v_dc = tk.BooleanVar(value=s["discord_enabled"])
    v_dc_fail = tk.BooleanVar(value=s["discord_only_fail"])
    v_hook = tk.StringVar(value=s["discord_webhook"])
    ttk.Checkbutton(f_dc, text="啟用 Discord 通知", variable=v_dc).grid(
        row=0, column=0, sticky="w")
    ttk.Checkbutton(f_dc, text="只在簽到失敗時通知", variable=v_dc_fail).grid(
        row=0, column=1, sticky="w", padx=(16, 0))
    ttk.Label(f_dc, text="Webhook 網址：").grid(row=1, column=0, sticky="w")
    ttk.Entry(f_dc, textvariable=v_hook, width=52).grid(
        row=1, column=1, sticky="ew")
    ttk.Label(f_dc, text="（Discord 頻道 → 編輯頻道 → 整合 → Webhook → 複製網址）",
              foreground="#666").grid(row=2, column=0, columnspan=2, sticky="w")

    # --- 狀態與結果 ---
    v_status = tk.StringVar(value=schedule_status(s))
    ttk.Label(body, textvariable=v_status).grid(row=4, column=0, sticky="w", **pad)
    t_out = tk.Text(body, width=64, height=8, state="disabled", wrap="word")
    t_out.grid(row=5, column=0, sticky="ew", **pad)

    def show_output(text):
        t_out.config(state="normal")
        t_out.delete("1.0", "end")
        t_out.insert("1.0", text)
        t_out.config(state="disabled")

    # 開窗先顯示最近一次的 log
    try:
        log_path = os.path.join(base_dir(), "signin.log")
        if os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8") as f:
                blocks = f.read().strip().split("===== ")
            if len(blocks) > 1:
                show_output("最近一次紀錄：\n===== " + blocks[-1])
    except Exception:  # noqa: BLE001
        pass

    def ui_settings():
        """把目前 UI 的值組成 settings dict（含驗證）。驗證失敗回傳 None。"""
        t = _valid_time(v_time.get())
        if v_daily.get() and t is None:
            messagebox.showerror("時間格式錯誤",
                                 "定點時間請輸入 24 小時制 HH:MM，例如 18:00")
            return None
        extra = [ln.strip() for ln in t_extra.get("1.0", "end").splitlines()
                 if ln.strip()]
        bad = [i for i, ck in enumerate(extra, 1) if "ltoken" not in ck]
        if bad:
            which = "、".join(f"第 {i} 行" for i in bad)
            if not messagebox.askyesno(
                    "Cookie 看起來不對",
                    f"手動貼的 Cookie {which} 缺少登入憑證（ltoken_v2），"
                    "可能複製不完整，簽到多半會失敗。\n\n"
                    "（按「❓ 怎麼取得 Cookie？」看正確複製方式）\n\n"
                    "仍要繼續嗎？"):
                return None
        return {
            "boot_enabled": v_boot.get(),
            "daily_enabled": v_daily.get(),
            "daily_time": f"{t[0]:02d}:{t[1]:02d}" if t else v_time.get().strip(),
            "games": {gid: v.get() for gid, v in v_games.items()},
            "firefox_account": v_ff.get(),
            "extra_cookies": extra,
            "discord_enabled": v_dc.get(),
            "discord_webhook": v_hook.get().strip(),
            "discord_only_fail": v_dc_fail.get(),
        }

    busy = []  # 簽到執行中旗標

    def on_sign_now():
        if busy:
            return
        cfg = ui_settings()
        if cfg is None:
            return
        busy.append(1)
        btn_sign.config(state="disabled")
        show_output("⏳ 簽到中…")
        result = []

        def worker():
            try:
                _, summary = do_signin("manual", cfg)
                result.append(summary)
            except Exception as e:  # noqa: BLE001
                result.append(f"❌ 簽到時發生錯誤：{e}")
            write_log_file()

        th = threading.Thread(target=worker, daemon=True)
        th.start()

        def poll():
            if th.is_alive():
                root.after(300, poll)
                return
            busy.clear()
            btn_sign.config(state="normal")
            show_output(result[0] if result else "（無結果）")
        poll()

    def on_save():
        cfg = ui_settings()
        if cfg is None:
            return
        save_settings(cfg)
        ok, msg = ensure_scheduled_task(cfg)
        v_status.set(schedule_status(cfg))
        show_output("💾 設定已儲存\n" + msg)

    def on_remove():
        if not messagebox.askyesno("移除排程", "確定要移除自動簽到排程嗎？\n（設定會保留，之後可再按「儲存並套用」重新安裝）"):
            return
        _, msg = remove_scheduled_task()
        v_status.set(schedule_status(s))
        show_output(msg)

    f_btn = ttk.Frame(body)
    f_btn.grid(row=6, column=0, sticky="ew", **pad)
    btn_sign = ttk.Button(f_btn, text="立即簽到", command=on_sign_now)
    btn_sign.grid(row=0, column=0, padx=(0, 8))
    ttk.Button(f_btn, text="儲存並套用排程", command=on_save).grid(
        row=0, column=1, padx=(0, 8))
    ttk.Button(f_btn, text="移除排程", command=on_remove).grid(row=0, column=2)

    root.mainloop()


# ---------------------------------------------------------------- 進入點

def main():
    args = sys.argv[1:]
    silent = "--silent" in args        # 排程背景呼叫：簽到，不開視窗
    install_only = "--install" in args  # 只依設定套用排程，不簽到
    uninstall = "--uninstall" in args   # 移除排程

    # 簽到來源：--source=boot / daily；其他情況為 manual
    source = "manual"
    for a in args:
        if a.startswith("--source="):
            source = a.split("=", 1)[1].strip() or "manual"

    if uninstall:
        ok, m = remove_scheduled_task()
        log(m)
        write_log_file()
        msgbox(m, "HoYoLAB 自動簽到 - 解除安裝")
        sys.exit(0 if ok else 1)

    if install_only:
        ok, m = ensure_scheduled_task(load_settings())
        log(m)
        write_log_file()
        sys.exit(0 if ok else 1)

    if silent:
        all_ok, _ = do_signin(source)
        write_log_file()
        sys.exit(0 if all_ok else 1)

    # 無參數（雙擊）＝開設定視窗；首次使用順便依預設值裝好排程
    if getattr(sys, "frozen", False) and not os.path.exists(_settings_path()):
        s = load_settings()
        save_settings(s)
        ensure_scheduled_task(s)
    open_ui()


if __name__ == "__main__":
    main()
