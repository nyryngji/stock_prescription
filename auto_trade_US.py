from func import * 
from db import *


current_date = datetime.today().strftime('%Y-%m-%d')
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

# 거래대금 100억 이상인 상위 종목만 추출
def return_us_top_symbol(access_token):
    ranking = requests.get(
        "https://openapi.tossinvest.com/api/v1/rankings",
        headers={
        "Authorization": f"Bearer {access_token}"
        },
        params={
        "type": "MARKET_TRADING_AMOUNT",
        "marketCountry": "US",
        "duration": "1d",
        "excludeInvestmentCaution": "false",
        "count": "50"
        }
    )

    top_symbol = [i['symbol'] for i in ranking.json()['result']['rankings'] if int(i['tradingAmount']) > 10 ** 10] + ['SPY']

    return top_symbol

# 추세추종을 위한 상위 종목의 52주 일봉 데이터 추출
def return_candle_info(current_date, symbol_list, access_token, n_day=260):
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
        
        # 5개 이상 쌓인 경우만 결과에 추가
        if len(all_candles) >= 15:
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

# 52주 일봉 데이터를 기반으로 추세추종 로직 적용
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

    candle_df = candle_df.sort_values('timestamp')

    return candle_df

# 미국 장 파악 -> 하락장인지 불장인지
def return_spy_status(daily_candle_df):
    market_df = daily_candle_df[daily_candle_df["symbol"] == 'SPY'].copy()

    if not market_df.empty:
        market_status = market_df["closePrice"] >= market_df["ma20"]
        return market_status.iloc[0]

# 살 종목 고르기
def choose_buy_stock(config, my_assets_cnt, daily_candle_df, is_market_bull):
    open_slots = config['max_positions'] - my_assets_cnt
    universe = pd.DataFrame()
    candidates = []

    # 만약 장이 좋으면
    if open_slots > 0 and is_market_bull:
        universe = daily_candle_df[
            ((daily_candle_df["volume"] > 10**7) | (daily_candle_df["ma_alignment"] == 1)) & (daily_candle_df['symbol'] != '069500')
        ]

    for idx, row in universe.iterrows():

        upper_shadow = (row["highPrice"] - row["closePrice"]) / row["closePrice"]
        prev_c = row.get("prev_close", row["closePrice"])
        daily_return = ((row["closePrice"] - prev_c) / prev_c if prev_c > 0 else 0)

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
            candidates.append(row['symbol'])

    candidates.sort(key=lambda x: x[2], reverse=True)
    selected = candidates[:open_slots]
    return selected

# 체결가 구하기
def return_buy_price(access_token, symbol):
  buy_price = requests.get(
      "https://openapi.tossinvest.com/api/v1/orderbook",
      headers={
        "Authorization": f"Bearer {access_token}"
      },
      params={
        "symbol": f"{symbol}"
      }
  ).json()['result']['asks'][0]['price']

  return float(buy_price)

