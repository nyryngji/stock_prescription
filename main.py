# 실행 : python -m uvicorn main:app --reload

from fastapi import FastAPI, Request, Form, Body, HTTPException
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
import pyodbc
from fastapi.responses import RedirectResponse
from starlette.middleware.sessions import SessionMiddleware
import requests
from func import *
from datetime import datetime
from for_security import *
from db import engine
from sqlalchemy import text

api_key = os.getenv("api_key")
secret_key = os.getenv("secret_key")
current_date = date.today()

KST = timezone(timedelta(hours=9))

app = FastAPI()

templates = Jinja2Templates(directory="templates")

# .env 에 session_secret 필요 (python -c "import secrets; print(secrets.token_hex(32))")
app.add_middleware(SessionMiddleware, secret_key=os.environ["session_secret"], max_age=60 * 60 * 24)
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
def first_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request},
    )

# 1. 회원가입 페이지
# 1-1) 회원가입 시 입력받은 ID, 비밀번호, API 키, API 시크릿 키 DB에 저장
# 1-2) 거래 파라미터 저장하기
# 1-3) 다시 처음 화면으로 복귀

@app.get("/signup")
def signup_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="signup.html",
        context={"request": request}
    )

@app.post("/signup")
def signup(
    request: Request,
    user_name: str = Form(...),
    password: str = Form(...),
    toss_api_key: str = Form(...),
    toss_secret_key: str = Form(...),
    kr_max_positions: int = Form(...),
    kr_max_position_weight: float = Form(...),
    kr_max_loss_per_trade: float = Form(...),
    kr_atr_multiplier: float = Form(...),
    kr_min_entry_score: float = Form(...),
    
    us_max_positions: int = Form(...),
    us_max_position_weight: float = Form(...),
    us_max_loss_per_trade: float = Form(...),
    us_atr_multiplier: float = Form(...),
    us_min_entry_score: float = Form(...)
):
    # access_token 생성
    access_token = make_access_token(toss_api_key, toss_secret_key)
    request.session["access_token"] = access_token
    print("access_token : ", access_token)

    # 신규 가입자 계좌번호
    account_number = account_info(access_token)

    # 입력 정보 저장 & 기존 거래내역 저장하기
    with engine.begin() as conn:
        query = text("""
            INSERT INTO user_info
            (유저명, 비밀번호, api_key, api_secret_key, 가입일, 계좌번호)
            OUTPUT INSERTED.유저ID
            VALUES (:user_name, :password, :api_key, :secret_key, :created_at, :account_number)
        """)

        user_id = conn.execute(query, {
            "user_name": user_name,
            "password": hash_password(password),
            "api_key": encrypt(toss_api_key),
            "secret_key": encrypt(toss_secret_key),
            "created_at": datetime.now(),
            "account_number": encrypt(account_number)
        }).scalar_one()

        config_query = text("""
            INSERT INTO user_trade_config
            (유저ID, market_type, max_positions, max_single_position_pct,
            risk_per_trade_pct, atr_multiplier, score_threshold)
            VALUES (:user_id, :market_type, :max_positions, :max_position_pct,
                    :risk_per_trade_pct, :atr_multiplier, :score_threshold)
        """)

        for market_type, max_positions, max_position_pct, risk_per_trade_pct, atr_multiplier, score_threshold in (
            (
                "KR", kr_max_positions, kr_max_position_weight,
                kr_max_loss_per_trade, kr_atr_multiplier, kr_min_entry_score
            ),
            (
                "US", us_max_positions, us_max_position_weight,
                us_max_loss_per_trade, us_atr_multiplier, us_min_entry_score
            ),
        ):
            conn.execute(config_query, {
                "user_id": user_id,
                "market_type": market_type,
                "max_positions": max_positions,
                "max_position_pct": max_position_pct,
                "risk_per_trade_pct": risk_per_trade_pct,
                "atr_multiplier": atr_multiplier,
                "score_threshold": score_threshold,
            })

    print("함수 시행 : insert_new_user_order_info")
    insert_new_user_order_info(access_token, user_id)

    return RedirectResponse(url="/login", status_code=303)

