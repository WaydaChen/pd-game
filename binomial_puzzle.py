"""
選擇權定價程式拼圖（雛形）— 兩個獨立的遊戲：
  二元樹  /binomial-puzzle    教師頁 /teacher-binomial-puzzle    成績 data/binpuzzle.json
  蒙地卡羅 /montecarlo-puzzle  教師頁 /teacher-montecarlo-puzzle  成績 data/mcpuzzle.json
另有合併版（兩關都在同一個遊戲，兩關都過才算過關）：
  合併版  /option-pricing-puzzle  教師頁 /teacher-option-pricing-puzzle  成績 data/optpricing.json
三個遊戲共用同一個頁面檔與這支程式，各自有輪次、成績、提示星星。

學生把程式片段放進固定骨架的空格裡（迴圈骨架鎖定，片段以文字說明為主）。
批改方式：把學生的排列組成程式，在 server 上用幾組參數實際執行，
和正確程式的結果比對。學生只能排列老師給的固定片段，不能自己打字，
所以執行的程式碼永遠只是這些片段的排列。

正確答案、干擾片段的標記與提示只存在 server，不會送到瀏覽器。
每次「檢查」都記到 data/binpuzzle-attempts.jsonl，之後可統計常見錯誤。

中英文：關卡文字、提示、錯誤訊息都有中文與英文（*_en 欄位），API 帶 lang=en 取英文。

成績（分輪次，同一輪以學號為鍵，格式同選擇權拼圖）：
  - 學生登記系級、學號、姓名後才能玩；同一學號只能由第一次登記的姓名使用。
  - 登入就算簽到（created_at = 簽到時間），拿 SCORE_LOGIN = 60 分。
  - 過關後分數 = 100 − 5 × 用掉的提示星星，最低 60。每個遊戲各有 HINT_STARS 顆星，
    已過關後再看提示不扣。
  - 過關與用掉的提示都由 server 記錄（check / hint 時寫入），不信任瀏覽器。
"""

import csv
import io
import json
import math
import os
import random
import threading
import time
import traceback
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from options_puzzle import _check_identity, _check_owner, _require_admin

router = APIRouter()

DATA_DIR = os.environ.get("ZIP_DATA_DIR", "data")
ATTEMPTS_PATH = os.path.join(DATA_DIR, "binpuzzle-attempts.jsonl")

HINT_STARS = 8
HINT_COST = 5
SCORE_FULL = 100
SCORE_MIN = 60
SCORE_LOGIN = 60   # 登入（簽到）就有的分數

_lock = threading.Lock()


# ── 關卡定義 ─────────────────────────────────────────────────────────
# 骨架 items：
#   {"slot": 縮排}                                    學生要放片段的空格
#   {"lock": 程式, "zh": 說明, "en": 英文說明, "ind": 縮排}  鎖定、顯示給學生
#   {"hide": 程式, "ind": 縮排}                        不顯示，只用來記錄畫圖用的資料
# 片段 blocks：
#   id, zh / en（說明）, code, ok（是否正確片段）, hint / hint_en（干擾片段的提示）,
#   focus（滑過時樹上要亮的節點：terminal / all / root）

