# CLAUDE.md

Unity WebGL 게임 "절벽 마법사"의 서버. 계정과 플레이어 데이터를 다룬다. Python FastAPI로 만들고, 인증과 DB는 Supabase(Auth, Postgres)를 쓴다.

```txt
게임(Unity WebGL) → FastAPI(이 저장소) → Supabase Auth / Postgres
```

## 작업 규칙

- 브랜치는 사용자의 명령이 없는 한 만들지 않는다. 커밋을 요청받아도 현재 브랜치에서 그대로 작업한다.
- 단순하게 만든다. 함수 7개짜리 서버이므로 한곳에서만 쓰는 로직을 잘게 쪼개거나 추상 계층을 만들지 않는다.
- 명세에 없는 API, 테이블, 기능을 임의로 더하지 않는다.
- 애매한 사항이 있으면 임의로 정하지 말고 사용자에게 묻는다. 계획 모드 중에는 최소 4개 이상의 질문을 한다.
- 원격 Supabase의 테이블, 함수, 설정을 바꾸기 전에 실행할 SQL을 보여 주고 확인을 받는다.
- 코드를 수정했으면 `경로:줄번호` 링크와 함께 무엇이 바뀌었는지 한 줄씩 알려 준다. 지운 파일은 경로만 적는다.

## 문서

구현하거나 바꾸기 전에 Notion MCP(`notion-fetch`)로 읽는다. 이 파일과 다르면 노션이 우선한다.

