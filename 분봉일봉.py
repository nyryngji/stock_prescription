from datetime import datetime
from datetime import time as dt_time
import time
from apscheduler.schedulers.background import BackgroundScheduler
import numpy as np
import pandas as pd
import pyodbc
import requests

INIT_CAPITAL = 10_000_000  # 초기 자본금 1,000만 원
MAX_POSITIONS = 5  # 최대 동시 보유 종목 수
ATR_MULT = 2.0  # ATR 트레일링 스탑 배수
RISK_PER_TRADE = 0.015  # 1회 매매당 계좌 자산의 1.5% 리스크 고정
MAX_SINGLE_POSITION_PCT = 0.30  # 단일 종목 최대 30% 비중
BUY_COST_RATE = 0.00115  # 매수 슬리피지+수수료
SELL_COST_RATE = 0.0030  # 매도 슬리피지+수수료/세금

capital = INIT_CAPITAL
positions = {}  
trade_logs = []
confirmed_hubo = []
stock_top3_code = []
final_hubo = []

# DB 연결
conn = pyodbc.connect(
    'DRIVER={ODBC Driver 17 for SQL Server};'
    'SERVER=localhost;'
    'DATABASE=stockhunter;'
    'Trusted_Connection=yes;'
)
cursor = conn.cursor()


# 1. Source 2 기반 실시간 수집 모듈 (Toss API)

def hubo1():
    stock_rank = 'https://wts-cert-api.tossinvest.com/api/v2/dashboard/wts/overview/ranking'
    headers = {'User-Agent': 'Mozilla/5.0', 'Content-Type': 'application/json'}

    money_standard = {
        'id': 'biggest_total_amount',
        'filters': [
            'KRX_MANAGEMENT_STOCK',
            'MARKET_CAP_GREATER_THAN_50M',
            'STOCKS_PRICE_GREATER_THAN_ONE_DOLLAR',
        ],
        'duration': 'realtime',
        'tag': 'all',
    }
    high_standard = {
        'id': 'heavy_soar',
        'filters': [
            'KRX_MANAGEMENT_STOCK',
            'MARKET_CAP_GREATER_THAN_50M',
            'STOCKS_PRICE_GREATER_THAN_ONE_DOLLAR',
        ],
        'duration': '1d',
        'tag': 'all',
    }

    try:
        r_money = requests.post(
            stock_rank, json=money_standard, headers=headers
        ).json()
        r_high = requests.post(
            stock_rank, json=high_standard, headers=headers
        ).json()

        stock_top_money = r_money['result']['products'][:10]
        stock_top_high = r_high['result']['products'][:30]

        money_name = [i['name'] for i in stock_top_money]
        high_name = [i['name'] for i in stock_top_high]
        hubo_name = set(money_name).intersection(set(high_name))

        hubo = [
            [i['productCode'], i['name'], i['logoImageUrl']]
            for i in stock_top_money
            if i['price']['tossSecuritiesAmount'] > (10**8)
            and i['name'] in hubo_name
        ]
        return hubo
    except Exception as e:
        print(f'[Error hubo1]: {e}')
        return []


def hubo2(hubo):
    headers = {'User-Agent': 'Mozilla/5.0'}
    hubo_info = []
    new_hubo_info = []

    for info in hubo:
        productCode, name, logoImageUrl = info
        url = f'https://wts-info-api.tossinvest.com/api/v1/c-chart/kr-s/{productCode}/min:1?count=1&useAdjustedRate=true'
        try:
            res = requests.get(url, headers=headers).json()
            candle = res['result']['candles'][0]
            if (candle['high'] - candle['close']) / candle['high'] <= 0.1:
                hubo_info.append(
                    {
                        'productCode': productCode,
                        'name': name,
                        'logoImageUrl': logoImageUrl,
                    }
                    | candle
                    | {'now_rank': 0, 'rank_duration': 0, 'score': 0}
                )
        except:
            continue

    for stock in hubo_info:
        url = f'https://wts-info-api.tossinvest.com/api/v1/stock-infos/header/{stock["productCode"]}'
        try:
            res = requests.get(url, headers=headers).json()
            sections = res['result']['sections']
            tradingStrength = (
                sections[-1].get('tradingStrength', 100) if sections else 100
            )

            return_rate = round(
                (stock['close'] - stock['base']) / stock['base'], 2
            )
            drop_from_high = round(
                (stock['high'] - stock['close']) / stock['high'], 2
            )

            if (
                return_rate >= 0.05
                and drop_from_high <= 0.05
                and tradingStrength >= 80
            ):
                new_hubo_info.append(stock)
        except:
            continue

    return new_hubo_info


