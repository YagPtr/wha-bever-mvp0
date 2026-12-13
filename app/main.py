# -*- coding: utf-8 -*-
"""WhA/Bever MVP-0 — веб-страница пилота. FastAPI + SQLite."""
import os
import secrets
from datetime import datetime

import segno
from fastapi import FastAPI, Form, Request, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, logic

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

ADMIN_KEY = os.environ.get("WHA_ADMIN_KEY", "change-me")
STEWARD_KEY = os.environ.get("WHA_STEWARD_KEY", "")  # отдельный ключ стюардов у входа
BASE_URL = os.environ.get("WHA_BASE_URL", "http://localhost:8000")


def key_role(key):
    """Права по ключу: 'admin' — всё; 'steward' — только отметки у входа; None — чужой."""
    if key:
        if secrets.compare_digest(key, ADMIN_KEY):
            return "admin"
        if STEWARD_KEY and secrets.compare_digest(key, STEWARD_KEY):
            return "steward"
    return None


if ADMIN_KEY == "change-me":
    print("!!! WHA_ADMIN_KEY не задана — ключ админки 'change-me'. "
          "Для сервера ОБЯЗАТЕЛЬНО задать свою (README, «Деплой»).")
if not STEWARD_KEY:
    print("i  WHA_STEWARD_KEY не задана: стюарды пользуются админским ключом. "
          "Если у входа стоят посторонние люди — завести отдельный ключ (README).")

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
    try:
        return datetime.fromisoformat(s).strftime("%d.%m %H:%M")
    except Exception:
        return s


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
    return f"{d.day} {_MO[d.month - 1]}" if d else s


def fmt_dtt(s):
    d = _dt(s)
    return d.strftime("%H:%M") if d else s


def fmt_dtru(s):
    d = _dt(s)
    return f"{_WD[d.weekday()]} {d.day} {_MO[d.month - 1]}, {d:%H:%M}" if d else s


def chel(n):
    n = int(n)
    if n % 10 == 1 and n % 100 != 11:
        return "человек"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "человека"
    return "человек"


templates.env.filters.update({"dt": fmt_dt, "dtwd": fmt_dtwd, "dtdm": fmt_dtdm,
                              "dtt": fmt_dtt, "dtru": fmt_dtru, "chel": chel})


# ---------- вход и личная страница ----------

@app.get("/start", response_class=HTMLResponse)
async def start(request: Request):
    return templates.TemplateResponse("start.html", {"request": request})


@app.post("/join")
async def join(name: str = Form(...), consent: bool = Form(False)):
    token = secrets.token_urlsafe(12)
    conn = db.get_db()
    try:
        conn.execute("INSERT INTO users(token, name, consent) VALUES (?,?,?)",
                     (token, name.strip()[:40] or "Гость", 1 if consent else 0))
        conn.commit()
    finally:
        conn.close()
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie("t", token, max_age=180 * 24 * 3600)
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
    resp.set_cookie("t", token, max_age=180 * 24 * 3600)
    return resp


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        # тот же формат, что у events.starts_at (пробел, а не «T») — иначе
        # посимвольное сравнение строк в SQL ломается на дате события
        now = datetime.now().isoformat(sep=" ", timespec="seconds")
        upcoming = conn.execute(
            """SELECT e.*, (SELECT COUNT(*) FROM marks m WHERE m.event_id=e.id) going_n
               FROM events e WHERE starts_at > ? ORDER BY starts_at""", (now,)).fetchall()
        past = conn.execute(
            """SELECT e.*, EXISTS(SELECT 1 FROM marks m WHERE m.event_id=e.id AND m.user_id=?) marked
               FROM events e WHERE starts_at <= ? ORDER BY starts_at DESC""", (user["id"], now)).fetchall()
        # события, по которым ждём опрос (отметился, прошло, опроса нет)
        surveys_due = conn.execute(
            """SELECT e.id, e.title FROM events e
               JOIN marks m ON m.event_id = e.id AND m.user_id = ?
               LEFT JOIN surveys s ON s.event_id = e.id AND s.user_id = ?
               WHERE e.starts_at <= ? AND s.id IS NULL""", (user["id"], user["id"], now)).fetchall()
        my_link = f"{BASE_URL}/j/{user['token']}"
    finally:
        conn.close()
    return templates.TemplateResponse("home.html", {
        "request": request, "user": user, "upcoming": upcoming, "past": past,
        "surveys_due": surveys_due, "my_link": my_link, "active_tab": "board"})


# ---------- событие ----------

