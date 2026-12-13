# -*- coding: utf-8 -*-
"""WhA/Bever MVP-0 — веб-страница пилота. FastAPI + SQLite."""
import hashlib
import hmac
import io
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone

import segno
from fastapi import FastAPI, Form, Request, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response, PlainTextResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, logic

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

ADMIN_KEY = os.environ.get("WHA_ADMIN_KEY", "change-me")
STEWARD_KEY = os.environ.get("WHA_STEWARD_KEY", "")  # отдельный ключ стюардов у входа
BASE_URL = os.environ.get("WHA_BASE_URL", "http://localhost:8000")

MSK = timezone(timedelta(hours=3))  # пилот — Москва; перехода на летнее время нет

SESSION_TTL = 7 * 24 * 3600  # сессия админа/стюарда после входа на /login


def _sign(payload):
    return hmac.new(ADMIN_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]


def make_session(role):
    exp = int(time.time()) + SESSION_TTL
    payload = f"{role}:{exp}"
    return f"{payload}:{_sign(payload)}"


def session_role(request):
    """Роль из подписанной cookie 'auth' (вход через /login). Подпись — HMAC
    от админского ключа: подделать, не зная ключа, нельзя."""
    parts = request.cookies.get("auth", "").split(":")
    if len(parts) != 3:
        return None
    if ADMIN_KEY == "change-me":  # забыли env — сессии тоже закрыты, как и ключи
        return None
    role, exp, sig = parts
    if role not in ("admin", "steward") or not exp.isdigit() or int(exp) < time.time():
        return None
    try:
        ok = hmac.compare_digest(sig.encode(), _sign(f"{role}:{exp}").encode())
    except UnicodeEncodeError:
        return None
    return role if ok else None


def role_of(request, key=""):
    """Роль по ключу из URL (как раньше) ИЛИ по сессионной cookie."""
    if key:
        return key_role(key)
    return session_role(request)


def now_str():
    """«Сейчас» в формате базы «ГГГГ-ММ-ДД ЧЧ:ММ:СС» — единая точка контракта дат
    (это же формат events.starts_at, сравниваются посимвольно). Зона фиксированная,
    чтобы границы «прошло/наступило» не зависели от таймзоны сервера."""
    return datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S")


def key_role(key):
    """Права по ключу: 'admin' — всё; 'steward' — только отметки у входа; None — чужой.
    С дефолтным 'change-me' админские права НЕ выдаются: забытая переменная
    окружения не должна открывать выгрузку данных."""
    if key:
        if ADMIN_KEY != "change-me" and secrets.compare_digest(key.encode(), ADMIN_KEY.encode()):
            return "admin"
        if STEWARD_KEY and secrets.compare_digest(key.encode(), STEWARD_KEY.encode()):
            return "steward"
    return None


if ADMIN_KEY == "change-me":
    print("!!! WHA_ADMIN_KEY не задана — админка ЗАКРЫТА (ключ 'change-me' не работает). "
          "Задать свой: python -c \"import secrets;print(secrets.token_urlsafe(16))\"")
if not STEWARD_KEY:
    print("i  WHA_STEWARD_KEY не задана: стюарды пользуются админским ключом. "
          "Если у входа стоят посторонние люди — завести отдельный ключ (README).")
print(f"i  Время сервера: {datetime.now(MSK).strftime('%d.%m %H:%M')} МСК (зона фиксирована)")

app = FastAPI(title="WhA/Bever MVP-0")
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")

db.init_db()  # идемпотентно: CREATE TABLE IF NOT EXISTS + миграции


# ---------- вспомогательное ----------

def current_user(request: Request):
    token = request.cookies.get("t")
    if not token:
        return None
    conn = db.get_db()
    try:
        return conn.execute("SELECT * FROM users WHERE token=?", (token,)).fetchone()
    finally:
        conn.close()


def fmt_dt(s):
    d = _dt(s)
    if not d:
        return s
    yr = f".{d.year}" if d.year != datetime.now(MSK).year else ""
    return d.strftime("%d.%m %H:%M") + yr


# русский формат дат для интерфейса «доска объявлений»
_WD = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_MO = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