# 매수 함수
def buy_func(access_token, daily_candle_df, buy_stock_symbol, config):
    will_buy = daily_candle_df[daily_candle_df['symbol'].isin(buy_stock_symbol)]
    trade_info_list = []
    for idx, row in will_buy.iterrows():
        c_atr = round(row["atr14"],2) # 변동성(달러)
        entry_p = row["closePrice"] # 종가

        # 1회 손절 시 계좌 전체의 1.5% 손실로 고정
        stop_distance = c_atr * config['atr_mult']  # 1주당 위험금액(주식 1주를 샀을 때 내가 감당할 최대 손실 금액 - 달러)
        # VOO가 한 700달러 하는데 내가 1주를 샀을 때 최대 감당할 손실 금액은 15달러

        # 만약 위험금액이랑 종가가 다 0달러 초과면:
        if stop_distance > 0 and entry_p > 0:
            max_risk_amount = round(config['total_portfolio_value_usd'] * config['risk_per_trade'],2) # 최대 손실 감수 금액 ex)63달러
            shares = round(max_risk_amount / stop_distance, 2) # 매수 수량()
            calculated_invest_amount = shares * entry_p

            # 한 종목당 최대 투자할 수 있는 금액 
            max_cap_amount = config['total_portfolio_value_usd'] * config['max_single_position_pct']

            cash_per_slot = config['capital_usd'] / config['open_slots'] if config['open_slots'] > 0 else 0

            # 한 종목당 최대 투자할 수 있는 금액과 살 수 있는 금액을 비교해서 더 작은 금액 선택
            target_invest_amount = min(calculated_invest_amount, max_cap_amount, cash_per_slot)    

            if target_invest_amount > 0 and config['capital_usd'] > target_invest_amount: 
                # 매수 때리기

                config['capital_usd'] -= target_invest_amount

                with engine.begin() as conn:
                    query = text("""
                        INSERT INTO buy_trade_log
                        (유저ID, 종목코드, 통화, 종목명, 거래유형, 거래일, 거래단가, 실제투자금액, 거래수량, 수수료)
                        VALUES (:유저ID, :종목코드, :통화, :종목명, :거래유형, :거래일, :거래단가, :실제투자금액, :거래수량, :수수료)
                    """)

                    trade_info = {
                        "유저ID" : config['user_id'],
                        "종목코드" : row['symbol'],
                        "통화" : 'USD',
                        "종목명" : find_stock_name(row['symbol'], access_token),
                        "거래유형" : "BUY",
                        "거래일" : datetime.today(),
                        "거래단가" : return_buy_price(access_token, row['symbol']),
                        "실제투자금액" : target_invest_amount,
                        "거래수량" : shares,
                        "수수료" : target_invest_amount * 0.001 if target_invest_amount > 10 else 0,
                    }
            
                    conn.execute(query, trade_info)
                    trade_info_list.append(trade_info)

    return trade_info_list

# 매수 최종 단계
def buy_all_phase(config, access_token, current_date, n_day):
    us_top_symbol = return_us_top_symbol(access_token)
    my_assets_symbol, _ = current_my_assets(access_token) 

    amount_us_top50_candle_df = return_candle_info(current_date, us_top_symbol, access_token, n_day)
    amount_us_top50_candle_df = trend_following_feature(amount_us_top50_candle_df)

    config["open_slots"] = config['max_positions'] - len(my_assets_symbol)

    daily_candle_df = amount_us_top50_candle_df[amount_us_top50_candle_df['timestamp'] == amount_us_top50_candle_df['timestamp'].max()]

    daily_candle_df.sort_values('daily_score', ascending=False)[['timestamp','symbol','daily_score']].head(5)

    daily_candle_df["disparity20"] = (daily_candle_df["closePrice"] / daily_candle_df["ma20"]) * 100

    daily_candle_df["prev_close_1"] = daily_candle_df.groupby("symbol")["closePrice"].shift(1)
    daily_candle_df["prev_close_2"] = daily_candle_df.groupby("symbol")["closePrice"].shift(2)
    daily_candle_df["is_continuous_down_3d"] = (
        (daily_candle_df["closePrice"] < daily_candle_df["prev_close_1"])
        & (daily_candle_df["prev_close_1"] < daily_candle_df["prev_close_2"])
    ).astype(int)

    my_assets_cnt = len(my_assets_symbol)

    is_market_bull = return_spy_status(daily_candle_df)

    buy_stock_symbol = choose_buy_stock(config, my_assets_cnt, daily_candle_df, is_market_bull)
    buy_stock_symbol = buy_stock_symbol[:config['open_slots']]

    trade_info_list = buy_func(access_token, daily_candle_df, buy_stock_symbol, config)
    return trade_info_list

