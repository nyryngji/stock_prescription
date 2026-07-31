from datetime import time as dt_time
import time
from apscheduler.schedulers.background import BackgroundScheduler
import numpy as np
import pyodbc
import requests
from dotenv import load_dotenv
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
from func import *
import yfinance as yf

access_token = make_access_token(api_key, secret_key)
KST = timezone(timedelta(hours=9))
today = '2026-07-28' 

invest_indicators = {
    "capital" : 10_000_000,  # 내가 주식 살 때 쓸 수 있는 돈
    "MAX_POSITIONS" : 5, # 최대 동시 보유 종목 수
    "atr_mult" : 2.0,  # ATR 트레일링 스탑 배수
    "SCORE_THRESHOLD" : 11.0,  # 데이터 스케일 보정 점수
    "RISK_PER_TRADE" : 0.015,  # 1회 매매당 전체 자산의 최대 1.5%까지만 손실 허용
    "MAX_SINGLE_POSITION_PCT" : 0.30, # 단일 종목에 자산의 최대 30%를 초과하여 진입 금지
    "BUY_COST_RATE" : 0.00115,  # 매수 슬리피지(0.1%) + 수수료(0.015%)
    "SELL_COST_RATE" : 0.0030  # 매도 슬리피지(0.1%) + 수수료/거래세(0.20%)
}

# 거래대금 100억 이상인 종목 50개 + 시장 지표용(KODEX 200) 추출
def select_candidates():
  ranking = requests.get(
      "https://openapi.tossinvest.com/api/v1/rankings",
      headers={
        "Authorization": f"Bearer {access_token}"
      },
      params={
        "type": "MARKET_TRADING_AMOUNT",
        "marketCountry": "KR",
        "duration": "1d",
        "excludeInvestmentCaution": "false",
        "count": "50"
      }
  )

  top_symbol = [i['symbol'] for i in ranking.json()['result']['rankings'] if int(i['tradingAmount']) > 10 ** 10] + ['069500']
  return top_symbol

selected_candidates_symbol = select_candidates()

# 추세추종을 위해 최대 52주 일봉 수집
def return_candle_info(symbol_list, access_token):
    top50_candles = []

    # 한국 표준시(KST) 기준 오늘 00:00:00 시간 생성
    
    for symbol in symbol_list:
        # 하드코딩 테스트용:
        before = f"{current_date}T00:00:00.000+09:00" 
        # 실전 운영 시:
        # before = default_before

        all_candles = []

        while len(all_candles) < 300:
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
        
        # 5개 이상 쌓인 경우만 결과에 추가
        if len(all_candles) >= 5:
            top50_candles.extend(all_candles)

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

    return candle_df

candidates_candle_df = return_candle_info(selected_candidates_symbol, access_token)

