import logging
import re
from datetime import datetime, timezone
from typing import Annotated, Literal

import httpx
import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from postgrest.exceptions import APIError
from pydantic import AwareDatetime, BaseModel, Field, StrictBool
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException
from supabase import Client, ClientOptions, create_client
from supabase_auth.errors import AuthApiError, AuthRetryableError

app = FastAPI()
logger = logging.getLogger("uvicorn.error")


# .env 파일 읽어오기
class Settings(BaseSettings):
    # hide_input_in_errors: 설정이 빠졌을 때 오류에 secret key가 찍히지 않게 한다
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    supabase_url: str
    supabase_secret_key: str
    allowed_origins: str  # 쉼표로 구분한다


settings = Settings()
AUTH_URL = settings.supabase_url.rstrip("/") + "/auth/v1"

# DB용 연결. 여기로 로그인하면 그 유저의 권한이 다른 요청에 섞이므로 rpc만 부른다.
# 여러 요청이 함께 쓰므로 기본값인 HTTP/2 대신 HTTP/1.1 클라이언트를 넣는다.
db = create_client(settings.supabase_url, settings.supabase_secret_key, ClientOptions(httpx_client=httpx.Client(timeout=10)))


# 로그인용 연결. 유저의 토큰이 남으므로 요청마다 새로 만든다.
def make_auth_client() -> Client:
    # 자동 갱신을 켜 두면 게임이 가진 refresh token을 서버가 먼저 써 버릴 수 있다
    options = ClientOptions(auto_refresh_token=False, persist_session=False)
    return create_client(settings.supabase_url, settings.supabase_secret_key, options)


# ---------- 오류: 모두 {"code", "message"}로 돌려준다 ----------

def api_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


@app.exception_handler(StarletteHTTPException)
def handle_http_error(request, error) -> JSONResponse:
    if isinstance(error.detail, dict):  # api_error로 만든 오류
        return JSONResponse(error.detail, error.status_code)

    # FastAPI가 만든 오류. 404와 405가 아니면 본문을 읽지 못한 것이다.
    codes = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}
    status = error.status_code if error.status_code in codes else 422
    return JSONResponse({"code": codes.get(status, "INVALID_REQUEST"), "message": "잘못된 요청입니다."}, status)


@app.exception_handler(RequestValidationError)
def handle_validation_error(request, error) -> JSONResponse:
    # error에는 비밀번호 같은 입력값이 들어 있으므로 기록하거나 돌려주지 않는다
    code = "INVALID_REQUEST"
    for item in error.errors():
        # 깨진 JSON과 빠진 항목은 요청 오류, 나머지와 강화 종류 누락은 저장할 값의 오류다
        is_broken = item["type"] in ("json_invalid", "missing") and "upgrades" not in item["loc"][:-1]
        if request.url.path == "/player-data" and not is_broken:
            code = "INVALID_PLAYER_DATA"
    return JSONResponse({"code": code, "message": "요청한 값이 올바르지 않습니다."}, 422)


# 나머지 오류는 모두 여기로 온다. exception_handler(Exception)을 쓰면 CORS 헤더가 빠져서 미들웨어로 잡는다.
@app.middleware("http")
async def handle_other_errors(request, call_next):
    try:
        return await call_next(request)
    except Exception as error:
        code = getattr(error, "code", None)
        # 오류 메시지에는 토큰이 들어 있을 수 있어 종류와 code만 남긴다
        logger.error("%s %s: %s, code=%s", request.method, request.url.path, type(error).__name__, code)

        if getattr(error, "status", None) == 429 or code == "429":
            return JSONResponse({"code": "TOO_MANY_REQUESTS", "message": "요청이 너무 많습니다."}, 429)
        # PGRST00x는 Supabase가 DB에 연결하지 못했다는 뜻이다
        is_db_down = isinstance(error, APIError) and str(code).startswith(("PGRST00", "502", "503", "504", "52"))
        if is_db_down or isinstance(error, (AuthRetryableError, httpx.RequestError, jwt.PyJWKClientConnectionError)):
            return JSONResponse({"code": "SERVICE_UNAVAILABLE", "message": "서버에 연결하지 못했습니다."}, 503)
        return JSONResponse({"code": "INTERNAL_ERROR", "message": "서버에서 오류가 발생했습니다."}, 500)