def hubo3(new_hubo_info):
    headers = {'User-Agent': 'Mozilla/5.0'}
    final_hubo = []

    for stock in new_hubo_info:
        try:
            url_1m = f'https://wts-info-api.tossinvest.com/api/v1/c-chart/kr-s/{stock["productCode"]}/min:1?count=2&useAdjustedRate=true'
            data_1m = requests.get(url_1m, headers=headers).json()['result'][
                'candles'
            ]

            url_ask = f'https://wts-info-api.tossinvest.com/api/v1/stock-infos/header/{stock["productCode"]}'
            data_ask = requests.get(url_ask, headers=headers).json()

            gap = (data_1m[0]['open'] - stock['close']) / stock['close']
            value_growth = (data_1m[0]['volume'] * data_1m[0]['close']) / 1e8

            rank = data_ask['result']['sections'][-2].get('ranking', 100)
            stock['now_rank'] = rank if rank else 100

            if rank and rank <= 10:
                stock['rank_duration'] += 1

            rank_score = (1 / stock['now_rank']) * 100
            score = (
                (rank_score * 0.4)
                + (value_growth * 0.3)
                + (stock['rank_duration'] * 0.2)
                + (gap * 0.1)
            )
            stock['score'] = round(score, 2)
            final_hubo.append(stock)
        except:
            continue

    return final_hubo


# ==========================================
# 2. Source 1 기반 지표 계산 & 매매 엔진
# ==========================================
def calculate_indicators(df):
    """실시간 수집된 N개의 1분봉 Dataframe을 기반으로 기술적 지표 계산"""
    if len(df) < 20:
        return df  # 최소 데이터 부족 시 스킵

    # 이동평균
    df['ma20'] = df['closePrice'].rolling(20).mean()
    df['disparity20'] = (df['closePrice'] / df['ma20']) * 100

    # ATR (14)
    df['prev_close'] = df['closePrice'].shift(1)
    df['tr'] = np.maximum(
        df['highPrice'] - df['lowPrice'],
        np.maximum(
            (df['highPrice'] - df['prev_close']).abs(),
            (df['lowPrice'] - df['prev_close']).abs(),
        ),
    )
    df['atr14'] = df['tr'].rolling(14).mean()

    # 3연속 하락 여부
    df['prev_close_2'] = df['closePrice'].shift(2)
    df['is_continuous_down_3d'] = (
        (df['closePrice'] < df['prev_close'])
        & (df['prev_close'] < df['prev_close_2'])
    ).astype(int)

    # RSI (14)
    delta = df['closePrice'].diff()
    gain = (delta.where(delta > 0, 0)).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
    rs = gain / loss
    df['rsi14'] = 100 - (100 / (1 + rs))
    df['rsi_overbought'] = (df['rsi14'] >= 70).astype(int)

    # 거래량 이평
    df['volume_ma20'] = df['volume'].rolling(20).mean()

    return df


def run_trading_strategy(code, current_df, score):
    """1분마다 실행되는 매수/매도 판정 핵심 알고리즘"""
    global capital, positions, trade_logs

    if current_df.empty or len(current_df) < 20:
        return

    df_calc = calculate_indicators(current_df.copy())
    latest = df_calc.iloc[-1]  # 가장 최근 1분봉 데이터

    c_close = latest['closePrice']
    c_high = latest['highPrice']
    c_atr = latest['atr14'] if not np.isnan(latest['atr14']) else c_close * 0.01
    c_ma20 = latest['ma20']
    c_vol = latest['volume']
    c_vol_ma20 = (
        latest['volume_ma20']
        if not np.isnan(latest['volume_ma20'])
        else c_vol
    )

    # ----------------------------------------------------
    # PART 1. 보유 종목 매도 검사 (Source 1 연동)
    # ----------------------------------------------------
    if code in positions:
        pos = positions[code]

        # 1. 트레일링 스탑 갱신
        if c_high > pos['highest_price']:
            pos['highest_price'] = c_high
            pos['stop_price'] = max(
                pos['stop_price'], c_high - (c_atr * ATR_MULT)
            )

        # 2. 매도 조건 체크
        s1 = c_close < pos['stop_price']  # ATR 스탑 이탈
        s2 = c_close < c_ma20  # MA20 이탈
        s3 = latest['is_continuous_down_3d'] == 1  # 3연속 음봉
        s4 = latest['rsi_overbought'] == 1  # 과매수
        is_volume_dump = c_vol >= (c_vol_ma20 * 1.5)
        ret_from_entry = (c_close - pos['entry_price']) / pos['entry_price']
        s5_smart_stop = (ret_from_entry <= -0.03) and is_volume_dump  # 분봉 손절 -3%

        m_count = sum([s1, s2, s3 * 2, s4, s5_smart_stop])
        should_sell = m_count >= 2 or s5_smart_stop

        if should_sell:
            real_exit_price = c_close * (1 - SELL_COST_RATE)
            ret = (
                real_exit_price - pos['real_entry_price']
            ) / pos['real_entry_price']
            realized_amount = pos['invest_amount'] * (1 + ret)
            profit_loss = realized_amount - pos['invest_amount']

            capital += realized_amount
            print(
                f'🔴 [매도 실행] {code} | 수익률: {round(ret * 100, 2)}% | 손익: {int(profit_loss):,}원'
            )

            del positions[code]
            return

    # ----------------------------------------------------
    # PART 2. 신규 종목 매수 검사 (Source 1 연동)
    # ----------------------------------------------------
    else:
        open_slots = MAX_POSITIONS - len(positions)
        if open_slots <= 0:
            return

        # 매수 조건 체크 (분봉 기준)
        b1 = c_close > c_ma20
        b2 = latest['disparity20'] <= 103  # 눌림목 진입
        b3 = score >= 10.0  # 토스 API 기반 점수 우수 종목

        if b1 and b2 and b3:
            total_portfolio_value = capital + sum(
                [p['invest_amount'] for p in positions.values()]
            )
            stop_distance = c_atr * ATR_MULT

            if stop_distance > 0:
                max_risk_amount = total_portfolio_value * RISK_PER_TRADE
                shares = max_risk_amount / stop_distance
                calculated_invest = shares * c_close

                max_cap_amount = (
                    total_portfolio_value * MAX_SINGLE_POSITION_PCT
                )
                target_invest = min(calculated_invest, max_cap_amount)
                actual_invest = min(capital, target_invest)

                if actual_invest > 300_000:  # 최소 주문금액 설정
                    capital -= actual_invest
                    real_entry_price = c_close * (1 + BUY_COST_RATE)

                    positions[code] = {
                        'entry_time': datetime.now(),
                        'entry_price': c_close,
                        'real_entry_price': real_entry_price,
                        'highest_price': c_high,
                        'stop_price': c_high - stop_distance,
                        'invest_amount': actual_invest,
                    }
                    print(
                        f'🟢 [매수 실행] {code} | 진입가: {c_close}원 | 투자금: {int(actual_invest):,}원'
                    )


