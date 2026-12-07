# 배포 (OCI 서버, cepagelab 과 같은 머신)

```
브라우저 ──:443──▶ cepagelab caddy (HTTPS) ──▶ today-word:8000 (Python, SQLite 볼륨)
```

- 주소: `https://word.144-24-68-147.sslip.io` (sslip.io 는 하위 이름도 같은 IP 로 풀린다. 도메인을 사면 caddy 주소만 바꾼다)
- `deploy/deploy.sh` — 테스트 → 파일 전송 → 서버에서 이미지 빌드 · 기동. 작업 중인 파일이 그대로 올라간다 (git 없음).
- 데이터: 볼륨 `today-word_data` 의 `words.db`. **백업 없음** (아래 수동 백업).
- **가입 닫힘** (2026-12-07): 서버 `~/today-word/.env` 에 `SIGNUP_ENABLED=false` → `docker compose up -d`.
- 가입이 닫혀 있을 때 계정 만들기 (서버에서, 비밀번호 길이 규칙을 거치지 않음):
  `docker compose exec -T today-word python -c "import server; c=server.connect(); c.execute('INSERT INTO users(username, pw) VALUES (?,?)', ('아이디', server.hash_pw('비밀번호'))); c.commit()"`

## 최초 1회: cepagelab caddy 에 주소 추가 (2026-12-07 완료)

`cepagelab/deploy/compose/Caddyfile` 에 추가:

```
word.144-24-68-147.sslip.io {
	encode gzip
	reverse_proxy today-word:8000
}
```

today-word 를 먼저 한 번 띄운 뒤(caddy 가 이름을 찾을 수 있게) cepagelab 을 배포하거나, 서버에서
`cd ~/cepagelab && docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`.

## 운영 메모

- 로그: `ssh -i ~/.ssh/oci_key ubuntu@144.24.68.147 'cd ~/today-word && docker compose logs -f'`
- 수동 백업: `docker compose exec -T today-word python -c "import sqlite3; sqlite3.connect('/data/words.db').backup(sqlite3.connect('/data/backup.db'))"` 후 `docker cp today-word:/data/backup.db .`
