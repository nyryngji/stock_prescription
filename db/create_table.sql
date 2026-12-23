-- 회원 정보 
create table user_info 
(유저ID int IDENTITY(1,1) primary key,
유저명 varchar(50),
비밀번호 varchar(200),
api_key varchar(200),
api_secret_key varchar(200),
가입일 date,
계좌번호 varchar(100)
);

-- 자동매매 기능 켜놓았는지 여부 추가
ALTER TABLE user_info
ADD auto_trade_activate BIT NOT NULL CONSTRAINT DF_auto_trade_activate DEFAULT 1;

-- 현재 보유 종목 
create table current_prescription 
(
    보유종목ID int IDENTITY(1,1) primary key,
    유저ID int,
    종목코드 varchar(100),
    종목명 varchar(300),
    최초매수일 date,
    KOUS varchar(50),
    평균매수가 float,
    실제매수가 float,
    현재보유수량 float,            -- 보유 수량 (주)
    진입후최고가 float,    -- Trailing Stop 기준용 
    손절가 float,          -- 현재 적용 중인 손절가 (매일 갱신)
    최종갱신일시 datetime           -- 손절가/최고가 마지막 업데이트 시간
);

ALTER TABLE current_prescription
ADD CONSTRAINT UQ_current_prescription UNIQUE (유저ID, 종목코드);


-- 과거 매매 기록
create table prescription_history 
(
    거래ID int IDENTITY(1,1) primary key,
    유저ID int, 
    종목코드 varchar(100),
    통화 varchar(20),
    종목명 varchar(300),
    매수일 date,
    매도일 date, 
    보유기간 int,
    매도수량 float,
    손익금액 float,
    손익률 float
);

create table buy_trade_log  
(
    매수기록ID int IDENTITY(1,1) primary key,
    유저ID int, 
    종목코드 varchar(100),
    통화 varchar(20),
    거래유형 varchar(20),
    거래일 datetime,
    거래단가 float,
    실제투자금액 float,
    거래수량 float,
    수수료 float
);

create table sell_trade_log  
(
    매도기록ID int IDENTITY(1,1) primary key,
    유저ID int, 
    종목코드 varchar(100),
    통화 varchar(20),
    매수일자 datetime,
    매도일자 datetime,
    보유일수 int,
    기준매수가 float,
    실전매수가 float,
    기준매도가 float,
    실전매도가 float,
    투자금액 float,
    손익금액 float,
    수익률 float,
    매도사유 varchar(500)
);

-- 주식 종목 기본 정보 
create table stock_candle_info  
(   
    주식캔들정보ID int IDENTITY(1,1) primary key,
    거래일시 datetime,
    시가 float,
    고가 float,
    저가 float,
    종가 float,
    거래량 int,
    통화 varchar(10),
    종목코드 varchar(50)
);

CREATE INDEX candle_info_idx
ON stock_candle_info (거래일시, 종목코드);

ALTER TABLE stock_candle_info
ADD CONSTRAINT UQ_stock_candle_info UNIQUE (거래일시, 종목코드);

CREATE TABLE user_trade_config (
    config_id                   BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    유저ID                      BIGINT NOT NULL,
    market_type                 VARCHAR(10) NOT NULL CONSTRAINT DF_utc_market_type DEFAULT 'US',
    capital_usd                 DECIMAL(20,5) NOT NULL CONSTRAINT DF_utc_capital_usd DEFAULT 0.00,
    total_portfolio_value_usd   DECIMAL(20,5) NOT NULL CONSTRAINT DF_utc_total_portfolio_value_usd DEFAULT 10.00,
    max_positions               INT NOT NULL CONSTRAINT DF_utc_max_positions DEFAULT 10,
    max_single_position_pct     DECIMAL(5,2) NOT NULL CONSTRAINT DF_utc_max_single_position_pct DEFAULT 10.00,
    risk_per_trade_pct          DECIMAL(5,2) NOT NULL CONSTRAINT DF_utc_risk_per_trade_pct DEFAULT 1.00,
    atr_multiplier              DECIMAL(4,2) NOT NULL CONSTRAINT DF_utc_atr_multiplier DEFAULT 3.00,
    score_threshold             DECIMAL(4,2) NOT NULL CONSTRAINT DF_utc_score_threshold DEFAULT 10.00,
    created_at                  DATETIME2 NOT NULL CONSTRAINT DF_utc_created_at DEFAULT SYSDATETIME(),
    updated_at                  DATETIME2 NOT NULL CONSTRAINT DF_utc_updated_at DEFAULT SYSDATETIME(),

    -- 유저별 & 시장별 복합 유니크 제약
    CONSTRAINT UQ_user_market UNIQUE (유저ID, market_type)
);