| 문서 | 내용 |
| --- | --- |
| [필요한 서버 함수들](https://app.notion.com/p/43f994b7d03380338afece8ae1b545b1) | **API 명세.** 요청, 응답, 처리 순서, 오류 code, 구현 순서 |
| [서버 DB 테이블 설계](https://app.notion.com/p/43f994b7d033817f9345ef122206d6b0) | 테이블과 타입. 추천안이며, API 명세 4장에 더하거나 바꿀 것이 있다 |

- "확정"은 규칙이다. "제안"은 기본으로 따르되, 바꾸려면 먼저 묻는다. "미확인"은 직접 실행해 확인한다.
- 명세와 다르게 구현해야 하면 먼저 알린다. API가 바뀌면 게임 코드도 함께 바뀐다.
- 게임 코드는 `D:\GitHub\GA01_GameJam_Incremental`에 있다. 읽기만 하고 고치지 않는다. 기획은 그 저장소의 `Docs/features/Login/spec-fixed.md`와 `Docs/features/PlayerDataSave/spec-fixed.md`에 있다.

## API

| 경로 | 토큰 | 하는 일 |
| --- | --- | --- |
| `POST /auth/signup` | 필요 없음 | 가입. 토큰을 돌려주지 않는다 |
| `POST /auth/login` | 필요 없음 | 로그인하고 토큰을 돌려준다 |
| `POST /auth/refresh` | refresh token(본문) | 새 토큰 한 쌍을 돌려준다 |
| `GET /player-data` | access token | 전체 데이터를 돌려준다. 없으면 처음 상태를 만든다 |
| `PUT /player-data` | access token | 전체 데이터를 한 번에 저장한다 |
| `GET /upgrade-spec` | access token | 업그레이드 스펙(강화 비용과 능력 배율)을 돌려준다 |
| `GET /server-time` | 필요 없음 | 현재 UTC 시각을 돌려준다 |

구매, 해금, 보스 승패마다 API를 만들지 않는다. 게임이 계산하고 `PUT /player-data`로 전체를 저장한다. 서버는 값의 범위만 검사하며, 조작을 막지 못하는 것은 감수하기로 했다.

## 꼭 지킬 것

**보안**
- `user_id`는 검증한 access token의 `sub`에서만 꺼낸다. 요청의 주소나 본문으로 받지 않는다.
- `SUPABASE_SECRET_KEY`는 RLS를 우회한다. 코드, 커밋, 로그, 응답에 넣지 않는다.
- Supabase 클라이언트는 로그인용과 DB용을 나눈다. 로그인용은 요청마다 새로 만든다. 하나를 함께 쓰면 로그인한 유저의 권한이 다른 요청에 섞일 수 있다.
- 비밀번호와 토큰은 로그에 남기지 않는다. FastAPI의 422 정보에는 입력값이 들어 있으므로 그대로 기록하거나 돌려주지 않는다.
- 없는 이메일과 틀린 비밀번호는 똑같이 `INVALID_CREDENTIALS`로 답한다.

**데이터**
- 읽기에 실패하면 오류를 돌려준다. 처음 상태를 돌려주면 다음 저장이 기존 진행을 덮어쓴다.
- 저장은 Postgres 함수(RPC) 하나로 `player_progress`와 `player_upgrades`에 함께 쓴다. 테이블마다 따로 요청하지 않는다.
- 두 RPC는 `user_id`를 인자로 받으므로 `public`, `anon`, `authenticated`의 실행 권한을 회수하고 `service_role`에만 준다.
- 재화는 `NaN`과 `Infinity`를 거부한다. Pydantic의 `float`은 기본으로 둘 다 받으므로 `allow_inf_nan=False`를 쓴다.
- 강화 종류는 `MagicStage`, `Damage`, `SpellBook`, `Archer`, `Warrior` 다섯 개다. 하나라도 없거나 모르는 이름이 있으면 거부한다.
- 업그레이드 스펙이 비었거나 일부가 빠졌으면 기본값으로 채우지 않고 500 `INTERNAL_ERROR`를 돌려준다. 서버에 캐시하지 않고, 비용과 효과는 게임이 계산한다.
- 마법 단계의 최대 7을 바꾸려면 네 곳을 함께 고친다: `src/main.py`의 `Upgrades.MagicStage`와 `get_upgrade_spec`의 단계 검사, DB의 `player_upgrades_level_check`와 `magic_stage_specs.stage` 제약.
- 시각은 UTC ISO 8601로 주고받는다. 저장 시각은 서버가 찍는다.

**오류와 CORS**
- 모든 오류는 `{ "code", "message" }` 형식이다. FastAPI가 기본으로 만드는 404, 405, 422와 예상하지 못한 500도 맞춘다. 게임은 `code`로 판단한다.
- Supabase에 연결하지 못한 것(503)과 인증 실패(401)를 섞지 않는다.
- CORS는 `ALLOWED_ORIGINS`에 적은 주소만 허용한다. 오류 응답에도 CORS 헤더가 있어야 브라우저에서 읽을 수 있다. 500에서 빠지기 쉬우므로 직접 확인한다.

## 코드

- 코드는 `src/`에 두고, 시작 파일은 `src/main.py`다.
- 요청과 응답은 Pydantic 모델로 정의한다. JSON 이름은 `snake_case`를 쓴다. 강화 종류의 이름만 예외다.
- 동기 Supabase 클라이언트를 쓰는 엔드포인트는 `def`로 만든다. `async def` 안에서 부르면 그동안 다른 요청이 멈춘다.
- 함수에는 타입 힌트를 쓴다. 주석은 한국어로, 코드만 봐서는 알 수 없는 이유를 적는다.
- 테이블, 제약, 권한, RPC를 만드는 SQL도 파일로 저장소에 남긴다.

## 실행

PowerShell 기준이다. 의존성은 `requirements.txt`에 적는다.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn main:app --app-dir src --reload
```

API 문서는 `http://127.0.0.1:8000/docs`에서 본다.

환경 변수는 `.env`에 둔다. `.env`는 커밋하지 않고, 이름만 적은 `.env.example`을 커밋한다.

| 이름 | 용도 |
| --- | --- |
| `SUPABASE_URL` | Supabase 프로젝트 주소 |
| `SUPABASE_SECRET_KEY` | 서버 전용 키(`sb_secret_...`). 예전 `service_role` 키는 쓰지 않는다 |
| `ALLOWED_ORIGINS` | CORS로 허용할 게임 주소 목록 |

Supabase 프로젝트는 이 게임 전용이며, `Confirm email`을 끈다. 켜져 있으면 가입 직후 로그인이 거절된다.

## 확인

- API를 만들거나 고치면 명세 11장의 확인 항목을 실제로 실행하고 결과를 알린다. 실행하지 못한 항목은 그렇다고 적는다.
- 테스트에는 `player@example.com` 같은 가짜 이메일을 쓴다.

## 커밋

- 형식은 `type: 설명`이고 설명은 한국어로 쓴다. type은 `build` `chore` `ci` `docs` `feat` `fix` `perf` `refactor` `revert` `style` `test` 중에서 고른다.

## 지금 하지 않는 것

임의로 만들지 않는다.

- 늦게 도착한 이전 저장 막기(`revision`), 여러 기기 동시 접속 막기
- 오프라인 수입, 음량 저장
- 업그레이드 스펙을 뺀 기획 데이터(보스, 몬스터, 필드) 조회, 기획 데이터 수정용 API
- 로그아웃, 자동 로그인, 비밀번호 찾기와 변경, 계정 삭제, 이메일 인증
