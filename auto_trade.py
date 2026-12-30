"""
국내·미국 주식 추세추종 자동매매 (토스증권 Open API)

  python auto_trade.py check --user=8 [--market=KR]  # 조회만 (DB 변경 X, 주문 X)
  python auto_trade.py sync --user=8    # 캔들 DB 갱신
  python worker.py                      # 자동매매 실행

.env : aes_256_key
"""

import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv
from sqlalchemy import text

from db import engine
from func import rate_limit_usd

load_dotenv()

BASE_URL = "https://openapi.tossinvest.com"
KST = timezone(timedelta(hours=9))

# 시장별로 다른 값
MARKETS = {
    "US": {"currency": "USD", "kous": ("US", "USD"), "bench": "SPY", "min_volume": 10 ** 7, "digits": 2},
    "KR": {"currency": "KRW", "kous": ("KR", "KRW"), "bench": "069500", "min_volume": 10 ** 10, "digits": 0},
}

CONFIG = {
    "market": "US",                   # 지금 처리 중인 시장
    "user_id": None,                  # 로그인한 사용자 (set_user 로 지정)
    "max_capital_usd": None,          # 봇이 운용할 최대 금액
    "max_positions": 0,
    "atr_mult": 0,
    "score_threshold": 0,
    "risk_per_trade": 0,           # 1회 허용 손실: 총자산의 10%
    "max_single_position_pct": 0,  # 종목당 최대 비중: 5%
    "min_trading_amount": 0,   # 랭킹 거래대금 하한 (API 응답 통화 기준)
    "n_day": 260,
    "intraday_stop": True,            # 장중 현재가가 손절가 아래면 즉시 매도
    "poll_seconds": 30,
}

LIVE = False          # --live 또는 auto_trade.LIVE = True
_token = None
_account_seq = None
_dry_done = set()     # 모의 실행에서 같은 작업 반복 방지
_keys = None          # 사용자별 (api_key, secret_key). 없으면 .env 사용
_sessions = {}
_synced = {}          # 시장별 캔들 동기화를 마친 기준일 (전 사용자 공통)

DEFAULTS = dict(CONFIG)

CANDLE_COLS = ["거래일시", "시가", "고가", "저가", "종가", "거래량", "통화", "종목코드"]


def log(msg):
    print(f"[{datetime.now(KST):%m-%d %H:%M:%S}] {msg}", flush=True)

# 
def set_user(user_id, api_key=None, secret_key=None, config=None):
    global _token, _account_seq, _dry_done, _keys
    uid = int(user_id)

    if CONFIG["user_id"] is not None:  # 이전 사용자 상태 저장
        _sessions[CONFIG["user_id"]] = (_token, _account_seq, _dry_done, _keys)
    
    token, account_seq, done, old_keys = _sessions.get(uid, (None, None, set(), None))
    _keys = (api_key, secret_key) if api_key and secret_key else None

    if old_keys != _keys:  # API 키가 바뀌면 다시 인증
        token = account_seq = None

    _token, _account_seq, _dry_done = token, account_seq, done
    
    CONFIG.clear()
    CONFIG.update(DEFAULTS)
    CONFIG.update(config or {})
    CONFIG["user_id"] = uid


def mkt():
    return MARKETS[CONFIG["market"]]


def current_user():
    if CONFIG["user_id"] is None:
        raise RuntimeError("로그인 사용자가 없습니다. set_user(user_id) 를 먼저 호출하세요.")
    return CONFIG["user_id"]


# ───────────────────────── API ─────────────────────────
def make_access_token():
    key, secret = _keys or (os.getenv("api_key"), os.getenv("secret_key"))
    res = requests.post(
        f"{BASE_URL}/oauth2/token",
        data={"grant_type": "client_credentials",
              "client_id": key,
              "client_secret": secret},
        timeout=10,
    )
    res.raise_for_status()
    return res.json()["access_token"]


def api(method, path, account=False, **kwargs):
    global _token
    for attempt in range(5):
        if _token is None:
            _token = make_access_token()
        headers = {"Authorization": f"Bearer {_token}"}
        if account:
            headers["X-Tossinvest-Account"] = str(get_account_seq())
        res = requests.request(method, BASE_URL + path, headers=headers, timeout=10, **kwargs)
        if res.status_code == 401:
            _token = None
        elif res.status_code == 429:
            time.sleep(float(res.headers.get("Retry-After", 2 ** attempt)))
        elif not res.ok:
            raise RuntimeError(f"{method} {path} -> {res.status_code} {res.text[:300]}")
        else:
            return res.json()["result"]
    raise RuntimeError(f"{method} {path} 재시도 초과")


def get_account_seq():
    global _account_seq
    if _account_seq is None:
        _account_seq = (None if _keys else os.getenv("ACCOUNT_SEQ")) or next(
            a["accountSeq"] for a in api("GET", "/api/v1/accounts")
            if a["accountType"] == "BROKERAGE")
    return _account_seq


