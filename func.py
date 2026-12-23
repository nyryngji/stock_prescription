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
def return_exchange_rate(access_token):
    exchange_rate = requests.get(
        "https://openapi.tossinvest.com/api/v1/exchange-rate",
        headers={
          "Authorization": f"Bearer {access_token}"
        },
        params={
          "baseCurrency": "USD",
          "quoteCurrency": "KRW"
        }
    ).json()['result']['midRate']

    exchange_rate = float(exchange_rate)

    return exchange_rate

exchange_rate = return_exchange_rate(access_token)

config = {
    # 기본 자금 설정 (원화 기준)
    "user_id" : 1,
    "capital": 1_000_000,
    "total_portfolio_value": 5_000_000 + 1_000_000,  # 6_000_000
    # 환율 적용 자금 설정 (단순 값 저장 시 return_exchange_rate 함수 호출 필요)
    "capital_usd": round(
        1_000_000 / exchange_rate, 2
    ),
    "total_portfolio_value_usd": round(
        6_000_000 / exchange_rate, 2
    ),
    # 트레이딩 파라미터
    "max_positions": 10,  # 최대 동시 보유 종목 수
    "atr_mult": 2.0,  # ATR 트레일링 스탑 배수
    "score_threshold": 10.0,  # 데이터 스케일 보정 점수
    
    # 리스크 자금 관리 설정
    "risk_per_trade": 0.015,  # 1회 매매당 전체 자산의 최대 1.5% 손실 허용
    "max_single_position_pct": 0.30,  # 단일 종목 자산의 최대 30% 초과 진입 금지
    # 실전 마찰 비용 설정
    "buy_cost_rate": 0.002,  # 매수 슬리피지(0.1%) + 수수료(0.1%)
    "sell_cost_rate": 0.002,  # 매도 슬리피지(0.1%) + 수수료/거래세(0.1%)
}

# 거래대금 100억 이상 상위 50개 추출
def return_amount_top50(access_token):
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

    # 거래대금 100억 이상인 종목만 추출
    top_symbol = [i['symbol'] for i in ranking.json()['result']['rankings'] if int(i['tradingAmount']) > 10 ** 10] + ['069500']

    return top_symbol

# 거래대금 100억 이상인 종목의 추세추종을 위해 400일치 일봉 데이터 가져오기
def return_candle_info(symbol_list, access_token):
    top50_candles = []

    for symbol in symbol_list:
        before = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%dT00:00:00.000+09:00")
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

            candles = res.json()["result"]["candles"]
            candles = [{**candle, "symbol": symbol} for candle in candles]

            if not candles:
                break

            all_candles.extend(candles)

            # 가장 오래된 캔들보다 1초 이전으로 이동
            oldest = datetime.fromisoformat(candles[-1]["timestamp"])
            before = (oldest - timedelta(seconds=1)).isoformat()

            # 마지막 페이지
            if len(candles) < 50:
                break

            time.sleep(0.1)
        
        if len(all_candles) >= 300:
            top50_candles.extend(all_candles)

    candle_df = (
        pd.DataFrame(top50_candles)
        .drop_duplicates(subset=["timestamp","symbol"])
        .sort_values(["timestamp","symbol"])
        .reset_index(drop=True)
    )

    cols = ["openPrice","highPrice","lowPrice","closePrice","volume"]
    candle_df[cols] = candle_df[cols].astype(float)

    return candle_df

