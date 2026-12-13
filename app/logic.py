# -*- coding: utf-8 -*-
"""Логика MVP-0: граф знакомств, A/B-назначение, статистика, экспорт."""
import csv
import io
import random
from . import db


def neighbours(conn, user_id):
    """Соседи по графу знакомств (ненаправленный: если хоть один назвал другого)."""
    rows = conn.execute(
        """SELECT DISTINCT known_user_id AS other FROM acquaintances WHERE user_id=?
           UNION
           SELECT DISTINCT user_id AS other FROM acquaintances WHERE known_user_id=?""",
        (user_id, user_id),
    ).fetchall()
    return {r["other"] for r in rows}


def going_user_ids(conn, event_id):
    rows = conn.execute("SELECT user_id FROM marks WHERE event_id=?", (event_id,)).fetchall()
    return {r["user_id"] for r in rows}


def acquaintances_going(conn, event_id, user_id):
    """Знакомые текущего пользователя среди уже отметившихся «иду»."""
    return neighbours(conn, user_id) & going_user_ids(conn, event_id)


def get_or_assign_variant(conn, event_id, user_id):
    """A/B внутри подгруппы «есть знакомые среди идущих» (методика v2).
    Если знакомых нет — возвращаем None (показываем счётчик без рандома)."""
    if not acquaintances_going(conn, event_id, user_id):
        return None
    row = conn.execute(
        "SELECT variant FROM assignments WHERE event_id=? AND user_id=?",
        (event_id, user_id),
    ).fetchone()
    if row:
        return row["variant"]
    variant = random.choice(["names", "counter"])
    conn.execute(
        """INSERT INTO assignments(event_id, user_id, variant) VALUES (?,?,?)
           ON CONFLICT(event_id, user_id) DO NOTHING""",
        (event_id, user_id, variant),
    )
    conn.commit()
    # при гонке двух вкладок побеждает первая вставка — перечитываем
    row = conn.execute(
        "SELECT variant FROM assignments WHERE event_id=? AND user_id=?",
        (event_id, user_id),
    ).fetchone()
    return row["variant"]


def mark(conn, event_id, user_id):
    """Отметка «иду»: фиксирует число знакомых, размер потока и вариант показа.
    Вариант здесь только ЧИТАЕТСЯ: назначение происходит при открытии страницы —
    иначе можно увидеть счётчик, а в данные попасть в группу «имена»."""
    acq = acquaintances_going(conn, event_id, user_id)
    n_going = len(going_user_ids(conn, event_id))
    acq_count = min(len(acq), 2) if acq else 0
    row = conn.execute(
        "SELECT variant FROM assignments WHERE event_id=? AND user_id=?",
        (event_id, user_id),
    ).fetchone()
    variant = row["variant"] if row else None
    conn.execute(
        """INSERT INTO marks(event_id, user_id, acq_count, variant, num_going)
           VALUES (?,?,?,?,?)
           ON CONFLICT(event_id, user_id) DO NOTHING""",
        (event_id, user_id, acq_count, variant, n_going),
    )
    conn.commit()


def checkin(conn, event_id, user_id, source):
    conn.execute(
        """INSERT INTO checkins(event_id, user_id, source) VALUES (?,?,?)
           ON CONFLICT(event_id, user_id) DO NOTHING""",
        (event_id, user_id, source),
    )
    conn.commit()


def event_stats(conn, event_id):
    total = conn.execute("SELECT COUNT(*) c FROM marks WHERE event_id=?", (event_id,)).fetchone()["c"]
    checked = conn.execute("SELECT COUNT(*) c FROM checkins WHERE event_id=?", (event_id,)).fetchone()["c"]
    by_acq = {r["acq_count"]: r["c"] for r in conn.execute(
        "SELECT acq_count, COUNT(*) c FROM marks WHERE event_id=? GROUP BY acq_count", (event_id,))}
    # явка по вариантам показа (среди тех, у кого были знакомые)
    by_variant = {}
    for r in conn.execute(
        """SELECT m.variant, COUNT(*) total,
                  SUM(EXISTS(SELECT 1 FROM checkins c WHERE c.event_id=m.event_id AND c.user_id=m.user_id)) came
           FROM marks m WHERE m.event_id=? AND m.variant IS NOT NULL GROUP BY m.variant""",
        (event_id,),
    ):
        by_variant[r["variant"]] = {"total": r["total"], "came": r["came"] or 0}
    return {"marks": total, "checkins": checked,
            "turnout": round(checked / total, 3) if total else None,
            "by_acq": by_acq, "by_variant": by_variant}


def _csv_safe(v):
    """Строки, начинающиеся с = + - @ (и таб/CR), получают ведущий апостроф —
    иначе Excel исполнит их как формулу (=HYPERLINK и т.п.) при открытии выгрузки."""
    s = str(v) if v is not None else ""
    if s.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + s
    return s


def export_csv(conn):
    """Пары «пользователь × событие» — готовый датасет для проверки H1.
    Ковариаты методики (время события, платность, место, район, «где договорились»)
    едут в конце, чтобы порядок старых колонок не менялся."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["event_id", "event_title", "user_id", "user_name",
                "marked_at", "variant", "acq_count", "num_going_at_mark",
                "checkin_source", "checkin_at", "survey_attended", "arranged_outside",
                "event_starts_at", "is_paid", "place", "arranged_where", "home_area"])
    rows = conn.execute(
        """SELECT m.event_id, e.title, m.user_id, u.name, m.created AS marked_at,
                  m.variant, m.acq_count, m.num_going,
                  c.source AS checkin_source, c.created AS checkin_at,
                  s.attended AS survey_attended, s.arranged AS arranged_outside,
                  e.starts_at AS event_starts_at, e.is_paid, e.place,
                  s.arranged_where, s.home_area
           FROM marks m
           JOIN events e ON e.id = m.event_id
           JOIN users u ON u.id = m.user_id
           LEFT JOIN checkins c ON c.event_id = m.event_id AND c.user_id = m.user_id
           LEFT JOIN surveys s ON s.event_id = m.event_id AND s.user_id = m.user_id
           ORDER BY m.event_id, m.created"""
    ).fetchall()
    for r in rows:
        w.writerow([r["event_id"], _csv_safe(r["title"]), r["user_id"], _csv_safe(r["name"]),
                    r["marked_at"], r["variant"], r["acq_count"], r["num_going"],
                    r["checkin_source"], r["checkin_at"], r["survey_attended"], r["arranged_outside"],
                    r["event_starts_at"], r["is_paid"], _csv_safe(r["place"]),
                    _csv_safe(r["arranged_where"]), _csv_safe(r["home_area"])])
    # BOM — чтобы Excel сразу открывал кириллицу правильно (pandas BOM тоже переваривает)
    return "﻿" + out.getvalue()