def get_prices(symbols):
    if not symbols:
        return {}
    res = api("GET", "/api/v1/prices", params={"symbols": ",".join(symbols)})
    return {r["symbol"]: float(r["lastPrice"]) for r in res}


def find_stock_name(symbol):
    return api("GET", "/api/v1/stocks", params={"symbols": symbol})[0]["name"]


def market_info():
    """(직전 마감 거래일, 현재/당일 거래일, 정규장 시작, 정규장 종료)"""
    kr = CONFIG["market"] == "KR"
    cal = api("GET", f"/api/v1/market-calendar/{CONFIG['market']}")
    today = cal["today"]
    session = (today["integrated"] or {}).get("regularMarket") if kr else today["regularMarket"]
    today_date = pd.Timestamp(today["date"]).date()
    prev_date = pd.Timestamp(cal["previousBusinessDay"]["date"]).date()
    if not session:
        return prev_date, today_date, None, None
    start = datetime.fromisoformat(session["startTime"])
    end = datetime.fromisoformat(session["endTime"])
    now = datetime.now(KST)
    closed = now > end
    if kr:  # 애프터마켓(20시)까지 일봉이 바뀔 수 있음
        closed = closed and (now.date() > today_date or now.hour >= 20)
    last_closed = today_date if closed else prev_date
    return last_closed, today_date, start, end


# ─────────────────────── 데이터 동기화 ───────────────────────
def return_top_symbol(period="1d"):
    res = api("GET", "/api/v1/rankings", params={
        "type": "MARKET_TRADING_AMOUNT", "marketCountry": CONFIG["market"],
        "duration": period, "excludeInvestmentCaution": "false", "count": 100})
    return [r["symbol"] for r in res["rankings"]
            if float(r["tradingAmount"]) > CONFIG["min_trading_amount"]]


def return_candle_info(symbol, last_closed, n_day):
    """last_closed 까지의 마감된 일봉 n_day개 (진행 중인 봉 제외)"""
    rows, before = {}, None
    while len(rows) < n_day:
        params = {"symbol": symbol, "interval": "1d", "count": 200, "adjusted": "true"}
        if before:
            params["before"] = before
        res = api("GET", "/api/v1/candles", params=params)
        for c in res["candles"]:
            day = pd.Timestamp(c["timestamp"][:10])
            if day.date() <= last_closed:
                rows[day] = [day.to_pydatetime(), float(c["openPrice"]), float(c["highPrice"]),
                             float(c["lowPrice"]), float(c["closePrice"]), float(c["volume"]),
                             c["currency"], symbol]
        nxt = res.get("nextBefore")
        if not res["candles"] or not nxt or nxt == before:
            break
        before = nxt
        time.sleep(0.07)
    data = [rows[d] for d in sorted(rows, reverse=True)[:n_day]]
    return pd.DataFrame(data[::-1], columns=CANDLE_COLS)


def get_holdings(include_off=False):
    """버튼이 켜진(auto_trade_on=1) 현재 시장 종목. include_off=True 는 체결 기록용."""
    query = f"SELECT * FROM current_prescription WHERE 유저ID = :u AND KOUS IN {mkt()['kous']}"
    if not include_off:
        query += " AND auto_trade_on = 1 AND 손절가 IS NOT NULL"
    with engine.begin() as conn:
        rows = conn.execute(text(query), {"u": current_user()}).mappings().fetchall()
    return {r["종목코드"]: dict(r) for r in rows}


def init_new_targets(last_closed):
    """방금 켠 종목(손절가 NULL)은 현재가 기준으로 손절가를 새로 설정"""
    with engine.begin() as conn:
        symbols = conn.execute(text(
            "SELECT 종목코드 FROM current_prescription WHERE 유저ID = :u "
            f"AND auto_trade_on = 1 AND 손절가 IS NULL AND KOUS IN {mkt()['kous']}"),
            {"u": current_user()}).scalars().all()
    prices = get_prices(symbols)
    for s in symbols:
        df = return_candle_info(s, last_closed, 15)
        if len(df) < 15 or s not in prices:
            log(f"⚠ {s} 일봉이 부족해 자동매매를 시작하지 못했습니다")
            continue
        prev = df["종가"].shift(1)
        tr = pd.concat([df["고가"] - df["저가"], (df["고가"] - prev).abs(),
                        (df["저가"] - prev).abs()], axis=1).max(axis=1)
        stop = round(prices[s] - float(tr.tail(14).mean()) * CONFIG["atr_mult"], mkt()["digits"])
        with engine.begin() as conn:
            conn.execute(text("UPDATE current_prescription SET 손절가 = :st, 진입후최고가 = :p "
                              "WHERE 유저ID = :u AND 종목코드 = :s"),
                         {"st": stop, "p": prices[s], "u": current_user(), "s": s})
        log(f"{s} 자동매매 시작: 손절가 {stop}")