# 로그인 페이지
@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request},
    )

@app.post("/login")
def login(
    request: Request,
    user_name: str = Form(...),
    password: str = Form(...)
):

    with engine.connect() as conn:
        query = text("SELECT * FROM user_info WHERE 유저명 = :user_name")

        result = conn.execute(query, {"user_name": user_name})

        # 단건 조회 시 fetchone(), 다건 조회 시 fetchall()
        row = result.fetchone()

    if row is None:
        return {"success": False, "msg": "아이디가 존재하지 않습니다."}

    # row.비밀번호 또는 row[1] (컬럼 위치에 맞게 수정)
    if not verify_password(password, row.비밀번호):
        return {"success": False, "msg": "비밀번호가 틀렸습니다."}

    # AES로 저장한 정보 복호화
    request.session["user_name"] = row.유저명
    request.session["account_no"] = decrypt(row.계좌번호)
    request.session["access_token"] = make_access_token(decrypt(row.API_KEY), decrypt(row.API_SECRET_KEY))
    request.session["user_id"] = row.유저ID

    return RedirectResponse(url="/main", status_code=303)

# 메인 페이지 
@app.get("/main")
def main_page(request: Request):

    # 유저명, toss api 가져오기
    user_name = request.session.get("user_name")
    account_no = request.session.get("account_no")
    account_no2 = account_no[:3] + '-**-' + '***' + account_no[-3:]
    user_id = request.session.get("user_id")

    with engine.connect() as conn:
        row = conn.execute(text("SELECT api_key, api_secret_key, auto_trade_activate, auto_trade_live "
                                "FROM user_info WHERE 유저ID = :u"), {"u": user_id}).fetchone()
    # worker 가 토큰을 새로 발급하면 기존 토큰은 무효가 되므로 매번 새로 발급
    access_token = make_access_token(decrypt(row[0]), decrypt(row[1]))
    request.session["access_token"] = access_token

    balance_krw = rate_limit_krw(access_token)
    balance_usd = rate_limit_usd(access_token)

    # 현재 매수 중인 주식
    portfolio_kr, portfolio_us, asset_count, my_invest_price, my_assets_price = my_assets_info(access_token, current_date, exchange_rate)
    my_profit = int(my_assets_price - my_invest_price)
    my_profit_percent = round(my_profit / int(my_invest_price) * 100, 2) 
    
    return templates.TemplateResponse(
        request=request,
        name="main.html",
        context={
            "request": request,
            "auto_trade": bool(row[2]),
            "live": bool(row[3]),
            "user_name": user_name,
            "account_number" : account_no2,
            "balance_krw": balance_krw,
            "balance_usd": balance_usd,
            "portfolio_kr" : portfolio_kr,
            "portfolio_us" : portfolio_us,
            "asset_count" : asset_count,
            "my_assets_price" : int(my_assets_price),
            "my_profit" : my_profit, 
            "my_profit_percent" : my_profit_percent,
        },
    )

