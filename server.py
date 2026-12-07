"""오늘의 단어 — 표준 라이브러리만 쓰는 서버. 실행: python3 server.py [port]
환경변수: DB_PATH (기본 ./words.db), SIGNUP_ENABLED (기본 true)"""
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).parent
DB_PATH = os.environ.get("DB_PATH", str(ROOT / "words.db"))
SIGNUP_ENABLED = os.environ.get("SIGNUP_ENABLED", "true").lower() != "false"
KST = timezone(timedelta(hours=9))  # 사용자가 한국 기준. 서버(UTC)와 무관하게 자정에 날짜가 바뀐다
LANGS = {"en", "ja"}
# ponytail: Leitner 박스. 정답률별 세밀한 조정이 필요하면 SM-2(ease factor)로 교체
INTERVALS = [1, 2, 4, 7, 15, 30]
SESSION_DAYS = 30
PBKDF2_ITER = 600_000
USERNAME_RE = re.compile(r"[A-Za-z0-9_]{3,30}")

# 스키마 변경은 리스트 끝에 추가만 한다. 이미 배포된 항목은 고치지 않는다 (PRAGMA user_version 으로 번호 관리)
MIGRATIONS = [
    """
    CREATE TABLE users(
        id INTEGER PRIMARY KEY,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        pw TEXT NOT NULL,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE sessions(
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires TEXT NOT NULL);
    -- owner_id NULL = 공유 기본 단어(seed.json), 아니면 그 사용자가 추가한 단어
    CREATE TABLE words(
        id INTEGER PRIMARY KEY,
        lang TEXT NOT NULL CHECK (lang IN ('en', 'ja')),
        term TEXT NOT NULL, reading TEXT NOT NULL DEFAULT '',
        meaning TEXT NOT NULL, example TEXT NOT NULL DEFAULT '',
        owner_id INTEGER REFERENCES users(id) ON DELETE CASCADE);
    CREATE INDEX words_lang_owner ON words(lang, owner_id);
    CREATE TABLE progress(
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
        box INTEGER NOT NULL DEFAULT 0, due TEXT NOT NULL, introduced TEXT NOT NULL,
        PRIMARY KEY (user_id, word_id));
    CREATE INDEX progress_due ON progress(user_id, due);
    """,
    # 2: 수준 (1 기초 · 2 초급 · 3 중급). 직접 추가한 단어는 수준과 상관없이 먼저 나온다
    "ALTER TABLE words ADD COLUMN level INTEGER NOT NULL DEFAULT 2;",
    # 3: 단어별 짧은 회화 — JSON [[대사, 한국어 번역], ...], 화자는 A · B 번갈아
    "ALTER TABLE words ADD COLUMN dialogue TEXT NOT NULL DEFAULT '[]';",
    # 4: 한글 발음 (일본어는 가나에서 자동, 영어는 seed 에 적은 값)
    "ALTER TABLE words ADD COLUMN pron TEXT NOT NULL DEFAULT '';",
]
LEVELS = {1, 2, 3}


def connect(path=DB_PATH):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0 and conn.execute("SELECT 1 FROM sqlite_master WHERE name='words'").fetchone():
        sys.exit(f"{path} 는 로그인 도입 전 프로토타입 DB 입니다. 지우고 다시 실행하세요.")
    for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(sql)
        conn.execute(f"PRAGMA user_version = {i}")
    sync_seed(conn)
    return conn


def sync_seed(conn):
    """seed.json = 공유 단어의 원본 (멱등, 시작할 때마다).
    {lang: {level: [[term, reading, meaning, example, dialogue?, pron?], ...]}}. pron 이 없으면 auto_pron. (lang, term) 이 같으면 내용 · 수준을 고치고, 없으면 넣는다.
    seed 에서 빠진 공유 단어는 아무도 배우지 않았을 때만 지운다 (누군가의 진도가 있으면 남김)."""
    seed = json.loads((ROOT / "seed.json").read_text(encoding="utf-8"))
    flat = [(lang, int(level), *row[:4], json.dumps(row[4] if len(row) > 4 else [], ensure_ascii=False),
             row[5] if len(row) > 5 else auto_pron(lang, row[0], row[1]))
            for lang, levels in seed.items() for level, rows in levels.items() for row in rows]
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS seed(lang, level, term, reading, meaning, example, dialogue, pron)")
    conn.execute("DELETE FROM seed")
    conn.executemany("INSERT INTO seed VALUES (?,?,?,?,?,?,?,?)", flat)
    conn.executescript("""
        UPDATE words SET (level, reading, meaning, example, dialogue, pron) =
            (SELECT s.level, s.reading, s.meaning, s.example, s.dialogue, s.pron FROM seed s WHERE s.lang = words.lang AND s.term = words.term)
        WHERE owner_id IS NULL AND EXISTS (SELECT 1 FROM seed s WHERE s.lang = words.lang AND s.term = words.term);
        INSERT INTO words(lang, level, term, reading, meaning, example, dialogue, pron)
            SELECT * FROM seed s WHERE NOT EXISTS
                (SELECT 1 FROM words w WHERE w.owner_id IS NULL AND w.lang = s.lang AND w.term = s.term);
        DELETE FROM words WHERE owner_id IS NULL
            AND NOT EXISTS (SELECT 1 FROM seed s WHERE s.lang = words.lang AND s.term = words.term)
            AND id NOT IN (SELECT word_id FROM progress);
        DROP TABLE seed;
    """)
    conn.commit()


