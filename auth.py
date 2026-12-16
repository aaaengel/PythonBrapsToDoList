import hashlib
import secrets
import sqlite3
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from database import Database

router = APIRouter(tags=["Пользователи"])
SESSION_SECONDS = 24 * 60 * 60
Password = Annotated[str, Field(min_length=8, max_length=128, pattern=r"\S")]


class Login(BaseModel, extra="forbid"):
    login: str = Field(pattern=r"^\S+$", max_length=50, examples=["ira"])
    password: Password = Field(examples=["example123"])


class Registration(Login):
    first_name: str = Field(pattern=r"\S", max_length=80, examples=["Ира"])
    last_name: str = Field(pattern=r"\S", max_length=80, examples=["Орлова"])


class PasswordChange(BaseModel, extra="forbid"):
    old_password: Password
    new_password: Password


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def check_password(user, password):
    candidate_hash = hash_password(password, user["salt"])
    return secrets.compare_digest(candidate_hash, user["password_hash"])


def hash_token(token):
    return hashlib.sha256(token.encode()).digest()


def start_session(db, user_id, response):
    token = secrets.token_urlsafe(32)
    db.execute(
        "UPDATE users SET token_hash = ?, expires_at = ? WHERE id = ?",
        (hash_token(token), int(time.time()) + SESSION_SECONDS, user_id),
    )
    response.set_cookie("token", token, max_age=SESSION_SECONDS, httponly=True, samesite="strict")
    return {"message": "Вход выполнен"}


def get_current_user(request: Request, db: Database):
    token = request.cookies.get("token", "")
    user = db.execute(
        "SELECT * FROM users WHERE token_hash = ? AND expires_at > ?",
        (hash_token(token), int(time.time())),
    ).fetchone()
    if user is None:
        raise HTTPException(401, "Сначала войдите в аккаунт")
    return user


CurrentUser = Annotated[sqlite3.Row, Depends(get_current_user)]


@router.post("/register", status_code=201, summary="Зарегистрироваться и войти")
def register(data: Registration, response: Response, db: Database):
    salt = secrets.token_bytes(16)
    try:
        cursor = db.execute(
            """
            INSERT INTO users (login, first_name, last_name, salt, password_hash)
            VALUES (?, ?, ?, ?, ?)
            """,
            (data.login, data.first_name, data.last_name, salt, hash_password(data.password, salt)),
        )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Логин уже занят") from None
    return start_session(db, cursor.lastrowid, response)


@router.post("/login", summary="Войти")
def login(data: Login, response: Response, db: Database):
    user = db.execute("SELECT * FROM users WHERE login = ?", (data.login,)).fetchone()
    if user is None or not check_password(user, data.password):
        raise HTTPException(401, "Неверный логин или пароль")
    return start_session(db, user["id"], response)


@router.post("/refresh", summary="Обновить токен")
def refresh(response: Response, user: CurrentUser, db: Database):
    return start_session(db, user["id"], response)


@router.post("/password", summary="Сменить пароль")
def change_password(data: PasswordChange, response: Response, user: CurrentUser, db: Database):
    if not check_password(user, data.old_password):
        raise HTTPException(401, "Неверный текущий пароль")
    salt = secrets.token_bytes(16)
    db.execute(
        "UPDATE users SET salt = ?, password_hash = ? WHERE id = ?",
        (salt, hash_password(data.new_password, salt), user["id"]),
    )
    start_session(db, user["id"], response)
    return {"message": "Пароль изменён"}
