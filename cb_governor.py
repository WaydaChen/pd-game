"""
央行總裁一年任期 Part II — 登記與成績儲存

和 Part I（bank_ceo.py）同一套流程：學生在 /central-bank 登記系級、學號、姓名後開始；
結算時寫下問題、按「送出成績」。
  - data/cbgov.json：以學號為鍵，保留最高分那一次（同分取較新）與最近一次。
  - data/cbgov-attempts.jsonl：每一次送出都留下完整紀錄（含學生寫的問題）。
  - data/cbgov-logins.jsonl：每一次登入都記一筆，當作點名紀錄。
教師頁 /teacher-central-bank；成績與 CSV 不需密碼即可讀取（與 Part I 相同）。
"""

import json
import os
import threading
from typing import Dict, List

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from bank_ceo import _add_name, _clip, _csv_response, _load_jsonl, _now_iso
from options_puzzle import DATA_DIR, _check_identity, _mask, _name_key

router = APIRouter()

RECORDS_PATH = os.path.join(DATA_DIR, "cbgov.json")
ATTEMPTS_PATH = os.path.join(DATA_DIR, "cbgov-attempts.jsonl")
LOGINS_PATH = os.path.join(DATA_DIR, "cbgov-logins.jsonl")

ENDINGS = {
    "F": "擠兌蔓延成金融危機", "M": "道德風險製造機", "X": "熱錢灌出泡沫",
    "I": "通膨失控", "R": "打贏通膨，但經濟衰退", "P": "說話不算話",
    "G": "軟著陸", "S": "勉強過關",
}
PARTS = ("macro", "fin", "cred", "con")   # 物價與景氣 40、金融穩定 20、公信力 20、觀念題 20

_lock = threading.Lock()


def _load() -> Dict[str, dict]:
    try:
        with open(RECORDS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save(records: Dict[str, dict]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = RECORDS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    os.replace(tmp, RECORDS_PATH)


def _public(rec):
    if not rec:
        return None
    return {k: rec.get(k) for k in ("dept", "sid", "name", "names", "plays", "best", "last",
                                    "logins", "first_login", "last_login",
                                    "first_submit", "created_at", "updated_at")}


# ── 頁面 ─────────────────────────────────────────────────────────────

@router.get("/central-bank")
def game_page():
    return FileResponse("static/central-bank.html")


@router.get("/teacher-central-bank")
def teacher_page():
    return FileResponse("static/teacher-central-bank.html")


# ── 學生 API ─────────────────────────────────────────────────────────

class LoginReq(BaseModel):
    dept: str
    sid: str
    name: str
    confirm: bool = False


@router.post("/api/cbgov/login")
def login(req: LoginReq):
    dept, sid, name = _check_identity(req.dept, req.sid, req.name)
    now = _now_iso()
    with _lock:
        records = _load()
        rec = records.get(sid)
        mismatch = bool(rec) and _name_key(rec.get("name")) != _name_key(name)
        if mismatch and not req.confirm:
            return {"sid": sid, "record": _public(rec), "name_hint": _mask(rec.get("name"))}
        new = dict(rec or {"created_at": now, "plays": 0})
        _add_name(new, name)
        new.update({"dept": dept, "sid": sid, "name": name,
                    "logins": (new.get("logins") or 0) + 1,
                    "first_login": new.get("first_login") or now, "last_login": now})
        records[sid] = new
        _save(records)
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOGINS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now, "sid": sid, "dept": dept, "name": name},
                               ensure_ascii=False) + "\n")
    return {"sid": sid, "record": _public(new), "name_hint": None}


class SubmitReq(BaseModel):
    dept: str
    sid: str
    name: str
    score: int
    end_key: str
    parts: Dict[str, int] = {}      # {"macro":32, "fin":20, "cred":15, "con":18}
    rates: List[float] = []         # 四次理監事會後的政策利率（%）
    pi_end: float = 0               # 期末預測通膨率（%）
    wrong: int = 0
    wrong_log: Dict[str, int] = {}
    notes: List[str] = []
    question: str


