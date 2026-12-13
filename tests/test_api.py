# -*- coding: utf-8 -*-
"""API/HTML-тесты WhA/Bever MVP-0 — только через fastapi.testclient.TestClient.

Изоляция: каждый тест поднимает приложение на СВОЕЙ чистой базе во временной
папке — reload(app.db) + подмена db.DB_PATH → reload(app.main) ДО создания
TestClient (app.main читает ключи и BASE_URL при импорте). Боевой wha.db
не открывается ни разу. Запуск (Windows, консоль в cp1251):

    python -X utf8 -m pytest tests/ -v
"""
import csv
import importlib
import io
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.db  # безопасно: import лишь вычисляет DB_PATH, файл не открывается

ADMIN_KEY = "t-admin-key"
STEWARD_KEY = "t-steward-key"
BASE_URL = "http://testlocal"
PAST_DT = "2020-01-01 18:00:00"  # «событие давно прошло» — как в tests/simulate.py
ROLES = {"admin": ADMIN_KEY, "steward": STEWARD_KEY, "чужой": "no-such-key"}
MSK = timezone(timedelta(hours=3))  # та же зона, что у приложения (now_str)


def msk_dt(**kw):
    return (datetime.now(MSK) + timedelta(**kw)).strftime("%Y-%m-%d %H:%M:%S")

CSV_HEADER = ["event_id", "event_title", "user_id", "user_name", "marked_at",
              "variant", "acq_count", "num_going_at_mark", "checkin_source",
              "checkin_at", "survey_attended", "arranged_outside",
              "event_starts_at", "is_paid", "place", "arranged_where", "home_area"]


# ---------- изоляция: свежая база на каждый тест ----------

def _boot(db_file, monkeypatch, admin_key=ADMIN_KEY):
    """Перезагружает приложение на новую базу; возвращает FastAPI-объект."""
    monkeypatch.setenv("WHA_ADMIN_KEY", admin_key)
    monkeypatch.setenv("WHA_STEWARD_KEY", STEWARD_KEY)
    monkeypatch.setenv("WHA_BASE_URL", BASE_URL)
    importlib.reload(app.db)                       # сброс пути к базе
    monkeypatch.setattr(app.db, "DB_PATH", str(db_file))
    main = importlib.import_module("app.main")     # ключи читаются при импорте
    importlib.reload(main)                         # init_db() уже на временной базе
    assert app.db.DB_PATH == str(db_file) and os.path.exists(db_file)
    return main.app


@pytest.fixture
def core(tmp_path, monkeypatch):
    """FastAPI-приложение на чистой базе в tmp_path (своя для каждого теста)."""
    return _boot(tmp_path / "test.db", monkeypatch)


# ---------- helpers: прямые запросы к текущей временной базе ----------