# 오류 응답에도 CORS 헤더가 붙도록 다른 미들웨어보다 나중에 더한다
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.allowed_origins.split(",")],
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["Authorization", "Content-Type"],
)


# ---------- 토큰 검사 ----------

bearer_scheme = HTTPBearer(auto_error=False)
jwks_client = jwt.PyJWKClient(AUTH_URL + "/.well-known/jwks.json", timeout=5)  # Supabase의 공개 키


# 토큰을 검사해서 누가 보낸 요청인지 알아낸다
def get_user_id(credentials=Depends(bearer_scheme)) -> str:
    if credentials is None:
        raise api_error(401, "INVALID_TOKEN", "로그인이 필요합니다.")

    token = credentials.credentials
    try:
        claims = jwt.decode(
            token,
            jwks_client.get_signing_key_from_jwt(token),
            algorithms=["ES256", "RS256"],
            audience="authenticated",
            issuer=AUTH_URL,
            options={"require": ["exp", "sub"]},
            leeway=10,  # 서버 시계가 조금 느려도 방금 받은 토큰을 거부하지 않게 한다
        )
    except jwt.ExpiredSignatureError:
        raise api_error(401, "TOKEN_EXPIRED", "토큰이 만료되었습니다.")
    except jwt.PyJWKClientConnectionError:
        raise  # 토큰이 아니라 연결 문제이므로 503으로 보낸다
    except (jwt.InvalidTokenError, jwt.PyJWKClientError):
        raise api_error(401, "INVALID_TOKEN", "로그인이 필요합니다.")

    return claims["sub"]


# ---------- 계정 ----------

class AccountRequest(BaseModel):
    email: str
    password: str


class SignupResponse(BaseModel):
    email: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int


class LoginResponse(TokenResponse):
    account_id: str


# 이메일을 정리하고 검사한다. 게임의 AccountRule.cs와 같은 규칙이다.
def check_email(body: AccountRequest) -> str:
    email = body.email.strip().lower()
    if not email or not body.password:
        raise api_error(422, "EMPTY_FIELD", "이메일과 비밀번호를 입력해 주세요.")
    if not re.fullmatch(r"[^@\s]+@([^@\s.]+\.)+[^@\s.]{2,}", email):
        raise api_error(422, "INVALID_EMAIL", "이메일 형식이 올바르지 않습니다.")
    return email


# 회원가입. 가입만으로 로그인되지 않으므로 토큰은 돌려주지 않는다.
@app.post("/auth/signup", status_code=201)
def signup(body: AccountRequest) -> SignupResponse:
    email = check_email(body)
    if not 8 <= len(body.password) <= 64:
        raise api_error(422, "INVALID_PASSWORD_LENGTH", "비밀번호는 8~64자여야 합니다.")

    try:
        make_auth_client().auth.sign_up({"email": email, "password": body.password})
    except AuthApiError as error:
        if error.code in ("user_already_exists", "email_exists"):
            raise api_error(409, "EMAIL_TAKEN", "이미 가입된 이메일입니다.")
        raise

    return SignupResponse(email=email)


@app.post("/auth/login")
def login(body: AccountRequest) -> LoginResponse:
    email = check_email(body)
    try:
        result = make_auth_client().auth.sign_in_with_password({"email": email, "password": body.password})
    except AuthApiError as error:
        if error.code == "invalid_credentials":
            raise api_error(401, "INVALID_CREDENTIALS", "이메일 또는 비밀번호가 올바르지 않습니다.")
        raise

    return LoginResponse(account_id=result.user.id, **result.session.model_dump())


@app.post("/auth/refresh")
def refresh(body: RefreshRequest) -> TokenResponse:
    if not body.refresh_token:
        raise api_error(401, "SESSION_EXPIRED", "다시 로그인해 주세요.")
    try:
        result = make_auth_client().auth.refresh_session(body.refresh_token)
    except AuthApiError as error:
        if error.code in ("refresh_token_not_found", "refresh_token_already_used", "session_expired", "validation_failed"):
            raise api_error(401, "SESSION_EXPIRED", "다시 로그인해 주세요.")
        raise

    return TokenResponse(**result.session.model_dump())


# ---------- 플레이어 데이터 ----------