def sync_candles(preview=False):
    """
    stock_candle_info 를 (전일 거래대금 상위 + SPY + 보유종목)에 맞춥니다.
      DB에 없음 -> 추가 / 날짜가 뒤처짐 -> 다시 받아 교체(액면분할 반영) / 대상 아님 -> 삭제
    보유 종목(current_prescription)은 여기서 삭제하지 않습니다.
    """
    last_closed = market_info()[0]
    top = return_top_symbol("1d")
    if len(top) < 5:
        raise RuntimeError(f"랭킹 결과가 {len(top)}개뿐이라 동기화를 중단합니다 (삭제 방지)")
    with engine.begin() as conn:  # 다른 사용자의 보유 종목도 삭제하면 안 되므로 전체 조회
        held = set(conn.execute(text(
            "SELECT DISTINCT 종목코드 FROM current_prescription "
            f"WHERE auto_trade_on = 1 AND KOUS IN {mkt()['kous']}")).scalars())
    targets = set(top) | held | {mkt()["bench"]}

    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT 종목코드, MAX(거래일시) AS d, COUNT(*) AS n FROM stock_candle_info WHERE 통화 = :c GROUP BY 종목코드"
        ), {"c": mkt()["currency"]}).fetchall()
    in_db = {r[0]: (pd.Timestamp(str(r[1])[:10]).date(), r[2]) for r in rows}

    add = sorted(targets - set(in_db))
    update = sorted(s for s in targets & set(in_db) if in_db[s][0] < last_closed)
    delete = sorted(set(in_db) - targets)
    log(f"기준일 {last_closed} | 추가 {len(add)} / 갱신 {len(update)} / 삭제 {len(delete)}")
    if preview:
        print(" 추가:", add, "\n 갱신:", update, "\n 삭제:", delete)
        return

    delete_q = text("DELETE FROM stock_candle_info WHERE 종목코드 = :s")
    insert_q = text(f"INSERT INTO stock_candle_info ({', '.join(CANDLE_COLS)}) "
                    f"VALUES ({', '.join(':' + c for c in CANDLE_COLS)})")
    for symbol in add + update:
        try:
            df = return_candle_info(symbol, last_closed, CONFIG["n_day"])
        except Exception as e:  # 한 종목 실패 시 기존 데이터 유지
            log(f"{symbol} 캔들 조회 실패: {e}")
            continue
        # 상장 기간이 짧은 종목은 제외 (보유 종목은 예외)
        if df.empty or (len(df) < CONFIG["n_day"] and symbol not in held):
            continue
        with engine.begin() as conn:
            conn.execute(delete_q, {"s": symbol})
            conn.execute(insert_q, [{**r, "거래일시": r["거래일시"].to_pydatetime()}
                                    for r in df.to_dict("records")])
    with engine.begin() as conn:
        for symbol in delete:
            conn.execute(delete_q, {"s": symbol})
    log("캔들 동기화 완료")


def pending_symbols():
    """두 시장 상태 파일의 체결 대기 종목"""
    found = set()
    for market in MARKETS:
        p = _state_path(market)
        if p.exists():
            found |= set(json.loads(p.read_text(encoding="utf-8"))["pending"])
    return found


def sync_holdings(state):
    """토스의 실제 보유 종목(KR, US)에 current_prescription을 맞춤"""
    uid, today = current_user(), datetime.now(KST).date()
    items = api("GET", "/api/v1/holdings", account=True)["items"]
    real = {i["symbol"]: i for i in items if i["marketCountry"] in ("KR", "US")}

    with engine.begin() as conn:
        db = set(conn.execute(text(
            "SELECT 종목코드 FROM current_prescription WHERE 유저ID=:u"),
            {"u": uid}).scalars())

        for s in (set(real) | db) - set(state["pending"]) - pending_symbols():  # 체결 대기 종목은 제외
            key = {"u": uid, "s": s}
            if s not in real:  # 전부 매도
                conn.execute(text("DELETE FROM current_prescription "
                                  "WHERE 유저ID=:u AND 종목코드=:s"), key)
                continue
            i = real[s]
            q = float(i["quantity"])
            p = float(i["averagePurchasePrice"])
            v = {**key, "q": q, "p": p, "d": today, "name": i["name"],
                 "kous": i["marketCountry"],
                 "real": (float(i["marketValue"]["purchaseAmount"])
                          + float(i["cost"]["commission"])) / q}
            if s in db:
                conn.execute(text("""
                    UPDATE current_prescription
                    SET 현재보유수량=:q, 평균매수가=:p, 실제매수가=:real, 최종갱신일시=:d
                    WHERE 유저ID=:u AND 종목코드=:s"""), v)
            else:  # 새로 매수: 자동매매는 꺼둠
                conn.execute(text("""
                    INSERT INTO current_prescription
                    (유저ID, 종목코드, 종목명, 최초매수일, KOUS, 평균매수가, 실제매수가,
                     현재보유수량, 진입후최고가, 최종갱신일시, auto_trade_on)
                    VALUES (:u, :s, :name, :d, :kous, :p, :real, :q, :p, :d, 0)"""), v)
                