# 400일치 일봉 데이터를 기반으로 추세추종 지표 구현 + 매수 우선순위를 위한 랭킹 만들기
def trend_following_feature(candle_df):
    candle_df["ma20"] = (
        candle_df.groupby("symbol")["closePrice"]
                .transform(lambda x: x.rolling(20).mean())
    )

    candle_df["ma60"] = (
        candle_df.groupby("symbol")["closePrice"]
                .transform(lambda x: x.rolling(60).mean())
    )

    candle_df["ma120"] = (
        candle_df.groupby("symbol")["closePrice"]
                .transform(lambda x: x.rolling(120).mean())
    )

    candle_df["ma_alignment"] = (
        (candle_df["ma20"] > candle_df["ma60"]) &
        (candle_df["ma60"] > candle_df["ma120"])
    ).astype(int)

    # 이동평균 기울기 : 이동평균선이 최근에도 계속 상승하고 있는지
    candle_df["ma20_shift5"] = (
        candle_df.groupby("symbol")["ma20"].shift(5)
    )

    candle_df["ma20_up"] = (
        candle_df["ma20"] > candle_df["ma20_shift5"]
    ).astype(int)

    candle_df["ma60_shift5"] = (
        candle_df.groupby("symbol")["ma60"].shift(5)
    )

    candle_df["ma60_up"] = (
        candle_df["ma60"] > candle_df["ma60_shift5"]
    ).astype(int)

    candle_df["ma120_shift5"] = (
        candle_df.groupby("symbol")["ma120"].shift(5)
    )

    candle_df["ma120_up"] = (
        candle_df["ma120"] > candle_df["ma120_shift5"]
    ).astype(int)

    # 20일 / 252일 최고가 (전일까지)
    candle_df["highest20"] = (
        candle_df.groupby("symbol")["highPrice"]
        .transform(lambda x: x.rolling(20).max().shift(1))
    )

    candle_df["highest252"] = (
        candle_df.groupby("symbol")["highPrice"]
        .transform(lambda x: x.rolling(252).max().shift(1))
    )

    # 돌파 여부
    candle_df["breakout20"] = (
        candle_df["closePrice"] > candle_df["highest20"]
    ).astype(int)

    candle_df["breakout252"] = (
        candle_df["closePrice"] > candle_df["highest252"]
    ).astype(int)

    # 돌파 폭(%)
    candle_df["breakout20_pct"] = (
        (candle_df["closePrice"] - candle_df["highest20"])
        / candle_df["highest20"]
    ) * 100

    candle_df["volume_ma20"] = (
    candle_df.groupby("symbol")["volume"]
             .transform(lambda x: x.rolling(20).mean().shift(1))
    )

    candle_df["volume_ratio"] = (
        candle_df["volume"] / candle_df["volume_ma20"]
    )

    candle_df["valid_breakout"] = (
        (candle_df["breakout20"] == 1) &
        (candle_df["volume_ratio"] >= 1.5)
    ).astype(int)

    # ROC (종목별)
    candle_df["roc20"] = (
        candle_df.groupby("symbol")["closePrice"]
                .pct_change(20)
    )

    candle_df["roc60"] = (
        candle_df.groupby("symbol")["closePrice"]
                .pct_change(60)
    )

    candle_df["roc120"] = (
        candle_df.groupby("symbol")["closePrice"]
                .pct_change(120)
    )

    # 절대 모멘텀
    candle_df["absolute_momentum20"] = (
        candle_df["roc20"] > 0
    ).astype(int)

    candle_df["absolute_momentum60"] = (
        candle_df["roc60"] > 0
    ).astype(int)


    # 52주 신고가 대비 현재가 비율
    candle_df["near_high_ratio"] = (
        candle_df["closePrice"] / candle_df["highest252"]
    )

    # 52주 신고가 갱신 여부(highest252는 이미 전일까지의 최고가)
    candle_df["new_high"] = (
        candle_df["highPrice"] >= candle_df["highest252"]
    ).astype(int)

    # 전일 종가 (종목별)
    candle_df["prev_close"] = (
        candle_df.groupby("symbol")["closePrice"]
                .shift(1)
    )

    # True Range
    candle_df["tr"] = pd.concat([
        candle_df["highPrice"] - candle_df["lowPrice"],
        (candle_df["highPrice"] - candle_df["prev_close"]).abs(),
        (candle_df["lowPrice"] - candle_df["prev_close"]).abs()
    ], axis=1).max(axis=1)

    # ATR 14 (종목별 변동성)
    candle_df["atr14"] = (
        candle_df.groupby("symbol")["tr"]
                .transform(lambda x: x.rolling(14).mean())
    )

    # ATR 비율
    candle_df["atr_ratio"] = (
        candle_df["atr14"] / candle_df["closePrice"]
    )

    # 최근 낙폭 (Drawdown)
    candle_df["drawdown"] = (
        candle_df["closePrice"] / candle_df["highest252"] - 1
    )

    # 종목별 가격 변화
    delta = (
        candle_df.groupby("symbol")["closePrice"]
                .diff()
    )

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    # 종목별 평균 상승폭 / 하락폭 (Wilder 방식)
    avg_gain = (
        gain.groupby(candle_df["symbol"])
            .transform(lambda x: x.ewm(alpha=1/14, adjust=False).mean())
    )

    avg_loss = (
        loss.groupby(candle_df["symbol"])
            .transform(lambda x: x.ewm(alpha=1/14, adjust=False).mean())
    )

    # RSI
    rs = avg_gain / avg_loss

    candle_df["rsi14"] = 100 - (100 / (1 + rs))

    # RSI 파생 지표
    candle_df["rsi_overbought"] = (candle_df["rsi14"] >= 70).astype(int)
    candle_df["rsi_oversold"] = (candle_df["rsi14"] <= 30).astype(int)
    candle_df["rsi_bull"] = (candle_df["rsi14"] >= 50).astype(int)

    candle_df["disparity20"] = (candle_df["closePrice"] / candle_df["ma20"]) * 100

    # 
    candle_df["prev_close_1"] = candle_df.groupby("symbol")["closePrice"].shift(1)
    candle_df["prev_close_2"] = candle_df.groupby("symbol")["closePrice"].shift(2)
    candle_df["is_continuous_down_3d"] = (
        (candle_df["closePrice"] < candle_df["prev_close_1"])
        & (candle_df["prev_close_1"] < candle_df["prev_close_2"])
    ).astype(int)


    rank_cols = [
            "roc20",
            "roc60",
            "roc120",
            "absolute_momentum20",
            "absolute_momentum60",
            "near_high_ratio",
            "volume_ratio",
            "atr_ratio",
            "rsi14",
            "drawdown",
        ]
    
    for col in rank_cols:
        candle_df[col + "_rank"] = candle_df.groupby("timestamp")[col].rank(pct=True)

    # 낮을수록 좋은 것들은 뒤집기
    candle_df["atr_ratio_rank"] = 1 - candle_df["atr_ratio_rank"]
    candle_df["drawdown_rank"] = 1 - candle_df["drawdown_rank"]

    # RSI는 55~70 정도를 선호
    candle_df["rsi_score"] = (
        1 - ((candle_df["rsi14"] - 62).abs() / 62)
    ).clip(0, 1)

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

    # 매수 전 대장주 종목 추출
    candle_df['daily_score'] = (
        5 * candle_df['roc120_rank']  # 장기 우상향 주도주
        + 4 * candle_df['roc60_rank']
        + 3 * candle_df['volume_ratio_rank']  # 전일 거래량 폭발
        + 2 * candle_df['near_high_ratio_rank']
        + 1 * candle_df['drawdown_rank']
    )

    return candle_df

