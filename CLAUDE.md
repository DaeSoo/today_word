# today_word

매일 영어 · 일본어 단어를 외우는 웹앱. 오늘의 단어 N개 · 플래시카드 · 간격 반복 복습(Leitner) · 발음 듣기(브라우저 TTS). 개인 프로젝트.
작업 방식 · 규칙은 형제 프로젝트 `../cepagelab/CLAUDE.md` 를 따르되, 이 저장소에 맞게 줄였다.

## 결정 사항

- **여러 명이 쓴다 (회원가입)** (2026-12-07): 기본 단어장(`seed.json`)은 공유, 직접 추가한 단어 · 복습 기록은 사용자별. 남의 데이터 id 로 요청하면 404 (존재 여부도 숨김).
- **호스팅**: cepagelab 과 같은 개인 OCI 서버에 Docker Compose + Caddy(HTTPS) 로 올린다 (`../cepagelab/deploy/compose/` 방식 참고). SQLite 파일은 Docker 볼륨에 둔다 — 서버리스(Vercel 등) 불가.
- **의존성 0개**: 백엔드는 Python 표준 라이브러리만 (`http.server` · `sqlite3`), 프론트는 빌드 없는 `index.html` 하나.

## 구조

| 경로 | 내용 |
|---|---|
| `server.py` | HTTP 서버 + API + SQLite. 첫 실행 시 `seed.json` 로드 |
| `index.html` | UI 전체 (탭: 오늘 / 복습 / 단어장) |
| `seed.json` | 공유 단어의 원본 `{lang: {level: [[term, reading, meaning, example, [[대사, 번역], ...]], ...]}}`. level 1 기초 · 2 초급 · 3 중급 (회화용, 언어별 500개). 고치면 서버 시작 때 DB 에 반영 (`sync_seed`) |
| `test_server.py` | assert 기반 로직 체크 |
| `words.db` | 실행 시 생성. 저장소에 넣지 않는다 |
| `Dockerfile` · `deploy/` | 운영 이미지 · compose · 배포 스크립트. 절차는 `deploy/README.md` |

## 명령

```bash
python3 server.py [port]     # 기본 :8000
python3 test_server.py       # 완료 전 필수, "ok" 출력
deploy/deploy.sh             # 운영 배포 (사용자가 요청할 때만)
```

## 규칙

**진행 방식**
- 기존 결정에 반하지 않는 작업은 알아서 진행하고, 테스트가 통과하면 다음으로 간다. 기존 결정과 충돌 · 되돌리기 어려운 것 · 데이터 삭제 · 비용 · 외부 공개 · push · 배포만 멈추고 묻는다.
- 화면 시안은 Artifact(claude.ai 페이지)로 만들지 않는다. 브라우저를 대신 열지 않는다 (`open` 금지).

**DB · API · 보안**
- SQL 은 전부 파라미터 바인딩(`?`). 입력은 서버에서 검증 (lang 화이트리스트, 필수값, 길이 제한).
- 스키마를 바꾸면 기존 `words.db` 가 깨지지 않게 서버 시작 시 마이그레이션 (`PRAGMA user_version` 으로 번호 관리). 이미 배포된 마이그레이션은 고치지 않고 새 번호를 추가한다.
- 기본은 인증 필요. 인증 없이 열어 두는 경로를 늘릴 때는 이유를 코드 주석으로 남긴다.
- 비밀번호는 평문 저장 금지 (`hashlib.pbkdf2_hmac` sha256 60만 회 + salt — macOS 기본 Python 에 scrypt 가 없음). 비밀값은 저장소 · 문서에 적지 않는다.

**테스트**
- 로직이 바뀌면 `test_server.py` 에 실패할 수 있는 assert 를 하나 이상 추가한다.

**문서**
- 문서에는 저장소 기준 상대 경로만 쓴다. 이 맥의 절대 경로(`/Users/...`)나 임시 폴더 경로를 적지 않는다 — 회사 이름이 든 폴더명이 남지 않게.

**git**
- 커밋은 사용자가 요청할 때만. 메시지는 `[feat] 한국어 요약` + 본문 bullet. push 도 요청할 때만.
- 원격: GitHub `DaeSoo/today_word` (**공개 저장소**, `origin`, 2026-12-07 연결). 비밀값 · 서버 접속 정보 외의 개인 정보를 커밋하지 않는다.
- **커밋 작성자는 개인 계정만**: `DaeSoo <23332962+DaeSoo@users.noreply.github.com>` (저장소 로컬 `git config` 로 설정). 회사 계정 · 회사 이메일이 커밋에 나오면 안 된다. 커밋 전에 `git config user.email` 확인 (전역 설정은 회사 이메일).

**인프라**
- kubectl · helm 을 쓸 일이 생기면 반드시 `KUBECONFIG=~/.kube/config-wine-local`. 셸 기본 KUBECONFIG 에는 회사 클러스터가 있으니 기본값으로 실행하지 않는다.