def _dt(s):
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def fmt_dtwd(s):
    d = _dt(s)
    return _WD[d.weekday()] if d else s


def fmt_dtdm(s):
    d = _dt(s)
    if not d:
        return s
    yr = f" {d.year}" if d.year != datetime.now(MSK).year else ""  # год — если не текущий
    return f"{d.day} {_MO[d.month - 1]}{yr}"


def fmt_dtt(s):
    d = _dt(s)
    return d.strftime("%H:%M") if d else s


def fmt_dtru(s):
    d = _dt(s)
    if not d:
        return s
    yr = f" {d.year}" if d.year != datetime.now(MSK).year else ""
    return f"{_WD[d.weekday()]} {d.day} {_MO[d.month - 1]}{yr}, {d:%H:%M}"


def chel(n):
    n = int(n)
    if n % 10 == 1 and n % 100 != 11:
        return "человек"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "человека"
    return "человек"


templates.env.filters.update({"dt": fmt_dt, "dtwd": fmt_dtwd, "dtdm": fmt_dtdm,
                              "dtt": fmt_dtt, "dtru": fmt_dtru, "chel": chel,
                              # для вставки строк в JS-контекст (onclick): json-экранирование
                              "tojson": lambda s: json.dumps(s, ensure_ascii=False)})


@app.exception_handler(StarletteHTTPException)
async def http_exception_page(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        return err_page(request, 404, "Страница не найдена",
                        "Проверь адрес — или начни с доски.")
    return PlainTextResponse(str(exc.detail), status_code=exc.status_code)


def err_page(request, code, title, note=""):
    return templates.TemplateResponse(request, "error.html",
                                      {"code": code, "title": title, "note": note,
                                       "user": current_user(request)},
                                      status_code=code)


# ---------- вход и личная страница ----------

@app.get("/start", response_class=HTMLResponse)
async def start(request: Request, next: str = ""):
    return templates.TemplateResponse(request, "start.html", {"next": next})


def _safe_next(next_url):
    """Возврат после входа: только внутренние пути, внешний адрес не подставляем."""
    return next_url if next_url.startswith("/") and not next_url.startswith("//") else "/"


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = ""):
    return templates.TemplateResponse(request, "login.html", {"next": next, "error": False})


@app.post("/login")
async def login_post(request: Request, key: str = Form(""), next: str = ""):
    """Вход админа/стюарда ключом — ставит сессию, чтобы ключ не жил в URL."""
    role = key_role(key)
    if not role:
        return templates.TemplateResponse(request, "login.html",
                                          {"next": next, "error": True}, status_code=403)
    fallback = "/admin" if role == "admin" else "/steward"
    resp = RedirectResponse(_safe_next(next) if next else fallback, status_code=303)
    resp.set_cookie("auth", make_session(role), max_age=SESSION_TTL, httponly=True,
                    samesite="lax", secure=BASE_URL.startswith("https"))
    return resp


@app.post("/logout")
async def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie("auth")
    return resp


@app.post("/rotate")
async def rotate_link(request: Request):
    """Смена личной ссылки: старый токен перестаёт работать (отзыв при утечке)."""
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    new_token = secrets.token_urlsafe(12)
    conn = db.get_db()
    try:
        conn.execute("UPDATE users SET token=? WHERE id=?", (new_token, user["id"]))
        conn.commit()
    finally:
        conn.close()
    resp = RedirectResponse("/profile?rotated=1", status_code=303)
    resp.set_cookie("t", new_token, max_age=30 * 24 * 3600, httponly=True,
                    samesite="lax", secure=BASE_URL.startswith("https"))
    return resp


@app.post("/join")
async def join(name: str = Form(...), consent: bool = Form(False), next: str = Form("")):
    token = secrets.token_urlsafe(12)
    conn = db.get_db()
    try:
        conn.execute("INSERT INTO users(token, name, consent) VALUES (?,?,?)",
                     (token, name.strip()[:40] or "Гость", 1 if consent else 0))
        conn.commit()
    finally:
        conn.close()
    resp = RedirectResponse(_safe_next(next), status_code=303)
    resp.set_cookie("t", token, max_age=30 * 24 * 3600, httponly=True,
                    samesite="lax", secure=BASE_URL.startswith("https"))
    return resp