# 추세추종 지표 계산
def trend_following_feature(candle_df):
    # 정렬 보장 (groupby 연산 시 필수)
    candle_df = candle_df.sort_values(["symbol", "timestamp"]).reset_index(drop=True)

    # 1. 이동평균선 (min_periods 적용으로 신규 상장주 지원)
    candle_df["ma20"] = (
        candle_df.groupby("symbol")["closePrice"]
                 .transform(lambda x: x.rolling(20, min_periods=5).mean())
    )

    candle_df["ma60"] = (
        candle_df.groupby("symbol")["closePrice"]
                 .transform(lambda x: x.rolling(60, min_periods=10).mean())
    )

    candle_df["ma120"] = (
        candle_df.groupby("symbol")["closePrice"]
                 .transform(lambda x: x.rolling(120, min_periods=15).mean())
    )

    candle_df["ma_alignment"] = (
        (candle_df["ma20"] > candle_df["ma60"]) &
        (candle_df["ma60"] > candle_df["ma120"])
    ).fillna(False).astype(int)

    # 이동평균 기울기 (shift 연산 시 min_periods 감안)
    candle_df["ma20_shift5"] = candle_df.groupby("symbol")["ma20"].shift(5)
    candle_df["ma20_up"] = (candle_df["ma20"] > candle_df["ma20_shift5"]).fillna(False).astype(int)

    candle_df["ma60_shift5"] = candle_df.groupby("symbol")["ma60"].shift(5)
    candle_df["ma60_up"] = (candle_df["ma60"] > candle_df["ma60_shift5"]).fillna(False).astype(int)

    candle_df["ma120_shift5"] = candle_df.groupby("symbol")["ma120"].shift(5)
    candle_df["ma120_up"] = (candle_df["ma120"] > candle_df["ma120_shift5"]).fillna(False).astype(int)

    # 2. 최고가 계산 (min_periods 적용)
    candle_df["highest20"] = (
        candle_df.groupby("symbol")["highPrice"]
        .transform(lambda x: x.rolling(20, min_periods=5).max().shift(1))
    )

    # 252일이 안 되는 신규주도 상장 이후 전체 기간 중 최고가를 잡도록 min_periods=15 적용
    candle_df["highest252"] = (
        candle_df.groupby("symbol")["highPrice"]
        .transform(lambda x: x.rolling(252, min_periods=15).max().shift(1))
    )

    # 돌파 여부
    candle_df["breakout20"] = (candle_df["closePrice"] > candle_df["highest20"]).fillna(False).astype(int)
    candle_df["breakout252"] = (candle_df["closePrice"] > candle_df["highest252"]).fillna(False).astype(int)

    # 돌파 폭(%)
    candle_df["breakout20_pct"] = (
        (candle_df["closePrice"] - candle_df["highest20"]) / candle_df["highest20"]
    ) * 100

    # 거래량 이평
    candle_df["volume_ma20"] = (
        candle_df.groupby("symbol")["volume"]
                 .transform(lambda x: x.rolling(20, min_periods=5).mean().shift(1))
    )

    candle_df["volume_ratio"] = candle_df["volume"] / candle_df["volume_ma20"]

    candle_df["valid_breakout"] = (
        (candle_df["breakout20"] == 1) &
        (candle_df["volume_ratio"] >= 1.5)
    ).fillna(False).astype(int)

    # 3. ROC (모멘텀) - min_periods 파라미터 지원
    candle_df["roc20"] = candle_df.groupby("symbol")["closePrice"].pct_change(20, fill_method=None)
    candle_df["roc60"] = candle_df.groupby("symbol")["closePrice"].pct_change(60, fill_method=None)
    candle_df["roc120"] = candle_df.groupby("symbol")["closePrice"].pct_change(120, fill_method=None)

    # 절대 모멘텀
    candle_df["absolute_momentum20"] = (candle_df["roc20"] > 0).fillna(False).astype(int)
    candle_df["absolute_momentum60"] = (candle_df["roc60"] > 0).fillna(False).astype(int)

    # 52주 신고가 비율
    candle_df["near_high_ratio"] = candle_df["closePrice"] / candle_df["highest252"]
    candle_df["new_high"] = (candle_df["highPrice"] >= candle_df["highest252"]).fillna(False).astype(int)

    # 변동성 (ATR 및 True Range)
    candle_df["prev_close"] = candle_df.groupby("symbol")["closePrice"].shift(1)

    tr_components = pd.concat([
        candle_df["highPrice"] - candle_df["lowPrice"],
        (candle_df["highPrice"] - candle_df["prev_close"]).abs(),
        (candle_df["lowPrice"] - candle_df["prev_close"]).abs()
    ], axis=1)
    
    candle_df["tr"] = tr_components.max(axis=1)

    candle_df["atr14"] = (
        candle_df.groupby("symbol")["tr"]
                 .transform(lambda x: x.rolling(14, min_periods=5).mean())
    )

    candle_df["atr_ratio"] = candle_df["atr14"] / candle_df["closePrice"]
    candle_df["drawdown"] = (candle_df["closePrice"] / candle_df["highest252"]) - 1

    # 4. RSI (Wilder 방식)
    delta = candle_df.groupby("symbol")["closePrice"].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    # ewm에는 min_periods 대신 min_periods 연산과 유사하게 min_periods 옵션 적용 가능
    avg_gain = gain.groupby(candle_df["symbol"]).transform(
        lambda x: x.ewm(alpha=1/14, min_periods=5, adjust=False).mean()
    )
    avg_loss = loss.groupby(candle_df["symbol"]).transform(
        lambda x: x.ewm(alpha=1/14, min_periods=5, adjust=False).mean()
    )

    rs = avg_gain / avg_loss
    candle_df["rsi14"] = 100 - (100 / (1 + rs))

    candle_df["rsi_overbought"] = (candle_df["rsi14"] >= 70).fillna(False).astype(int)
    candle_df["rsi_oversold"] = (candle_df["rsi14"] <= 30).fillna(False).astype(int)
    candle_df["rsi_bull"] = (candle_df["rsi14"] >= 50).fillna(False).astype(int)

    candle_df["disparity20"] = (candle_df["closePrice"] / candle_df["ma20"]) * 100

    # 연속 하락 여부
    candle_df["prev_close_1"] = candle_df.groupby("symbol")["closePrice"].shift(1)
    candle_df["prev_close_2"] = candle_df.groupby("symbol")["closePrice"].shift(2)
    candle_df["is_continuous_down_3d"] = (
        (candle_df["closePrice"] < candle_df["prev_close_1"]) &
        (candle_df["prev_close_1"] < candle_df["prev_close_2"])
    ).fillna(False).astype(int)

    # 5. 순위(Rank) 계산 - 데이터가 없는 항목은 0으로 결측치 처리 후 순위 부여
    rank_cols = [
        "roc20", "roc60", "roc120",
        "absolute_momentum20", "absolute_momentum60",
        "near_high_ratio", "volume_ratio", "atr_ratio",
        "rsi14", "drawdown",
    ]

    for col in rank_cols:
        # 결측치를 최하위값으로 보정하여 랭킹 에러 방지
        filled_series = candle_df[col].fillna(0)
        candle_df[col + "_rank"] = candle_df.groupby("timestamp")[col].transform(
            lambda x: x.fillna(x.min()).rank(pct=True)
        )

    # Reverse ranks
    candle_df["atr_ratio_rank"] = 1 - candle_df["atr_ratio_rank"]
    candle_df["drawdown_rank"] = 1 - candle_df["drawdown_rank"]

    # RSI Score
    candle_df["rsi_score"] = (
        1 - ((candle_df["rsi14"].fillna(62) - 62).abs() / 62)
    ).clip(0, 1)

    # 스코어 계산 (NaN 발생 방지를 위한 fillna(0) 연산 포함)
    candle_df["momentum_score"] = (
        0.10 * candle_df["roc20_rank"].fillna(0)
        + 0.20 * candle_df["roc60_rank"].fillna(0)
        + 0.30 * candle_df["roc120_rank"].fillna(0)
        + 0.15 * candle_df["absolute_momentum20_rank"].fillna(0)
        + 0.15 * candle_df["absolute_momentum60_rank"].fillna(0)
        + 0.10 * candle_df["near_high_ratio_rank"].fillna(0)
    )

    candle_df["quality_score"] = (
        0.35 * candle_df["volume_ratio_rank"].fillna(0)
        + 0.30 * candle_df["atr_ratio_rank"].fillna(0)
        + 0.20 * candle_df["drawdown_rank"].fillna(0)
        + 0.15 * candle_df["rsi_score"].fillna(0)
    )

    # 최종 대장주 스코어
    candle_df['daily_score'] = (
        5 * candle_df['roc120_rank'].fillna(0)
        + 4 * candle_df['roc60_rank'].fillna(0)
        + 3 * candle_df['volume_ratio_rank'].fillna(0)
        + 2 * candle_df['near_high_ratio_rank'].fillna(0)
        + 1 * candle_df['drawdown_rank'].fillna(0)
    )

    return candle_df