# 주식 종목 이름 찾기
def find_stock_name(symbol, access_token):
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

# 현재 보유 종목 정보 가져오기
def my_assets_info(access_token, current_date, exchange_rate):

    my_assets = requests.get(
        "https://openapi.tossinvest.com/api/v1/holdings",
        headers={
        "X-Tossinvest-Account": "1",
        "Authorization": f"Bearer {access_token}"
        },
    ).json()['result']['items']

    with engine.connect() as conn:
        # SQLAlchemy에서는 SQL문 작성 시 text()로 감싸주는 것이 안전합니다.
        query = text("SELECT 종목코드, 최초매수일 FROM current_prescription")
        db_cp = conn.execute(query).fetchall()

    purchase_date_map = {row[0]: (current_date - row[1]).days for row in db_cp}

    for item in my_assets:
        item['purchaseDate'] = purchase_date_map.get(item['symbol'])

    my_invest_price = 0
    my_assets_price = 0
    for i in my_assets:
        if i['marketCountry'] == 'US':
            my_invest_price += round(float(i['marketValue']['purchaseAmount']),2) * exchange_rate
            my_assets_price += round(float(i['marketValue']['amount']),2) * exchange_rate
        else:
            my_invest_price += float(i['marketValue']['purchaseAmount']) 
            my_assets_price += float(i['marketValue']['amount']) 


    portfolio_kr = [i for i in my_assets if i['marketCountry'] == 'KR']
    portfolio_us = [i for i in my_assets if i['marketCountry'] == 'US']
    asset_count = len(my_assets)

    return portfolio_kr, portfolio_us, asset_count, my_invest_price, my_assets_price

