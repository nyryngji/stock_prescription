from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import os
import base64
from dotenv import load_dotenv
from passlib.context import CryptContext

# 암호화 키 생성하기 : key = AESGCM.generate_key(bit_length=256)

load_dotenv()

AES_KEY = base64.b64decode(os.getenv("aes_256_key"))
aesgcm = AESGCM(AES_KEY)

# 암호화
def encrypt(text: str) -> str:
    nonce = os.urandom(12)

    encrypted = aesgcm.encrypt(
        nonce,
        text.encode(),
        None
    )

    return base64.b64encode(nonce + encrypted).decode()

# 복호화
def decrypt(cipher: str) -> str:
    raw = base64.b64decode(cipher)

    nonce = raw[:12]
    ciphertext = raw[12:]

    plain = aesgcm.decrypt(
        nonce,
        ciphertext,
        None
    )

    return plain.decode()


pwd_context = CryptContext(
    schemes=["argon2"],
    deprecated="auto"
)

def hash_password(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(
        plain_password,
        hashed_password
    )