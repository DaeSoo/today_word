from datetime import datetime, timedelta
from pathlib import Path

from server import (add_word, answer, connect, delete_word, list_words, login, review_words,
                    session_user, signup, stats, today_words)

now = datetime(2026, 1, 1, 9, 0)
d0 = now.date()
conn = connect(":memory:")
shared = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]

# 가입 · 로그인 · 세션
ta = signup(conn, "alice", "password1", now)
uid_a = session_user(conn, ta, now)["id"]
uid_b = session_user(conn, signup(conn, "bob", "password2", now), now)["id"]
for bad in [("ALICE", "password9"), ("a", "password9"), ("carol", "short")]:
    try:
        signup(conn, *bad, now); raise AssertionError(bad)
    except ValueError:
        pass
assert login(conn, "alice", "wrong-pass", now) is None
assert session_user(conn, login(conn, "Alice", "password1", now), now)["id"] == uid_a
assert session_user(conn, ta, now + timedelta(days=31)) is None   # 만료
assert session_user(conn, "garbage", now) is None

# 오늘의 단어: 같은 날 두 번 호출해도 같은 결과, 사용자별 진도 분리
a = today_words(conn, uid_a, "en", 5, d0)
assert len(a) == 5 and [w["id"] for w in a] == [w["id"] for w in today_words(conn, uid_a, "en", 5, d0)]
assert stats(conn, uid_b, "en", d0)["learned"] == 0
d1 = d0 + timedelta(days=1)
assert {w["id"] for w in review_words(conn, uid_a, "en", d1)} == {w["id"] for w in a}
assert review_words(conn, uid_b, "en", d1) == []
assert not {w["id"] for w in today_words(conn, uid_a, "en", 5, d1)} & {w["id"] for w in a}

# Leitner
wid = a[0]["id"]
assert answer(conn, uid_a, wid, True, d1) == {"id": wid, "box": 1, "due": "2026-01-04"}
assert answer(conn, uid_a, wid, False, d1) == {"id": wid, "box": 0, "due": "2026-01-03"}
for _ in range(10):
    r = answer(conn, uid_a, wid, True, d1)
assert r["box"] == 5 and r["due"] == "2026-02-01"
assert answer(conn, uid_b, wid, True, d1) is None   # 배우지 않은 단어

# 직접 추가한 단어: 본인에게만 보이고 본인만 삭제
mine = add_word(conn, uid_a, {"lang": "en", "term": "serendipity", "meaning": "뜻밖의 행운"})
assert any(w["id"] == mine for w in list_words(conn, uid_a, "en"))
assert not any(w["id"] == mine for w in list_words(conn, uid_b, "en"))
assert not delete_word(conn, uid_b, mine) and not delete_word(conn, uid_a, wid)  # 남의 것 · 공유 단어
assert delete_word(conn, uid_a, mine)
try:
    add_word(conn, uid_a, {"lang": "xx", "term": "a", "meaning": "b"}); raise AssertionError
except ValueError:
    pass

# 수준: 고른 수준 이상에서만, 쉬운 순. 내가 추가한 단어는 수준과 상관없이 먼저
uid_c = session_user(conn, signup(conn, "carol", "password3", now), now)["id"]
mine_c = add_word(conn, uid_c, {"lang": "ja", "term": "猫", "meaning": "고양이"})
levels = {r["level"] for r in conn.execute("SELECT level FROM words WHERE owner_id IS NULL AND lang='ja'")}
top = max(levels)
got = today_words(conn, uid_c, "ja", 3, d0, level=top)
assert got[0]["id"] == mine_c and all(w["level"] >= top for w in got[1:]), got

# 문제: 배운 단어에서만, 보기 4개 중 정답 1개, 오답은 정답과 다름
import random
from server import blank, quiz
assert quiz(conn, uid_b, "en", 5) == []                                  # 배운 게 없으면 문제 없음
qs = quiz(conn, uid_a, "en", 30, random.Random(0))
learned_a = {r[0] for r in conn.execute("SELECT word_id FROM progress WHERE user_id=?", (uid_a,))}
assert qs and {q["id"] for q in qs} <= learned_a
for q in qs:
    assert len(q["choices"]) == 4 == len(set(q["choices"])) and 0 <= q["answer"] < 4
    w = conn.execute("SELECT term, meaning FROM words WHERE id=?", (q["id"],)).fetchone()
    assert q["choices"][q["answer"]] == (w["meaning"] if q["kind"] == "meaning" else w["term"])
assert blank("Hang out with me!", "hang out") == "____ with me!"
assert blank("間に合った", "間に合う") is None

# 한글 발음: 일본어는 가나에서 자동 (요음 · 촉음 · 발음 · 장음 · 외래어), 영어는 입력값만
from server import kana_to_hangul as k2h
for kana, ko in {"なるほど": "나루호도", "ちょっと": "촛토", "しんぶん": "신분", "コーヒー": "코오히이",
                 "ファイル": "파이루", "ウィーン": "위인", "じゃあ": "자아", "つまらない": "츠마라나이"}.items():
    assert k2h(kana) == ko, (kana, k2h(kana))
cat = add_word(conn, uid_a, {"lang": "ja", "term": "猫", "reading": "ねこ", "meaning": "고양이"})
dog = add_word(conn, uid_a, {"lang": "en", "term": "dog", "meaning": "개"})
pr = {r["id"]: r["pron"] for r in conn.execute("SELECT id, pron FROM words WHERE id IN (?,?)", (cat, dog))}
assert pr == {cat: "네코", dog: ""}
assert conn.execute("SELECT pron FROM words WHERE term='こんにちは'").fetchone()[0] == "콘니치와"  # seed 직접 지정

# 시드 동기화: 내용 · 수준 수정 반영, 빠진 공유 단어는 아무도 안 배웠으면 삭제 · 배운 사람이 있으면 남김
import json, os, tempfile
import server
tmp = tempfile.mkdtemp()
server.ROOT = Path(tmp)
def write_seed(d):
    Path(tmp, "seed.json").write_text(json.dumps(d, ensure_ascii=False))
db = os.path.join(tmp, "t.db")
write_seed({"en": {"1": [["hi", "", "안녕", "Hi!"], ["bye", "", "잘 가", "Bye!"], ["yo", "", "야", "Yo!"]]}})
c2 = connect(db)
assert c2.execute("SELECT COUNT(*) FROM words").fetchone()[0] == 3
u = session_user(c2, signup(c2, "dave", "password4", now), now)["id"]
learned = {w["term"] for w in today_words(c2, u, "en", 1, d0)}          # "hi" 학습
write_seed({"en": {"2": [["bye", "", "안녕히", "Bye now!"]], "1": [["new", "", "새", "New!"]]}})
c2 = connect(db)
w = {r["term"]: dict(r) for r in c2.execute("SELECT * FROM words")}
assert set(w) == {"hi", "bye", "new"} and learned == {"hi"}            # yo 삭제, hi 는 진도 있어 남음
assert w["bye"]["meaning"] == "안녕히" and w["bye"]["level"] == 2
c2 = connect(db)                                                        # 멱등
assert c2.execute("SELECT COUNT(*) FROM words").fetchone()[0] == 3
print("ok")