# ==========================================
# 3. 실시간 스케줄러 연동 (Source 2 기반)
# ==========================================
def select_hubo():
    global final_hubo
    now = datetime.now().time()
    if dt_time(9, 0) <= now <= dt_time(9, 10):  # 장 초반 후보 수집
        h1 = hubo1()
        h2 = hubo2(h1)
        final_hubo = hubo3(h2)
        print(f'[{datetime.now().strftime("%H:%M:%S")}] 후보 탐색 중...')


def confirm_hubo():
    global confirmed_hubo, stock_top3_code
    now = datetime.now().time()

    if dt_time(9, 10) <= now <= dt_time(9, 11) and not confirmed_hubo:
        confirmed_hubo = final_hubo.copy()
        confirmed_hubo.sort(key=lambda x: -x['score'])
        stock_top3_code = [i['productCode'] for i in confirmed_hubo[:3]]
        print('🔥 [오늘의 최종 확정 매매 종목]:', stock_top3_code)


def job_1m():
    """1분마다 캔들 수집 + DB 저장 + 매매 로직 일괄 실행"""
    if not stock_top3_code:
        return

    headers = {'User-Agent': 'Mozilla/5.0'}

    for stock in confirmed_hubo:
        code = stock['productCode']
        url = f'https://wts-info-api.tossinvest.com/api/v1/c-chart/kr-s/{code}/min:1?count=30&useAdjustedRate=true'

        try:
            res = requests.get(url, headers=headers).json()
            candles = res['result']['candles']

            # 1. DB에 최근 1분봉 데이터 Insert (Source 2)
            latest_candle = candles[0]
            minute_data = [code, datetime.now()] + list(
                latest_candle.values()
            )[1:-1]
            cursor.execute(
                'INSERT INTO PRICE_1M_KR VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                minute_data,
            )
            conn.commit()

            # 2. 최근 30개 분봉 가져와서 DataFrame 변환
            df_recent = pd.DataFrame(candles)
            df_recent.rename(
                columns={
                    'open': 'openPrice',
                    'high': 'highPrice',
                    'low': 'lowPrice',
                    'close': 'closePrice',
                },
                inplace=True,
            )
            df_recent = df_recent.iloc[::-1].reset_index(
                drop=True
            )  # 시간순 정렬

            # 3. 매수/매도 알고리즘 판단 및 execution (Source 1)
            run_trading_strategy(code, df_recent, stock['score'])

        except Exception as e:
            print(f'[Error job_1m - {code}]: {e}')


# 스케줄러 세팅
scheduler = BackgroundScheduler(timezone='Asia/Seoul')
scheduler.add_job(select_hubo, 'interval', seconds=10)
scheduler.add_job(confirm_hubo, 'interval', seconds=5)
scheduler.add_job(job_1m, 'cron', second=0)  # 매 분 0초마다 자동매매 실행

scheduler.start()

try:
    while True:
        time.sleep(1)
except (KeyboardInterrupt, SystemExit):
    scheduler.shutdown()