@app.get("/treat_record")
def show_treat_record(request: Request):
    access_token = request.session.get("access_token")

    with engine.connect() as conn:
        query = text("SELECT * FROM prescription_history WHERE 유저ID = :u and YEAR(매도일) = YEAR(GETDATE())")
        db_ph = conn.execute(query, {"u": request.session.get("user_id")}).fetchall()   

    db_ph = pd.DataFrame(db_ph)
    db_ph['매도일'] = pd.to_datetime(db_ph['매도일'])
    db_ph['연월'] = db_ph['매도일'].dt.strftime('%Y-%m')
    db_ph['환율전환 후 손익금액'] = np.where(db_ph['통화'] == 'USD', db_ph['손익금액'] * exchange_rate, db_ph['손익금액'])

    grouped_records = {}
    db_ph['매도일'] = pd.to_datetime(db_ph['매도일']).dt.strftime('%Y-%m-%d')


    trades = []
    for (code, bought), g in db_ph.groupby(["종목코드", "매수일"]):
        g = g.sort_values("매도일")
        cost = g["투자금액"].astype(float).sum()
        rate = (g["손익금액"].astype(float).sum() / cost * 100) if cost else g["손익률"].astype(float).mean()
        last = g["매도일"].iloc[-1]
        trades.append({"name": g["종목명"].iloc[-1], "bought": bought, "sold": last,
                    "rate": round(float(rate), 2), "sells": g.to_dict(orient="records")})
        print(code, bought, len(g), g["손익금액"].sum(), cost, round(float(rate), 2))

    for t in sorted(trades, key=lambda t: t["sold"], reverse=True):
        grouped_records.setdefault(t["sold"][:7], []).append(t)

    plus_cnt, minus_cnt, plus_money, minus_money = return_pm(db_ph)

    success_rate = round(plus_cnt / (plus_cnt + minus_cnt) * 100, 2) # 치료 성공률
    profit_loss_ratio = round(abs((plus_money / plus_cnt) / (minus_money / minus_cnt)), 2) # 손익비

    best_profit_name, best_profit, worst_profit_name, worst_profit = return_bw_profit_info(db_ph)

    # 손익 그래프
    for_graph_df = db_ph.groupby('연월').agg({'환율전환 후 손익금액': 'sum'}).reset_index()
    for_graph_df['환율전환 후 손익금액'] = for_graph_df['환율전환 후 손익금액'].astype('int') 

    graph_label = for_graph_df['연월'].tolist()
    graph_value = for_graph_df['환율전환 후 손익금액'].tolist()

    return templates.TemplateResponse(
        request=request,
        name="treat_record.html",
        context={
            "request": request,
            "len_records": len(db_ph),
            "grouped_records": grouped_records,
            "max_profit_loss_percentage": db_ph['손익률'].min(),
            "avg_holding_period": round(db_ph['보유기간'].mean(), 1),
            "success_rate": success_rate,
            "profit_loss_ratio": profit_loss_ratio,
            "avg_profit_loss_percentage": round(db_ph['손익률'].mean(), 2),
            "best_profit_name" : best_profit_name, 
            "best_profit" : best_profit, 
            "worst_profit_name" : worst_profit_name, 
            "worst_profit" : worst_profit,
            "graph_label" : graph_label,
            "graph_value" : graph_value
        },
    )

# 자동매매 켜기/끄기 (매매 자체는 worker.py 가 수행)
@app.post("/auto-trade")
def set_auto_trade(request: Request, enabled: bool = Body(..., embed=True)):
    user_id = request.session.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=401)
    with engine.begin() as conn:
        conn.execute(text("UPDATE user_info SET auto_trade_activate = :e WHERE 유저ID = :u"),
                     {"e": int(enabled), "u": user_id})
    return {"enabled": enabled}


# 종목별 버튼 상태: {"AAPL": true, ...} (목록에 없으면 꺼짐)
@app.get("/auto-trade/stocks")
def get_stock_flags(request: Request):
    user_id = request.session.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=401)
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT 종목코드, auto_trade_on FROM current_prescription "
                                 "WHERE 유저ID = :u"), {"u": user_id}).fetchall()
    return {r[0]: bool(r[1]) for r in rows}

