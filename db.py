import urllib
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

# 1. pyodbc 커넥션 문자열 작성
odbc_str = (
    "DRIVER={ODBC Driver 17 for SQL Server};"
    "SERVER=localhost;"
    "DATABASE=presstock;"
    "Trusted_Connection=yes;"
)

# 2. URL 인코딩 적용
params = urllib.parse.quote_plus(odbc_str)
DATABASE_URL = f"mssql+pyodbc:///?odbc_connect={params}"

# 3. SQLAlchemy Engine 생성 (Connection Pool 옵션 설정)
engine = create_engine(
    DATABASE_URL,
    pool_size=10,        # 기본 유지할 커넥션 수
    max_overflow=20,     # 트래픽 폭주 시 추가로 생성할 최대 커넥션 수
    pool_timeout=30,     # 커넥션을 얻기 위해 대기하는 최대 시간 (초)
    pool_recycle=1800,   # 30분마다 오래된 커넥션 재연결 (DB 타임아웃 방지)
    pool_pre_ping=True   # 끊어진 연결 자동 감지 후 재연결
)

# 4. 세션 팩토리 생성
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# 5. Dependency Injection용 세션 제너레이터
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()  # 커넥션을 완전히 닫지 않고 연결 풀로 반환함