# 계좌 번호 조회
def account_info(access_token):
    account_info = requests.get(
        "https://openapi.tossinvest.com/api/v1/accounts",
        headers={
        "Authorization": f"Bearer {access_token}"
        }
    )

    account_num = account_info.json()['result'][0]['accountNo']
    return account_num

# 계좌 잔고 - KRW
def rate_limit_krw(access_token):
    rate_limit_krw = requests.get(
        "https://openapi.tossinvest.com/api/v1/buying-power",
        headers={
        "X-Tossinvest-Account": "1",
        "Authorization": f"Bearer {access_token}"
        },
        params={
        "currency": "KRW"
        }
    ).json()

    krw = rate_limit_krw['result']['cashBuyingPower']
    return krw

# 계좌 잔고 - USD
def rate_limit_usd(access_token):
    rate_limit_usd = requests.get(
        "https://openapi.tossinvest.com/api/v1/buying-power",
        headers={
        "X-Tossinvest-Account": "1",
        "Authorization": f"Bearer {access_token}"
        },
        params={
        "currency": "USD"
        }
    ).json()

    usd = rate_limit_usd['result']['cashBuyingPower']
    return usd

# 주식 매매 기록 조회 
def buy_sell_record(access_token):
    time.sleep(0.1)
    order_history = requests.get(
        "https://openapi.tossinvest.com/api/v1/orders",
        headers={
        "X-Tossinvest-Account": "1",
        "Authorization": f"Bearer {access_token}"
        },
        params={
        "status": "CLOSED",
        "limit": "100",
        }
    ).json()['result']

    cnt = 0
    nextCursor = order_history['nextCursor']
    all_order_history = order_history['orders']

    while True:
        if cnt >= 1 and nextCursor == None:
            break
        time.sleep(0.1)
        order_history2 = requests.get(
            "https://openapi.tossinvest.com/api/v1/orders",
            headers={
            "X-Tossinvest-Account": "1",
            "Authorization": f"Bearer {access_token}"
            },
            params={
            "status": "CLOSED",
            "limit": "100",
            "cursor" : f"{nextCursor}"
            }
        ).json()['result']

        all_order_history += order_history2['orders']
        cnt += 1
        nextCursor = order_history2['nextCursor']

    all_order_history = [[i['symbol'], i['side'], i['execution']['filledQuantity'],
        i['execution']['averageFilledPrice'], i['execution']['filledAmount'],
        i['execution']['commission'], i['execution']['tax'], i['execution']['filledAt'].split('T')[0]] 
        for i in all_order_history if i['status'] == 'FILLED']

    df = pd.DataFrame(all_order_history, columns=['symbol','side','filledQuantity', 'averageFilledPrice',
                        'filledAmount', 'commission', 'tax', 'filledAt'])

    numeric_cols = [
    'filledQuantity', 'averageFilledPrice',
    'filledAmount', 'commission', 'tax']

    df[numeric_cols] = df[numeric_cols].apply(pd.to_numeric)
    df['filledAt_dt'] = pd.to_datetime(df['filledAt'])

    return df