LEVELS: Dict[str, dict] = {
    "b2": {
        "part": "Part I｜二元樹",
        "part_en": "Part I | Binomial tree",
        "title": "N 期歐式買權（call）",
        "title_en": "N-step European call",
        "kind": "binomial",
        "intro": (
            "把股價的未來切成 N 期，每期只會上漲（×u）或下跌（×d）。"
            "先算出到期時每個節點的選擇權價值，再一期一期往回推、折現，"
            "推回今天的那個節點，就是選擇權價格。"
        ),
        "intro_en": (
            "Split the stock's future into N steps; in each step the price either goes up (×u) or down (×d). "
            "First work out the option value at every node at expiry, then step back one period at a time, "
            "discounting as you go. The value at today's node is the option price."
        ),
        "params_zh": "S0 = 100、K = 100、r = 5%、σ = 20%、T = 1 年、N = 4 期",
        "params_en": "S0 = 100, K = 100, r = 5%, σ = 20%, T = 1 year, N = 4 steps",
        "items": [
            {"slot": 0}, {"slot": 0}, {"slot": 0}, {"slot": 0},
            {"slot": 0}, {"slot": 0}, {"slot": 0},
            {"hide": "_hist.append(list(V))", "ind": 0},
            {"lock": "for i in range(N - 1, -1, -1):", "ind": 0,
             "zh": "從倒數第二期開始，一期一期往回推（i = N−1, …, 1, 0）",
             "en": "Step backwards one period at a time, starting from the second-to-last (i = N−1, …, 1, 0)"},
            {"lock": "for j in range(i + 1):", "ind": 1,
             "zh": "第 i 期的每個節點 j（j = 到這裡為止往上走的次數）",
             "en": "Each node j at step i (j = number of up-moves so far)"},
            {"slot": 2},
            {"hide": "_hist.append(V[:i + 1])", "ind": 1},
            {"lock": "price = V[0]", "ind": 0,
             "zh": "推回今天（第 0 期只剩一個節點），它的價值就是選擇權價格",
             "en": "Back at today (step 0 has a single node): its value is the option price"},
        ],
        "blocks": [
            {"id": "dt", "ok": True, "zh": "每一期的長度 Δt = T / N",
             "en": "Length of one step Δt = T / N",
             "code": "dt = T / N"},
            {"id": "u", "ok": True, "zh": "上漲倍數 u = e^(σ√Δt)",
             "en": "Up factor u = e^(σ√Δt)",
             "code": "u = exp(sigma * sqrt(dt))"},
            {"id": "u_bad", "ok": False, "zh": "上漲倍數 u = e^(σΔt)",
             "en": "Up factor u = e^(σΔt)",
             "code": "u = exp(sigma * dt)",
             "hint": "波動跟時間的平方根成正比：一期的標準差是 σ√Δt，不是 σΔt。",
             "hint_en": "Volatility scales with the square root of time: the standard deviation over one step is σ√Δt, not σΔt."},
            {"id": "d", "ok": True, "zh": "下跌倍數 d = 1 / u",
             "en": "Down factor d = 1 / u",
             "code": "d = 1 / u"},
            {"id": "p", "ok": True, "zh": "風險中立機率 p = (e^(rΔt) − d) / (u − d)",
             "en": "Risk-neutral probability p = (e^(rΔt) − d) / (u − d)",
             "code": "p = (exp(r * dt) - d) / (u - d)"},
            {"id": "p_bad", "ok": False, "zh": "風險中立機率 p = (u − e^(rΔt)) / (u − d)",
             "en": "Risk-neutral probability p = (u − e^(rΔt)) / (u − d)",
             "code": "p = (u - exp(r * dt)) / (u - d)",
             "hint": "p 要讓股票的期望報酬等於無風險報酬：p·u + (1−p)·d = e^(rΔt)。"
                     "把這條式子解出 p 看看。（你選的那個其實是 1 − p。）",
             "hint_en": "p must make the stock's expected return equal the risk-free return: "
                        "p·u + (1−p)·d = e^(rΔt). Solve that for p. (The one you picked is actually 1 − p.)"},
            {"id": "disc", "ok": True, "zh": "每往回推一步的折現因子 = e^(−rΔt)",
             "en": "Discount factor for each step back = e^(−rΔt)",
             "code": "disc = exp(-r * dt)"},
            {"id": "disc_bad", "ok": False, "zh": "每往回推一步的折現因子 = e^(−rT)",
             "en": "Discount factor for each step back = e^(−rT)",
             "code": "disc = exp(-r * T)",
             "hint": "倒推時每一步只往回走一期，所以每一步只折現 Δt，不是整個 T。",
             "hint_en": "Each backward step covers only one period, so discount by Δt each step, not the whole T."},
            {"id": "st", "ok": True, "focus": "terminal",
             "zh": "到期的 N+1 個股價：往上走 j 次、往下走 N−j 次（j = 0…N）",
             "en": "The N+1 stock prices at expiry: j up-moves and N−j down-moves (j = 0…N)",
             "code": "ST = [S0 * u**j * d**(N - j) for j in range(N + 1)]"},
            {"id": "st_bad", "ok": False, "focus": "terminal",
             "zh": "到期的 N 個股價：往上走 j 次、往下走 N−j 次（j = 0…N−1）",
             "en": "The N stock prices at expiry: j up-moves and N−j down-moves (j = 0…N−1)",
             "code": "ST = [S0 * u**j * d**(N - j) for j in range(N)]",
             "hint": "走了 N 期之後，往上走的次數可以是 0、1、…、N，一共有 N+1 個節點。",
             "hint_en": "After N steps the number of up-moves can be 0, 1, …, N: that is N+1 nodes."},
            {"id": "vt", "ok": True, "focus": "terminal",
             "zh": "到期時每個節點的價值 = max(S − K, 0)",
             "en": "Value at each node at expiry = max(S − K, 0)",
             "code": "V = [max(s - K, 0) for s in ST]"},
            {"id": "vt_bad", "ok": False, "focus": "terminal",
             "zh": "到期時每個節點的價值 = max(K − S, 0)",
             "en": "Value at each node at expiry = max(K − S, 0)",
             "code": "V = [max(K - s, 0) for s in ST]",
             "hint": "這一關是買權（call）：到期時股價高於履約價才有價值，所以是 max(S − K, 0)。",
             "hint_en": "This level is a call: it only pays when the stock ends above the strike, so it is max(S − K, 0)."},
            {"id": "back", "ok": True, "focus": "all",
             "zh": "節點價值 = 折現 × [ p × V[j+1] + (1−p) × V[j] ]",
             "en": "Node value = discount × [ p × V[j+1] + (1−p) × V[j] ]",
             "code": "V[j] = disc * (p * V[j + 1] + (1 - p) * V[j])"},
            {"id": "back_swap", "ok": False, "focus": "all",
             "zh": "節點價值 = 折現 × [ p × V[j] + (1−p) × V[j+1] ]",
             "en": "Node value = discount × [ p × V[j] + (1−p) × V[j+1] ]",
             "code": "V[j] = disc * (p * V[j] + (1 - p) * V[j + 1])",
             "hint": "j 是往上走的次數。從節點 j 再往上走一步，下一期會到 j+1；"
                     "往下走則還是 j。上漲的機率 p 要配上漲後的價值。",
             "hint_en": "j counts up-moves. One more up-move from node j lands on j+1 at the next step; "
                        "a down-move stays at j. The up probability p goes with the up-state value."},
            {"id": "back_nodisc", "ok": False, "focus": "all",
             "zh": "節點價值 = [ p × V[j+1] + (1−p) × V[j] ]",
             "en": "Node value = [ p × V[j+1] + (1−p) × V[j] ]",
             "code": "V[j] = p * V[j + 1] + (1 - p) * V[j]",
             "hint": "下一期的期望價值要折回這一期，記得乘上每期的折現因子。",
             "hint_en": "The expected value at the next step must be discounted back to this step: "
                        "multiply by the per-step discount factor."},
        ],
        # 第一組用來畫樹；其餘用來抓「剛好對一組」的錯誤（N 不同、參數不同）。
        "tests": [
            dict(S0=100, K=100, r=0.05, sigma=0.20, T=1.0, N=4),
            dict(S0=50, K=55, r=0.03, sigma=0.30, T=0.5, N=3),
            dict(S0=100, K=90, r=0.08, sigma=0.25, T=2.0, N=40),
        ],
    },
    "m1": {
        "part": "Part II｜蒙地卡羅",
        "part_en": "Part II | Monte Carlo",
        "title": "歐式買權（call）",
        "title_en": "European call",
        "kind": "mc",
        "intro": (
            "在風險中立的世界裡模擬很多條到期股價，每條算一次買權的 payoff，"
            "把所有 payoff 平均，再折現回今天，就是選擇權價格。"
            "注意：題目也給了股票的實際預期報酬 μ，想想看定價時該不該用它。"
        ),
        "intro_en": (
            "Simulate many stock prices at expiry in the risk-neutral world, compute the call payoff for each, "
            "average all the payoffs, then discount back to today. That is the option price. "
            "Note: you are also given the stock's real expected return μ. Think about whether pricing should use it."
        ),
        "params_zh": "S0 = 100、K = 100、r = 5%、σ = 20%、T = 1 年、股票預期報酬 μ = 12%、模擬 M = 2000 次",
        "params_en": "S0 = 100, K = 100, r = 5%, σ = 20%, T = 1 year, expected stock return μ = 12%, M = 2000 simulations",
        "items": [
            {"slot": 0}, {"slot": 0}, {"slot": 0},
            {"lock": "for k in range(M):", "ind": 0,
             "zh": "重複 M 次，每次模擬一條到期股價",
             "en": "Repeat M times, simulating one stock price at expiry each time"},
            {"slot": 1}, {"slot": 1}, {"slot": 1},
            {"hide": "_ST.append(ST)", "ind": 1},
            {"slot": 0}, {"slot": 0},
        ],
        "blocks": [
            {"id": "drift", "ok": True, "zh": "漂移項 = (r − σ²/2)·T",
             "en": "Drift = (r − σ²/2)·T",
             "code": "drift = (r - 0.5 * sigma**2) * T"},
            {"id": "drift_mu", "ok": False, "zh": "漂移項 = (μ − σ²/2)·T",
             "en": "Drift = (μ − σ²/2)·T",
             "code": "drift = (mu - 0.5 * sigma**2) * T",
             "hint": "風險中立定價：在風險中立的世界裡，所有資產的期望報酬都是 r，"
                     "不是股票實際的預期報酬 μ。所以選擇權價格跟 μ 無關。",
             "hint_en": "Risk-neutral pricing: in the risk-neutral world every asset is expected to earn r, "
                        "not the stock's real expected return μ. So the option price does not depend on μ."},
            {"id": "drift_noito", "ok": False, "zh": "漂移項 = r·T",
             "en": "Drift = r·T",
             "code": "drift = r * T",
             "hint": "ln S_T 的平均是 (r − σ²/2)T。少了 −σ²/2，"
                     "S_T 的平均就會比 S0·e^(rT) 還高（對數常態的修正項）。",
             "hint_en": "The mean of ln S_T is (r − σ²/2)T. Without the −σ²/2 term, the mean of S_T "
                        "comes out above S0·e^(rT) (the lognormal correction)."},
            {"id": "vol", "ok": True, "zh": "波動項 = σ·√T",
             "en": "Volatility term = σ·√T",
             "code": "vol = sigma * sqrt(T)"},
            {"id": "vol_bad", "ok": False, "zh": "波動項 = σ·T",
             "en": "Volatility term = σ·T",
             "code": "vol = sigma * T",
             "hint": "標準差跟時間的平方根成正比：σ√T，不是 σT。",
             "hint_en": "Standard deviation grows with the square root of time: σ√T, not σT."},
            {"id": "init", "ok": True, "zh": "準備一個空清單，記錄每條路徑的 payoff",
             "en": "Start an empty list to record each path's payoff",
             "code": "payoffs = []"},
            {"id": "init_bad", "ok": False, "zh": "準備一個空清單，記錄每條路徑的到期股價",
             "en": "Start an empty list to record each path's stock price at expiry",
             "code": "prices = []",
             "hint": "選擇權的價值來自每條路徑各自的 payoff，要記的是 payoff。",
             "hint_en": "The option's value comes from each path's own payoff, so record the payoffs."},
            {"id": "z", "ok": True, "zh": "抽一個標準常態亂數 z",
             "en": "Draw a standard normal random number z",
             "code": "z = rng.gauss(0, 1)"},
            {"id": "st", "ok": True, "zh": "到期股價 S_T = S0 · e^(漂移項 + 波動項 · z)",
             "en": "Stock price at expiry S_T = S0 · e^(drift + volatility term · z)",
             "code": "ST = S0 * exp(drift + vol * z)"},
            {"id": "pay", "ok": True, "zh": "記下這條路徑的 payoff：max(S_T − K, 0)",
             "en": "Record this path's payoff: max(S_T − K, 0)",
             "code": "payoffs.append(max(ST - K, 0))"},
            {"id": "pay_bad", "ok": False, "zh": "記下這條路徑的到期股價 S_T",
             "en": "Record this path's stock price at expiry S_T",
             "code": "prices.append(ST)",
             "hint": "先把股價平均、再取 max，跟每條路徑先取 max、再平均，結果不一樣"
                     "（Jensen 不等式）。選擇權的價值要用每條路徑的 payoff 平均。",
             "hint_en": "Averaging the prices first and then taking the max is not the same as taking the max "
                        "on each path and then averaging (Jensen's inequality). The option's value is the "
                        "average of the per-path payoffs."},
            {"id": "avg", "ok": True, "zh": "把所有路徑的 payoff 平均",
             "en": "Average the payoffs over all paths",
             "code": "avg = sum(payoffs) / M"},
            {"id": "avg_bad", "ok": False, "zh": "先把到期股價平均，再算 max(平均 − K, 0)",
             "en": "Average the prices at expiry first, then compute max(average − K, 0)",
             "code": "avg = max(sum(prices) / M - K, 0)",
             "hint": "max(平均 − K, 0) ≠ 平均[max(S_T − K, 0)]。股價跌到 K 以下時，"
                     "買權最多損失到 0，不會變負，這個不對稱就是選擇權的價值來源。",
             "hint_en": "max(average − K, 0) ≠ average[max(S_T − K, 0)]. When the stock falls below K, "
                        "the call can only drop to 0, never below. That asymmetry is where option value comes from."},
            {"id": "price", "ok": True, "zh": "價格 = e^(−rT) × 平均",
             "en": "Price = e^(−rT) × average",
             "code": "price = exp(-r * T) * avg"},
            {"id": "price_mu", "ok": False, "zh": "價格 = e^(−μT) × 平均",
             "en": "Price = e^(−μT) × average",
             "code": "price = exp(-mu * T) * avg",
             "hint": "風險中立下算出來的期望值，要用無風險利率 r 折現。",
             "hint_en": "An expected value computed under risk neutrality is discounted at the risk-free rate r."},
        ],
        "tests": [
            dict(S0=100, K=100, r=0.05, sigma=0.20, T=1.0, mu=0.12, M=2000, seed=2026),
            dict(S0=50, K=60, r=0.02, sigma=0.35, T=0.5, mu=0.10, M=2000, seed=7),
            dict(S0=80, K=75, r=0.04, sigma=0.25, T=2.0, mu=0.15, M=2000, seed=11),
        ],
    },
}