def sync_history(state, last_closed):
    """장 마감 기준일이 바뀔 때마다 매도 내역과 최초매수일을 갱신"""
    if state.get("history_day") == str(last_closed):
        return

    from func import return_all_order_record, return_trade_df

    uid = current_user()
    orders = return_all_order_record(_token)  # 봇이 쓰는 토큰을 그대로 사용
    log(f"주문 조회 {len(orders)}건")
    df = return_trade_df(orders, _token, uid) if not orders.empty else None
    if df is None or df.empty:
        return

    opened = df[df["매도일"] == "-"]          # 보유 중인 종목
    closed = df[df["매도일"] != "-"].copy()   # 매도 건 (분할매도 포함)
    for col in ("매수일", "매도일"):
        closed[col] = closed[col].map(lambda x: x.date())

    with engine.begin() as conn:  # 실패하면 전부 취소
        for symbol, bought in zip(opened["종목코드"], opened["매수일"]):
            conn.execute(text("UPDATE current_prescription SET 최초매수일=:d "
                              "WHERE 유저ID=:u AND 종목코드=:s"),
                         {"d": bought.date(), "u": uid, "s": symbol})

        if not closed.empty:
            cols = ", ".join(closed.columns)
            params = ", ".join(f":{c}" for c in closed.columns)
            conn.execute(text("DELETE FROM prescription_history WHERE 유저ID=:u"), {"u": uid})
            conn.execute(text(f"INSERT INTO prescription_history ({cols}) VALUES ({params})"),
                         closed.to_dict(orient="records"))

    log(f"내역 {len(closed)}건 저장, 보유 {len(opened)}종목 최초매수일 확인")
    state["history_day"] = str(last_closed)
    save_state(state)


# ─────────────────────── 지표 / 신호 ───────────────────────
def trend_following_feature(candle_df):
    df = candle_df.sort_values(["종목코드", "거래일시"]).reset_index(drop=True)
    g = df.groupby("종목코드")

    for n in (20, 60, 120):
        df[f"ma{n}"] = g["종가"].transform(lambda x: x.rolling(n).mean())
    df["ma_alignment"] = ((df.ma20 > df.ma60) & (df.ma60 > df.ma120)).astype(int)

    df["highest20"] = g["고가"].transform(lambda x: x.rolling(20).max().shift(1))
    df["highest252"] = g["고가"].transform(lambda x: x.rolling(252).max().shift(1))
    df["volume_ma20"] = g["거래량"].transform(lambda x: x.rolling(20).mean().shift(1))
    df["volume_ratio"] = df["거래량"] / df["volume_ma20"]

    for n in (20, 60, 120):
        df[f"roc{n}"] = g["종가"].pct_change(n, fill_method=None)
    df["absolute_momentum20"] = (df.roc20 > 0).astype(int)
    df["absolute_momentum60"] = (df.roc60 > 0).astype(int)
    df["near_high_ratio"] = df["종가"] / df["highest252"]
    df["new_high"] = (df["고가"] >= df["highest252"]).astype(int)

    df["prev_close"] = g["종가"].shift(1)
    df["tr"] = pd.concat([df["고가"] - df["저가"],
                          (df["고가"] - df.prev_close).abs(),
                          (df["저가"] - df.prev_close).abs()], axis=1).max(axis=1)
    df["atr14"] = df.groupby("종목코드")["tr"].transform(lambda x: x.rolling(14).mean())
    df["atr_ratio"] = df["atr14"] / df["종가"]
    df["drawdown"] = df["near_high_ratio"] - 1

    delta = g["종가"].diff()
    ewm = lambda x: x.ewm(alpha=1 / 14, adjust=False).mean()
    gain = delta.clip(lower=0).groupby(df["종목코드"]).transform(ewm)
    loss = (-delta.clip(upper=0)).groupby(df["종목코드"]).transform(ewm)
    df["rsi14"] = 100 - 100 / (1 + gain / loss)
    df["disparity20"] = df["종가"] / df["ma20"] * 100
    df["is_continuous_down_3d"] = (
        (df["종가"] < df.prev_close) & (df.prev_close < g["종가"].shift(2))).astype(int)

    for col in ["roc20", "roc60", "roc120", "absolute_momentum20", "absolute_momentum60",
                "near_high_ratio", "volume_ratio", "atr_ratio", "drawdown"]:
        df[col + "_rank"] = df.groupby("거래일시")[col].rank(pct=True)
    df["atr_ratio_rank"] = 1 - df["atr_ratio_rank"]
    df["rsi_score"] = (1 - (df.rsi14.fillna(62) - 62).abs() / 62).clip(0, 1)

    momentum = (0.10 * df.roc20_rank + 0.20 * df.roc60_rank + 0.30 * df.roc120_rank
                + 0.15 * df.absolute_momentum20_rank + 0.15 * df.absolute_momentum60_rank
                + 0.10 * df.near_high_ratio_rank)
    quality = (0.35 * df.volume_ratio_rank + 0.30 * df.atr_ratio_rank
               + 0.20 * df.drawdown_rank + 0.15 * df.rsi_score)
    df["daily_score"] = (0.70 * momentum + 0.30 * quality) * 100 + df.ma_alignment * 10

    return df[df["거래일시"] == df["거래일시"].max()].reset_index(drop=True)