@app.get("/event/{event_id}", response_class=HTMLResponse)
async def event_page(request: Request, event_id: int):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not ev:
            return PlainTextResponse("Событие не найдено", status_code=404)
        is_past = ev["starts_at"] <= datetime.now().isoformat(sep=" ", timespec="seconds")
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
    acq_names = [g["name"] for g in going if g["id"] in acq_ids]
    return templates.TemplateResponse("event.html", {
        "request": request, "user": user, "ev": ev, "going": going,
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
        if ev["starts_at"] <= datetime.now().isoformat(sep=" ", timespec="seconds"):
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
        valid = logic.going_user_ids(conn, event_id) - {user["id"]}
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
            return PlainTextResponse("Событие не найдено", status_code=404)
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
    return templates.TemplateResponse("checkin.html", {
        "request": request, "user": user, "ev": ev, "state": state, "already": already})


# ---------- мои события и профиль (вкладки нижнего меню) ----------

@app.get("/mine", response_class=HTMLResponse)
async def mine(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    conn = db.get_db()
    try:
        now = datetime.now().isoformat(sep=" ", timespec="seconds")
        rows = conn.execute(
            """SELECT e.*, EXISTS(SELECT 1 FROM checkins c WHERE c.event_id=e.id AND c.user_id=?) came
               FROM events e JOIN marks m ON m.event_id=e.id
               WHERE m.user_id=? ORDER BY e.starts_at""", (user["id"], user["id"])).fetchall()
    finally:
        conn.close()
    upcoming = [e for e in rows if e["starts_at"] > now]
    past = list(reversed([e for e in rows if e["starts_at"] <= now]))
    return templates.TemplateResponse("mine.html", {
        "request": request, "user": user, "upcoming": upcoming, "past": past,
        "active_tab": "mine"})


@app.get("/profile", response_class=HTMLResponse)
async def profile(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/start", status_code=303)
    return templates.TemplateResponse("profile.html", {
        "request": request, "user": user,
        "my_link": f"{BASE_URL}/j/{user['token']}", "active_tab": "profile"})


# ---------- опрос ----------

@app.post("/survey/{event_id}")
async def do_survey(event_id: int, request: Request,
                    attended: bool = Form(False), arranged: int = Form(2),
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
        conn.execute(
            """INSERT INTO surveys(event_id, user_id, attended, arranged, arranged_where, home_area)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(event_id, user_id) DO UPDATE SET
               attended=excluded.attended, arranged=excluded.arranged,
               arranged_where=excluded.arranged_where, home_area=excluded.home_area""",
            (event_id, user["id"], 1 if attended else 0, arranged,
             arranged_where[:60], home_area.strip()[:60]))
        conn.commit()
        # «да, был» в опросе — тоже сигнал прихода (кросс-проверка)
        if attended:
            logic.checkin(conn, event_id, user["id"], "survey")
    finally:
        conn.close()
    return RedirectResponse("/", status_code=303)


# ---------- стюард (ручная отметка организатором) ----------

@app.get("/steward/{event_id}", response_class=HTMLResponse)
async def steward(event_id: int, request: Request, key: str = ""):
    role = key_role(key)
    if role not in ("admin", "steward"):
        return PlainTextResponse("Неверный ключ", status_code=403)
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        rows = conn.execute(
            """SELECT u.id, u.name, m.created marked,
                      EXISTS(SELECT 1 FROM checkins c WHERE c.event_id=m.event_id AND c.user_id=m.user_id) came
               FROM marks m JOIN users u ON u.id=m.user_id WHERE m.event_id=? ORDER BY u.name""",
            (event_id,)).fetchall()
    finally:
        conn.close()
    return templates.TemplateResponse("steward.html",
                                      {"request": request, "ev": ev, "rows": rows,
                                       "key": key, "role": role})


@app.post("/steward/{event_id}/mark")
async def steward_mark(event_id: int, user_id: int = Form(...), key: str = Form(...)):
    if key_role(key) not in ("admin", "steward"):
        return PlainTextResponse("Неверный ключ", status_code=403)
    conn = db.get_db()
    try:
        logic.checkin(conn, event_id, user_id, "steward")
    finally:
        conn.close()
    return RedirectResponse(f"/steward/{event_id}?key={key}", status_code=303)


# ---------- админка ----------

@app.get("/admin", response_class=HTMLResponse)
async def admin(request: Request, key: str = ""):
    if key != ADMIN_KEY:
        return PlainTextResponse("Неверный ключ. /admin?key=...", status_code=403)
    conn = db.get_db()
    try:
        events = conn.execute("SELECT * FROM events ORDER BY starts_at DESC").fetchall()
        stats = {e["id"]: logic.event_stats(conn, e["id"]) for e in events}
        users_n = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    finally:
        conn.close()
    return templates.TemplateResponse("admin.html",
                                      {"request": request, "key": key, "events": events,
                                       "stats": stats, "users_n": users_n, "base_url": BASE_URL})


@app.post("/admin/event")
async def admin_create_event(key: str = Form(...), title: str = Form(...),
                             starts_at: str = Form(...), place: str = Form(""),
                             note: str = Form(""), is_paid: bool = Form(False)):
    if key != ADMIN_KEY:
        return PlainTextResponse("Неверный ключ", status_code=403)
    conn = db.get_db()
    try:
        # datetime-local шлёт «ГГГГ-ММ-ДДTЧЧ:ММ»; нормализуем к формату базы
        # «ГГГГ-ММ-ДД ЧЧ:ММ:СС» — тем же разделителем, что и «сейчас» в запросах
        try:
            starts_norm = datetime.fromisoformat(starts_at).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            starts_norm = starts_at.replace("T", " ") + ":00"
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
    buf = io_buf = __import__("io").BytesIO()
    segno.make(url, error="m").save(buf, scale=10, border=2, kind="png")
    return Response(content=buf.getvalue(), media_type="image/png")


@app.get("/qr-sheet/{event_id}", response_class=HTMLResponse)
async def qr_sheet(event_id: int, request: Request, key: str = ""):
    if key != ADMIN_KEY:
        return PlainTextResponse("Неверный ключ", status_code=403)
    conn = db.get_db()
    try:
        ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    finally:
        conn.close()
    return templates.TemplateResponse("qr_sheet.html",
                                      {"request": request, "ev": ev, "key": key, "base_url": BASE_URL})


@app.get("/admin/export.csv")
async def admin_export(key: str = ""):
    if key != ADMIN_KEY:
        return PlainTextResponse("Неверный ключ", status_code=403)
    conn = db.get_db()
    try:
        csv_text = logic.export_csv(conn)
    finally:
        conn.close()
    return PlainTextResponse(csv_text, media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=wha_marks.csv"})