VAR_NAMES = {
    "zh": {
        "dt": "Δt（每期長度）", "u": "u（上漲倍數）", "d": "d（下跌倍數）",
        "p": "p（風險中立機率）", "disc": "折現因子", "ST": "到期股價",
        "V": "選擇權價值 V", "drift": "漂移項", "vol": "波動項", "z": "亂數 z",
        "payoffs": "payoff 清單", "prices": "股價清單", "avg": "平均", "price": "價格",
    },
    "en": {
        "dt": "Δt (step length)", "u": "u (up factor)", "d": "d (down factor)",
        "p": "p (risk-neutral probability)", "disc": "the discount factor", "ST": "the stock price at expiry",
        "V": "the option values V", "drift": "the drift", "vol": "the volatility term", "z": "the random number z",
        "payoffs": "the payoff list", "prices": "the price list", "avg": "the average", "price": "the price",
    },
}

# 伺服器產生的訊息
MSG = {
    "zh": {
        "no_level": "沒有這一關",
        "no_price": "程式跑完了，但沒有算出價格。",
        "loc_prog": "程式", "loc_slot": "第 {n} 格", "loc_lock": "「{t}」這一行", "loc_hide": "進入下一步之前",
        "name": "{loc}用到了 {v}，但它還沒被算出來。檢查順序：{v} 要在更前面先算好。",
        "index": "{loc}：清單的索引超出範圍。清單的長度和迴圈的次數對不上，想想到期一共有幾個節點。",
        "zero": "{loc}：除以 0 了。檢查分母用到的數字是不是已經正確算好。",
        "other": "{loc}執行時出錯（{e}）。檢查片段的順序。",
        "cancel": "價格剛好對了，但你用了兩個錯誤的片段，它們的錯誤互相抵銷。找找看是哪兩個。",
        "empty": "還有空格沒填", "bad_blocks": "片段不正確",
        "fill_first": "先把每一格都填上，再按「檢查」。",
        "order": "你選的片段都是對的，只剩順序問題。每個片段用到的東西，都要在它前面先算好。",
    },
    "en": {
        "no_level": "No such level",
        "no_price": "The program finished but did not compute a price.",
        "loc_prog": "The program", "loc_slot": "Slot {n}", "loc_lock": 'The line "{t}"', "loc_hide": "The step before moving on",
        "name": "{loc} uses {v}, but it has not been computed yet. Check the order: {v} must be computed earlier.",
        "index": "{loc}: list index out of range. The list length doesn't match the loop count. "
                 "Think about how many nodes there are at expiry.",
        "zero": "{loc}: division by zero. Check that the numbers in the denominator have already been computed correctly.",
        "other": "{loc} raised an error ({e}). Check the order of the pieces.",
        "cancel": "The price happens to be right, but you used two wrong pieces whose errors cancel out. Find which two.",
        "empty": "Some slots are still empty", "bad_blocks": "Invalid pieces",
        "fill_first": "Fill every slot first, then press Check.",
        "order": "All your pieces are correct; only the order is off. Everything a piece uses must be computed before it.",
    },
}