# 손익비, 수익률 계산
def return_pm(trade_df):
    plus_cnt, minus_cnt = 0, 0
    plus_money, minus_money = 0, 0

    for idx,row in trade_df.iterrows():
        if row['통화'] == 'KRW':
            if row['손익률'] > 0:
                plus_cnt += 1
                plus_money += row['환율전환 후 손익금액']
            else:
                minus_cnt += 1
                minus_money += row['환율전환 후 손익금액']
        elif row['통화'] == 'USD':
            if row['손익률'] > 0:
                plus_cnt += 1
                plus_money += row['환율전환 후 손익금액'] 
            else:
                minus_cnt += 1
                minus_money += row['환율전환 후 손익금액'] 

    return plus_cnt, minus_cnt, plus_money, minus_money

# 최고, 최악 손익 종목 정보 -> 최고 수익 종목, 수익금액, 최악 손실 종목, 손실금액
def return_bw_profit_info(trade_df):
    profit_margin_df = trade_df.groupby('종목명').agg({'환율전환 후 손익금액': 'sum'}).reset_index()

    # 최대 / 최소 행 전체 가져오기
    max_row = profit_margin_df.loc[profit_margin_df['환율전환 후 손익금액'].idxmax()]
    min_row = profit_margin_df.loc[profit_margin_df['환율전환 후 손익금액'].idxmin()]

    best_profit_name = max_row['종목명']
    best_profit= int(max_row['환율전환 후 손익금액'])
    worst_profit_name = min_row['종목명']
    worst_profit = int(min_row['환율전환 후 손익금액'])

    return best_profit_name, best_profit, worst_profit_name, worst_profit

# 현재 보유 종목코드 list, [종목코드, 종목명, KO/US, 평균매수가, 현재보유수량] 반환
def current_my_assets(access_token): 

    # 현재 내가 보유하고 있는 종목 데이터 가져오기
    my_assets = requests.get(
        "https://openapi.tossinvest.com/api/v1/holdings",
        headers={
        "X-Tossinvest-Account": "1",
        "Authorization": f"Bearer {access_token}"
        },
    ).json()['result']['items']

    # 종목코드, 종목명, 최초매수일, KOUS, 평균매수가, 현재보유수량
    my_assets_detail = pd.DataFrame([{
    '종목코드' : i['symbol'],  
    '종목명' : i['name'], 
    'KOUS' : i['marketCountry'], 
    '평균매수가' : float(i['averagePurchasePrice']),
    '실제매수가' : (float(i['marketValue']['purchaseAmount']) + float(i['cost']['commission'])) / float(i['quantity']),
    '현재보유수량' : float(i['quantity'])} for i in my_assets])

    my_assets_symbol_list = list(my_assets_detail['종목코드'])

    return my_assets_symbol_list, my_assets_detail