# ── 일본어 가나 → 한글 발음 ───────────────────────────────
# 한국 학습서 표기 (なるほど 나루호도 · ちょっと 촛토 · コーヒー 코오히이). 조사 は · へ 는 구분 못 하므로 seed 에서 직접 적는다
_V = {"a": 0, "i": 20, "u": 13, "e": 5, "o": 8, "U": 18}  # U = ㅡ (す · つ · ず · づ)
_Y = {0: 2, 13: 17, 8: 12}  # ㅏ→ㅑ ㅜ→ㅠ ㅗ→ㅛ
_KANA = {}
for row, init, vowels in [
    ("あいうえお", 11, "aiueo"), ("かきくけこ", 15, "aiueo"), ("がぎぐげご", 0, "aiueo"),
    ("さしすせそ", 9, "aiUeo"), ("ざじずぜぞ", 12, "aiUeo"), ("たてと", 16, "aeo"), ("ちつ", 14, "iU"),
    ("だでど", 3, "aeo"), ("ぢづ", 12, "iU"), ("なにぬねの", 2, "aiueo"), ("はひふへほ", 18, "aiueo"),
    ("ばびぶべぼ", 7, "aiueo"), ("ぱぴぷぺぽ", 17, "aiueo"), ("まみむめも", 6, "aiueo"),
    ("らりるれろ", 5, "aiueo"), ("を", 11, "o"), ("ゔ", 7, "u"),
]:
    for ch, v in zip(row, vowels):
        _KANA[ch] = (init, _V[v])
_KANA.update({"や": (11, 2), "ゆ": (11, 17), "よ": (11, 12), "わ": (11, 9)})
_SMALL_Y = {"ゃ": 0, "ゅ": 13, "ょ": 8}
_SMALL_V = {"ぁ": 0, "ぃ": 20, "ぅ": 13, "ぇ": 5, "ぉ": 8}
_W = {0: 9, 20: 16, 5: 15, 8: 14}
_PLAIN = {2: 0, 17: 13, 12: 8, 9: 0, 16: 20, 15: 5, 14: 4}  # 장음 반복용: ㅑ→ㅏ ㅠ→ㅜ ㅛ→ㅗ ㅘ→ㅏ ㅟ→ㅣ ㅞ→ㅔ ㅝ→ㅓ  # ウ + 작은 모음: ウァ 와 · ウィ 위 · ウェ 웨 · ウォ 워


def kana_to_hangul(text):
    out = []  # 한글은 [초성, 중성, 종성] 리스트, 나머지는 문자 그대로
    for ch in text:
        if "ァ" <= ch <= "ヶ":
            ch = chr(ord(ch) - 0x60)  # 가타카나 → 히라가나
        last = out[-1] if out and isinstance(out[-1], list) else None
        if ch in _KANA:
            out.append([*_KANA[ch], 0])
        elif ch in _SMALL_Y and last:
            v = _SMALL_Y[ch]
            last[1] = v if last[0] in (12, 14) else _Y[v]  # じゃ 자 · ちゃ 차, きゃ 캬
        elif ch in _SMALL_V and last:
            v = _V["aiueo"[list(_SMALL_V).index(ch)]]
            if last[0] == 18 and last[1] == 13:  # ファ 파 · フィ 피 · フェ 페 · フォ 포
                last[0], last[1] = 17, v
            else:
                last[1] = _W[v] if last[1] == 13 and v in _W and last[0] == 11 else v
        elif ch in "っッ" and last:
            last[2] = 19  # ㅅ 받침
        elif ch in "んン" and last:
            last[2] = 4  # ㄴ 받침
        elif ch in "んン":
            out.append([11, 18, 4])  # 맨 앞 ん → 은
        elif ch == "ー" and last:
            out.append([11, _PLAIN.get(last[1], last[1]), 0])  # 장음은 모음을 한 번 더: コーヒー 코오히이
        else:
            out.append({"、": ", ", "。": "", "？": "?", "！": "!", "　": " ", "〜": "~", "～": "~"}.get(ch, ch))
    return "".join(chr(0xAC00 + (c[0] * 21 + c[1]) * 28 + c[2]) if isinstance(c, list) else c for c in out).strip()