def _lang(lang: str) -> str:
    return "en" if lang == "en" else "zh"


def _tx(d: dict, key: str, lang: str) -> str:
    """取中文欄位 key，或英文欄位 key_en（沒有英文就退回中文）。"""
    if lang == "en":
        return d.get(key + "_en") or d[key]
    return d[key]


def _text(d: dict, lang: str) -> str:
    """片段 / 鎖定行的說明文字：zh 或 en 欄位。"""
    return (d.get("en") or d["zh"]) if lang == "en" else d["zh"]


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _level(lid: str, lang: str = "zh") -> dict:
    lv = LEVELS.get(lid)
    if not lv:
        raise HTTPException(404, MSG[_lang(lang)]["no_level"])
    return lv


def _correct_ids(lv: dict) -> List[str]:
    return [b["id"] for b in lv["blocks"] if b["ok"]]


def _n_slots(lv: dict) -> int:
    return sum(1 for it in lv["items"] if "slot" in it)


def _build(lv: dict, ids: List[str]):
    """組出程式碼；回傳 (code, 每一行對應的 (item 索引, 空格編號或 None))。"""
    by_id = {b["id"]: b for b in lv["blocks"]}
    lines, where, k = [], [], 0
    for idx, it in enumerate(lv["items"]):
        if "slot" in it:
            lines.append("    " * it["slot"] + by_id[ids[k]]["code"])
            k += 1
            where.append((idx, k))
        else:
            lines.append("    " * it["ind"] + (it.get("lock") or it.get("hide")))
            where.append((idx, None))
    return "\n".join(lines), where