def load_signals():
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT * FROM stock_candle_info WHERE 통화 = :c"),
                            {"c": mkt()["currency"]}).mappings().fetchall()
    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError("캔들 DB가 비어 있습니다. 먼저 sync 를 실행하세요.")
    df["거래일시"] = pd.to_datetime(df["거래일시"].astype(str).str[:10])
    num = ["시가", "고가", "저가", "종가", "거래량"]
    df[num] = df[num].astype(float)
    return trend_following_feature(df.drop_duplicates(["종목코드", "거래일시"]))


def return_spy_status(daily):
    spy = daily[daily["종목코드"] == mkt()["bench"]]
    return bool(len(spy) and spy["종가"].iloc[0] >= spy["ma20"].iloc[0])


def choose_buy_stock(daily, open_slots):
    if open_slots <= 0 or not return_spy_status(daily):
        return []
    universe = daily[((daily["거래량"] > mkt()["min_volume"]) | (daily.ma_alignment == 1))
                     & (daily["종목코드"] != mkt()["bench"])]
    picks = []
    for _, r in universe.iterrows():
        upper_shadow = (r["고가"] - r["종가"]) / r["종가"]
        daily_return = (r["종가"] - r.prev_close) / r.prev_close if r.prev_close > 0 else 0
        if upper_shadow > 0.03 or daily_return > 0.15:
            continue
        m = sum([r.roc20 > 0.05, r.volume_ratio > 2, r.disparity20 <= 104,
                 r.new_high == 1, r.ma_alignment == 1])
        if m >= 4 or (m >= 3 and r.daily_score >= CONFIG["score_threshold"]):
            picks.append((r.daily_score, r["종목코드"]))
    return [s for _, s in sorted(picks, reverse=True)][:open_slots]


def evaluate_sell(pos, row, data_date):
    """일봉 기준 매도 판정 -> (사유 목록, 새 손절가, 진입후최고가)"""
    entry = float(pos["평균매수가"])
    stop = float(pos["손절가"])
    highest = float(pos["진입후최고가"])
    if data_date >= pd.Timestamp(pos["최초매수일"]).date():  # 매수 전 고가는 반영 X
        highest = max(highest, float(row["고가"]))
    close, ret = float(row["종가"]), (float(row["종가"]) - entry) / entry

    if not math.isnan(row["atr14"]):
        stop = max(stop, highest - float(row["atr14"]) * CONFIG["atr_mult"])
    if ret >= 0.15:
        stop = max(stop, entry * 1.02)

    below_ma20 = close < row["ma20"]
    reasons = []
    if close < stop:
        reasons.append("트레일링/익절스탑" if ret > 0 else "ATR손절")
    if ret <= -0.07 and row["거래량"] >= row["volume_ma20"] * 1.5:
        reasons.append("대량음봉손절")
    if ret >= 0.30 and close < highest * 0.93:
        reasons.append("+30%목표익절")
    if below_ma20 and row["is_continuous_down_3d"] == 1:
        reasons.append("20일선이탈+3일하락")
    if below_ma20 and row["daily_score"] < CONFIG["score_threshold"]:
        reasons.append("20일선이탈+저점수")
    return reasons, float(round(stop, mkt()["digits"])), float(highest)


# ─────────────────────── 주문 / 기록 ───────────────────────
def _state_path(market=None):
    suffix = "_KR" if (market or CONFIG["market"]) == "KR" else ""  # US는 기존 파일명 유지
    return Path(__file__).with_name(f"auto_trade_state_{current_user()}{suffix}.json")


def load_state():
    p = _state_path()
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"pending": {}, "sell_day": None, "buy_day": None, "tried": []}


def save_state(state):
    tmp = _state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(_state_path())