@app.get("/j/{token}")
async def personal_link(token: str):
    conn = db.get_db()
    try:
        u = conn.execute("SELECT id FROM users WHERE token=?", (token,)).fetchone()
    finally:
        conn.close()
    if not u:
        return RedirectResponse("/start", status_code=303)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie("t", token, max_age=30 * 24 * 3600, httponly=True,
                    secure=BASE_URL.startswith("https"))
    return resp


@app.get("/", response_class=HTMLResponse)
async def home(request: Request, done: str = ""):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        now = now_str()
        upcoming = conn.execute(
            """SELECT e.*, (SELECT COUNT(*) FROM marks m WHERE m.event_id=e.id) going_n
               FROM events e WHERE starts_at > ? AND is_hidden=0 ORDER BY starts_at""", (now,)).fetchall()
        past = conn.execute(
            """SELECT e.*, EXISTS(SELECT 1 FROM marks m WHERE m.event_id=e.id AND m.user_id=?) marked
               FROM events e WHERE starts_at <= ? AND is_hidden=0 ORDER BY starts_at DESC""",
            (user["id"], now)).fetchall()
        # события, по которым ждём опрос (отметился, прошло больше 4 часов, опроса нет).
        # Задержка: в момент начала человек ещё может быть НА событии — вопрос «Был(а)?»
        # приходит после, иначе ложные «нет» и фальш-чек-ины от «да».
        surveys_due = conn.execute(
            """SELECT e.id, e.title FROM events e
               JOIN marks m ON m.event_id = e.id AND m.user_id = ?
               LEFT JOIN surveys s ON s.event_id = e.id AND s.user_id = ?
               WHERE e.starts_at <= datetime(?, '-4 hours') AND e.is_hidden=0 AND s.id IS NULL""",
            (user["id"], user["id"], now)).fetchall()
        my_link = f"{BASE_URL}/j/{user['token']}"
    finally:
        conn.close()
    return templates.TemplateResponse(request, "home.html", {"user": user, "upcoming": upcoming, "past": past,
        "surveys_due": surveys_due, "my_link": my_link, "done": done, "active_tab": "board"})


# ---------- событие ----------

@app.get("/event/{event_id}", response_class=HTMLResponse)
async def event_page(request: Request, event_id: int):
    user = current_user(request)
    if not user:
        return RedirectResponse(f"/start?next=/event/{event_id}", status_code=303)
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not ev:
            return err_page(request, 404, "Событие не найдено")
        is_past = ev["starts_at"] <= now_str()
        going_rows = conn.execute(
            """SELECT u.id, u.name, u.consent FROM marks m JOIN users u ON u.id=m.user_id
               WHERE m.event_id=? ORDER BY m.created""", (event_id,)).fetchall()
        going = [g for g in going_rows if g["id"] != user["id"]]
        my_mark = conn.execute(
            "SELECT * FROM marks WHERE event_id=? AND user_id=?", (event_id, user["id"])).fetchone()
        acq_ids = logic.acquaintances_going(conn, event_id, user["id"])
        variant = None
        if not my_mark and going:
            variant = logic.get_or_assign_variant(conn, event_id, user["id"])
        # кого я уже называл знакомым на этом событии
        named = {r["known_user_id"] for r in conn.execute(
            "SELECT known_user_id FROM acquaintances WHERE event_id=? AND user_id=?",
            (event_id, user["id"]))}
    finally:
        conn.close()
    # показ: «names» — имена знакомых (+ счётчик остальных), иначе — только счётчик
    show_names = (variant == "names") or bool(my_mark)  # после отметки список виден всем (для вопроса «кого знаешь»)
    # имена несогласившихся не показываем нигде (серверная проверка согласия)
    acq_names = [g["name"] for g in going if g["id"] in acq_ids and g["consent"]]
    return templates.TemplateResponse(request, "event.html", {"user": user, "ev": ev, "going": going,
        "my_mark": my_mark, "variant": variant or (my_mark["variant"] if my_mark else None),
        "acq_names": acq_names, "show_names": show_names, "named": named,
        "is_past": is_past, "active_tab": "board"})