def _run(lv: dict, ids: List[str], params: dict, lang: str = "zh") -> dict:
    code, where = _build(lv, ids)
    g = {"__builtins__": {"range": range, "max": max, "min": min, "sum": sum,
                          "list": list, "len": len},
         "exp": math.exp, "sqrt": math.sqrt, "_hist": [], "_ST": []}
    g.update({k: v for k, v in params.items() if k != "seed"})
    if "seed" in params:
        g["rng"] = random.Random(params["seed"])
    try:
        exec(compile(code, "<student>", "exec"), g)
        price = g.get("price")
        if not isinstance(price, (int, float)) or math.isnan(price):
            return {"error": MSG[lang]["no_price"]}
        return {"price": float(price), "hist": g["_hist"], "ST": g["_ST"]}
    except Exception as e:  # noqa: BLE001 — 任何錯誤都翻成給學生看的訊息
        return {"error": _explain(e, lv, where, lang)}


def _explain(e: Exception, lv: dict, where, lang: str = "zh") -> str:
    m = MSG[lang]
    lineno = None
    for fr in traceback.extract_tb(e.__traceback__):
        if fr.filename == "<student>":
            lineno = fr.lineno
    loc = m["loc_prog"]
    if lineno and 1 <= lineno <= len(where):
        idx, slot = where[lineno - 1]
        it = lv["items"][idx]
        if slot:
            loc = m["loc_slot"].format(n=slot)
        elif "lock" in it:
            loc = m["loc_lock"].format(t=_text(it, lang))
        else:
            loc = m["loc_hide"]
    if isinstance(e, NameError):
        name = getattr(e, "name", None) or str(e)
        v = VAR_NAMES[lang].get(name, name)
        return m["name"].format(loc=loc, v=v)
    if isinstance(e, IndexError):
        return m["index"].format(loc=loc)
    if isinstance(e, ZeroDivisionError):
        return m["zero"].format(loc=loc)
    return m["other"].format(loc=loc, e=type(e).__name__)


