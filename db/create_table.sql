-- 회원 정보 
create table user_info 
(유저ID int IDENTITY(1,1) primary key,
유저명 varchar(50),
비밀번호 varchar(200),
토스_api_key varchar(200),
토스_api_secret_key varchar(200),
가입일 date,
계좌번호 varchar(100));


-- 현재 보유 종목 -> 수정 필요 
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
    진입후최고가 float,    -- Trailing Stop 기준용 (Chandelier Exit)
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

-- 새로 만들어야 됨
create table buy_trade_log  
(
    매수기록ID int IDENTITY(1,1) primary key,
    유저ID int, 
    종목코드 varchar(100),
    통화 varchar(20),
    거래유형 varchar(20),
    거래일 date,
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
    거래유형 varchar(20),
    거래일 date,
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