# strict: "3"이나 true를 숫자로 바꿔 받지 않는다. 2147483647은 DB integer의 최댓값이다.
Money = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
FromZero = Annotated[int, Field(strict=True, ge=0, le=2147483647)]
FromOne = Annotated[int, Field(strict=True, ge=1, le=2147483647)]


class Currency(BaseModel):
    experience: Money
    jam: Money


class Upgrades(BaseModel, extra="forbid"):  # 모르는 강화 이름은 거부한다
    MagicStage: Annotated[FromOne, Field(le=7)]
    Damage: FromOne
    SpellBook: FromOne
    Archer: FromZero
    Warrior: FromZero


class Progress(BaseModel):
    stage: FromOne
    recovery_end_at: AwareDatetime | None  # 회복 중이 아니면 null
    is_in_boss_battle: StrictBool


class PlayerData(BaseModel):
    currency: Currency
    upgrades: Upgrades
    progress: Progress


class ServerTimeResponse(BaseModel):
    server_time: datetime


class PlayerDataResponse(PlayerData, ServerTimeResponse):
    pass


class SaveResponse(BaseModel):
    saved_at: datetime


# 불러오기에 실패하면 오류를 낸다. 처음 상태로 대신하면 다음 저장이 기존 진행을 덮어쓴다.
@app.get("/player-data")
def get_player_data(user_id: str = Depends(get_user_id)) -> PlayerDataResponse:
    result = db.rpc("load_or_create_player_data", {"p_user_id": user_id}).execute()
    return PlayerDataResponse(**result.data, server_time=datetime.now(timezone.utc))


@app.put("/player-data")
def save_player_data(body: PlayerData, user_id: str = Depends(get_user_id)) -> SaveResponse:
    data = body.model_dump(mode="json")
    result = db.rpc("save_player_data", {
        "p_user_id": user_id,
        "p_experience": data["currency"]["experience"],
        "p_jam": data["currency"]["jam"],
        "p_stage": data["progress"]["stage"],
        "p_recovery_end_at": data["progress"]["recovery_end_at"],
        "p_is_in_boss_battle": data["progress"]["is_in_boss_battle"],
        "p_upgrades": data["upgrades"],
    }).execute()
    return SaveResponse(saved_at=result.data)


# ---------- 업그레이드 스펙 ----------

Number = Annotated[float, Field(allow_inf_nan=False)]


class MagicStageSpec(BaseModel):
    stage: int
    name: str
    base_damage: Number
    radius: Number
    cooldown: Number
    fall_duration: Number
    cost: Number  # 앞 단계에서 이 단계로 올리는 비용


class RepeatUpgradeSpec(BaseModel):
    first_cost: Number
    cost_growth: Number
    effect_growth: Number


class CompanionSpec(BaseModel):
    type: Literal["Archer", "Warrior"]
    unlock_jam: Number
    first_attack_delay: Number
    first_cost: Number
    cost_growth: Number
    base_damage: Number
    damage_growth: Number
    base_range: Number
    range_step: Number
    max_range: Number
    base_period: Number
    period_growth: Number
    min_period: Number
    attack_duration: Number


class UpgradeSpecResponse(BaseModel):
    magic_stages: list[MagicStageSpec]
    damage: RepeatUpgradeSpec
    spell_book: RepeatUpgradeSpec
    companions: list[CompanionSpec]


# 일부가 빠졌으면 기본값으로 채우지 않고 500을 낸다. 항목이 빠진 것은 응답 모델이, 행이 빠진 것은 아래 검사가 잡는다.
@app.get("/upgrade-spec", dependencies=[Depends(get_user_id)])
def get_upgrade_spec() -> UpgradeSpecResponse:
    spec = UpgradeSpecResponse(**db.rpc("load_upgrade_spec").execute().data)
    stages = [item.stage for item in spec.magic_stages]
    companions = [item.type for item in spec.companions]
    if stages != [1, 2, 3, 4, 5, 6, 7] or companions != ["Archer", "Warrior"]:
        raise ValueError("업그레이드 스펙의 행이 빠졌거나 순서가 다르다")
    return spec


@app.get("/server-time")
def server_time() -> ServerTimeResponse:
    return ServerTimeResponse(server_time=datetime.now(timezone.utc))