@router.post("/api/cbgov/submit")
def submit(req: SubmitReq):
    dept, sid, name = _check_identity(req.dept, req.sid, req.name)
    end_key = (req.end_key or "").strip().upper()
    if end_key not in ENDINGS:
        raise HTTPException(400, "結局代號錯誤")
    question = _clip(req.question, 2000)
    if len(question) < 15:
        raise HTTPException(400, "問題至少要寫 15 個字")
    now = _now_iso()
    run = {
        "ts": now,
        "score": max(0, min(100, int(req.score))),
        "end_key": end_key,
        "end": ENDINGS[end_key],
        "parts": {k: max(0, min(40, int(req.parts.get(k, 0)))) for k in PARTS},
        "rates": [round(max(-5.0, min(20.0, float(r))), 3) for r in req.rates[:4]],
        "pi_end": round(max(-20.0, min(30.0, float(req.pi_end))), 2),
        "wrong": max(0, min(200, int(req.wrong))),
        "wrong_log": {_clip(k, 30): max(0, min(200, int(v)))
                      for k, v in list(req.wrong_log.items())[:20]},
        "notes": [_clip(n, 200) for n in req.notes[:30]],
        "question": question,
    }
    with _lock:
        records = _load()
        rec = records.get(sid)
        new = dict(rec or {"created_at": now, "plays": 0})
        _add_name(new, name)
        new.update({"dept": dept, "sid": sid, "name": name, "updated_at": now,
                    "first_submit": new.get("first_submit") or now,
                    "plays": (new.get("plays") or 0) + 1, "last": run})
        if not new.get("best") or run["score"] >= new["best"]["score"]:
            new["best"] = run
        records[sid] = new
        _save(records)
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(ATTEMPTS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({"sid": sid, "dept": dept, "name": name, **run},
                               ensure_ascii=False) + "\n")
    return {"ok": True, "record": _public(new)}


# ── 教師 API ─────────────────────────────────────────────────────────

@router.get("/api/cbgov/records")
def records():
    with _lock:
        recs = sorted(_load().values(), key=lambda r: (r.get("dept", ""), r.get("sid", "")))
    return {"records": [_public(r) for r in recs]}


RUN_HEAD = ["分數", "結局", "物價與景氣(40)", "金融穩定(20)", "公信力(20)", "觀念題(20)",
            "四季政策利率", "期末預測通膨", "觀念題答錯", "答錯明細", "學生的問題", "決策紀錄"]


def _run_cols(run: dict) -> list:
    p = run.get("parts") or {}
    wl = "、".join(f"{k}×{v}" for k, v in (run.get("wrong_log") or {}).items())
    return ([run.get("score"), f'{run.get("end_key")} {run.get("end")}' if run.get("end_key") else ""]
            + [p.get(k, "") for k in PARTS]
            + [" → ".join(f"{r:g}%" for r in (run.get("rates") or [])),
               run.get("pi_end", ""), run.get("wrong"), wl, run.get("question"),
               " / ".join(run.get("notes") or [])])


@router.get("/api/cbgov/export.csv")
def export_csv():
    """每位學生一列：最高分那一次的完整內容。"""
    with _lock:
        recs = sorted(_load().values(), key=lambda r: (r.get("dept", ""), r.get("sid", "")))
    rows = [["系級", "學號", "姓名", "曾用姓名", "登入次數", "第一次登入", "最後登入",
             "送出次數", "第一次送出", "最後送出"] + RUN_HEAD]
    for r in recs:
        others = [n for n in (r.get("names") or []) if n != r.get("name")]
        rows.append([r.get("dept"), r.get("sid"), r.get("name"), "、".join(others),
                     r.get("logins") or 0, r.get("first_login"), r.get("last_login"),
                     r.get("plays") or 0, r.get("first_submit") or "",
                     r.get("updated_at") if r.get("plays") else ""] + _run_cols(r.get("best") or {}))
    return _csv_response(rows, "central-bank-scores.csv")


@router.get("/api/cbgov/attempts.csv")
def export_attempts():
    """每次送出一列（含每一次寫的問題）。"""
    with _lock:
        atts = _load_jsonl(ATTEMPTS_PATH)
    rows = [["送出時間", "系級", "學號", "姓名"] + RUN_HEAD]
    for a in atts:
        rows.append([a.get("ts"), a.get("dept"), a.get("sid"), a.get("name")] + _run_cols(a))
    return _csv_response(rows, "central-bank-attempts.csv")


@router.get("/api/cbgov/attendance.csv")
def export_attendance():
    """點名紀錄：每位學生每天一列（台灣時間）。"""
    with _lock:
        logs = _load_jsonl(LOGINS_PATH)
        recs = _load()
    days: Dict[tuple, dict] = {}
    for g in logs:
        ts = g.get("ts") or ""
        key = (ts[:10], g.get("sid"))
        d = days.setdefault(key, {"first": ts, "last": ts, "n": 0,
                                  "dept": g.get("dept"), "name": g.get("name")})
        d["first"], d["last"], d["n"] = min(d["first"], ts), max(d["last"], ts), d["n"] + 1
        d["dept"], d["name"] = g.get("dept"), g.get("name")
    rows: List[list] = [["日期", "系級", "學號", "姓名", "第一次登入", "最後登入", "當天登入次數", "目前最高分"]]
    for (day, sid), d in sorted(days.items(), key=lambda kv: (kv[0][0], kv[1]["dept"] or "", kv[0][1] or "")):
        best = (recs.get(sid) or {}).get("best") or {}
        rows.append([day, d["dept"], sid, d["name"], d["first"][11:19], d["last"][11:19], d["n"],
                     best.get("score", "")])
    return _csv_response(rows, "central-bank-attendance.csv")
