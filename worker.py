
# python worker.py
# 정해진 시간에 자동 매매 켜져있는 유저 모두 조회하기 -> 자본 update -> 거래내역 업데이트 -> 매수/매도 시작

import os
import socket
import sys
import time

from sqlalchemy import text

import auto_trade as at
from db import engine
from for_security import decrypt

# 자동 매매 켜져있는 유저 모두 조회하기
def load_active_users():
    with engine.begin() as conn:
        return conn.execute(text(
            "SELECT 유저ID AS user_id, auto_trade_live AS live "
            "FROM user_info WHERE auto_trade_activate = 1"
        )).mappings().fetchall()


# api_key, api_secret_key, config 채워넣기
def load_user_config(user_id, market="US"):
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT u.api_key, u.api_secret_key, c.max_positions,
                   c.max_single_position_pct, c.risk_per_trade_pct,
                   c.atr_multiplier, c.score_threshold
            FROM user_info u
            JOIN user_trade_config c ON c.유저ID = u.유저ID AND c.market_type = :m
            WHERE u.유저ID = :u"""), {"u": user_id, "m": market}).mappings().fetchone()
        
    if not row:
        raise RuntimeError("사용자 설정이 없습니다")
    
    config = {
        "market": market,
        "max_positions": int(row["max_positions"]),
        "max_single_position_pct": float(row["max_single_position_pct"]) / 100, # DB에는 % 로 저장되어 있어 비율로 변환
        "risk_per_trade": float(row["risk_per_trade_pct"]) / 100, # DB에는 % 로 저장되어 있어 비율로 변환
        "atr_mult": float(row["atr_multiplier"]),
        "score_threshold": float(row["score_threshold"]),
    }

    return decrypt(row["api_key"]), decrypt(row["api_secret_key"]), config

# 거래내역 업데이트
def update_stock_record():
    pass


def main():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 47651))  # 중복 실행(=중복 주문) 방지
    except OSError:
        sys.exit("worker 가 이미 실행 중입니다.")

    at.log("worker 시작")
    while True:
        try:
            for user in load_active_users():
                uid = user["user_id"]
                for market in at.MARKETS:
                    try:
                        api_key, secret_key, config = load_user_config(uid, market)

                        at.set_user(uid, api_key, secret_key, config)
                        # 국내 실전 주문은 .env 에 kr_live=1 을 넣어야만 나감
                        at.LIVE = bool(user["live"]) and (market == "US" or os.getenv("kr_live") == "1")
                        at.run_once()

                    except Exception as e:  # 한 사용자·시장의 오류가 다른 쪽을 막지 않게
                        at.log(f"user {uid} {market} 오류: {type(e).__name__}: {e}")
        except Exception as e:
            at.log(f"worker 오류: {type(e).__name__}: {e}")
        time.sleep(at.DEFAULTS["poll_seconds"])


if __name__ == "__main__":
    main()