# 현재까지 거래한 모든 주식 매매 내역 불러오기
def return_all_order_record(access_token):
    cnt = 0
    nextCursor = None
    all_order_history = []

    while True:
        if cnt >= 1 and nextCursor == None:
            break
        time.sleep(0.1)
        order_history = requests.get(
            "https://openapi.tossinvest.com/api/v1/orders",
            headers={
            "X-Tossinvest-Account": "1",
            "Authorization": f"Bearer {access_token}"
            },
            params={
            "status": "CLOSED",
            "limit": "100",
            "cursor" : nextCursor
            }
        ).json()['result']

        all_order_history += order_history['orders']
        cnt += 1
        nextCursor = order_history['nextCursor']

    all_order_history = [[i['symbol'], 
                        i['currency'],
                        i['side'], 
                        float(i['execution']['filledQuantity']),
                        round(float(i['execution']['averageFilledPrice']),2), 
                        round(float(i['execution']['filledAmount']),2),
                        round(float(i['execution']['commission']),2), 
                        round(float(i['execution']['tax']),2), 
                        i['execution']['filledAt']] 
        for i in all_order_history if i['status'] == 'FILLED']

    all_order_history = pd.DataFrame(all_order_history, columns=['symbol','currency','side','filledQuantity', 'averageFilledPrice',
                        'filledAmount', 'commission', 'tax', 'filledAt'])

    numeric_cols = [
    'filledQuantity', 'averageFilledPrice',
    'filledAmount', 'commission', 'tax']

    all_order_history[numeric_cols] = all_order_history[numeric_cols].apply(pd.to_numeric)
    all_order_history['filledAt'] = pd.to_datetime(all_order_history['filledAt'])

    return all_order_history

# 손익률 계산 후 df 반환
def return_trade_df(all_order_history, access_token, user_id):

    # KST 타임존 설정
    KST = timezone(timedelta(hours=9))
    current_day = datetime.now(KST)

    trade_df = []

    # 그룹별로 주식 매매내역 확인
    for group, group_data in all_order_history.groupby('symbol'):
        group_data = group_data.sort_values(by='filledAt').reset_index(drop=True)

        buy_date, sell_date = None, None  # 매수/매도 날짜
        buy_price, sell_price = 0, 0      # 매수/매도 총금액
        buy_cnt, sell_cnt = 0, 0          # 매수/매도 수량
        commision = 0                      # 수수료 및 세금 합계

        for idx, row in group_data.iterrows():
            # 1. 매수 주문 처리
            if row['side'] == 'BUY':
                if buy_date is None:  # 첫 번째 매수일 기록
                    buy_date = row['filledAt']
                buy_price += row['filledAmount']
                buy_cnt += row['filledQuantity']
                commision += row['commission'] + row['tax']

            # 2. 매도 주문 처리
            elif row['side'] == 'SELL':
                if buy_date is not None:  # 매수 내역이 존재하는 경우
                    sell_date = row['filledAt']
                    sell_price += row['filledAmount']
                    sell_cnt += row['filledQuantity']
                    commision += (row['commission'] + row['tax'])

                    # 모든 수량을 매도했는지 확인 (완청)
                    if buy_cnt > 0 and (buy_cnt - sell_cnt < 1e-4):
                        profit_loss = sell_price - buy_price - commision
                        profit_loss_percentage = (profit_loss / buy_price) * 100 if buy_price != 0 else 0

                        trade_df.append({
                            '종목코드': group,
                            '통화': row['currency'],
                            '종목명': find_stock_name(group, access_token),
                            '매수일': buy_date,
                            '매도일': sell_date,
                            '보유기간': (sell_date - buy_date).days,
                            '매도수량': sell_cnt,
                            '손익금액': round(profit_loss, 2),
                            '손익률': round(profit_loss_percentage, 2)
                        })

                        # 완전 매도 후 변수 초기화
                        buy_date = None
                        sell_date = None
                        buy_price, buy_cnt = 0, 0
                        sell_price, sell_cnt = 0, 0
                        commision = 0

        # 3. 해당 종목의 모든 주문 내역 순회가 끝난 후 잔여 수량 확인
        remaining_cnt = buy_cnt - sell_cnt
        if remaining_cnt > 1e-4 and buy_date is not None:
            last_row = group_data.iloc[-1]

            trade_df.append({
                '종목코드': group,
                '통화': last_row['currency'],
                '종목명': find_stock_name(group, access_token),
                '매수일': buy_date,
                '매도일': '-',
                '보유기간': (current_day - buy_date).days,
                '매도수량': 0,
                '손익금액': 0,
                '손익률': 0
            })

    trade_df = pd.DataFrame(trade_df)

    if not trade_df.empty:
        # 종목명 매핑
        unique_symbols = trade_df['종목코드'].unique()
        stock_map = {symbol: find_stock_name(symbol, access_token) for symbol in unique_symbols}
        trade_df['종목명'] = trade_df['종목코드'].map(stock_map)

        # 유저ID 추가
        trade_df['유저ID'] = user_id

        # '잔여수량' 컬럼을 포함하여 최종 출력
        trade_df = trade_df[['유저ID', '종목코드', '통화', '종목명', '매수일', '매도일', '보유기간', '매도수량', '손익금액', '손익률']]

        return trade_df