@app.post("/event/{event_id}/mark")
async def do_mark(event_id: int, request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT starts_at FROM events WHERE id=?", (event_id,)).fetchone()
        if not ev:  # событие не найдено — просто назад
            return RedirectResponse("/", status_code=303)
        if ev["starts_at"] <= now_str():
            # на прошедшее нельзя отмечаться: условия эксперимента (число знакомых,
            # размер потока) обязаны фиксироваться до исхода
            return RedirectResponse(f"/event/{event_id}", status_code=303)
        logic.mark(conn, event_id, user["id"])
    finally:
        conn.close()
    return RedirectResponse(f"/event/{event_id}", status_code=303)


@app.post("/event/{event_id}/know")
async def do_know(event_id: int, request: Request, known: list[int] = Form(default=[])):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        # назвать знакомым можно только идущего И согласившегося на показ имени
        valid = {r["user_id"] for r in conn.execute(
            """SELECT m.user_id FROM marks m JOIN users u ON u.id=m.user_id
               WHERE m.event_id=? AND u.consent=1""", (event_id,))} - {user["id"]}
        for uid in known:
            if int(uid) in valid:
                conn.execute(
                    """INSERT INTO acquaintances(event_id, user_id, known_user_id) VALUES (?,?,?)
                       ON CONFLICT(event_id, user_id, known_user_id) DO NOTHING""",
                    (event_id, user["id"], int(uid)))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/event/{event_id}", status_code=303)


# ---------- чек-ин ----------

@app.get("/checkin/{event_id}", response_class=HTMLResponse)
async def checkin_page(event_id: int, request: Request):
    user = current_user(request)
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not ev:
            return err_page(request, 404, "Событие не найдено")
        state, already = "no_user", False
        if user:
            m = conn.execute("SELECT * FROM marks WHERE event_id=? AND user_id=?",
                             (event_id, user["id"])).fetchone()
            c = conn.execute("SELECT * FROM checkins WHERE event_id=? AND user_id=?",
                             (event_id, user["id"])).fetchone()
            already = bool(c)
            state = "marked" if m else "not_marked"
            if m and not c:
                logic.checkin(conn, event_id, user["id"], "qr")
                already, state = True, "done"
    finally:
        conn.close()
    return templates.TemplateResponse(request, "checkin.html", {"user": user, "ev": ev, "state": state, "already": already})


# ---------- мои события и профиль (вкладки нижнего меню) ----------

@app.get("/mine", response_class=HTMLResponse)
async def mine(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        now = now_str()
        rows = conn.execute(
            """SELECT e.*, EXISTS(SELECT 1 FROM checkins c WHERE c.event_id=e.id AND c.user_id=?) came
               FROM events e JOIN marks m ON m.event_id=e.id
               WHERE m.user_id=? AND e.is_hidden=0 ORDER BY e.starts_at""", (user["id"], user["id"])).fetchall()
    finally:
        conn.close()
    upcoming = [e for e in rows if e["starts_at"] > now]
    past = list(reversed([e for e in rows if e["starts_at"] <= now]))
    return templates.TemplateResponse(request, "mine.html", {"user": user, "upcoming": upcoming, "past": past,
        "active_tab": "mine"})


@app.get("/profile", response_class=HTMLResponse)
async def profile(request: Request, rotated: str = ""):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    return templates.TemplateResponse(request, "profile.html", {"user": user, "rotated": rotated,
        "my_link": f"{BASE_URL}/j/{user['token']}", "active_tab": "profile"})


# ---------- опрос ----------

@app.post("/survey/{event_id}")
async def do_survey(event_id: int, request: Request,
                    attended: str = Form(""), arranged: int = Form(2),
                    arranged_where: str = Form(""), home_area: str = Form("")):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        m = conn.execute("SELECT 1 FROM marks WHERE event_id=? AND user_id=?",
                         (event_id, user["id"])).fetchone()
        if not m:  # опрос имеет смысл только для отметившихся
            return RedirectResponse("/", status_code=303)
        arranged = arranged if arranged in (0, 1, 2) else 2  # мусор из POST → «не помню»
        conn.execute(
            """INSERT INTO surveys(event_id, user_id, attended, arranged, arranged_where, home_area)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(event_id, user_id) DO UPDATE SET
               attended=excluded.attended, arranged=excluded.arranged,
               arranged_where=excluded.arranged_where, home_area=excluded.home_area""",
            (event_id, user["id"], 1 if attended == "true" else 0, arranged,
             arranged_where.strip()[:60], home_area.strip()[:60]))
        conn.commit()
        # «да, был» в опросе — тоже сигнал прихода (кросс-проверка)
        if attended == "true":
            logic.checkin(conn, event_id, user["id"], "survey")
    finally:
        conn.close()
    return RedirectResponse("/?done=1", status_code=303)


# ---------- стюард (ручная отметка организатором) ----------

@app.get("/steward", response_class=HTMLResponse)
async def steward_hub(request: Request, key: str = ""):
    """Посадочная стюарда после /login: выбрать событие и отмечать входящих."""
    if role_of(request, key) not in ("admin", "steward"):
        return err_page(request, 403, "Неверный ключ", "Вход для организатора — на /login")
    conn = db.get_db()
    try:
        events = conn.execute(
            "SELECT id, title, starts_at FROM events ORDER BY starts_at DESC").fetchall()
    finally:
        conn.close()
    return templates.TemplateResponse(request, "steward_hub.html",
                                      {"key": key, "events": events})


@app.get("/steward/{event_id}", response_class=HTMLResponse)
async def steward(event_id: int, request: Request, key: str = ""):
    role = role_of(request, key)
    if role not in ("admin", "steward"):
        return err_page(request, 403, "Неверный ключ", "Вход для организатора — на /login")
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        rows = conn.execute(
            """SELECT u.id, u.name,
                      EXISTS(SELECT 1 FROM checkins c WHERE c.event_id=m.event_id AND c.user_id=m.user_id) came
               FROM marks m JOIN users u ON u.id=m.user_id WHERE m.event_id=?""",
            (event_id,)).fetchall()
        rows = sorted(rows, key=lambda r: (r["came"], r["name"]))  # ждём у входа — сверху
    finally:
        conn.close()
    return templates.TemplateResponse(request, "steward.html", {"ev": ev, "rows": rows,
                                       "key": key, "role": role})


@app.post("/steward/{event_id}/mark")
async def steward_mark(event_id: int, request: Request, user_id: int = Form(...),
                         key: str = Form("")):
    if role_of(request, key) not in ("admin", "steward"):
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        m = conn.execute("SELECT 1 FROM marks WHERE event_id=? AND user_id=?",
                         (event_id, user_id)).fetchone()
        if not m:  # отметка «иду» есть только у реальных участников — иначе накрутка явки
            return err_page(request, 404, "Этот человек не отмечался «иду»",
                            "Отметить можно только записавшихся на событие.")
        logic.checkin(conn, event_id, user_id, "steward")
    finally:
        conn.close()
    return RedirectResponse(f"/steward/{event_id}?key={key}", status_code=303)


# ---------- админка ----------

@app.get("/admin", response_class=HTMLResponse)
async def admin(request: Request, key: str = ""):
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ", "Вход для организатора — на /login")
    conn = db.get_db()
    try:
        events = conn.execute("SELECT * FROM events ORDER BY starts_at DESC").fetchall()
        stats = {e["id"]: logic.event_stats(conn, e["id"]) for e in events}
        users_n = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    finally:
        conn.close()
    return templates.TemplateResponse(request, "admin.html", {"key": key, "events": events,
                                       "stats": stats, "users_n": users_n, "base_url": BASE_URL})


@app.post("/admin/event")
async def admin_create_event(request: Request, key: str = Form(...), title: str = Form(...),
                             starts_at: str = Form(...), place: str = Form(""),
                             note: str = Form(""), is_paid: bool = Form(False)):
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        # datetime-local шлёт «ГГГГ-ММ-ДДTЧЧ:ММ»; нормализуем к формату базы
        # «ГГГГ-ММ-ДД ЧЧ:ММ:СС» — тем же разделителем, что и «сейчас» в запросах
        try:
            starts_norm = datetime.fromisoformat(starts_at).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            return err_page(request, 400, "Дата не разобрана",
                            "Формат: ГГГГ-ММ-ДД ЧЧ:ММ. Событие не сохранено.")
        if not title.strip():
            return err_page(request, 400, "Пустое название", "Событие не сохранено.")
        conn.execute(
            "INSERT INTO events(title, starts_at, place, note, is_paid) VALUES (?,?,?,?,?)",
            (title.strip()[:120], starts_norm,
             place.strip()[:120], note.strip()[:300], 1 if is_paid else 0))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/admin?key={key}", status_code=303)


@app.get("/qr/{event_id}.png")
async def qr_png(event_id: int):
    url = f"{BASE_URL}/checkin/{event_id}"
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, scale=10, border=2, kind="png")
    return Response(content=buf.getvalue(), media_type="image/png")


@app.get("/qr-sheet/{event_id}", response_class=HTMLResponse)
async def qr_sheet(event_id: int, request: Request, key: str = ""):
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    finally:
        conn.close()
    return templates.TemplateResponse(request, "qr_sheet.html", {"ev": ev, "key": key, "base_url": BASE_URL})


@app.post("/admin/event/{event_id}/hide")
async def admin_toggle_hide(event_id: int, request: Request, key: str = Form("")):
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        conn.execute("UPDATE events SET is_hidden = 1 - is_hidden WHERE id=?", (event_id,))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/admin?key={key}", status_code=303)


@app.get("/admin/users", response_class=HTMLResponse)
async def admin_users(request: Request, key: str = ""):
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        users = conn.execute(
            """SELECT u.id, u.name, u.consent, u.created,
                      (SELECT COUNT(*) FROM marks m WHERE m.user_id=u.id) marks_n,
                      (SELECT COUNT(*) FROM checkins c WHERE c.user_id=u.id) checkins_n
               FROM users u ORDER BY u.id DESC""").fetchall()
    finally:
        conn.close()
    return templates.TemplateResponse(request, "admin_users.html",
                                      {"key": key, "users": users})


@app.post("/admin/user/{user_id}/delete")
async def admin_delete_user(user_id: int, request: Request, key: str = Form("")):
    """«Удаление по запросу» — обещано на экране согласия. Вычищаем всё,
    включая рёбра графа в обе стороны."""
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        conn.execute("DELETE FROM marks WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM checkins WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM surveys WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM assignments WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM acquaintances WHERE user_id=? OR known_user_id=?",
                     (user_id, user_id))
        conn.execute("DELETE FROM users WHERE id=?", (user_id,))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/admin/users?key={key}", status_code=303)


@app.get("/admin/event/{event_id}/edit", response_class=HTMLResponse)
async def admin_edit_event_page(event_id: int, request: Request, key: str = ""):
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    finally:
        conn.close()
    if not ev:
        return err_page(request, 404, "Событие не найдено")
    return templates.TemplateResponse(request, "admin_edit.html", {"key": key, "ev": ev})


@app.post("/admin/event/{event_id}/edit")
async def admin_edit_event(event_id: int, request: Request, key: str = Form(""),
                           title: str = Form(...), starts_at: str = Form(...),
                           place: str = Form(""), note: str = Form(""),
                           is_paid: bool = Form(False)):
    """Правка опечаток в листке — без удаления отметок."""
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    try:
        starts_norm = datetime.fromisoformat(starts_at).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return err_page(request, 400, "Дата не разобрана",
                        "Формат: ГГГГ-ММ-ДД ЧЧ:ММ. Правка не сохранена.")
    if not title.strip():
        return err_page(request, 400, "Пустое название", "Правка не сохранена.")
    conn = db.get_db()
    try:
        conn.execute(
            """UPDATE events SET title=?, starts_at=?, place=?, note=?, is_paid=? WHERE id=?""",
            (title.strip()[:120], starts_norm, place.strip()[:120],
             note.strip()[:300], 1 if is_paid else 0, event_id))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(f"/admin?key={key}", status_code=303)


@app.get("/admin/export.csv")
async def admin_export(request: Request, key: str = ""):
    if role_of(request, key) != "admin":
        return err_page(request, 403, "Неверный ключ")
    conn = db.get_db()
    try:
        csv_text = logic.export_csv(conn)
    finally:
        conn.close()
    return PlainTextResponse(csv_text, media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=wha_marks.csv"})