daily_candidates_candle_df = trend_following_feature(candidates_candle_df)

# 주식 이름 가져오기
def find_stock_name(symbol):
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

daily_candidates_candle_df = daily_candidates_candle_df[daily_candidates_candle_df['timestamp'] == f"{current_date}T00:00:00.000+09:00"]
daily_candidates_candle_df["name"] = daily_candidates_candle_df["symbol"].apply(find_stock_name)

# 장이 좋은지 안좋은지 판단
today_kodex = daily_candidates_candle_df[daily_candidates_candle_df['symbol'] == '069500']

# KODEX 200 추세로 국내 장 추세 파악 
def return_market_status(today_kodex):
    return bool((today_kodex["closePrice"] >= today_kodex["ma20"]).iloc[0])

# False면 진입 금지
market_status = return_market_status(today_kodex)

# VOO 같은 n년 장기적으로 들고 갈 주식은 매도에서 보류
def is_buy_and_hold_asset(symbol):

    ticker = yf.Ticker(symbol)
    
    try:
        info = ticker.info
    except Exception as e:
        print(f"[{symbol}] 정보 조회 실패: {e}")
        return False, "조회 실패"

    quote_type = info.get("quoteType", "")
    if quote_type != "ETF":
        return False

    category = info.get("category", "")
    name = (info.get("longName") or info.get("shortName") or "").upper()
    dividend_yield = info.get("dividendYield", 0) or 0  # 예: 0.035 (3.5%)
    total_assets = info.get("totalAssets", 0) or 0

    # 1. 지수 추종 카테고리 (대형 혼합/성장)
    is_broad_index = category in ["Large Blend", "Large Growth"]

    # 2. 배당 ETF 조건 (Large Value 카테고리 OR 이름에 Dividend 포함 OR 시가배당률 2.5% 이상)
    dividend_keywords = ["DIVIDEND", "YIELD", "HIGH DIVIDEND"]
    has_dividend_name = any(kw in name for kw in dividend_keywords)
    
    is_dividend_etf = (
        category == "Large Value" or 
        has_dividend_name or 
        dividend_yield >= 0.025
    )

    # 3. 레버리지/인버스 상품 제외 (TQQQ, SOXL 등은 추세추종 대상이어야 함)
    leverage_keywords = ["3X", "2X", "ULTRA", "LEVERAGED", "INVERSE", "BEAR"]
    is_leveraged = any(kw in name for kw in leverage_keywords)

    if is_leveraged:
        return False

    # 최종 판별: (지수형 OR 배당형) 이면서 자산 규모 $1B(10억 달러) 이상인 우량 ETF
    if (is_broad_index or is_dividend_etf) and total_assets >= 1_000_000_000:
        return True

    return False

