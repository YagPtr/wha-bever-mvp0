# -*- coding: utf-8 -*-
"""E2E-симуляция пилота: 3 пользователя, 2 события, A/B, чек-ины, опрос, экспорт."""
import os
import sqlite3
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["WHA_ADMIN_KEY"] = "test-admin"
os.environ["WHA_BASE_URL"] = "http://test"

# чистая база для теста — С ПРЕДОХРАНИТЕЛЕМ: не стирать базу, где есть люди
from app import db
if os.path.exists(db.DB_PATH):
    _c = sqlite3.connect(db.DB_PATH)
    try:
        _n = _c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    except sqlite3.Error:
        _n = 0
    _c.close()
    if _n and "--force" not in sys.argv:
        sys.exit(f"В {db.DB_PATH} уже {_n} пользователей — возможно, это база пилота.\n"
                 "Проверить и стереть: python tests/simulate.py --force")
    os.remove(db.DB_PATH)

from fastapi.testclient import TestClient
from app.main import app

KEY = "test-admin"
c = TestClient(app, follow_redirects=True)


def join(name):
    cl = TestClient(app, follow_redirects=True)
    cl.post("/join", data={"name": name, "consent": "on"})
    r = cl.get("/")
    assert name in r.text, f"{name}: не вижу своё имя на главной"
    return cl


admin = TestClient(app, follow_redirects=True)

# --- события: ev1 будущая, ev2 «скоро начнётся» (потом переведём часы, как в жизни) ---
admin.post("/admin/event", data={"key": KEY, "title": "Квиз в пятницу",
                                 "starts_at": "2099-01-01T19:00", "place": "Бар «Хорошо»"})
_soon = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
admin.post("/admin/event", data={"key": KEY, "title": "Настолки в среду",
                                 "starts_at": _soon, "place": "Антикафе"})
ev1, ev2 = 1, 2

# --- три пользователя ---
u1 = join("Аня")
u2 = join("Максим")
u3 = join("Оля")

# --- ev1: Аня первая (никого не знает), Максим и Оля видят счётчик ---
u1.post(f"/event/{ev1}/mark")
r = u2.get(f"/event/{ev1}")
assert "Идут: 1" in r.text, "Максим должен видеть счётчик (знакомств ещё нет)"
u2.post(f"/event/{ev1}/mark")
u2.post(f"/event/{ev1}/know", data={"known": ["1"]})       # Максим знает Аню
r = u3.get(f"/event/{ev1}")
assert "Идут: 2" in r.text, "Оля должна видеть счётчик (её ни с кем не связывают)"
u3.post(f"/event/{ev1}/mark")
u3.post(f"/event/{ev1}/know", data={"known": ["1", "2"]})  # Оля знает Аню и Максима

# после ответов Оли граф: Оля~Аня, Оля~Максим, Максим~Аня

# --- ev2: Аня отмечается первой, Максим открывает — уже есть знакомая Аня → A/B ---
u1.post(f"/event/{ev2}/mark")
r = u2.get(f"/event/{ev2}")
has_names = "знакомые" in r.text
print("Максим на ev2, вариант:", "names (имена знакомых)" if has_names else "counter (счётчик)")
u2.post(f"/event/{ev2}/mark")
u2.post(f"/event/{ev2}/know", data={"known": ["1"]})

# Оля тоже отмечается (граф: знает Аню и Максима → вторая A/B-строка)
u3.get(f"/event/{ev2}")   # назначение A/B происходит при открытии страницы
u3.post(f"/event/{ev2}/mark")

# «событие наступило и прошло» — двигаем дату, как это сделал бы календарь
# (напрямую отмечаться на прошедшем приложение теперь не даёт)
_c = sqlite3.connect(db.DB_PATH)
_c.execute("UPDATE events SET starts_at='2020-01-01 18:00:00' WHERE id=?", (ev2,))
_c.commit()
_c.close()

# --- чек-ины ---
r = u1.get(f"/checkin/{ev2}")
assert "Аня, ты на событии" in r.text, "QR-чек-ин Ани не сработал (или не показано имя)"
admin.post(f"/steward/{ev2}/mark", data={"user_id": "2", "key": KEY})  # стюард отметил Максима

# --- опрос (ev2 прошедшая) ---
r = u2.get("/")
assert "Пара вопросов" in r.text and "Настолки" in r.text, "Максиму должен прийти опрос"
u2.post(f"/survey/{ev2}", data={"attended": "false", "arranged": "0"})
u3.post(f"/survey/{ev2}", data={"attended": "true", "arranged": "1", "arranged_where": "телеграм"})

# --- статистика и экспорт ---
r = admin.get(f"/admin?key={KEY}")
assert "Квиз" in r.text and "Настолки" in r.text
r = admin.get(f"/admin/export.csv?key={KEY}")
print("\n=== CSV ===")
print(r.text)

rows = [l for l in r.text.strip().splitlines()[1:]]
assert len(rows) == 6, f"ожидалось 6 пар пользователь×событие, получено {len(rows)}"
qr = [l for l in rows if ",qr," in l]
st = [l for l in rows if ",steward," in l]
sv = [l for l in rows if ",survey," in l]
assert len(qr) == 1 and len(st) == 1 and len(sv) == 1, f"источники чек-ина: qr={len(qr)} steward={len(st)} survey={len(sv)}"
variants = [l.split(",")[5] for l in rows]
print("варианты по строкам:", variants)

# QR-картинка
r = admin.get(f"/qr/{ev1}.png")
assert r.status_code == 200 and r.headers["content-type"] == "image/png", "QR-PNG не отдаётся"

print("\nOK: e2e-симуляция прошла — отметки, A/B, чек-ины (qr/steward/survey), опрос, CSV, QR")