# 종목별 버튼 켜기/끄기
@app.post("/auto-trade/stocks")
def set_stock_flag(request: Request, symbol: str = Body(...), enabled: bool = Body(...)):
    user_id = request.session.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=401)
    key = {"u": user_id, "s": symbol}

    if not enabled:
        with engine.begin() as conn:
            conn.execute(text("UPDATE current_prescription SET auto_trade_on = 0 "
                              "WHERE 유저ID = :u AND 종목코드 = :s"), key)
        return {"symbol": symbol, "enabled": False}

    # 켤 때는 실제 계좌의 수량·평균가로 맞춤 (가입 이후 직접 거래했을 수 있음)
    holding = next((i for i in current_holdings(new_token(user_id))
                    if i["symbol"] == symbol and i["marketCountry"] == "US"), None)
    if holding is None:
        raise HTTPException(status_code=400, detail="보유 중인 미국 주식만 켤 수 있습니다.")
    values = {**key, "name": holding["name"], "p": float(holding["averagePurchasePrice"]),
              "q": float(holding["quantity"]), "d": date.today(), "now": datetime.now()}

    with engine.begin() as conn:
        row = conn.execute(text("SELECT auto_trade_on FROM current_prescription "
                                "WHERE 유저ID = :u AND 종목코드 = :s"), key).fetchone()
        if row is None:
            conn.execute(text("""
                INSERT INTO current_prescription
                (유저ID, 종목코드, 종목명, 최초매수일, KOUS, 평균매수가, 실제매수가,
                 현재보유수량, 최종갱신일시, auto_trade_on)
                VALUES (:u, :s, :name, :d, 'US', :p, :p, :q, :now, 1)"""), values)
        elif not row[0]:  # 손절가를 비우면 worker 가 현재가 기준으로 다시 설정
            conn.execute(text("""
                UPDATE current_prescription
                SET auto_trade_on = 1, 평균매수가 = :p, 실제매수가 = :p, 현재보유수량 = :q,
                    손절가 = NULL, 진입후최고가 = NULL, 최종갱신일시 = :now
                WHERE 유저ID = :u AND 종목코드 = :s"""), values)
    return {"symbol": symbol, "enabled": True}


# worker 가 토큰을 새로 발급하면 기존 토큰은 무효가 되므로 저장해 두지 않고 새로 발급
def new_token(user_id):
    with engine.connect() as conn:
        row = conn.execute(text("SELECT api_key, api_secret_key FROM user_info WHERE 유저ID = :u"),
                           {"u": user_id}).fetchone()
    return make_access_token(decrypt(row[0]), decrypt(row[1]))


def current_holdings(access_token):
    res = requests.get("https://openapi.tossinvest.com/api/v1/holdings",
                       headers={"Authorization": f"Bearer {access_token}",
                                "X-Tossinvest-Account": "1"}, timeout=10)
    res.raise_for_status()
    return res.json()["result"]["items"]


@app.get("/logout")
def logout_page(request: Request):
    request.session.clear()

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request},
    )


@app.post("/settings")
def save_settings(
    request: Request,
    market_type: str = Form(...),
    max_positions: int = Form(..., ge=1, le=100),
    max_single_position_pct: float = Form(..., gt=0, le=100),
    risk_per_trade_pct: float = Form(..., gt=0, le=100),
    atr_multiplier: float = Form(..., gt=0, le=99),
    score_threshold: float = Form(..., ge=0, le=99.99),
):
    user_id = request.session.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=401)

    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE user_trade_config
            SET max_positions = :mp, max_single_position_pct = :sp,
                risk_per_trade_pct = :rp, atr_multiplier = :am,
                score_threshold = :st, updated_at = SYSDATETIME()
            WHERE 유저ID = :u AND market_type = :m"""),
            {"mp": max_positions, "sp": max_single_position_pct,
             "rp": risk_per_trade_pct, "am": atr_multiplier,
             "st": score_threshold, "u": user_id, "m": market_type})

    return RedirectResponse(url="/settings?saved=1", status_code=303)

@app.get("/settings")
def settings_page(request: Request, saved: int = 0):
    user_id = request.session.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=401)

    token = new_token(user_id)

    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT * FROM user_trade_config WHERE 유저ID = :u"),
            {"u": user_id},
        )
        rows = [dict(row) for row in result.mappings().all()]

    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={"configs": rows, "saved": saved}
    )