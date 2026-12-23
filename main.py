# 실행 : uvicorn main:app --reload

from fastapi import FastAPI, Request, Form
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
import pyodbc
from fastapi.responses import RedirectResponse
from starlette.middleware.sessions import SessionMiddleware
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

app.add_middleware(SessionMiddleware, secret_key="212rgsdjfjkdsg", max_age=60 * 60 * 24)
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
    access_token = request.session.get("access_token")
    user_id = request.session.get("user_id")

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
            "user_name": user_name,
            "account_number" : account_no2,
            "balance_krw": balance_krw,
            "balance_usd": balance_usd,
            "portfolio_kr" : portfolio_kr,
            "portfolio_us" : portfolio_us,
            "asset_count" : asset_count,
            "my_assets_price" : int(my_assets_price),
            "my_profit" : my_profit, 
            "my_profit_percent" : my_profit_percent
        },
    )

@app.get("/treat_record")
def show_treat_record(request: Request):
    access_token = request.session.get("access_token")

    with engine.connect() as conn:
        query = text("SELECT * FROM prescription_history")
        db_ph = conn.execute(query).fetchall()   

    db_ph = pd.DataFrame(db_ph)
    db_ph['매도일'] = pd.to_datetime(db_ph['매도일'])
    db_ph['연월'] = db_ph['매도일'].dt.strftime('%Y-%m')
    db_ph['환율전환 후 손익금액'] = np.where(db_ph['통화'] == 'USD', db_ph['손익금액'] * exchange_rate, db_ph['손익금액'])

    grouped_records = {}
    db_ph['매도일'] = pd.to_datetime(db_ph['매도일']).dt.strftime('%Y-%m-%d')

    for i,j in sorted(db_ph.groupby('연월'), reverse=True):
        grouped_records[i] = j.to_dict(orient="records")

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

@app.get("/logout")
def logout_page(request: Request):
    request.session.clear()

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request},
    )