# 매수 후 최고가 구하기
def return_max_price(access_token, symbol, my_portfolio):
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
            first_buy_date = str(my_portfolio[my_portfolio['종목코드'] == f'{symbol}']['최초매수일'].iloc[0]).split(' ')[0]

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
      headers={
        "Authorization": f"Bearer {access_token}"
      },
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

# 현재 내가 보유하고 있는 주식 정보(current_prescription에 insert하기 위해)
def return_my_portfolio(access_token, my_assets_detail, trade_df, user_id):
    my_portfolio = pd.merge(my_assets_detail, trade_df[(trade_df['매도일'] == '-')][['종목코드','매수일']])
    my_portfolio['유저ID'] = user_id
    my_portfolio = my_portfolio.rename(columns={'매수일':'최초매수일'})

    my_portfolio['진입후최고가'] = my_portfolio['종목코드'].apply(
        lambda symbol: return_max_price(access_token, symbol, my_portfolio)
    )

    my_portfolio['손절가'] = my_portfolio['종목코드'].apply(
        lambda symbol: return_stop_price(access_token, symbol, config, current_date)
    )

    my_portfolio = my_portfolio[['유저ID','종목코드','종목명','최초매수일','KOUS','평균매수가','실제매수가','현재보유수량','진입후최고가','손절가']]
    my_portfolio['최종갱신일시'] = datetime.now()

    return my_portfolio

# 신규 유저 가입 시 기존 거래 정보 및 현재 보유 주식 정보 저장
def insert_new_user_order_info(access_token, user_id):
    # 토스증권 API를 위한 토큰 발급
    my_assets_symbol, my_assets_detail = current_my_assets(access_token)
    print(f"현재 보유 종목코드: {my_assets_symbol}")

    # 현재까지 거래한 모든 주식 매매 내역 불러오기
    all_order_history = return_all_order_record(access_token)
    print(f"전체 거래 내역: {len(all_order_history)}건")

    # 손익률 계산
    trade_df = return_trade_df(all_order_history, access_token, user_id)
    print(f"거래_df shape: {trade_df.shape[0]}")

    # 현재 보유 종목
    my_portfolio = return_my_portfolio(access_token, my_assets_detail, trade_df, user_id)
    print(f"내 포트폴리오 shape: {my_portfolio.shape[0]}")
    # 현재 내 포트폴리오를 DB에 저장
    mp_cols = ", ".join(my_portfolio.columns)
    mp_params = ", ".join([f":{col}" for col in my_portfolio.columns])

    portfolio_data = my_portfolio.to_dict(orient="records")

    td_cols = ", ".join(trade_df.columns)
    td_params = ", ".join([f":{col}" for col in trade_df.columns])

    trade_df = trade_df[(~trade_df['종목코드'].isin(my_assets_symbol)) & (trade_df['매도일'] != '-')]
    trade_df = trade_df.to_dict(orient="records")
    
    with engine.begin() as conn:
        # 현재 보유하고 있는 주식 종목 for 최초매수일 계산 줄이기 위해
        query1 = text(f"INSERT INTO current_prescription ({mp_cols}) VALUES ({mp_params})")
        conn.execute(query1, portfolio_data)

        query2 = text(f"INSERT INTO prescription_history ({td_cols}) VALUES ({td_params})")
        conn.execute(query2, trade_df)