def auto_pron(lang, term, reading):
    """일본어는 읽기(없으면 단어가 가나일 때 단어)에서 자동. 한자가 남으면 비운다. 영어는 자동 없음."""
    if lang != "ja":
        return ""
    src = reading or term
    return "" if re.search(r"[\u4e00-\u9fff]", src) else kana_to_hangul(src)


def rows(cur):
    out = [dict(r) for r in cur.fetchall()]
    for r in out:
        if "dialogue" in r:
            r["dialogue"] = json.loads(r["dialogue"])
    return out


# ── 인증 ──────────────────────────────────────────────

def hash_pw(password, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ITER).hex()
    return f"pbkdf2_sha256${PBKDF2_ITER}${salt}${h}"


def check_pw(password, stored):
    _, _, salt, _ = stored.split("$")
    return hmac.compare_digest(hash_pw(password, salt), stored)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(conn, user_id, now):
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO sessions VALUES (?,?,?)",
                 (token_hash(token), user_id, (now + timedelta(days=SESSION_DAYS)).isoformat()))
    conn.execute("DELETE FROM sessions WHERE expires < ?", (now.isoformat(),))
    conn.commit()
    return token


def signup(conn, username, password, now):
    """성공하면 토큰, 실패하면 ValueError(사용자에게 보여줄 문구)."""
    if not USERNAME_RE.fullmatch(username or ""):
        raise ValueError("아이디는 영문 · 숫자 · _ 3~30자")
    if not 8 <= len(password or "") <= 128:
        raise ValueError("비밀번호는 8~128자")
    try:
        cur = conn.execute("INSERT INTO users(username, pw) VALUES (?,?)", (username, hash_pw(password)))
    except sqlite3.IntegrityError:
        raise ValueError("이미 있는 아이디예요") from None
    return new_session(conn, cur.lastrowid, now)


def login(conn, username, password, now):
    row = conn.execute("SELECT id, pw FROM users WHERE username=?", (username or "",)).fetchone()
    if not row or not check_pw(password or "", row["pw"]):
        return None
    return new_session(conn, row["id"], now)


def session_user(conn, token, now):
    if not token:
        return None
    row = conn.execute(
        "SELECT u.id, u.username FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash=? AND s.expires>=?",
        (token_hash(token), now.isoformat())).fetchone()
    return dict(row) if row else None


# ── 학습 ──────────────────────────────────────────────

VISIBLE = "(w.owner_id IS NULL OR w.owner_id = :uid)"
WITH_PROGRESS = """SELECT w.*, p.box, p.due, p.introduced FROM words w
                   JOIN progress p ON p.word_id = w.id AND p.user_id = :uid"""


def today_words(conn, uid, lang, n, today, level=1):
    """새 단어는 내가 추가한 단어 먼저, 그다음 고른 수준 이상에서 쉬운 순."""
    a = {"uid": uid, "lang": lang, "level": level, "t": today.isoformat(), "tomorrow": (today + timedelta(days=1)).isoformat()}
    have = conn.execute("SELECT COUNT(*) FROM progress p JOIN words w ON w.id=p.word_id "
                        "WHERE p.user_id=:uid AND w.lang=:lang AND p.introduced=:t", a).fetchone()[0]
    if have < n:
        conn.execute(f"""INSERT INTO progress(user_id, word_id, box, due, introduced)
            SELECT :uid, w.id, 0, :tomorrow, :t FROM words w
            WHERE w.lang=:lang AND {VISIBLE} AND (w.owner_id = :uid OR w.level >= :level)
              AND w.id NOT IN (SELECT word_id FROM progress WHERE user_id=:uid)
            ORDER BY w.owner_id IS NULL, w.level, w.id LIMIT :k""", {**a, "k": n - have})
        conn.commit()
    return rows(conn.execute(f"{WITH_PROGRESS} WHERE w.lang=:lang AND p.introduced=:t ORDER BY w.owner_id IS NULL, w.level, w.id", a))


