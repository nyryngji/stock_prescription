
from db import *
from sqlalchemy import text
import time
import requests
from dotenv import load_dotenv
import os
from zoneinfo import ZoneInfo
import pandas as pd
from datetime import datetime, timezone, timedelta, date
import numpy as np
from db import engine 
import requests
import yfinance as yf

load_dotenv()

# 필요 변수
api_key = os.getenv("api_key")
secret_key = os.getenv("secret_key")
current_date = date.today()

KST = timezone(timedelta(hours=9))

# access token 생성하기
def make_access_token(api_key, secret_key):
    res = requests.post(
        "https://openapi.tossinvest.com/oauth2/token",
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        },
        data={
            "grant_type": "client_credentials",
            "client_id": api_key,
            "client_secret": secret_key,
        },
    )

    access_token = res.json().get("access_token")
    return access_token

access_token = make_access_token(api_key, secret_key)

# 환율 조회
def get_usd_krw(date):
    date = pd.Timestamp(date)

    # 이전 7일간 데이터를 조회
    df = yf.download(
        "KRW=X",
        start=(date - pd.Timedelta(days=7)).strftime("%Y-%m-%d"),
        end=(date + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
        progress=False
    )

    # 요청 날짜 이하의 가장 최근 데이터
    df = df.loc[df.index <= date]

    if df.empty:
        return None

    return float(df["Close"]["KRW=X"].iloc[-1])

# 어제 자 거래대금 기준 상위 종목 100개 추출 (단, 거래대금 100억 이상만 추출)
# period : realtime(실시간), 1d(1일), 1w(1주), 1mo(1개월), 3mo(3개월), 6mo(6개월), 1y(1년)

def return_us_top_symbol(access_token, period):
    ranking = requests.get(
        "https://openapi.tossinvest.com/api/v1/rankings",
        headers={
        "Authorization": f"Bearer {access_token}"
        },
        params={
        "type": "MARKET_TRADING_AMOUNT",
        "marketCountry": "US",
        "duration": f"{period}",
        "excludeInvestmentCaution": "false",
        "count": "100"
        }
    )

    top_symbol = [i['symbol'] for i in ranking.json()['result']['rankings'] if int(i['tradingAmount']) > 10 ** 10] + ['SPY']

    return top_symbol

# 오전 8:30쯤 미리 실행
# 52주 최고가까지 구하기 위해서 추세추종을 위한 260일 데이터 수집 
# 이미 DB에 있으면 추가하지 않고, 없는 경우만 추가 -> 향후 구현 예정

def return_candle_info(current_date, symbol_list, access_token, n_day):
    top50_candles = []

    # 한국 표준시(KST) 기준 오늘 00:00:00 시간 생성
    
    for symbol in symbol_list:
        before = f"{current_date}T00:00:00.000+09:00" 
        all_candles = []

        while len(all_candles) < n_day:
            res = requests.get(
                "https://openapi.tossinvest.com/api/v1/candles",
                headers={
                    "Authorization": f"Bearer {access_token}"
                },
                params={
                    "symbol": symbol,
                    "interval": "1d",
                    "count": 200,
                    "before": before,
                    "adjusted": "true"
                }
            )

            res_data = res.json()
            candles = res_data.get("result", {}).get("candles", [])
            candles = [{**candle, "symbol": symbol} for candle in candles]

            # 가져온 캔들이 없으면 탈출
            if not candles:
                break

            all_candles.extend(candles)

            # 1. 가장 오래된 캔들 시간 파싱 후 1초 차감
            oldest_dt = pd.to_datetime(candles[-1]["timestamp"])
            next_dt = oldest_dt - timedelta(seconds=1)
            
            # 2. 토스 API 규격에 맞게 시간 포맷 재구성 (YYYY-MM-DDTHH:MM:SS.000+09:00)
            next_before = next_dt.strftime("%Y-%m-%dT%H:%M:%S.000+09:00")

            # 3. 만약 이전 before와 같다면 무한 루프 방지를 위해 탈출
            if next_before == before:
                break
            
            before = next_before            
            time.sleep(0.1)
        
        if len(all_candles) >= n_day:
            temp_df = pd.DataFrame(all_candles[:n_day])

            if not temp_df.isna().any().any():
                top50_candles.extend(all_candles[:n_day])

    if not top50_candles:
        return pd.DataFrame()

    candle_df = (
        pd.DataFrame(top50_candles)
        .drop_duplicates(subset=["timestamp", "symbol"])
        .sort_values(["timestamp", "symbol"])
        .reset_index(drop=True)
    )

    cols = ["openPrice", "highPrice", "lowPrice", "closePrice", "volume"]
    candle_df[cols] = candle_df[cols].astype(float)

    candle_df = candle_df.rename(columns={'timestamp' : '거래일시',
                                          'openPrice' : '시가',
                                          'highPrice' : '고가',
                                          'lowPrice' : '저가',
                                          'closePrice' : '종가',
                                          'volume' : '거래량',
                                          'currency' : '통화',
                                          'symbol' : '종목코드'})

    candle_df['거래일시'] = pd.to_datetime(candle_df['거래일시'])

    # with engine.begin() as conn:
    #     query = text("""
    #         INSERT INTO stock_candle_info
    #         VALUES (:거래일시, :시가, :고가, :저가, :종가, :거래량, :통화, :종목코드)
    #     """)

    #     conn.execute(query, candle_df.to_dict(orient='records'))
    
    return candle_df

# 추세추종 계산을 위한 변수 생성
def trend_following_feature(candle_df):

    # 정렬 보장 (groupby 연산 시 필수)
    candle_df = candle_df.sort_values(['종목코드', "거래일시"]).reset_index(drop=True)

    # 1. 이동평균선 - 주가가 장기적으로 상승하고 있는가
    candle_df["ma20"] = (
        candle_df.groupby('종목코드')["종가"]
                 .transform(lambda x: x.rolling(20).mean())
    )

    candle_df["ma60"] = (
        candle_df.groupby('종목코드')["종가"]
                 .transform(lambda x: x.rolling(60).mean())
    )

    candle_df["ma120"] = (
        candle_df.groupby('종목코드')["종가"]
                 .transform(lambda x: x.rolling(120).mean())
    )

    candle_df["ma_alignment"] = (
        (candle_df["ma20"] > candle_df["ma60"]) &
        (candle_df["ma60"] > candle_df["ma120"])
    ).fillna(False).astype(int)

    # 이동평균 기울기
    candle_df["ma20_shift5"] = candle_df.groupby('종목코드')["ma20"].shift(5)
    candle_df["ma20_up"] = (candle_df["ma20"] > candle_df["ma20_shift5"]).fillna(False).astype(int)

    candle_df["ma60_shift5"] = candle_df.groupby('종목코드')["ma60"].shift(5)
    candle_df["ma60_up"] = (candle_df["ma60"] > candle_df["ma60_shift5"]).fillna(False).astype(int)

    candle_df["ma120_shift5"] = candle_df.groupby('종목코드')["ma120"].shift(5)
    candle_df["ma120_up"] = (candle_df["ma120"] > candle_df["ma120_shift5"]).fillna(False).astype(int)

    # 2. 최고가 계산
    candle_df["highest20"] = (
        candle_df.groupby('종목코드')["고가"]
        .transform(lambda x: x.rolling(20).max().shift(1))
    )

    candle_df["highest252"] = (
        candle_df.groupby('종목코드')["고가"]
        .transform(lambda x: x.rolling(252).max().shift(1))
    )

    # 돌파 여부
    candle_df["breakout20"] = (candle_df["종가"] > candle_df["highest20"]).fillna(False).astype(int)
    candle_df["breakout252"] = (candle_df["종가"] > candle_df["highest252"]).fillna(False).astype(int)

    # 돌파 폭(%)
    candle_df["breakout20_pct"] = (
        (candle_df["종가"] - candle_df["highest20"]) / candle_df["highest20"]
    ) * 100

    # 거래량 이평
    candle_df["volume_ma20"] = (
        candle_df.groupby('종목코드')["거래량"]
                 .transform(lambda x: x.rolling(20).mean().shift(1))
    )

    candle_df["volume_ratio"] = candle_df["거래량"] / candle_df["volume_ma20"]

    candle_df["valid_breakout"] = (
        (candle_df["breakout20"] == 1) &
        (candle_df["volume_ratio"] >= 1.5)
    ).fillna(False).astype(int)

    # 3. ROC (모멘텀)
    candle_df["roc20"] = candle_df.groupby('종목코드')["종가"].pct_change(20, fill_method=None)
    candle_df["roc60"] = candle_df.groupby('종목코드')["종가"].pct_change(60, fill_method=None)
    candle_df["roc120"] = candle_df.groupby('종목코드')["종가"].pct_change(120, fill_method=None)

    # 절대 모멘텀
    candle_df["absolute_momentum20"] = (candle_df["roc20"] > 0).fillna(False).astype(int)
    candle_df["absolute_momentum60"] = (candle_df["roc60"] > 0).fillna(False).astype(int)

    # 52주 신고가 비율
    candle_df["near_high_ratio"] = candle_df["종가"] / candle_df["highest252"]
    candle_df["new_high"] = (candle_df["고가"] >= candle_df["highest252"]).fillna(False).astype(int)

    # 변동성 (ATR 및 True Range)
    candle_df["prev_close"] = candle_df.groupby('종목코드')["종가"].shift(1)

    tr_components = pd.concat([
        candle_df["고가"] - candle_df["저가"],
        (candle_df["고가"] - candle_df["prev_close"]).abs(),
        (candle_df["저가"] - candle_df["prev_close"]).abs()
    ], axis=1)
    
    candle_df["tr"] = tr_components.max(axis=1)

    candle_df["atr14"] = (
        candle_df.groupby('종목코드')["tr"]
                 .transform(lambda x: x.rolling(14).mean())
    )

    candle_df["atr_ratio"] = candle_df["atr14"] / candle_df["종가"]
    candle_df["drawdown"] = (candle_df["종가"] / candle_df["highest252"]) - 1

    # 4. RSI
    delta = candle_df.groupby('종목코드')["종가"].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    # ewm 
    avg_gain = gain.groupby(candle_df['종목코드']).transform(
        lambda x: x.ewm(alpha=1/14, adjust=False).mean()
    )
    avg_loss = loss.groupby(candle_df['종목코드']).transform(
        lambda x: x.ewm(alpha=1/14, adjust=False).mean()
    )

    rs = avg_gain / avg_loss
    candle_df["rsi14"] = 100 - (100 / (1 + rs))

    candle_df["rsi_overbought"] = (candle_df["rsi14"] >= 70).fillna(False).astype(int)
    candle_df["rsi_oversold"] = (candle_df["rsi14"] <= 30).fillna(False).astype(int)
    candle_df["rsi_bull"] = (candle_df["rsi14"] >= 50).fillna(False).astype(int)

    candle_df["disparity20"] = (candle_df["종가"] / candle_df["ma20"]) * 100

    # 연속 하락 여부
    candle_df["prev_close_1"] = candle_df.groupby('종목코드')["종가"].shift(1)
    candle_df["prev_close_2"] = candle_df.groupby('종목코드')["종가"].shift(2)
    candle_df["is_continuous_down_3d"] = (
        (candle_df["종가"] < candle_df["prev_close_1"]) &
        (candle_df["prev_close_1"] < candle_df["prev_close_2"])
    ).fillna(False).astype(int)

    # 5. 순위(Rank) 계산 - 데이터가 없는 항목은 0으로 결측치 처리 후 순위 부여

    rank_cols = [
        "roc20", "roc60", "roc120",
        "absolute_momentum20", "absolute_momentum60",
        "near_high_ratio", "volume_ratio", "atr_ratio",
        "rsi14", "drawdown"
    ]

    for col in rank_cols:
        candle_df[col + "_rank"] = candle_df.groupby("거래일시")[col].rank(pct=True)

    # Reverse ranks
    candle_df["atr_ratio_rank"] = 1 - candle_df["atr_ratio_rank"]

    # RSI Score
    candle_df["rsi_score"] = (
        1 - ((candle_df["rsi14"].fillna(62) - 62).abs() / 62)
    ).clip(0, 1)


    # 스코어 계산 (NaN 발생 방지를 위한 fillna(0) 연산 포함)
    candle_df["momentum_score"] = (
        0.10 * candle_df["roc20_rank"]
        + 0.20 * candle_df["roc60_rank"]
        + 0.30 * candle_df["roc120_rank"]
        + 0.15 * candle_df["absolute_momentum20_rank"]
        + 0.15 * candle_df["absolute_momentum60_rank"]
        + 0.10 * candle_df["near_high_ratio_rank"]
    )

    candle_df["quality_score"] = (
        0.35 * candle_df["volume_ratio_rank"]
        + 0.30 * candle_df["atr_ratio_rank"]
        + 0.20 * candle_df["drawdown_rank"]
        + 0.15 * candle_df["rsi_score"]
    )

    # 최종 대장주 스코어
    candle_df['daily_score'] = (
        (
          0.70 * candle_df['momentum_score'] + 
          0.30 * candle_df['quality_score']
        ) * 100 
        + (candle_df['ma_alignment'] * 10)  # 정배열이면 +10점
    )

    candle_df = candle_df[candle_df["거래일시"] == max(candle_df["거래일시"])].reset_index(drop=True)

    return candle_df

# 미국 장이 좋은지 안 좋은지
def return_spy_status(daily_candle_df):
    market_df = daily_candle_df[daily_candle_df["종목코드"] == 'SPY'].copy()

    if not market_df.empty:
        market_status = market_df["종가"] >= market_df["ma20"]
        return market_status.iloc[0]

# 만약 장이 좋으면 조건 파악 후 (최대 매수 종목 개수 - 현재 종목 개수) 뺀만큼 종목 코드 반환
def choose_buy_stock(config, daily_candle_df, is_market_bull):
    open_slots = config['open_slots']
    universe = pd.DataFrame()
    candidates = []

    # 만약 장이 좋으면
    if open_slots > 0 and is_market_bull:
        universe = daily_candle_df[
            ((daily_candle_df["거래량"] > 10**7) | (daily_candle_df["ma_alignment"] == 1)) & (daily_candle_df['종목코드'] != 'SPY')
        ]

    for idx, row in universe.iterrows():

        upper_shadow = (row["고가"] - row["종가"]) / row["종가"]
        prev_c = row.get("prev_close", row["종가"])
        daily_return = ((row["종가"] - prev_c) / prev_c if prev_c > 0 else 0)

        if (upper_shadow > 0.03) or (daily_return > 0.15):
            continue

        b1 = row["roc20"] > 0.05
        b2 = row["volume_ratio"] > 2
        b3 = row["disparity20"] <= 104  # 이격도 104 이하로 강화 (눌림목 진입)
        b4 = row["new_high"] == 1
        b5 = row["ma_alignment"] == 1

        m_count = sum([b1, b2, b3, b4, b5])
        feature_score = row.get("daily_score", 0)
        
        should_buy = (m_count >= 4) or (
            m_count >= 3 and feature_score >= config['score_threshold']
        )

        if should_buy:
            candidates.append([row['종목코드'], feature_score])
    
    candidates.sort(key=lambda x: x[1], reverse=True)
    selected = [i[0] for i in candidates][:open_slots]
    return selected

# 주식 종목 이름 찾기
def find_stock_name(access_token, symbol):
    stock_name = requests.get(
        "https://openapi.tossinvest.com/api/v1/stocks",
        headers={
        "Authorization": f"Bearer {access_token}"
        },
        params={
        "symbols": f"{symbol}"
        }
    )
    time.sleep(0.1)
    return stock_name.json()['result'][0]['name']

# 매수 후 최고가 구하기
def return_max_price(access_token, symbol, existing_my_stock):
    max_price = 0
    first_buy_date_arrive = False

    param ={
            "symbol": f"{symbol}",
            "interval": "1d",
            "adjusted": "true"
            }

    while True:
        candle_info = requests.get(
            "https://openapi.tossinvest.com/api/v1/candles",
            headers={
            "Authorization": f"Bearer {access_token}"
            },
            params = param
        ).json()['result']

        time.sleep(0.1)

        for i in candle_info['candles']:
            first_buy_date = existing_my_stock['최초매수일'].strftime('%Y-%m-%d')

            if max_price < float(i['highPrice']):
                max_price = float(i['highPrice'])

            if first_buy_date in str(i['timestamp']):
                first_buy_date_arrive = True
                break

        if first_buy_date_arrive == True:
            break

        param['before'] = candle_info['nextBefore']

    return max_price

# 손절가 구하기
def return_stop_price(access_token, symbol, config, current_date):
    candle_14day = requests.get(
        "https://openapi.tossinvest.com/api/v1/candles",
        headers={"Authorization": f"Bearer {access_token}"},

        params={
            "symbol": f"{symbol}",
            "interval": "1d",
            "count": "14",
            "adjusted": "true",
            "before": f"{current_date}T00:00:00+09:00"
        }
        ).json()['result']['candles']

    candle_14day_df = pd.DataFrame(candle_14day).sort_values('timestamp').reset_index(drop=True)

    candle_14day_df[candle_14day_df.columns[1:-1]] = candle_14day_df[candle_14day_df.columns[1:-1]].astype('float')

    candle_14day_df["prev_close"] = candle_14day_df["closePrice"].shift(1)

    tr_components = pd.concat([
    candle_14day_df["highPrice"] - candle_14day_df["lowPrice"],
    (candle_14day_df["highPrice"] - candle_14day_df["prev_close"]).abs(),
    (candle_14day_df["lowPrice"] - candle_14day_df["prev_close"]).abs()
    ], axis=1)

    candle_14day_df["tr"] = tr_components.max(axis=1)

    candle_14day_df["atr14"] = (
    candle_14day_df["tr"]
                .transform(lambda x: x.rolling(14, min_periods=5).mean())
    )

    row = candle_14day_df.iloc[-1]

    # 손절 금액
    c_atr = round(row["atr14"],2) # 변동성(달러)
    entry_p = row["closePrice"]

    stop_distance = c_atr * config['atr_mult']
    stop_price = round(entry_p - stop_distance, 2)

    return float(stop_price)

# 금액 기반 주식 주문 수행
def order_stock(access_token, symbol, order_amount):
    order = requests.post(
        "https://openapi.tossinvest.com/api/v1/orders",
        headers={
            "X-Tossinvest-Account": "1",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {access_token}"
        },
        json={
            "symbol": f"{symbol}",
            "side": "BUY",
            "orderType": "MARKET",
            "orderAmount": f"{order_amount}"
        }
    )

    return order.json()

#