def place_order(symbol, side, meta, state, amount=None, qty=None):
    """시장가 주문. 미국 매수는 금액(USD), 국내 매수와 모든 매도는 수량 기준."""
    what = f"${amount:.2f}" if amount is not None else f"{qty}주"
    if not LIVE:
        log(f"[모의] {side} {symbol} {what} {meta.get('reason', '')}")
        return
    cid = f"{CONFIG['user_id']}-{datetime.now(KST):%y%m%d%H%M%S}-{side[0]}-{symbol}"
    cid = cid.replace(".", "_")[:36]
    body = {"clientOrderId": cid, "symbol": symbol, "side": side, "orderType": "MARKET"}
    if amount is not None:
        body["orderAmount"] = f"{amount:.2f}"
    else:
        body["quantity"] = f"{qty:.6f}".rstrip("0").rstrip(".")

    # 전송 전에 먼저 기록: 응답을 못 받아도 같은 종목을 중복 주문하지 않음
    state["pending"][symbol] = {"side": side, "order_id": None, **meta}
    save_state(state)
    try:
        res = api("POST", "/api/v1/orders", account=True, json=body)
    except RuntimeError as e:
        if "-> 4" in str(e) and "-> 409" not in str(e):  # 명확한 거절
            state["pending"].pop(symbol)
            save_state(state)
        log(f"{side} {symbol} 주문 실패: {e}")
        return
    state["pending"][symbol]["order_id"] = res["orderId"]
    save_state(state)
    log(f"{side} {symbol} {what} 주문 접수")
    time.sleep(2)
    reconcile(state)


def reconcile(state):
    """접수한 주문의 체결 결과를 DB에 반영"""
    for symbol, p in list(state["pending"].items()):
        if not p["order_id"]:
            log(f"⚠ {symbol} 주문 결과 불명. 토스 앱에서 확인 후 {_state_path().name} 에서 제거하세요.")
            continue
        order = api("GET", f"/api/v1/orders/{p['order_id']}", account=True)
        if order["status"] not in ("FILLED", "CANCELED", "REJECTED"):
            continue
        ex = order["execution"]
        qty = float(ex["filledQuantity"] or 0)
        if qty > 0:
            price = float(ex["averageFilledPrice"])
            fee = float(ex["commission"] or 0) + float(ex["tax"] or 0)
            (record_buy if p["side"] == "BUY" else record_sell)(symbol, qty, price, fee, p)
            log(f"체결 {p['side']} {symbol} {qty}주 @ {price}")
        else:
            log(f"{symbol} 체결 없음 ({order['status']})")
        state["pending"].pop(symbol)
        save_state(state)


def record_buy(symbol, qty, price, fee, meta):
    uid, day = CONFIG["user_id"], pd.Timestamp(meta["day"]).date()
    old = get_holdings(include_off=True).get(symbol)
    name = None if old else find_stock_name(symbol)
    currency, market = mkt()["currency"], CONFIG["market"]
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO buy_trade_log
            (유저ID, 종목코드, 통화, 거래유형, 거래일, 거래단가, 실제투자금액, 거래수량, 수수료)
            VALUES (:u, :s, :cur, 'BUY', :d, :p, :amt, :q, :fee)"""),
            {"u": uid, "s": symbol, "cur": currency, "d": day, "p": price, "amt": price * qty, "q": qty, "fee": fee})
        if old:
            old_qty = float(old["현재보유수량"])
            total = old_qty + qty
            conn.execute(text("""
                UPDATE current_prescription
                SET 현재보유수량 = :q, 평균매수가 = :avg, 실제매수가 = :real, 최종갱신일시 = :d
                WHERE 유저ID = :u AND 종목코드 = :s"""),
                {"q": total, "d": day, "u": uid, "s": symbol,
                 "avg": (float(old["평균매수가"]) * old_qty + price * qty) / total,
                 "real": (float(old["실제매수가"]) * old_qty + price * qty) / total})
        else:
            conn.execute(text("""
                INSERT INTO current_prescription
                (유저ID, 종목코드, 종목명, 최초매수일, KOUS, 평균매수가, 실제매수가,
                 현재보유수량, 진입후최고가, 손절가, 최종갱신일시, auto_trade_on)
                VALUES (:u, :s, :name, :d, :market, :p, :p, :q, :p, :stop, :d, 1)"""),
                {"u": uid, "s": symbol, "name": name, "market": market, "d": day, "p": price, "q": qty,
                 "stop": round(price - meta["atr"] * CONFIG["atr_mult"], mkt()["digits"])})


def record_sell(symbol, qty, price, fee, meta):
    uid, day = CONFIG["user_id"], pd.Timestamp(meta["day"]).date()
    pos = get_holdings(include_off=True)[symbol]
    entry, real = float(pos["평균매수가"]), float(pos["실제매수가"])
    bought = pd.Timestamp(pos["최초매수일"]).date()
    cost = real * qty
    profit = (price - real) * qty - fee
    left = float(pos["현재보유수량"]) - qty
    pct = round(profit / cost * 100, 2)
    currency = mkt()["currency"]
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO sell_trade_log
            (유저ID, 종목코드, 통화, 매수일자, 매도일자, 보유일수, 기준매수가, 실전매수가,
             기준매도가, 실전매도가, 투자금액, 손익금액, 수익률, 매도사유)
            VALUES (:u, :s, :cur, :bought, :d, :days, :entry, :real, :ref, :p,
             :cost, :profit, :ret, :reason)"""),
            {"u": uid, "s": symbol, "cur": currency, "bought": bought, "d": day, "days": (day - bought).days,
             "entry": entry, "real": real, "ref": meta["ref_price"], "p": price,
             "cost": cost, "profit": profit, "ret": pct,
             "reason": meta["reason"]})
        conn.execute(text("""
            INSERT INTO prescription_history
            (유저ID, 종목코드, 통화, 종목명, 매수일, 매도일, 보유기간, 매도수량, 손익금액, 손익률, 투자금액)
            VALUES (:u, :s, :cur, :name, :bought, :d, :days, :q, :profit, :ret, :cost)"""),
            {"u": uid, "s": symbol, "cur": currency, "cost": round(cost, 2), "name": pos["종목명"], "bought": bought, "d": day,
             "days": (day - bought).days, "q": qty, "profit": round(profit, 2), "ret": pct})
        if left <= 1e-6:
            conn.execute(text("DELETE FROM current_prescription WHERE 유저ID=:u AND 종목코드=:s"),
                         {"u": uid, "s": symbol})
        else:
            conn.execute(text("UPDATE current_prescription SET 현재보유수량=:q "
                              "WHERE 유저ID=:u AND 종목코드=:s"), {"q": left, "u": uid, "s": symbol})