def review_words(conn, uid, lang, today):
    return rows(conn.execute(f"{WITH_PROGRESS} WHERE w.lang=:lang AND p.due<=:t AND p.introduced<:t ORDER BY p.due, w.id",
                             {"uid": uid, "lang": lang, "t": today.isoformat()}))


def answer(conn, uid, word_id, known, today):
    row = conn.execute("SELECT box FROM progress WHERE user_id=? AND word_id=?", (uid, word_id)).fetchone()
    if not row:
        return None
    box = min(row["box"] + 1, len(INTERVALS) - 1) if known else 0
    due = (today + timedelta(days=INTERVALS[box])).isoformat()
    conn.execute("UPDATE progress SET box=?, due=? WHERE user_id=? AND word_id=?", (box, due, uid, word_id))
    conn.commit()
    return {"id": word_id, "box": box, "due": due}


def stats(conn, uid, lang, today):
    a = {"uid": uid, "lang": lang, "t": today.isoformat()}
    one = lambda sql: conn.execute(sql, a).fetchone()[0]
    return {
        "review": one(f"SELECT COUNT(*) FROM ({WITH_PROGRESS} WHERE w.lang=:lang AND p.due<=:t AND p.introduced<:t)"),
        "learned": one(f"SELECT COUNT(*) FROM ({WITH_PROGRESS} WHERE w.lang=:lang)"),
        "total": one(f"SELECT COUNT(*) FROM words w WHERE w.lang=:lang AND {VISIBLE}"),
    }


def blank(example, term):
    """예문에서 단어를 ____ 로. 영어는 대소문자 무시, 일본어는 그대로 찾는다. 못 찾으면 None (활용형 등)."""
    m = re.search(re.escape(term), example, re.IGNORECASE)
    return example[:m.start()] + "____" + example[m.end():] if m and term.strip() else None


def quiz(conn, uid, lang, n, rng=random):
    """이미 배운 단어로 4지선다. kind: meaning(단어→뜻) · term(뜻→단어) · blank(예문 빈칸→단어).
    오답 보기는 같은 언어에서, 같은 수준을 먼저 고른다. 정답 판정은 화면에서 (개인용이라 숨기지 않음)."""
    learned = rows(conn.execute(f"{WITH_PROGRESS} WHERE w.lang=:lang", {"uid": uid, "lang": lang}))
    pool = rows(conn.execute(f"SELECT id, term, meaning, level FROM words w WHERE w.lang=:lang AND {VISIBLE}",
                             {"uid": uid, "lang": lang}))
    out = []
    for w in rng.sample(learned, min(n, len(learned))):
        sentence = blank(w["example"], w["term"])
        kind = rng.choice(["meaning", "term"] + (["blank"] if sentence else []))
        field = "meaning" if kind == "meaning" else "term"
        others = sorted((x for x in pool if x[field] != w[field]), key=lambda x: (x["level"] != w["level"], rng.random()))
        wrong = list(dict.fromkeys(x[field] for x in others))[:3]
        if len(wrong) < 3:
            continue
        choices = wrong + [w[field]]
        rng.shuffle(choices)
        prompt = {"meaning": w["term"], "term": w["meaning"], "blank": sentence}[kind]
        out.append({"id": w["id"], "kind": kind, "term": w["term"], "pron": w["pron"], "prompt": prompt, "reading": w["reading"] if kind == "meaning" else "",
                    "hint": w["meaning"] if kind == "blank" else "", "choices": choices, "answer": choices.index(w[field])})
    return out


def list_words(conn, uid, lang):
    return rows(conn.execute(f"""SELECT w.*, p.box, p.introduced FROM words w
        LEFT JOIN progress p ON p.word_id = w.id AND p.user_id = :uid
        WHERE w.lang=:lang AND {VISIBLE} ORDER BY w.owner_id IS NULL, w.id DESC""", {"uid": uid, "lang": lang}))


def add_word(conn, uid, b):
    clean = lambda k, limit: str(b.get(k) or "").strip()[:limit]
    lang, term, meaning = b.get("lang"), clean("term", 100), clean("meaning", 300)
    if lang not in LANGS or not term or not meaning:
        raise ValueError("lang, term, meaning 필수")
    reading = clean("reading", 100)
    pron = clean("pron", 100) or auto_pron(lang, term, reading)
    cur = conn.execute("INSERT INTO words(lang, term, reading, meaning, example, pron, owner_id) VALUES (?,?,?,?,?,?,?)",
                       (lang, term, reading, meaning, clean("example", 300), pron, uid))
    conn.commit()
    return cur.lastrowid