# 매수 - 차후 DB에 넣던 직접 매수 알고리즘 하던 해야됨
def daily_buy(
    open_slots, # 내가 최대 몇 종목을 매수할건지 (10 - 현재 보유 주식 종목 수 고민 중)
    daily_candle_df, 
    invest_indicators,
    positions, # 현재 보유 종목 symbol
    is_market_bull, # 현재 하락장인지
):
            
    # 상승장이 아니거나 남은 슬롯이 없으면 매수 진행 안 함
    if not is_market_bull or open_slots <= 0 or invest_indicators['capital'] <= 0:
        return "상승장이 아니므로 매수를 진행하지 않겠음"

    will_buy = []

    # 2. 매수 후보군 1차 필터링
    for idx, row in daily_candle_df.iterrows():
        symbol = row.get("symbol", idx)
        name = row.get("name", symbol)

        # 이미 보유 중인 종목은 제외
        if symbol in positions:
            continue

        # 진입 배제 조건 (윗꼬리 3% 초과 or 당일 15% 초과 급등)
        upper_shadow = (row["highPrice"] - row["closePrice"]) / row["closePrice"]
        prev_c = row.get("prev_close", row["closePrice"])
        daily_return = (row["closePrice"] - prev_c) / prev_c if prev_c > 0 else 0

        if upper_shadow > 0.03 or daily_return > 0.15:
            continue

        # 조건 5가지 검사
        b1 = row.get("roc20", 0) > 0.05
        b2 = row.get("volume_ratio", 0) > 2
        b3 = row.get("disparity20", 0) <= 104
        b4 = row.get("new_high", 0) == 1
        b5 = row.get("ma_alignment", 0) == 1

        m_count = sum([b1, b2, b3, b4, b5])
        feature_score = row.get("score", 0)

        should_buy = (m_count >= 4) or (
            m_count >= 3 and feature_score >= invest_indicators["SCORE_THRESHOLD"]
        )

        if should_buy:
            will_buy.append((symbol, name, row, feature_score))

    # 3. 점수(score) 높은 순으로 정렬 후 open_slots 만큼만 추출
    will_buy.sort(key=lambda x: x[3], reverse=True)
    selected_candidates = will_buy[:open_slots]

    # 4. 최종 선택된 종목들 주문 집행 및 자금 배분
    for symbol, name, row, f_score in selected_candidates:

        # 돈 없으면 매수 안 함
        if invest_indicators['capital'] <= 0:
            break

        c_atr = row.get("atr14", 0)
        entry_p = row["closePrice"] # 진입가격 ex) 10000
        stop_distance = c_atr * invest_indicators["atr_mult"] # 손절 폭
        # ex) 500 X 2 = 1000원

        if stop_distance <= 0 or entry_p <= 0:
            continue

        # 1. 한 종목에 최대로 넣을 수 있는 '투자 금액' 한도 설정 (예: 자본금의 20%)
        
        # 최대 손실 가능 금액 -> 1000만 X 1.5% -> 10만 5천원
        max_risk_amount = invest_indicators['capital'] * invest_indicators["RISK_PER_TRADE"]
            
        # 한 종목당 최대 투자 가능 금액 200만원
        max_cap_amount = invest_indicators['capital'] * invest_indicators['MAX_SINGLE_POSITION_PCT']

        # 10만 5천 / 1000 = 105
        shares = max_risk_amount / stop_distance
        
        # 2. 리스크 기반 계산된 '총 투자 금액'
        # 105 X 10000 = 105만원
        calculated_invest_amount = shares * entry_p

        # 3. [수정] 리스크 기반 투자금 vs 1종목 최대 투자금 한도 중 작은 값 선택
        # 105만원 vs 200만 -> 105만
        target_invest_amount = min(calculated_invest_amount, max_cap_amount)

        # 4. 현재 보유 현금(capital)을 초과하지 않도록 최종 결정
        # 1000만 vs 105만
        actual_invest_amount = min(invest_indicators['capital'], target_invest_amount)

        # 5. 최종 매수 수량 및 최소 1주 이상 체크
        order_qty = int(actual_invest_amount // entry_p)
        if order_qty < 1:
            continue

        print(symbol, order_qty)

# 기존 주문 내역 확인
def return_order_info(access_token, symbol):
  order_info = requests.get(
      "https://openapi.tossinvest.com/api/v1/orders",
      headers={
        "X-Tossinvest-Account": "1",
        "Authorization": f"Bearer {access_token}"
      },
      params={
        "status": "CLOSED",
        "symbol": f"{symbol}",
      }
  ).json()

  order_info2 = [i for i in order_info['result']['orders'] if i['status'] != 'CANCELED']
  return order_info2

# 현재 내가 보유하고 있는 주식 symbol 반환
def my_assets_symbol(access_token):
    my_assets = requests.get(
        "https://openapi.tossinvest.com/api/v1/holdings",
        headers={
        "X-Tossinvest-Account": "1",
        "Authorization": f"Bearer {access_token}"
        },
    )

    # symbol, 주식명, 수량, 가격, 얼마나 떨어졌는지,
    my_symbol_list = [i['symbol'] for i in my_assets.json()['result']['items']]
    return my_symbol_list

my_symbol_list = my_assets_symbol(access_token)

# 보유 주식 종목 캔들 차트 + 추세추종 지표 가져오기
my_stock_info = return_candle_info(my_symbol_list, access_token)
my_stock_info = trend_following_feature(my_stock_info)
my_stock_info = my_stock_info[my_stock_info['timestamp'] == f"{current_date}T00:00:00.000+09:00"]

def daily_sell(my_stock_info):
    for idx, row in my_stock_info.iterrows():
        # 만약 VOO 같이 장기적으로 들고 갈 주식은 pass
        

        # 1. 과거 거래 내역 기반 pos 파싱 (포지션 라이프사이클 계산)
        order_info = return_order_info(access_token, row['symbol'])
        if not order_info:
            continue

        # 체결 시각 기준 오름차순 정렬
        sorted_orders = sorted(
            order_info, 
            key=lambda x: x['execution']['filledAt'] if x.get('execution') else ''
        )
        
        total_qty = 0.0          # 누적 보유 수량
        total_amt = 0.0          # 누적 투자 금액 (USD)
        total_commission = 0.0   # 누적 수수료
        first_entry_date = None  # 최초 매수일
        
        for order in sorted_orders:
            if order.get('status') != 'FILLED' or order.get('side') != 'BUY':
                continue
                
            exec_info = order.get('execution')
            if not exec_info:
                continue
                
            qty = float(exec_info['filledQuantity'])
            amt = float(exec_info['filledAmount'])
            comm = float(exec_info.get('commission', 0.0))
            filled_date = exec_info['filledAt'][:10]
            
            # 잔고 0에서 첫 진입 시점 기록
            if total_qty == 0 and qty > 0:
                first_entry_date = filled_date
                
            total_qty += qty
            total_amt += amt
            total_commission += comm
        
        # 보유 수량이 없으면 통과
        if total_qty <= 0 or first_entry_date is None:
            continue

        # --- 가중평균 단가 계산 ---
        avg_entry_price = total_amt / total_qty
        real_entry_price = (total_amt + total_commission) / total_qty

        # --- pos 딕셔너리 구성 ---
        pos = {
            "entry_date": first_entry_date,
            "entry_price": avg_entry_price,
            "real_entry_price": real_entry_price,
            "invest_amount": total_amt,
            "qty": total_qty,
            "highest_price": row.get("highest_price", avg_entry_price),
            "stop_price": row.get("stop_price", avg_entry_price - (row["atr14"] * invest_indicators['atr_mult']))
        }

        # 2. 시세 데이터 감시 및 트레일링 스탑 갱신
        c_close = float(row["closePrice"])
        c_high = float(row["highPrice"])
        c_atr = float(row["atr14"])
        c_ma20 = float(row["ma20"])
        feature_score = row.get("daily_score", 0)    

        # 최고가 경신 시 Stop Price 상향
        if c_high > pos["highest_price"]:
            pos["highest_price"] = c_high
            pos["stop_price"] = max(pos["stop_price"], c_high - (c_atr * invest_indicators['atr_mult']))
        
        # 3. 매도 세부 조건 검사
        s1 = c_close < pos["stop_price"]                  # ATR 스탑 이탈
        s2 = c_close < c_ma20                              # 20일선 이탈
        s3 = row.get("is_continuous_down_3d", 0) == 1       # 3일 연속 하락
        s4 = row.get("rsi_overbought", 0) == 1              # RSI 과매수

        ret_from_entry = (c_close - pos["entry_price"]) / pos["entry_price"]
        ma_vol = row.get("volume_ma20", row.get("volume", 1))
        is_volume_dump = row.get("volume", 0) >= (ma_vol * 1.5)

        # 스마트 하드스탑 -7% (거래량 동반)
        s5_smart_stop = (ret_from_entry <= -0.07) and is_volume_dump

        m_count = sum([s1, s2, s3 * 2, s4, s5_smart_stop])
        should_sell = (
            (m_count >= 3)
            or (m_count == 2 and feature_score < invest_indicators['SCORE_THRESHOLD'])
            or s5_smart_stop
        )

        # 매도 조건을 안 채웠으면 다음 종목으로 진행
        if not should_sell:
            continue

        # 4. 매도 조건 충족 시 결과 기록 (trade_info)
        
        print(f'매도{row.symbol}')
        real_exit_price = c_close * (1 - invest_indicators['SELL_COST_RATE'])
        ret = (real_exit_price - pos["real_entry_price"]) / pos["real_entry_price"]
        realized_amount = pos["invest_amount"] * (1 + ret)
        profit_loss = realized_amount - pos["invest_amount"]

        holding_days = (pd.to_datetime(current_date) - pd.to_datetime(pos["entry_date"])).days + 1

        reasons = []
        if s1: reasons.append("ATR스탑")
        if s2: reasons.append("20일선이탈")
        if s3: reasons.append("3일연속하락")
        if s4: reasons.append("RSI과매수")
        if s5_smart_stop: reasons.append("거래량폭발-7%손절")