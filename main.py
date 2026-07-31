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

app = FastAPI()

templates = Jinja2Templates(directory="templates")

app.add_middleware(SessionMiddleware, secret_key="212rgsdjfjkdsg")

app.mount("/static", StaticFiles(directory="static"), name="static")

conn_str = (
    "DRIVER={ODBC Driver 17 for SQL Server};"
    "SERVER=localhost;"
    "DATABASE=presstock;"
    "Trusted_Connection=yes;"
)

@app.get("/")
def first_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request},
    )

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
    conn = pyodbc.connect(conn_str)
    cursor = conn.cursor()

    # 비밀번호 조건 제거
    cursor.execute("""
        SELECT *
        FROM user_info
        WHERE 유저명 = ?
    """, user_name)

    row = cursor.fetchone()

    if row is None:
        return {"success": False, "msg": "아이디가 존재하지 않습니다."}

    # row.비밀번호 또는 row[1] (컬럼 위치에 맞게 수정)
    if not verify_password(password, row.비밀번호):
        return {"success": False, "msg": "비밀번호가 틀렸습니다."}

    # AES로 저장한 정보 복호화
    request.session["user_name"] = row.유저명
    request.session["account_no"] = decrypt(row.계좌번호)
    request.session["access_token"] = make_access_token(decrypt(row.토스_api_key), decrypt(row.토스_api_secret_key))
    request.session["user_id"] = row.유저ID

    return RedirectResponse(url="/main", status_code=303)

# 회원가입 페이지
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
    nickname: str = Form(...),
    password: str = Form(...),
    toss_api_key: str = Form(...),
    toss_secret_key: str = Form(...)
):
    # access_token 생성
    access_token = make_access_token(toss_api_key, toss_secret_key)
    request.session["access_token"] = access_token

    # 계좌번호 조회 후 저장
    account_number = account_info(access_token)

    conn = pyodbc.connect(conn_str)
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO user_info
        (유저명, 비밀번호, 토스_api_key, 토스_api_secret_key, 가입일, 계좌번호)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            nickname,
            hash_password(password),        # bcrypt
            encrypt(toss_api_key),          # AES
            encrypt(toss_secret_key),       # AES
            pyodbc.Timestamp.now(),
            encrypt(account_number)         # AES
        ))

    conn.commit()
    cursor.close()
    conn.close()

    return RedirectResponse(url="/login", status_code=303)

@app.get("/main")
def main_page(request: Request):
    conn = pyodbc.connect(conn_str)
    
    # 유저명, toss api 가져오기
    user_name = request.session.get("user_name")
    account_no = request.session.get("account_no")
    account_no2 = account_no[:3] + '-**-' + '***' + account_no[-3:]
    access_token = request.session.get("access_token")
    user_id = request.session.get("user_id")

    balance_krw = rate_limit_krw(access_token)
    balance_usd = rate_limit_usd(access_token)


    # 현재 매수 중인 주식
    portfolio_kr, portfolio_us, asset_count = my_assets_info(access_token)
     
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
            "asset_count" : asset_count
        },
    )

@app.get("/treat_record")
def main_page(request: Request):

    df = buy_sell_record(access_token)
    result_df = for_show_bs_record(df)

    groups = result_df.groupby('판매날짜', sort=False)

    return templates.TemplateResponse(
        request=request,
        name="treat_record.html",
        context={
            "request": request,
            "groups" : groups
        },
    )