-- 회원 정보 
create table user_info 
(유저ID int IDENTITY(1,1) primary key,
유저명 varchar(50),
비밀번호 varchar(200),
토스_api_key varchar(200),
토스_api_secret_key varchar(200),
가입일 date,
계좌번호 varchar(100));


-- 현재 보유 종목
create table current_prescription 
(보유종목ID int IDENTITY(1,1) primary key,
유저ID int,
종목코드 varchar(100),
종목명 varchar(300),
최초매수일 date,
KOUS varchar(50),
평균매수가 float
);

ALTER TABLE current_prescription
ADD CONSTRAINT UQ_current_prescription UNIQUE (유저ID, 종목코드);


-- 과거 매매 기록
create table prescription_history 
(거래ID int IDENTITY(1,1) primary key,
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