def delete_word(conn, uid, word_id):
    """본인이 추가한 단어만. 공유 단어 · 남의 단어는 False (→ 404)."""
    deleted = conn.execute("DELETE FROM words WHERE id=? AND owner_id=?", (word_id, uid)).rowcount
    conn.commit()
    return bool(deleted)


# ── HTTP ─────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    conn = None

    def send(self, code, body=None, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 10_000:
            raise ValueError("요청이 너무 큽니다")
        return json.loads(self.rfile.read(length) or b"{}")

    def route(self, method):
        url = urlparse(self.path)
        path, q = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        c, now = self.conn, datetime.now(KST)
        today = now.date()

        if method == "GET" and path in ("/", "/index.html"):
            return self.send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        # 인증 없이 열린 경로: 가입 · 로그인 (토큰을 받기 위한 것이므로)
        if method == "POST" and path == "/api/signup":
            if not SIGNUP_ENABLED:
                return self.send(403, {"error": "지금은 가입을 받지 않아요"})
            b = self.body()
            try:
                return self.send(201, {"token": signup(c, b.get("username"), b.get("password"), now)})
            except ValueError as e:
                return self.send(400, {"error": str(e)})
        if method == "POST" and path == "/api/login":
            b = self.body()
            token = login(c, b.get("username"), b.get("password"), now)
            return self.send(200, {"token": token}) if token else self.send(401, {"error": "아이디 또는 비밀번호가 틀려요"})

        token = self.headers.get("X-Auth-Token")
        user = session_user(c, token, now)
        if not user:
            return self.send(401, {"error": "로그인이 필요해요"})
        uid = user["id"]
        lang = q.get("lang", "en")
        if lang not in LANGS:
            raise ValueError("lang 은 en 또는 ja")

        if method == "GET" and path == "/api/me":
            return self.send(200, {"username": user["username"]})
        if method == "POST" and path == "/api/logout":
            c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
            c.commit()
            return self.send(204)
        if method == "GET" and path == "/api/today":
            level = int(q.get("level", 1))
            if level not in LEVELS:
                raise ValueError("level 은 1~3")
            return self.send(200, today_words(c, uid, lang, max(1, min(int(q.get("n", 10)), 50)), today, level))
        if method == "GET" and path == "/api/review":
            return self.send(200, review_words(c, uid, lang, today))
        if method == "GET" and path == "/api/quiz":
            return self.send(200, quiz(c, uid, lang, max(1, min(int(q.get("n", 10)), 30))))
        if method == "GET" and path == "/api/stats":
            return self.send(200, stats(c, uid, lang, today))
        if method == "GET" and path == "/api/words":
            return self.send(200, list_words(c, uid, lang))
        if method == "POST" and path == "/api/answer":
            b = self.body()
            res = answer(c, uid, int(b["id"]), bool(b.get("known")), today)
            return self.send(200, res) if res else self.send(404, {"error": "not found"})
        if method == "POST" and path == "/api/words":
            return self.send(201, {"id": add_word(c, uid, self.body())})
        m = re.fullmatch(r"/api/words/(\d+)", path)
        if method == "DELETE" and m:
            return self.send(204) if delete_word(c, uid, int(m.group(1))) else self.send(404, {"error": "not found"})
        self.send(404, {"error": "not found"})

    def run(self, method):
        try:
            self.route(method)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            self.send(400, {"error": str(e)})

    def do_GET(self): self.run("GET")
    def do_POST(self): self.run("POST")
    def do_DELETE(self): self.run("DELETE")

    def log_message(self, fmt, *args):  # 토큰이 쿼리에 없으므로 기본 로그 그대로 써도 안전. 경로만 남긴다
        sys.stderr.write(f"{self.command} {urlparse(self.path).path} {args[1] if len(args) > 1 else ''}\n")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", 8000))
    Handler.conn = connect()
    print(f"http://localhost:{port}  (signup {'on' if SIGNUP_ENABLED else 'off'})", flush=True)
    # ponytail: 단일 스레드 — sqlite 연결 공유가 안전하고 소수 사용자엔 충분. 비밀번호 해시(~0.3s) 동안 다른 요청이 기다린다.
    # 사용자가 늘면 ThreadingHTTPServer + 요청마다 connect(), 로그인 시도 횟수 제한 추가
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