# 매도 최종 단계 - VOO나 배당주 같은 장투용은 제외
def sell_all_phase(access_token, config, current_date, user_id, n_day):
    us_top_symbol = return_us_top_symbol(access_token)
    my_assets_symbol, _ = current_my_assets(access_token) 

    amount_us_top50_candle_df = return_candle_info(current_date, us_top_symbol, access_token, n_day)
    amount_us_top50_candle_df = trend_following_feature(amount_us_top50_candle_df)

    my_assets_candle_df = return_candle_info(current_date, my_assets_symbol, access_token, n_day)
    my_assets_candle_df = trend_following_feature(my_assets_candle_df)

    config["open_slots"] = config['max_positions'] - len(my_assets_symbol)

    daily_candle_df = amount_us_top50_candle_df[amount_us_top50_candle_df['timestamp'] == amount_us_top50_candle_df['timestamp'].max()]

    daily_candle_df.sort_values('daily_score', ascending=False)[['timestamp','symbol','daily_score']].head(5)

    daily_candle_df["disparity20"] = (daily_candle_df["closePrice"] / daily_candle_df["ma20"]) * 100

    daily_candle_df["prev_close_1"] = daily_candle_df.groupby("symbol")["closePrice"].shift(1)
    daily_candle_df["prev_close_2"] = daily_candle_df.groupby("symbol")["closePrice"].shift(2)
    daily_candle_df["is_continuous_down_3d"] = (
        (daily_candle_df["closePrice"] < daily_candle_df["prev_close_1"])
        & (daily_candle_df["prev_close_1"] < daily_candle_df["prev_close_2"])
    ).astype(int)

    my_daily_assets = my_assets_candle_df[my_assets_candle_df['timestamp'] == my_assets_candle_df['timestamp'].max()]

    with engine.begin() as conn:
        query = text("SELECT * FROM current_prescription WHERE 유저ID = :user_name")

        my_current_p = conn.execute(query, {"user_name": user_id}).fetchall()

    x = pd.DataFrame(my_current_p)

    trade_logs = []

    for _, row in my_daily_assets.iterrows(): 
        my_cp_row = x[x['종목코드'] == row['symbol']].iloc[0]

        positions = {
            'highest_price' : my_cp_row['진입후최고가'],
            'stop_price' : my_cp_row['손절가'],
            'entry_price' : my_cp_row['평균매수가'],
            'real_entry_price' : my_cp_row['실제매수가'],
            'invest_amount' : my_cp_row['현재보유수량']
        }

        c_close = row["closePrice"]
        c_high = row["highPrice"]
        c_atr = row["atr14"]
        c_ma20 = row["ma20"]
        feature_score = row.get("score", 0)

        # 1. 트레일링 스탑 갱신
        if c_high > positions["highest_price"]:
            positions["highest_price"] = c_high
            positions["stop_price"] = max(
                positions["stop_price"], c_high - (c_atr * config['atr_mult'])
            )

        # 2. 매도 조건 체크
        s1 = c_close < positions["stop_price"]  # ATR 스탑 이탈
        s2 = c_close < c_ma20  # 20일선 이탈
        s3 = row["is_continuous_down_3d"] == 1  # 3일 연속 하락
        s4 = row["rsi_overbought"] == 1  # RSI 과매수

        ret_from_entry = (c_close - positions["entry_price"]) / positions["entry_price"]
        ma_vol = row.get("volume_ma20", row["volume"])
        is_volume_dump = row["volume"] >= (ma_vol * 1.5)

        # 스마트 하드스탑 -7%로 강화 (손실 축소)
        s5_smart_stop = (ret_from_entry <= -0.07) and is_volume_dump

        m_count = sum([s1, s2, s3 * 2, s4, s5_smart_stop])
        should_sell = (
            (m_count >= 3)
            or (m_count == 2 and feature_score < config['score_threshold'])
            or s5_smart_stop
        )

        if should_sell:
            real_exit_price = c_close * (1 - config['sell_cost_rate'])

            ret = (
                real_exit_price - positions["real_entry_price"]
            ) / positions["real_entry_price"]
            
            realized_amount = positions["invest_amount"] * (1 + ret)
            profit_loss = realized_amount - positions["invest_amount"]

            config['capital'] += realized_amount

            reasons = []
            if s1:
                reasons.append("ATR스탑")
            if s2:
                reasons.append("20일선이탈")
            if s3:
                reasons.append("3일연속하락")
            if s4:
                reasons.append("RSI과매수")
            if s5_smart_stop:
                reasons.append("거래량폭발-7%손절")

            trade_logs.append(
                {
                    "종목코드": row['symbol'],
                    "통화" : "USD",
                    "매수일자": my_cp_row["최초매수일"],
                    "매도일자": current_date,
                    "보유일수": (
                        pd.to_datetime(current_date) - pd.to_datetime(my_cp_row["최초매수일"])
                    ).days,
                    "기준매수가": float(positions["entry_price"]),
                    "실전매수가": float(positions["real_entry_price"]),
                    "기준매도가": float(c_close),
                    "실전매도가": float(real_exit_price),
                    "투자금액": positions["real_entry_price"],
                    "손익금액": profit_loss,
                    "수익률(%)": round(ret * 100, 2),
                    "매도사유": "/".join(reasons) if reasons else "조건충족",
                }
            )

    return trade_logs