def sell(symbol, pos, price, reason, day, fractional_ok, state):
    if symbol in state["pending"]:
        return
    qty = float(pos["현재보유수량"])
    if LIVE:
        res = api("GET", "/api/v1/sellable-quantity", account=True, params={"symbol": symbol})
        qty = min(qty, float(res["sellableQuantity"]))
    # 국내는 1주 단위, 미국은 마감 1시간 전 이후에는 정수 수량만 가능
    if CONFIG["market"] == "KR" or not fractional_ok:
        qty = math.floor(qty)
    qty = math.floor(qty * 1e6 + 1e-3) / 1e6
    if qty <= 0:
        log(f"⚠ {symbol} 매도 신호({reason})지만 지금 팔 수 있는 수량이 없습니다")
        return
    place_order(symbol, "SELL", {"reason": reason, "ref_price": price, "day": str(day)},
                state, qty=qty)


# ─────────────────────── 매매 단계 ───────────────────────
def sell_all_phase(daily, day, fractional_ok, state):
    """일봉 매도 신호: 하루 1회"""
    holdings = get_holdings()
    data_date = daily["거래일시"].max().date()
    prices = get_prices(list(holdings))
    for _, row in daily[daily["종목코드"].isin(holdings)].iterrows():
        s = row["종목코드"]
        reasons, stop, highest = evaluate_sell(holdings[s], row, data_date)
        if LIVE:
            with engine.begin() as conn:
                conn.execute(text("""
                    UPDATE current_prescription SET 진입후최고가=:h, 손절가=:st, 최종갱신일시=:d
                    WHERE 유저ID=:u AND 종목코드=:s"""),
                    {"h": highest, "st": stop, "d": day, "u": CONFIG["user_id"], "s": s})
        if reasons and s in prices:
            sell(s, holdings[s], prices[s], "/".join(reasons), day, fractional_ok, state)


def monitor_stops(day, fractional_ok, state):
    """실시간 손절 감시"""
    holdings = get_holdings()
    prices = get_prices(list(holdings))
    for s, pos in holdings.items():
        if s in prices and prices[s] < float(pos["손절가"]):
            if not LIVE and ("stop", day, s) in _dry_done:
                continue
            _dry_done.add(("stop", day, s))
            sell(s, pos, prices[s], "장중손절", day, fractional_ok, state)