def _bs_call(S0, K, r, sigma, T, q=0.0) -> float:
    d1 = (math.log(S0 / K) + (r - q + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731
    return S0 * math.exp(-q * T) * N(d1) - K * math.exp(-r * T) * N(d2)


def _tree(hist: list, N: int) -> Optional[List[List[float]]]:
    """_hist 依序是第 N、N−1、…、0 期；轉成 tree[i] = 第 i 期的節點價值。"""
    if len(hist) != N + 1:
        return None
    return [list(map(float, hist[N - i])) for i in range(N + 1)]


def _log(entry: dict) -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(ATTEMPTS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ── 遊戲：二元樹、蒙地卡羅各自獨立（各有輪次、成績檔、教師頁）────────

GAMES: Dict[str, dict] = {
    "binomial": {"levels": ["b2"], "file": "binpuzzle.json", "name": "二元樹選擇權定價拼圖",
                 "csv": "binomial-puzzle-scores.csv"},
    "montecarlo": {"levels": ["m1"], "file": "mcpuzzle.json", "name": "蒙地卡羅選擇權定價拼圖",
                   "csv": "montecarlo-puzzle-scores.csv"},
    # 合併版：二元樹 + 蒙地卡羅兩關，共用一份輪次、成績與提示星星
    "pricing": {"levels": ["b2", "m1"], "file": "optpricing.json", "name": "選擇權定價拼圖（二元樹＋蒙地卡羅）",
                "csv": "option-pricing-puzzle-scores.csv"},
}


def _game(game: str) -> dict:
    g = GAMES.get(game)
    if not g:
        raise HTTPException(404, "沒有這個遊戲")
    return g


def _game_level(game: str, lid: str, lang: str) -> dict:
    if lid not in _game(game)["levels"]:
        raise HTTPException(404, MSG[lang]["no_level"])
    return _level(lid, lang)


# ── 成績儲存（分輪次，格式同選擇權拼圖；每個遊戲一個檔案）──────────
#   {"rounds": [{"id", "name", "created_at"}], "current": id, "records": {id: {sid: rec}}}
#   rec = {dept, sid, name, lang, levels: {lid: {attempts, hints, solved, solved_at}},
#          created_at（= 簽到時間）, updated_at}

def _path(game: str) -> str:
    return os.path.join(DATA_DIR, GAMES[game]["file"])


def _new_round(db: dict, name: str) -> dict:
    rid = "r%d" % int(time.time() * 1000)
    while rid in db["records"]:
        rid += "x"
    r = {"id": rid, "name": name, "created_at": _now_iso()}
    db["rounds"].append(r)
    db["records"][rid] = {}
    db["current"] = rid
    return r


def _save(game: str, db: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    path = _path(game)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _load(game: str) -> dict:
    try:
        with open(_path(game), encoding="utf-8") as f:
            db = json.load(f)
    except FileNotFoundError:
        db = None
    if not (isinstance(db, dict) and isinstance(db.get("rounds"), list) and isinstance(db.get("records"), dict)):
        db = {"rounds": [], "current": None, "records": {}}
    changed = False
    if not db["rounds"]:
        _new_round(db, "第一輪")
        changed = True
    if db.get("current") not in db["records"]:
        db["current"] = db["rounds"][-1]["id"]
        changed = True
    if changed:
        _save(game, db)
    return db


def _round_info(db: dict, rid: str) -> Optional[dict]:
    return next((r for r in db["rounds"] if r["id"] == rid), None)


def _pick_round(db: dict, rid: str) -> str:
    rid = rid or db["current"]
    if rid not in db["records"]:
        raise HTTPException(409, {"code": "round_gone"})
    return rid


def _lv_state(rec: dict, lid: str) -> dict:
    return rec.setdefault("levels", {}).setdefault(
        lid, {"attempts": 0, "hints": 0, "solved": False, "solved_at": None})


def _hints_used(rec: dict, game: str) -> int:
    levels = rec.get("levels") or {}
    return sum((levels.get(lid) or {}).get("hints", 0) for lid in GAMES[game]["levels"])


def _all_solved(rec: dict, game: str) -> bool:
    levels = rec.get("levels") or {}
    return all((levels.get(lid) or {}).get("solved") for lid in GAMES[game]["levels"])


def _score(rec: dict, game: str) -> int:
    """登入（簽到）= SCORE_LOGIN 分；全部過關 = 100 − 5 × 用掉的提示星星，最低 SCORE_MIN。"""
    if _all_solved(rec, game):
        return max(SCORE_MIN, SCORE_FULL - HINT_COST * _hints_used(rec, game))
    return SCORE_LOGIN


def _public(rec: Optional[dict], game: str) -> Optional[dict]:
    if not rec:
        return None
    levels = rec.get("levels") or {}
    lids = GAMES[game]["levels"]
    used = _hints_used(rec, game)
    return {
        "dept": rec.get("dept"), "sid": rec.get("sid"), "name": rec.get("name"), "lang": rec.get("lang"),
        "levels": {lid: dict(levels.get(lid) or {"attempts": 0, "hints": 0, "solved": False, "solved_at": None})
                   for lid in lids},
        "hints_used": used, "stars_left": max(0, HINT_STARS - used),
        "score": _score(rec, game), "passed": _all_solved(rec, game),
        "solved": sum(1 for lid in lids if (levels.get(lid) or {}).get("solved")), "n_levels": len(lids),
        "attempts": sum((levels.get(lid) or {}).get("attempts", 0) for lid in lids),
        "created_at": rec.get("created_at"), "updated_at": rec.get("updated_at"),
    }


class Ident(BaseModel):
    dept: str = ""
    sid: str = ""
    name: str = ""
    round: str = ""
    lang: str = "zh"


def _player(db: dict, ident: Ident, create: bool = True):
    """驗證身分、取出（或建立）這位學生在這一輪的紀錄。呼叫前要先拿 _lock。"""
    dept, sid, name = _check_identity(ident.dept, ident.sid, ident.name)
    rid = _pick_round(db, ident.round)
    recs = db["records"][rid]
    rec = recs.get(sid)
    _check_owner(rec, name)
    if rec is None and create:
        now = _now_iso()
        rec = recs[sid] = {"dept": dept, "sid": sid, "name": name, "lang": _lang(ident.lang),
                           "levels": {}, "created_at": now, "updated_at": now}
    elif rec is not None:
        rec["dept"] = dept
        rec["lang"] = _lang(ident.lang)
    return rid, rec


# ── 頁面（兩個遊戲共用同一個頁面檔，頁面依網址判斷是哪個遊戲）──────

@router.get("/binomial-puzzle")
@router.get("/montecarlo-puzzle")
@router.get("/option-pricing-puzzle")
def puzzle_page():
    return FileResponse("static/binomial-puzzle.html")


@router.get("/teacher-binomial-puzzle")
@router.get("/teacher-montecarlo-puzzle")
@router.get("/teacher-option-pricing-puzzle")
def teacher_page():
    return FileResponse("static/teacher-binomial-puzzle.html")


# ── 學生 API ─────────────────────────────────────────────────────────

@router.get("/api/binpuzzle/{game}/round")
def current_round(game: str):
    _game(game)
    with _lock:
        db = _load(game)
    return {"round": _round_info(db, db["current"])}


@router.post("/api/binpuzzle/{game}/login")
def login(game: str, req: Ident):
    """登入 = 簽到：第一次登入就建立紀錄（created_at 是簽到時間），拿到登入分數。"""
    _game(game)
    with _lock:
        db = _load(game)
        rid, rec = _player(db, req)
        _save(game, db)
        return {"sid": rec["sid"], "record": _public(rec, game), "round": _round_info(db, rid)}


@router.get("/api/binpuzzle/{game}/levels")
def list_levels(game: str, lang: str = "zh"):
    lang = _lang(lang)
    return [{"id": k, "part": _tx(LEVELS[k], "part", lang), "title": _tx(LEVELS[k], "title", lang),
             "kind": LEVELS[k]["kind"]} for k in _game(game)["levels"]]


@router.get("/api/binpuzzle/{game}/level/{lid}")
def get_level(game: str, lid: str, lang: str = "zh"):
    lang = _lang(lang)
    lv = _game_level(game, lid, lang)
    pool = [{"id": b["id"], "text": _text(b, lang), "code": b["code"], "focus": b.get("focus")}
            for b in lv["blocks"]]
    random.shuffle(pool)
    items = []
    for it in lv["items"]:
        if "slot" in it:
            items.append({"slot": it["slot"]})
        elif "lock" in it:
            items.append({"lock": it["lock"], "text": _text(it, lang), "ind": it["ind"]})
    t0 = lv["tests"][0]
    return {"id": lid, "part": _tx(lv, "part", lang), "title": _tx(lv, "title", lang), "kind": lv["kind"],
            "intro": _tx(lv, "intro", lang), "params_text": lv["params_en"] if lang == "en" else lv["params_zh"],
            "params": t0, "items": items, "pool": pool,
            "hint_stars": HINT_STARS, "hint_cost": HINT_COST,
            "score_login": SCORE_LOGIN, "score_full": SCORE_FULL, "score_min": SCORE_MIN}


class CheckReq(Ident):
    level: str
    slots: List[str]


def _validate(lv: dict, slots: List[str], lang: str) -> None:
    ids = {b["id"] for b in lv["blocks"]}
    if len(slots) != _n_slots(lv) or any(not s for s in slots):
        raise HTTPException(400, MSG[lang]["empty"])
    if any(s not in ids for s in slots) or len(set(slots)) != len(slots):
        raise HTTPException(400, MSG[lang]["bad_blocks"])


@router.post("/api/binpuzzle/{game}/check")
def check(game: str, req: CheckReq):
    lang = _lang(req.lang)
    lv = _game_level(game, req.level, lang)
    _validate(lv, req.slots, lang)
    with _lock:  # 先確認身分，免得算完才發現登入失效
        _player(_load(game), req, create=False)
    ref_ids = _correct_ids(lv)
    tests, all_ok, error = [], True, None
    for i, params in enumerate(lv["tests"]):
        mine = _run(lv, req.slots, params, lang)
        ref = _run(lv, ref_ids, params, lang)
        ok = "price" in mine and abs(mine["price"] - ref["price"]) < 1e-9 * max(1, ref["price"])
        all_ok &= ok
        if "error" in mine and error is None:
            error = mine["error"]
        tests.append({"yours": mine.get("price"), "correct": ref["price"], "ok": ok})
        if i == 0:
            first_mine, first_ref = mine, ref

    # 兩個錯誤互相抵銷時（例：p 寫成 1−p，倒推又把 p 配到 V[j]），價格會剛好對。
    bad_used = any(not b["ok"] for b in lv["blocks"] if b["id"] in req.slots)
    if all_ok and bad_used:
        all_ok = False
        error = MSG[lang]["cancel"]

    p0 = lv["tests"][0]
    out = {"ok": all_ok, "error": error, "tests": tests,
           "bs": _bs_call(p0["S0"], p0["K"], p0["r"], p0["sigma"], p0["T"])}
    if lv["kind"] == "binomial":
        N = p0["N"]
        dt = p0["T"] / N
        u = math.exp(p0["sigma"] * math.sqrt(dt))
        out["S"] = [[p0["S0"] * u**j * (1 / u)**(i - j) for j in range(i + 1)] for i in range(N + 1)]
        out["tree_yours"] = _tree(first_mine.get("hist", []), N) if "price" in first_mine else None
        out["tree_correct"] = _tree(first_ref["hist"], N)
        if all_ok:
            big = dict(p0, N=500)
            out["big_n"] = {"N": 500, "price": _run(lv, ref_ids, big)["price"]}
    else:
        out["ST_yours"] = first_mine.get("ST", [])[:2000] if "price" in first_mine else []

    with _lock:
        db = _load(game)
        rid, rec = _player(db, req)
        st = _lv_state(rec, req.level)
        if not st["solved"]:
            st["attempts"] += 1
            if all_ok:
                st["solved"], st["solved_at"] = True, _now_iso()
        rec["updated_at"] = _now_iso()
        _save(game, db)
        out["record"] = _public(rec, game)

    _log({"t": _now_iso(), "game": game, "round": rid, "sid": rec["sid"], "lang": lang,
          "level": req.level, "slots": req.slots, "ok": all_ok, "error": error})
    return out


@router.post("/api/binpuzzle/{game}/hint")
def hint(game: str, req: CheckReq):
    """回傳第一個用錯片段的提示；沒有用錯片段就給順序提示。
    還沒過關的關卡每看一次用掉一顆星；星星用完就不給。"""
    lang = _lang(req.lang)
    lv = _game_level(game, req.level, lang)
    by_id = {b["id"]: b for b in lv["blocks"]}
    out = None
    for k, bid in enumerate(req.slots):
        b = by_id.get(bid)
        if b and not b["ok"]:
            out = {"slot": k + 1, "hint": _tx(b, "hint", lang)}
            break
    if out is None:
        if len(req.slots) < _n_slots(lv) or any(not s for s in req.slots):
            out = {"slot": None, "hint": MSG[lang]["fill_first"]}
        else:
            out = {"slot": None, "hint": MSG[lang]["order"]}
    with _lock:
        db = _load(game)
        _, rec = _player(db, req)
        st = _lv_state(rec, req.level)
        if not st["solved"]:
            if _hints_used(rec, game) >= HINT_STARS:
                raise HTTPException(409, {"code": "no_stars"})
            st["hints"] += 1
            rec["updated_at"] = _now_iso()
            _save(game, db)
        out["record"] = _public(rec, game)
    return out


# ── 教師 API ─────────────────────────────────────────────────────────

def _rounds_out(db: dict) -> dict:
    return {"current": db["current"],
            "rounds": [dict(r, count=len(db["records"].get(r["id"]) or {})) for r in db["rounds"]]}


@router.get("/api/binpuzzle/{game}/rounds")
def list_rounds(game: str, token: str = ""):
    _require_admin(token)
    _game(game)
    with _lock:
        return _rounds_out(_load(game))


class RoundReq(BaseModel):
    token: str
    name: str = ""
    id: str = ""


@router.post("/api/binpuzzle/{game}/rounds")
def create_round(game: str, req: RoundReq):
    """開新的一輪並設為目前開放的輪次。"""
    _require_admin(req.token)
    _game(game)
    name = (req.name or "").strip()[:40]
    with _lock:
        db = _load(game)
        _new_round(db, name or f"第 {len(db['rounds']) + 1} 輪")
        _save(game, db)
        return _rounds_out(db)


@router.post("/api/binpuzzle/{game}/rounds/current")
def set_current_round(game: str, req: RoundReq):
    _require_admin(req.token)
    _game(game)
    with _lock:
        db = _load(game)
        if req.id not in db["records"]:
            raise HTTPException(404, "找不到這一輪")
        db["current"] = req.id
        _save(game, db)
        return _rounds_out(db)


def _round_records(db: dict, rid: str) -> List[dict]:
    rid = rid or db["current"]
    if rid not in db["records"]:
        raise HTTPException(404, "找不到這一輪")
    return sorted(db["records"][rid].values(), key=lambda r: (r.get("dept", ""), r.get("sid", "")))


@router.get("/api/binpuzzle/{game}/records")
def records(game: str, token: str = "", round: str = ""):
    _require_admin(token)
    g = _game(game)
    with _lock:
        recs = _round_records(_load(game), round)
    return {"game": g["name"], "records": [_public(r, game) for r in recs],
            "levels": [{"id": k, "title": f"{LEVELS[k]['part']} {LEVELS[k]['title']}"} for k in g["levels"]],
            "hint_stars": HINT_STARS, "hint_cost": HINT_COST,
            "score_login": SCORE_LOGIN, "score_min": SCORE_MIN, "score_full": SCORE_FULL}


@router.get("/api/binpuzzle/{game}/export.csv")
def export_csv(game: str, token: str = "", round: str = ""):
    _require_admin(token)
    g = _game(game)
    with _lock:
        db = _load(game)
        recs = _round_records(db, round)
        rname = (_round_info(db, round or db["current"]) or {}).get("name", "")
    head = ["遊戲", "輪次", "系級", "學號", "姓名", "語言", "簽到時間", "分數", "過關", "用掉提示星星", "剩餘提示星星"]
    multi = len(g["levels"]) > 1
    for lid in g["levels"]:
        t = f"{LEVELS[lid]['title']} " if multi else ""
        head += [f"{t}檢查次數", f"{t}提示次數", f"{t}過關時間"]
    head += ["最後更新"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    for r in recs:
        p = _public(r, game)
        row = [g["name"], rname, p["dept"], p["sid"], p["name"], p["lang"], p["created_at"], p["score"],
               "是" if p["passed"] else "否", p["hints_used"], p["stars_left"]]
        for lid in g["levels"]:
            s = p["levels"][lid]
            row += [s["attempts"], s["hints"], s.get("solved_at") or ""]
        row += [p["updated_at"]]
        w.writerow(row)
    data = "\ufeff" + buf.getvalue()  # BOM 讓 Excel 正確顯示中文
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{g["csv"]}"'})