def q(sql, params=()):
    conn = sqlite3.connect(app.db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def q1(sql, params=()):
    return q(sql, params)[0]


def run_sql(sql, params=()):
    conn = sqlite3.connect(app.db.DB_PATH)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def future_dt(hours):
    # та же зона, что у now_str() приложения, иначе граничные тесты плывут
    return (datetime.now(MSK) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


def make_past(event_id):
    """«Событие наступило и прошло» — переводим дату прямым SQL (как simulate.py)."""
    run_sql("UPDATE events SET starts_at=? WHERE id=?", (PAST_DT, event_id))


def join(app_obj, name, consent=True):
    c = TestClient(app_obj, follow_redirects=False)
    data = {"name": name}
    if consent:
        data["consent"] = "on"
    r = c.post("/join", data=data)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert "t=" in r.headers.get("set-cookie", "")
    return c


def create_event(app_obj, title="Событие", starts_at=None, place="", note="",
                 is_paid=False, key=ADMIN_KEY):
    data = {"key": key, "title": title, "starts_at": starts_at or future_dt(24)}
    if place:
        data["place"] = place
    if note:
        data["note"] = note
    if is_paid:
        data["is_paid"] = "on"
    admin = TestClient(app_obj, follow_redirects=False)
    r = admin.post("/admin/event", data=data)
    assert r.status_code == 303, r.text
    return q1("SELECT id FROM events ORDER BY id DESC LIMIT 1")["id"]


def uid(client):
    token = client.cookies.get("t")
    return q1("SELECT id FROM users WHERE token=?", (token,))["id"]


def mark(client, event_id):
    r = client.post(f"/event/{event_id}/mark")
    assert r.status_code == 303 and r.headers["location"] == f"/event/{event_id}"


def know(client, event_id, ids):
    r = client.post(f"/event/{event_id}/know",
                    data={"known": [str(i) for i in ids]})
    assert r.status_code == 303


def shown_variant(html):
    """Какой вариант показан на странице события: names / counter / None."""
    if "идут твои знакомые" in html:
        return "names"
    if "сколько идёт" in html:
        return "counter"
    return None


def build_graph(app_obj):
    """Три пользователя с графом знакомств (u2~u1, u3~u1, u3~u2) на своём событии."""
    ev = create_event(app_obj, "Графовое")
    u1, u2, u3 = join(app_obj, "Аня"), join(app_obj, "Максим"), join(app_obj, "Оля")
    mark(u1, ev)
    mark(u2, ev)
    know(u2, ev, [uid(u1)])
    mark(u3, ev)
    know(u3, ev, [uid(u1), uid(u2)])
    return ev, u1, u2, u3


# ---------- 0. изоляция ----------

def test_iso_two_dbs(tmp_path_factory, monkeypatch):
    """Паттерн reload+tmp даёт изоляцию: две базы подряд, данные не пересекаются."""
    dir1 = tmp_path_factory.mktemp("iso1")
    dir2 = tmp_path_factory.mktemp("iso2")
    app1 = _boot(dir1 / "a.db", monkeypatch)
    c1 = TestClient(app1, follow_redirects=False)
    c1.post("/join", data={"name": "Аня", "consent": "on"})
    token1 = c1.cookies.get("t")

    app2 = _boot(dir2 / "b.db", monkeypatch)
    c2 = TestClient(app2, follow_redirects=False)
    r = c2.get(f"/j/{token1}")                     # токен из базы 1 в базе 2 не действует
    assert r.status_code == 303 and r.headers["location"] == "/start"
    assert c2.get("/").status_code == 303           # и «/» без cookie → /start
    c2.post("/join", data={"name": "Максим", "consent": "on"})

    for db_file, expected in ((dir1 / "a.db", ["Аня"]), (dir2 / "b.db", ["Максим"])):
        conn = sqlite3.connect(db_file)
        names = [r[0] for r in conn.execute("SELECT name FROM users")]
        conn.close()
        assert names == expected


# ---------- 1. вход ----------

def test_join_creates_user_and_cookie(core):
    c = join(core, "Аня")
    token = c.cookies.get("t")
    row = q1("SELECT * FROM users")
    assert row["token"] == token and row["name"] == "Аня" and row["consent"] == 1
    r = c.get("/")
    assert r.status_code == 200 and "привет, Аня" in r.text


def test_join_blank_name_becomes_guest(core):
    join(core, "   ")
    assert q1("SELECT name FROM users")["name"] == "Гость"


def test_personal_link_valid(core):
    u1 = join(core, "Аня")
    token = u1.cookies.get("t")
    anon = TestClient(core, follow_redirects=False)
    r = anon.get(f"/j/{token}")
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert f"t={token}" in r.headers.get("set-cookie", "")
    r = anon.get("/")
    assert r.status_code == 200 and "привет, Аня" in r.text


def test_personal_link_garbage(core):
    anon = TestClient(core, follow_redirects=False)
    r = anon.get("/j/no-such-token-xyz")
    assert r.status_code == 303 and r.headers["location"] == "/start"
    assert "t=" not in r.headers.get("set-cookie", "")


def test_home_without_cookie_redirects(core):
    anon = TestClient(core, follow_redirects=False)
    r = anon.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/start"


# ---------- 2. события (админ) ----------

def test_create_event_normalizes_date(core):
    create_event(core, "  Квиз осень  ", starts_at="2099-01-01T19:00",
                 place="Бар «Ромашка»", note="команда 2–6", is_paid=True)
    e = q1("SELECT * FROM events")
    assert e["starts_at"] == "2099-01-01 19:00:00"   # «T» → пробел, +»:00»
    assert e["title"] == "Квиз осень"                # strip по краям
    assert e["place"] == "Бар «Ромашка»" and e["note"] == "команда 2–6"
    assert e["is_paid"] == 1


def test_create_event_wrong_key(core):
    admin = TestClient(core, follow_redirects=False)
    r = admin.post("/admin/event",
                   data={"key": "wrong", "title": "X", "starts_at": "2099-01-01T19:00"})
    assert r.status_code == 403
    assert q("SELECT * FROM events") == []


def test_missing_event_404(core):
    u1 = join(core, "Аня")
    r = u1.get("/event/99999")
    assert r.status_code == 404 and "Событие не найдено" in r.text
    r = u1.post("/event/99999/mark")                 # POST по коду «просто назад»
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert q("SELECT * FROM marks") == []
    assert u1.get("/checkin/99999").status_code == 404


# ---------- 3. регресс «день события» ----------

def test_same_day_event_stays_upcoming(core):
    """Событие «сегодня +3 часа»: весь день в предстоящих, опроса нет;
    после перевода даты в прошлое опрос появляется."""
    ev = create_event(core, "Настолки сегодня", starts_at=future_dt(3))
    u1 = join(core, "Аня")
    mark(u1, ev)

    r = u1.get("/")
    assert "Настолки сегодня" in r.text              # на доске в предстоящих
    assert "Сняли с доски" not in r.text
    assert "Пара вопросов" not in r.text             # опрос НЕ появился
    r = u1.get("/mine")
    assert "записан" in r.text and "Уже прошли" not in r.text

    make_past(ev)
    r = u1.get("/")
    assert "Пара вопросов" in r.text and "Настолки сегодня" in r.text
    assert "Сняли с доски" in r.text
    r = u1.get("/mine")
    assert "Уже прошли" in r.text


# ---------- 4. «иду» ----------

def test_mark_creates_pair(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    m = q1("SELECT * FROM marks")
    assert m["event_id"] == ev and m["user_id"] == uid(u1)
    assert m["acq_count"] == 0 and m["num_going"] == 0 and m["variant"] is None
    assert m["created"]


def test_mark_no_duplicate(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    mark(u1, ev)
    assert len(q("SELECT * FROM marks")) == 1


def test_mark_num_going_grows(core):
    ev = create_event(core, "Квиз")
    u1, u2 = join(core, "Аня"), join(core, "Максим")
    mark(u1, ev)
    r = u2.get(f"/event/{ev}")
    assert "Идут: 1" in r.text and "имён сегодня не видно" in r.text
    mark(u2, ev)
    rows = {r["user_id"]: r for r in q("SELECT * FROM marks")}
    assert rows[uid(u1)]["num_going"] == 0
    assert rows[uid(u2)]["num_going"] == 1


def test_mark_past_event_forbidden(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    make_past(ev)
    r = u1.post(f"/event/{ev}/mark")
    assert r.status_code == 303 and r.headers["location"] == f"/event/{ev}"
    assert q("SELECT * FROM marks") == []            # пара НЕ создаётся
    r = u1.get(f"/event/{ev}")
    assert "Я тоже иду" not in r.text                # формы нет
    assert "отметки «иду» уже закрыты" in r.text


# ---------- 5. «кого знаешь» ----------

def test_know_creates_edge_no_dup(core):
    ev = create_event(core, "Квиз")
    u1, u2 = join(core, "Аня"), join(core, "Максим")
    mark(u1, ev)
    mark(u2, ev)
    know(u2, ev, [uid(u1)])
    know(u2, ev, [uid(u1)])                          # повтор — без дубля
    rows = q("SELECT * FROM acquaintances")
    assert len(rows) == 1
    assert rows[0]["user_id"] == uid(u2) and rows[0]["known_user_id"] == uid(u1)


def test_know_rejects_self_unknown_not_going(core):
    ev = create_event(core, "Квиз")
    u1, u2, u3, u4 = (join(core, n) for n in ("Аня", "Максим", "Оля", "Пётр"))
    mark(u1, ev)
    mark(u2, ev)
    mark(u3, ev)                                     # u4 не отмечался
    know(u3, ev, [uid(u3), uid(u1), 99999, uid(u4)])  # себя / валидный / мусор / не-идущий
    rows = q("SELECT * FROM acquaintances")
    assert [(r["user_id"], r["known_user_id"]) for r in rows] == [(uid(u3), uid(u1))]


# ---------- 6. A/B ----------

def test_ab_no_acquaintances_no_assignment(core):
    ev = create_event(core, "Квиз")
    u1, u2 = join(core, "Аня"), join(core, "Максим")
    mark(u1, ev)
    r = u2.get(f"/event/{ev}")
    assert shown_variant(r.text) == "counter"        # знакомых нет — только счётчик
    assert q("SELECT * FROM assignments") == []      # назначение не создаётся
    mark(u2, ev)
    assert q1("SELECT * FROM marks WHERE user_id=?", (uid(u2),))["variant"] is None


def test_ab_assignment_stable_and_recorded(core):
    _ev, u1, u2, _u3 = build_graph(core)
    ev = create_event(core, "Целевое")
    mark(u1, ev)                                     # знакомая u2 уже идёт
    v1 = shown_variant(u2.get(f"/event/{ev}").text)
    assert v1 in ("names", "counter")
    a = q1("SELECT * FROM assignments")
    assert a["event_id"] == ev and a["user_id"] == uid(u2) and a["variant"] == v1
    v2 = shown_variant(u2.get(f"/event/{ev}").text)
    assert v2 == v1                                  # повторное открытие — тот же вариант
    mark(u2, ev)
    assert q1("SELECT variant FROM marks WHERE event_id=? AND user_id=?",
              (ev, uid(u2)))["variant"] == v1


def test_ab_counter_seen_variant_stays_null(core):
    """Видел счётчик (знакомых при открытии не было) → mark() пишет variant=NULL,
    даже если знакомые отметились позже."""
    _ev, u1, _u2, _u3 = build_graph(core)
    ev = create_event(core, "Целевое")
    mark(u1, ev)
    u4 = join(core, "Пётр")                          # свежий, без графа
    r = u4.get(f"/event/{ev}")
    assert shown_variant(r.text) == "counter"
    assert q("SELECT * FROM assignments WHERE user_id=?", (uid(u4),)) == []
    # u4 обзаводится знакомством с u1 на ДРУГОМ событии — после просмотра счётчика
    ev2 = create_event(core, "Второе")
    mark(u1, ev2)
    mark(u4, ev2)
    know(u4, ev2, [uid(u1)])
    # mark() на целевом событии БЕЗ повторного открытия страницы
    mark(u4, ev)
    m = q1("SELECT * FROM marks WHERE event_id=? AND user_id=?", (ev, uid(u4)))
    assert m["variant"] is None                      # счётчик видел — вариант не назначен
    assert m["acq_count"] == 1                       # знакомый на момент отметки уже есть
    assert q("SELECT * FROM assignments WHERE event_id=? AND user_id=?",
             (ev, uid(u4))) == []


# ---------- 7. чек-ины ----------

def test_checkin_auto_qr(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    r = u1.get(f"/checkin/{ev}")
    assert r.status_code == 200 and "ты на событии" in r.text
    c = q1("SELECT * FROM checkins")
    assert c["user_id"] == uid(u1) and c["source"] == "qr"


def test_checkin_repeat_no_overwrite(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    u1.get(f"/checkin/{ev}")
    r = u1.get(f"/checkin/{ev}")                     # повторное открытие
    assert "Отметка уже стоит" in r.text
    rows = q("SELECT * FROM checkins")
    assert len(rows) == 1 and rows[0]["source"] == "qr"


def test_checkin_not_marked_writes_nothing(core):
    ev = create_event(core, "Квиз")
    u1, u2 = join(core, "Аня"), join(core, "Максим")
    mark(u1, ev)
    make_past(ev)
    r = u2.get(f"/checkin/{ev}")                     # u2 не отмечался «иду»
    assert "Отметку поставить нельзя" in r.text
    assert q("SELECT * FROM checkins WHERE user_id=?", (uid(u2),)) == []


def test_checkin_anonymous_no_user(core):
    ev = create_event(core, "Квиз")
    anon = TestClient(core, follow_redirects=False)
    r = anon.get(f"/checkin/{ev}")
    assert r.status_code == 200 and "личную ссылку" in r.text
    assert q("SELECT * FROM checkins") == []


def test_checkin_steward_source(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    admin = TestClient(core, follow_redirects=False)
    r = admin.post(f"/steward/{ev}/mark",
                   data={"user_id": str(uid(u1)), "key": STEWARD_KEY})
    assert r.status_code == 303 and r.headers["location"].startswith(f"/steward/{ev}")
    assert q1("SELECT * FROM checkins")["source"] == "steward"


def test_checkin_survey_yes_source(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    r = u1.post(f"/survey/{ev}", data={"attended": "true", "arranged": "2"})
    assert r.status_code == 303 and r.headers["location"] == "/?done=1"
    assert q1("SELECT * FROM checkins")["source"] == "survey"


def test_checkin_first_source_wins(core):
    """qr раньше — стюард и опрос его не перезаписывают."""
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    u1.get(f"/checkin/{ev}")                                          # 1) qr
    admin = TestClient(core, follow_redirects=False)
    admin.post(f"/steward/{ev}/mark",
               data={"user_id": str(uid(u1)), "key": STEWARD_KEY})     # 2) стюард
    u1.post(f"/survey/{ev}", data={"attended": "true", "arranged": "2"})  # 3) опрос
    rows = q("SELECT * FROM checkins")
    assert len(rows) == 1 and rows[0]["source"] == "qr"


# ---------- 8. опрос ----------

def test_survey_requires_mark(core):
    ev = create_event(core, "Квиз")
    u1, u2 = join(core, "Аня"), join(core, "Максим")
    mark(u1, ev)                                     # u2 не отмечался
    make_past(ev)
    r = u2.post(f"/survey/{ev}", data={"attended": "true", "arranged": "1"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert q("SELECT * FROM surveys") == []
    assert q("SELECT * FROM checkins WHERE user_id=?", (uid(u2),)) == []


def test_survey_upsert(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    assert "Пара вопросов" in u1.get("/").text       # опрос на доске
    u1.post(f"/survey/{ev}", data={"attended": "true", "arranged": "1",
                                   "arranged_where": "телеграм", "home_area": "Сокол"})
    s = q1("SELECT * FROM surveys")
    assert (s["attended"], s["arranged"], s["arranged_where"],
            s["home_area"]) == (1, 1, "телеграм", "Сокол")
    assert q1("SELECT source FROM checkins")["source"] == "survey"
    assert "Пара вопросов" not in u1.get("/").text   # опрос ушёл с доски

    u1.post(f"/survey/{ev}", data={"attended": "false", "arranged": "0",
                                   "arranged_where": "", "home_area": "  Тушино  "})
    rows = q("SELECT * FROM surveys")
    assert len(rows) == 1                            # upsert, не дубль
    s = rows[0]
    assert s["attended"] == 0 and s["arranged"] == 0
    assert s["home_area"] == "Тушино"                # strip и перезапись
    assert q1("SELECT source FROM checkins")["source"] == "survey"  # чек-ин остался


def test_survey_attended_false_no_checkin(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    u1.post(f"/survey/{ev}", data={"attended": "false", "arranged": "2",
                                   "home_area": "Сокол"})
    assert q1("SELECT attended FROM surveys")["attended"] == 0
    assert q("SELECT * FROM checkins") == []


# ---------- 9. роли ----------

def test_roles_matrix(core):
    ev = create_event(core, "Ролевое", starts_at=future_dt(5))
    target = join(core, "Цель")                  # стюард отмечает только реально идущих
    mark(target, ev)
    target_id = str(uid(target))
    anon = TestClient(core, follow_redirects=False)
    matrix = [
        ("GET /admin", lambda k: anon.get(f"/admin?key={k}"),
         {"admin": 200, "steward": 403, "чужой": 403}),
        ("GET /admin/export.csv", lambda k: anon.get(f"/admin/export.csv?key={k}"),
         {"admin": 200, "steward": 403, "чужой": 403}),
        ("GET /qr-sheet", lambda k: anon.get(f"/qr-sheet/{ev}?key={k}"),
         {"admin": 200, "steward": 403, "чужой": 403}),
        ("POST /admin/event", lambda k: anon.post("/admin/event", data={
            "key": k, "title": "Лишнее", "starts_at": "2099-01-01T10:00"}),
         {"admin": 303, "steward": 403, "чужой": 403}),
        ("GET /steward", lambda k: anon.get(f"/steward/{ev}?key={k}"),
         {"admin": 200, "steward": 200, "чужой": 403}),
        ("POST /steward/mark", lambda k: anon.post(f"/steward/{ev}/mark", data={
            "user_id": target_id, "key": k}),
         {"admin": 303, "steward": 303, "чужой": 403}),
        ("GET /admin без ключа", lambda k: anon.get("/admin"),
         {"admin": 403, "steward": 403, "чужой": 403}),
    ]
    for name, call, expected in matrix:
        for role, key in ROLES.items():
            assert call(key).status_code == expected[role], f"{name}: роль {role}"
    assert len(q("SELECT * FROM events WHERE title='Лишнее'")) == 1  # создал только админ


def test_steward_page_admin_link_only_for_admin(core):
    ev = create_event(core, "Ролевое")
    anon = TestClient(core, follow_redirects=False)
    r = anon.get(f"/steward/{ev}?key={STEWARD_KEY}")
    assert r.status_code == 200 and "в админку" not in r.text
    r = anon.get(f"/steward/{ev}?key={ADMIN_KEY}")
    assert r.status_code == 200 and "в админку" in r.text


# ---------- 10. CSV-экспорт ----------

def test_export_csv(core):
    ev = create_event(core, "Квиз, осень", starts_at="2099-01-01T19:00",
                      place="Бар «Ромашка»", is_paid=True)
    u1, u2, u3 = join(core, "Аня"), join(core, "Максим"), join(core, "Оля")
    mark(u1, ev)
    mark(u2, ev)
    mark(u3, ev)
    u1.get(f"/checkin/{ev}")                                          # qr
    u1.post(f"/survey/{ev}", data={"attended": "true", "arranged": "1",
                                   "arranged_where": "телеграм", "home_area": "Сокол"})
    admin = TestClient(core, follow_redirects=False)
    admin.post(f"/steward/{ev}/mark",
               data={"user_id": str(uid(u2)), "key": ADMIN_KEY})       # steward
    u2.post(f"/survey/{ev}", data={"attended": "false", "arranged": "0",
                                   "home_area": "Тушино"})
    # u3 — только отметка, без чек-ина и опроса

    r = admin.get(f"/admin/export.csv?key={ADMIN_KEY}")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith(b"\xef\xbb\xbf")     # BOM в начале
    assert '"Квиз, осень"' in r.text                 # запятая в названии квотится

    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0] == CSV_HEADER                     # полный заголовок без изменений
    data = rows[1:]
    assert len(data) == 3                            # строка на каждую пару
    by_user = {int(row[2]): row for row in data}
    a, m, o = by_user[uid(u1)], by_user[uid(u2)], by_user[uid(u3)]
    assert a[1] == m[1] == "Квиз, осень"             # event_title
    assert a[8] == "qr" and m[8] == "steward" and o[8] == ""   # checkin_source
    assert a[10] == "1" and m[10] == "0" and o[10] == ""       # survey_attended
    assert a[11] == "1" and m[11] == "0"                       # arranged_outside
    assert a[15] == "телеграм" and a[16] == "Сокол"            # arranged_where, home_area
    assert m[16] == "Тушино" and o[16] == ""
    assert a[12] == "2099-01-01 19:00:00"            # event_starts_at нормализован
    assert a[13] == "1" and a[14] == "Бар «Ромашка»"            # is_paid, place
    assert a[7] == "0" and m[7] == "1" and o[7] == "2"          # num_going_at_mark
    assert all(row[4] and row[5] == "" for row in data)         # marked_at есть, вариантов нет


# ---------- 11. QR-картинка ----------

def test_qr_png(core):
    ev = create_event(core, "Квиз")
    anon = TestClient(core, follow_redirects=False)
    r = anon.get(f"/qr/{ev}.png")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


# =====================================================================
# Расширение: логика графа, обрезка/экранирование, границы поведения
# =====================================================================

from app import logic  # noqa: E402  (тот же модуль-объект, что у приложения)


def db_conn():
    conn = sqlite3.connect(app.db.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# ---------- 12. логика: граф, кэп знакомых, статистика ----------

def test_graph_edges_undirected(core):
    """Ребро u2→u1 делает u2 и u1 соседями в обе стороны (граф ненаправленный)."""
    ev, u1, u2, u3 = build_graph(core)
    conn = db_conn()
    try:
        # u1 никто не «называл» сам, но её назвали u2 и u3 — соседство симметрично
        assert logic.neighbours(conn, uid(u1)) == {uid(u2), uid(u3)}
        assert uid(u1) in logic.neighbours(conn, uid(u2))
        # все трое в going, знакомые u1 среди идущих — u2 и u3
        assert logic.acquaintances_going(conn, ev, uid(u1)) == {uid(u2), uid(u3)}
    finally:
        conn.close()


def test_acq_count_capped_at_two(core):
    """Три знакомых среди идущих → acq_count фиксируется как 2+ (кэп методики)."""
    ev_a = create_event(core, "Знакомство")            # событие A: строим граф
    u1, u2, u3, u4 = (join(core, n) for n in ("Аня", "Макс", "Оля", "Ира"))
    for u in (u1, u2, u3, u4):
        mark(u, ev_a)
    for u in (u2, u3, u4):
        know(u, ev_a, [uid(u1)])                       # все трое знают Аню

    ev_b = create_event(core, "Проверка кэпа")         # событие B: Аня идёт последней
    for u in (u2, u3, u4):
        mark(u, ev_b)
    u1.get(f"/event/{ev_b}")                           # открытие → назначение A/B
    mark(u1, ev_b)

    row = q1("SELECT * FROM marks WHERE event_id=? AND user_id=?", (ev_b, uid(u1)))
    assert row["acq_count"] == 2                       # 3 знакомых, зафиксировано 2+
    assert row["num_going"] == 3
    assert row["variant"] in ("names", "counter")      # вариант назначен и записан в пару
    assignment = q1("SELECT variant FROM assignments WHERE event_id=? AND user_id=?",
                    (ev_b, uid(u1)))
    assert assignment["variant"] == row["variant"]     # тот же, что назначен при открытии


def test_event_stats_counts_and_turnout(core):
    ev, u1, u2, u3 = build_graph(core)
    u1.get(f"/checkin/{ev}")                           # qr
    admin = TestClient(core)
    admin.post(f"/steward/{ev}/mark", data={"user_id": uid(u2), "key": ADMIN_KEY})
    conn = db_conn()
    try:
        st = logic.event_stats(conn, ev)
    finally:
        conn.close()
    assert st["marks"] == 3 and st["checkins"] == 2
    assert st["turnout"] == round(2 / 3, 3)
    assert st["by_acq"] == {0: 3}                      # ни у кого не было знакомых при отметке


def test_export_csv_empty_only_header(core):
    admin = TestClient(core, follow_redirects=False)
    r = admin.get("/admin/export.csv", params={"key": ADMIN_KEY})
    assert r.status_code == 200 and r.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows == [CSV_HEADER]


# ---------- 13. тексты: обрезка, экранирование, unicode ----------

def test_long_name_truncated_to_40(core):
    join(core, "А" * 50)
    assert len(q1("SELECT name FROM users")["name"]) == 40


def test_long_event_fields_truncated(core):
    create_event(core, "З" * 150, place="П" * 150, note="Н" * 350)
    e = q1("SELECT title, place, note FROM events")
    assert len(e["title"]) == 120 and len(e["place"]) == 120 and len(e["note"]) == 300


def test_survey_fields_truncated_and_stripped(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    u1.post(f"/survey/{ev}", data={"attended": "true", "arranged": "1",
                                   "arranged_where": "м" * 70, "home_area": "  Строгино  "})
    s = q1("SELECT arranged_where, home_area FROM surveys")
    assert len(s["arranged_where"]) == 60
    assert s["home_area"] == "Строгино"                # strip + обрезка


def test_name_is_escaped_on_board(core):
    u1 = join(core, "<script>alert(1)</script>")
    r = u1.get("/")
    assert "<script>alert(1)</script>" not in r.text   # сырого скрипта нет
    assert "&lt;script&gt;" in r.text                  # есть экранированный


def test_event_title_is_escaped(core):
    title = '<img src=x onerror="alert(1)">'
    ev = create_event(core, title)
    u1 = join(core, "Аня")
    r = u1.get(f"/event/{ev}")
    assert "<img src=x" not in r.text
    assert "&lt;img src=x" in r.text


def test_unicode_survives_whole_chain(core):
    join(core, "Дима 🎸")
    create_event(core, "Джем 🎶")
    u1 = TestClient(core, cookies={"t": q1("SELECT token FROM users")["token"]})
    r = u1.get("/")
    assert "🎸" in r.text and "🎶" in r.text


# ---------- 14. границы поведения ----------

def test_create_event_with_seconds(core):
    create_event(core, "С секундами", starts_at="2099-01-01T19:00:30")
    assert q1("SELECT starts_at FROM events")["starts_at"] == "2099-01-01 19:00:30"


def test_two_joins_get_distinct_tokens(core):
    join(core, "Аня")
    join(core, "Максим")
    toks = {r["token"] for r in q("SELECT token FROM users")}
    assert len(toks) == 2


def test_join_without_consent_still_works(core):
    u1 = join(core, "Тихоня", consent=False)
    assert q1("SELECT consent FROM users")["consent"] == 0
    assert u1.get("/").status_code == 200


def test_first_opener_sees_nobody_yet(core):
    ev = create_event(core, "Раннее утро")
    u1 = join(core, "Аня")
    r = u1.get(f"/event/{ev}")
    assert "пока никто" in r.text and "Я тоже иду" in r.text


def test_marked_user_sees_going_names_in_know_form(core):
    ev, u1, u2, u3 = build_graph(core)
    r = u2.get(f"/event/{ev}")                         # u2 записан, u1 и u3 идут
    assert "кого из идущих знаешь лично" in r.text
    assert "Аня" in r.text and "Оля" in r.text         # имена видны после своей отметки


def test_past_event_marked_user_lists_closed(core):
    ev = create_event(core, "Вчерашний квиз")
    u1 = join(core, "Аня")
    u2 = join(core, "Максим")
    mark(u1, ev)
    mark(u2, ev)
    make_past(ev)
    r = u1.get(f"/event/{ev}")
    assert "ты записан" in r.text and "списки закрыты" in r.text
    assert "кого из идущих знаешь" not in r.text and "Позови своих" not in r.text
    assert "/know" not in r.text


def test_mine_splits_upcoming_and_past(core):
    ev_f = create_event(core, "Будущее")
    ev_p = create_event(core, "Становится прошедшим", starts_at=future_dt(1))
    u1 = join(core, "Аня")
    mark(u1, ev_f)
    mark(u1, ev_p)
    make_past(ev_p)
    r = u1.get("/mine")
    assert "Уже прошли" in r.text
    assert r.text.index("Будущее") < r.text.index("Уже прошли") < r.text.index("Становится прошедшим")


def test_board_shows_going_count(core):
    ev = create_event(core, "Двое идут")
    mark(join(core, "Аня"), ev)
    mark(join(core, "Максим"), ev)
    u3 = join(core, "Оля")
    r = u3.get("/")
    assert "идут 2" in r.text


def test_qr_sheet_contains_checkin_url(core):
    ev = create_event(core, "QR-лист")
    admin = TestClient(core)
    r = admin.get(f"/qr-sheet/{ev}", params={"key": ADMIN_KEY})
    assert r.status_code == 200
    assert f"/checkin/{ev}" in r.text and "Наведи камеру" in r.text


def test_admin_page_lists_events(core):
    create_event(core, "Квиз листком")
    admin = TestClient(core)
    r = admin.get("/admin", params={"key": ADMIN_KEY})
    assert r.status_code == 200 and "Квиз листком" in r.text


def test_stale_cookie_redirects_to_start(core):
    join(core, "Аня")                                  # чтобы база не была пустой
    ghost = TestClient(core, cookies={"t": "deadbeef-no-such"}, follow_redirects=False)
    r = ghost.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/start"


def test_export_rows_equal_marks(core):
    ev1 = create_event(core, "Раз")
    ev2 = create_event(core, "Два")
    for name in ("Аня", "Максим", "Оля"):
        u = join(core, name)
        mark(u, ev1)
        mark(u, ev2)
    admin = TestClient(core)
    r = admin.get("/admin/export.csv", params={"key": ADMIN_KEY})
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert len(rows) - 1 == 6 == q1("SELECT COUNT(*) c FROM marks")["c"]


# =====================================================================
# Пакет правок по ревью (архитектура/безопасность/UI): +11 кейсов
# =====================================================================

# ---------- 15. порядок веток события (баг «первый отметившийся») ----------

def test_marked_first_user_sees_confirmation(core):
    """Первый отметившийся видит «ты записан» и «позови своих», а не вечное
    «пока никто» + кнопку (раньше ветка going==0 стояла раньше проверки my_mark)."""
    ev = create_event(core, "Первый")
    u1 = join(core, "Аня")
    mark(u1, ev)
    r = u1.get(f"/event/{ev}")
    assert "ты записан" in r.text
    assert "пока никто" not in r.text and "Я тоже иду" not in r.text
    assert "Позови своих" in r.text


def test_reverse_graph_edge_assigns_variant(core):
    """Ядро H1: «меня назвали» — достаточное ребро. u1 назвал u2; на новом событии
    идёт только u2; u1 открывает — у него есть знакомый среди идущих → A/B назначается."""
    ev_a = create_event(core, "Знакомство")
    u1, u2 = join(core, "Аня"), join(core, "Максим")
    mark(u1, ev_a)
    mark(u2, ev_a)
    know(u1, ev_a, [uid(u2)])                     # ребро создал u1, u2 никого не называл

    ev_b = create_event(core, "Обратное ребро")
    mark(u2, ev_b)                                # идёт только u2
    r = u1.get(f"/event/{ev_b}")
    assert shown_variant(r.text) in ("names", "counter")
    mark(u1, ev_b)
    row = q1("SELECT variant, acq_count FROM marks WHERE event_id=? AND user_id=?",
             (ev_b, uid(u1)))
    assert row["variant"] in ("names", "counter")
    assert row["acq_count"] == 1                  # знакомый по обратному ребру посчитан


# ---------- 16. скрытие события с доски ----------

def test_hidden_event_off_board_and_back(core):
    ev = create_event(core, "Секретное")
    admin = TestClient(core)
    admin.post(f"/admin/event/{ev}/hide", data={"key": ADMIN_KEY})
    assert q1("SELECT is_hidden FROM events WHERE id=?", (ev,))["is_hidden"] == 1
    u1 = join(core, "Аня")
    assert "Секретное" not in u1.get("/").text    # с доски снято, данные живы

    admin.post(f"/admin/event/{ev}/hide", data={"key": ADMIN_KEY})   # вернуть
    assert q1("SELECT is_hidden FROM events WHERE id=?", (ev,))["is_hidden"] == 0
    assert "Секретное" in u1.get("/").text


def test_hide_route_forbidden_for_steward(core):
    ev = create_event(core, "Квиз")
    r = TestClient(core, follow_redirects=False).post(
        f"/admin/event/{ev}/hide", data={"key": STEWARD_KEY})
    assert r.status_code == 403


# ---------- 17. безопасность ----------

def test_csv_formula_names_neutralized(core):
    """Имя/название вида =HYPERLINK... не исполнятся в Excel: апостроф впереди."""
    ev = create_event(core, "=SUM(A1)")
    u1 = join(core, '=HYPERLINK("http://evil","приз")')
    mark(u1, ev)
    r = TestClient(core).get("/admin/export.csv", params={"key": ADMIN_KEY})
    assert "'=SUM(A1)" in r.text
    assert "'=HYPERLINK" in r.text


def test_steward_mark_requires_going(core):
    """Стюард не может отметить пришедшим произвольный user_id (накрутка явки)."""
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    r = TestClient(core, follow_redirects=False).post(
        f"/steward/{ev}/mark", data={"user_id": "999", "key": ADMIN_KEY})
    assert r.status_code == 404
    assert q("SELECT * FROM checkins") == []


def test_default_admin_key_is_closed(tmp_path, monkeypatch):
    """Забытая WHA_ADMIN_KEY ('change-me') не открывает админку — только 403."""
    app_obj = _boot(tmp_path / "t.db", monkeypatch, admin_key="change-me")
    a = TestClient(app_obj, follow_redirects=False)
    assert a.get("/admin", params={"key": "change-me"}).status_code == 403
    assert a.get("/admin/export.csv", params={"key": "change-me"}).status_code == 403


def test_know_ignores_non_consenting(core):
    """Несогласившегося нельзя назвать знакомым (сервер, не только disabled-чекбокс);
    в списке он помечен «(не показывается)»."""
    ev = create_event(core, "Согласие")
    u1 = join(core, "Тихоня", consent=False)
    u2 = join(core, "Аня")
    mark(u1, ev)
    mark(u2, ev)
    know(u2, ev, [uid(u1)])                       # попытка назвать несогласившегося
    assert q("SELECT * FROM acquaintances") == []
    r = u2.get(f"/event/{ev}")
    assert "не показывается" in r.text


def test_cookie_httponly_30d(core):
    c = TestClient(core, follow_redirects=False)
    r = c.post("/join", data={"name": "Аня", "consent": "on"})
    sc = r.headers.get("set-cookie", "").lower()
    assert "httponly" in sc and "max-age=2592000" in sc   # 30 дней, не 180


# ---------- 18. опрос: задержка 4 часа и пустой выбор ----------

def test_survey_waits_four_hours_after_event(core):
    """В момент начала события и 2 часа спустя опроса быть не должно;
    спустя 5 часов — появляется."""
    ev = create_event(core, "Недавно было", starts_at=future_dt(1))
    u1 = join(core, "Аня")
    mark(u1, ev)

    run_sql("UPDATE events SET starts_at=? WHERE id=?", (msk_dt(hours=-2), ev))
    assert "Пара вопросов" not in u1.get("/").text

    run_sql("UPDATE events SET starts_at=? WHERE id=?", (msk_dt(hours=-5), ev))
    r = u1.get("/")
    assert "Пара вопросов" in r.text and "Недавно было" in r.text


def test_survey_empty_choice_counts_as_no(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    u1.post(f"/survey/{ev}", data={"attended": "", "arranged": "2"})
    assert q1("SELECT attended FROM surveys")["attended"] == 0
    assert q("SELECT * FROM checkins") == []      # «—» не создаёт чек-ин


# ---------- 19. возврат на событие после входа ----------

def test_join_next_redirect_and_guard(core):
    create_event(core, "Цель")
    anon = TestClient(core, follow_redirects=False)
    r = anon.get("/event/1")                      # гость → на вход с возвратом
    assert r.status_code == 303 and r.headers["location"] == "/start?next=/event/1"

    r = anon.post("/join", data={"name": "Аня", "consent": "on", "next": "/event/1"})
    assert r.status_code == 303 and r.headers["location"] == "/event/1"

    r2 = TestClient(core, follow_redirects=False).post(
        "/join", data={"name": "Оля", "consent": "on", "next": "http://evil.example"})
    assert r2.headers["location"] == "/"          # внешний адрес не подставляем


# =====================================================================
# «Негорящий» backlog: сессии, rotate, удаление, правка событий, UI-мелочи
# =====================================================================

# ---------- 20. вход организатора сессией (/login) ----------

def test_login_session_for_admin(core):
    create_event(core, "Квиз")
    anon = TestClient(core, follow_redirects=False)
    r = anon.get("/login")
    assert r.status_code == 200 and "Ключ" in r.text
    r = anon.post("/login", data={"key": ADMIN_KEY})
    assert r.status_code == 303 and "auth=" in r.headers.get("set-cookie", "")
    # сессия открывает админку без ключа в URL
    assert anon.get("/admin").status_code == 200
    assert anon.get("/admin/users").status_code == 200
    assert anon.get("/admin/export.csv").status_code == 200
    assert anon.get("/qr-sheet/1").status_code == 200


def test_login_wrong_key_rejected(core):
    anon = TestClient(core, follow_redirects=False)
    r = anon.post("/login", data={"key": "nope"})
    assert r.status_code == 403
    assert anon.get("/admin").status_code == 403


def test_login_steward_session_limited(core):
    ev = create_event(core, "Ролевое")
    target = join(core, "Цель")
    mark(target, ev)
    anon = TestClient(core, follow_redirects=False)
    anon.post("/login", data={"key": STEWARD_KEY, "next": f"/steward/{ev}"})
    assert anon.get(f"/steward/{ev}").status_code == 200      # свой маршрут — ок
    assert anon.get("/admin").status_code == 403                # чужие — нет
    assert anon.get("/admin/export.csv").status_code == 403


def test_logout_kills_session(core):
    anon = TestClient(core, follow_redirects=False)
    anon.post("/login", data={"key": ADMIN_KEY})
    assert anon.get("/admin").status_code == 200
    anon.post("/logout")
    assert anon.get("/admin").status_code == 403


def test_forged_session_cookie_rejected(core):
    anon = TestClient(core, follow_redirects=False, cookies={"auth": "admin:9999999999:deadbeef"})
    assert anon.get("/admin").status_code == 403


# ---------- 21. смена личной ссылки ----------

def test_rotate_link(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    old_token = u1.cookies.get("t")
    r = u1.post("/rotate")
    assert r.status_code == 303 and r.headers["location"] == "/profile?rotated=1"
    new_token = q1("SELECT token FROM users")["token"]
    assert new_token != old_token
    assert "t=" in r.headers.get("set-cookie", "")
    # старая ссылка мертва, новая жива, данные на месте
    anon = TestClient(core, follow_redirects=False)
    assert anon.get(f"/j/{old_token}").headers["location"] == "/start"
    anon2 = TestClient(core, follow_redirects=False)
    r = anon2.get(f"/j/{new_token}")
    assert r.headers["location"] == "/"
    assert q1("SELECT COUNT(*) c FROM marks")["c"] == 1


# ---------- 22. удаление пользователя по запросу ----------

def test_delete_user_cascades_everywhere(core):
    ev, u1, u2, u3 = build_graph(core)                 # рёбра u2~u1, u3~u1, u3~u2
    make_past(ev)
    u2.get(f"/checkin/{ev}")                           # qr-чекин u2
    u3.post(f"/survey/{ev}", data={"attended": "true", "arranged": "0"})
    u2_id = uid(u2)                                    # до удаления!

    admin = TestClient(core, follow_redirects=True)
    r = admin.post(f"/admin/user/{u2_id}/delete", data={"key": ADMIN_KEY})
    assert r.status_code == 200
    assert q("SELECT * FROM users WHERE id=?", (u2_id,)) == []
    for tbl, col in (("marks", "user_id"), ("checkins", "user_id"), ("surveys", "user_id"),
                     ("assignments", "user_id"), ("acquaintances", "user_id"),
                     ("acquaintances", "known_user_id")):
        assert q(f"SELECT * FROM {tbl} WHERE {col}=?", (u2_id,)) == [], tbl
    # остальные живы: u1 и u3 остались с пользователями и рёбрами между собой
    assert q1("SELECT COUNT(*) c FROM users")["c"] == 2
    assert q1("""SELECT COUNT(*) c FROM acquaintances WHERE user_id=? AND known_user_id=?""",
              (uid(u3), uid(u1)))["c"] == 1


def test_delete_user_forbidden_for_steward(core):
    u1 = join(core, "Аня")
    r = TestClient(core, follow_redirects=False).post(
        f"/admin/user/{uid(u1)}/delete", data={"key": STEWARD_KEY})
    assert r.status_code == 403
    assert q1("SELECT COUNT(*) c FROM users")["c"] == 1


# ---------- 23. правка события ----------

def test_edit_event(core):
    ev = create_event(core, "Опечатка", starts_at="2099-01-01T19:00", place="Старое")
    u1 = join(core, "Аня")
    mark(u1, ev)
    admin = TestClient(core, follow_redirects=True)
    r = admin.get(f"/admin/event/{ev}/edit", params={"key": ADMIN_KEY})
    assert r.status_code == 200 and "Опечатка" in r.text
    admin.post(f"/admin/event/{ev}/edit", data={
        "key": ADMIN_KEY, "title": "Квиз в баре", "starts_at": "2099-02-02T20:30",
        "place": "Бар «Хорошо»", "note": "взять ручку"})
    e = q1("SELECT * FROM events WHERE id=?", (ev,))
    assert e["title"] == "Квиз в баре" and e["starts_at"] == "2099-02-02 20:30:00"
    assert e["place"] == "Бар «Хорошо»"
    assert q1("SELECT COUNT(*) c FROM marks")["c"] == 1      # отметки целы


# ---------- 24. UI-мелочи из backlog ----------

def test_survey_thanks_flash(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    u1.post(f"/survey/{ev}", data={"attended": "true", "arranged": "0"})
    r = u1.get("/?done=1")
    assert "Спасибо, записал!" in r.text


def test_year_shown_for_other_years(core):
    ev = create_event(core, "Древний квиз", starts_at="2099-01-01T19:00")
    u1 = join(core, "Аня")
    mark(u1, ev)
    r = u1.get("/")                                          # 2099-й — предстоящий lead
    assert "янв 2099" in r.text                              # год — если не текущий


def test_steward_waiting_first(core):
    ev = create_event(core, "Очередь")
    u1, u2 = join(core, "Аня"), join(core, "Максим")
    mark(u1, ev)
    mark(u2, ev)
    u1.get(f"/checkin/{ev}")                                 # Аня пришла
    admin = TestClient(core)
    r = admin.get(f"/steward/{ev}", params={"key": ADMIN_KEY})
    assert r.text.index("Максим") < r.text.index("Аня")      # непришедшие сверху
    assert "на месте ✓" in r.text


def test_error_page_styled(core):
    u1 = join(core, "Аня")
    r = u1.get("/event/99999")
    assert r.status_code == 404
    assert "text/html" in r.headers.get("content-type", "")
    assert "Событие не найдено" in r.text and "На доску" in r.text


def test_fresh_schema_has_foreign_keys(core):
    assert q("PRAGMA foreign_key_list(marks)") != []
    assert q("PRAGMA foreign_key_list(checkins)") != []


# =====================================================================
# Правки по второму ревью: confirm/инъекции, сессии, даты, хаб, 404, год
# =====================================================================

def test_confirm_name_injection_neutralized(core):
    """Имя с JS-конструкцией не попадает в код confirm(): только в json-строку."""
    ev = create_event(core, "Квиз")
    u1 = join(core, "x');alert(1);//")
    mark(u1, ev)
    admin = TestClient(core)
    r = admin.get("/admin/users", params={"key": ADMIN_KEY})
    assert r.status_code == 200
    assert "confirm('Удалить ' +" in r.text            # статичная структура onsubmit
    assert "Удалить x');" not in r.text                # сырой инъекции нет
    assert "Отменить будет нельзя" in r.text


def test_apostrophe_name_confirms_correctly(core):
    join(core, "Д'Артаньян")
    admin = TestClient(core)
    r = admin.get("/admin/users", params={"key": ADMIN_KEY})
    assert r.status_code == 200
    assert "Д&#39;Артаньян" in r.text                  # экранировано, валидный JS


def test_forged_session_blocked_on_default_key(tmp_path, monkeypatch):
    """Даже ЗНАЯ секрет ('change-me') и умея считать HMAC — сессия не принимается."""
    import app.main as m
    app_obj = _boot(tmp_path / "t.db", monkeypatch, admin_key="change-me")
    exp = int(__import__("time").time()) + 3600
    forged = f"admin:{exp}:{m._sign(f'admin:{exp}')}"
    a = TestClient(app_obj, follow_redirects=False, cookies={"auth": forged})
    assert a.get("/admin").status_code == 403


def test_garbage_session_cookie_no_500(core):
    # сырой заголовок: браузер может прислать и не-ASCII — сервер не должен падать
    a = TestClient(core)
    raw = "auth=admin:9999999999:привет".encode("utf-8")   # браузер шлёт сырые байты
    r = a.get("/admin", headers={"Cookie": raw})
    assert r.status_code == 403


def test_create_event_invalid_date_rejected(core):
    r = TestClient(core, follow_redirects=False).post("/admin/event", data={
        "key": ADMIN_KEY, "title": "Банан", "starts_at": "банана"})
    assert r.status_code == 400
    assert q("SELECT * FROM events") == []


def test_edit_event_invalid_date_rejected(core):
    ev = create_event(core, "Целое")
    before = q1("SELECT starts_at FROM events WHERE id=?", (ev,))["starts_at"]
    r = TestClient(core, follow_redirects=False).post(f"/admin/event/{ev}/edit", data={
        "key": ADMIN_KEY, "title": "Целое", "starts_at": "не дата"})
    assert r.status_code == 400
    assert q1("SELECT starts_at FROM events WHERE id=?", (ev,))["starts_at"] == before


def test_survey_arranged_garbage_clamped(core):
    ev = create_event(core, "Квиз")
    u1 = join(core, "Аня")
    mark(u1, ev)
    make_past(ev)
    u1.post(f"/survey/{ev}", data={"attended": "false", "arranged": "5"})
    assert q1("SELECT arranged FROM surveys")["arranged"] == 2   # мусор → «не помню»


def test_login_redirects_by_role(core):
    create_event(core, "Хабовое")
    a = TestClient(core, follow_redirects=False)
    r = a.post("/login", data={"key": ADMIN_KEY})
    assert r.headers["location"] == "/admin"
    s = TestClient(core, follow_redirects=False)
    r = s.post("/login", data={"key": STEWARD_KEY})
    assert r.headers["location"] == "/steward"
    assert s.get("/steward").status_code == 200
    assert "Хабовое" in s.get("/steward").text


def test_unknown_path_styled_404(core):
    u1 = join(core, "Аня")
    r = u1.get("/xyz")
    assert r.status_code == 404 and "text/html" in r.headers.get("content-type", "")
    assert "Страница не найдена" in r.text


def test_event_page_shows_year_for_other_years(core):
    ev = create_event(core, "Квиз 2099", starts_at="2099-01-01T19:00")
    u1 = join(core, "Аня")
    r = u1.get(f"/event/{ev}")
    assert "янв 2099" in r.text


def test_error_page_keeps_dock_for_logged_in(core):
    u1 = join(core, "Аня")
    r = u1.get("/event/99999")
    assert 'class="dock"' in r.text


def test_admin_has_logout(core):
    admin = TestClient(core)
    r = admin.get("/admin", params={"key": ADMIN_KEY})
    assert 'action="/logout"' in r.text


def test_rotate_flash_shown(core):
    u1 = join(core, "Аня")
    u1.post("/rotate")
    assert "Ссылка сменена" in u1.get("/profile?rotated=1").text