def buy_all_phase(daily, day, state):
    holdings = get_holdings()
    pending_buys = {s for s, p in state["pending"].items() if p["side"] == "BUY"}
    open_slots = max(0, CONFIG["max_positions"] - len(set(holdings) | pending_buys))
    picks = choose_buy_stock(daily, open_slots)
    log(f"매수 후보 {picks} (시장 강세: {return_spy_status(daily)}, 빈 슬롯 {open_slots})")
    if not picks:
        return

    # 오늘 이미 매도한 종목은 다시 사지 않음
    with engine.begin() as conn:
        sold = set(conn.execute(text(
            "SELECT 종목코드 FROM sell_trade_log WHERE 유저ID=:u AND 매도일자=:d"),
            {"u": CONFIG["user_id"], "d": day}).scalars())

    # 사용자가 직접 보유한 종목은 사지 않음 (섞이면 구분 불가)
    with engine.begin() as conn:
        owned = set(conn.execute(text("SELECT 종목코드 FROM current_prescription WHERE 유저ID = :u"),
                                 {"u": CONFIG["user_id"]}).scalars())
    account = api("GET", "/api/v1/holdings", account=True)["items"]
    owned = (owned | {i["symbol"] for i in account}) - set(holdings)

    prices = get_prices(list(set(holdings) | set(picks)))
    values = {s: float(p["현재보유수량"]) * prices.get(s, float(p["평균매수가"]))
              for s, p in holdings.items()}
    invested = sum(float(p["현재보유수량"]) * float(p["실제매수가"]) for p in holdings.values())
    cash = float(api("GET", "/api/v1/buying-power", account=True,
                     params={"currency": mkt()["currency"]})["cashBuyingPower"])
    capital = max(0.0, cash)
    total = capital + sum(values.values())

    by_symbol = daily.set_index("종목코드")
    for s in picks:
        if s in owned or s in sold or s in state["pending"] or s in state["tried"] or s not in prices:
            continue
        atr = float(by_symbol.at[s, "atr14"])
        stop_distance = atr * CONFIG["atr_mult"]
        if not stop_distance > 0 or open_slots <= 0:
            continue
        risk_amount = total * CONFIG["risk_per_trade"] / stop_distance * prices[s]
        room = total * CONFIG["max_single_position_pct"] - values.get(s, 0)
        amount = min(risk_amount, room, capital / open_slots, capital / 1.002)
        if CONFIG["market"] == "KR":  # 국내는 1주 단위
            qty = math.floor(max(amount, 0) / prices[s])
            amount = qty * prices[s]
            order = {"qty": qty}
        else:
            amount = math.floor(amount * 100) / 100
            order = {"amount": amount}
        if amount < 1:
            continue
        if LIVE:
            state["tried"].append(s)
        place_order(s, "BUY", {"atr": atr, "day": str(day)}, state, **order)
        capital -= amount * 1.002
        if s not in holdings:
            open_slots -= 1


# ─────────────────────── 실행 ───────────────────────
def run_once():
    """현재 시각에 해야 할 일을 1회 수행"""
    current_user()
    last_closed, day, start, end = market_info()
    state = load_state()
    if LIVE:
        reconcile(state)
    sync_holdings(state)
    sync_history(state, last_closed)
    init_new_targets(last_closed)

    market = CONFIG["market"]
    if _synced.get(market) != last_closed:
        sync_candles()
        _synced[market] = last_closed

    now = datetime.now(KST)
    if start and market == "KR":  # 09:00~15:20 접속매매 시간만 (마감 동시호가 제외)
        start = max(start, start.replace(hour=9, minute=0, second=0))
        end = min(end, end.replace(hour=15, minute=20, second=0))
    if not start or not (start + timedelta(minutes=5) <= now < end - timedelta(minutes=1)):
        return  # 정규장 밖
    fractional_ok = market == "KR" or now < end - timedelta(minutes=65)

    if state["sell_day"] != str(day):
        state["tried"] = []

    daily = load_signals()
    fresh = daily["거래일시"].max().date() == last_closed

    if fresh and fractional_ok and state["sell_day"] != str(day) and ("sell", market, day) not in _dry_done:
        sell_all_phase(daily, day, fractional_ok, state)
        _dry_done.add(("sell", market, day))
        if LIVE:
            state["sell_day"] = str(day)
            save_state(state)

    if CONFIG["intraday_stop"]:
        monitor_stops(day, fractional_ok, state)

    if fresh and fractional_ok and state["buy_day"] != str(day) and ("buy", market, day) not in _dry_done:
        buy_all_phase(daily, day, state)
        _dry_done.add(("buy", market, day))
        if LIVE:
            state["buy_day"] = str(day)
            save_state(state)


def check():
    last_closed, day, start, end = market_info()
    log(f"직전 마감일 {last_closed} | 거래일 {day} | 정규장 {start} ~ {end}")
    top = return_top_symbol("1d")
    log(f"거래대금 조건 통과 {len(top)}개: {top[:10]} ...")
    sync_candles(preview=True)

    daily = load_signals()
    data_date = daily["거래일시"].max().date()
    holdings = get_holdings()
    log(f"DB 최신 일봉 {data_date} | {len(daily)}종목 | 시장 강세: {return_spy_status(daily)}")
    log(f"매수 후보: {choose_buy_stock(daily, CONFIG['max_positions'] - len(holdings))}")

    prices = get_prices(list(holdings))
    for _, row in daily[daily["종목코드"].isin(holdings)].iterrows():
        s = row["종목코드"]
        reasons, stop, _ = evaluate_sell(holdings[s], row, data_date)
        print(f"  {s:6} 수량 {holdings[s]['현재보유수량']} 현재가 {prices.get(s)} "
              f"손절가 {stop} -> {'매도: ' + '/'.join(reasons) if reasons else '보유'}")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    user = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--user=")), None)
    commands = {"check": check, "sync": sync_candles}  # 매매는 worker.py 만 수행
    if cmd not in commands or not user:
        sys.exit(__doc__)
    
    from worker import load_user_config
    market = next((a.split("=", 1)[1].upper() for a in sys.argv if a.startswith("--market=")), "US")
    set_user(user, *load_user_config(int(user), market))  # DB에 저장된 그 사용자의 키·설정
    commands[cmd]()


if __name__ == "__main__":
    main()