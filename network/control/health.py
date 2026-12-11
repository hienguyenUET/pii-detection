"""Lịch sử health của các service (docs/design/2026-12-11-service-health.md).

Bên giám sát (stack.py trên máy dev, control/docker.py trong Docker) là bên DUY NHẤT ghi file này; Admin UI chỉ đọc
(mode=ro). File chỉ có tên service cố định, trạng thái up / down / disabled, số và tên tài khoản admin đã yêu cầu
restart: không có nội dung request, không có IP.

- Bảng spans: một dòng là một đoạn thời gian liền nhau cùng trạng thái [start, until). Mẫu mới cùng trạng thái chỉ
  kéo dài until, nên 90 ngày lấy mẫu 30 giây / lần vẫn chỉ có vài dòng khi service ổn định. Một mẫu phủ `step` giây
  kể từ lúc lấy; mẫu kế tiếp tới muộn hơn GAP × step thì phần giữa là "không có dữ liệu" (bên giám sát đang tắt),
  không tính là down.
- Bảng events: các lần restart (requested / ok / failed, ai yêu cầu).
- Giữ KEEP_DAYS ngày, phần cũ hơn tự xoá.

Biến môi trường: CONTROL_HEALTH_DB (mặc định network/logs/health/health.db), CONTROL_HEALTH_STEP (30 giây).
"""
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # network/
HEALTH_DB = Path(os.environ.get("CONTROL_HEALTH_DB") or ROOT / "logs" / "health" / "health.db")
SERVICES = ("proxy", "inspector", "ner", "ocr", "vlm")  # panel trên Admin UI
STATUSES = ("up", "down", "disabled")
TARGETS = ("proxy", "inspector", "ner", "vision")  # đơn vị restart; OCR và VLM chạy chung process vision
TARGET_OF = {"proxy": "proxy", "inspector": "inspector", "ner": "ner", "ocr": "vision", "vlm": "vision"}
ACTIONS = ("restart",)
RESULTS = ("requested", "ok", "failed")
ACTOR = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
try:
    STEP = max(1.0, float(os.environ.get("CONTROL_HEALTH_STEP", "30")))
except ValueError:
    STEP = 30.0
GAP = 2.5  # hai mẫu cách nhau quá GAP × step: phần giữa là "không có dữ liệu"
KEEP_DAYS = 90
KEEP = KEEP_DAYS * 86400
PRUNE_EVERY = 3600.0
CELLS = 90
MAX_INCIDENTS = 50
MAX_EVENTS = 200
VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
    id INTEGER PRIMARY KEY,
    service TEXT NOT NULL,
    status TEXT NOT NULL,
    start REAL NOT NULL,
    until REAL NOT NULL,
    step REAL NOT NULL,
    samples INTEGER NOT NULL DEFAULT 1,
    latency_sum INTEGER NOT NULL DEFAULT 0,
    latency_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS spans_service_until ON spans(service, until);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    service TEXT NOT NULL,
    action TEXT NOT NULL,
    result TEXT NOT NULL,
    actor TEXT
);
CREATE INDEX IF NOT EXISTS events_at ON events(at);
"""


class NoHealth(Exception):
    """Chưa có health.db: bên giám sát chưa chạy lần nào."""


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class HealthLog:
    """Bên ghi (một process). Lỗi ghi chỉ in cảnh báo: đây là số liệu vận hành, không làm dừng bên giám sát."""

    def __init__(self, path: Path = HEALTH_DB, step: float = STEP, clock=time.time):
        self.path, self.step, self.clock = Path(path), step, clock
        self._lock = threading.Lock()
        self._con = None
        self._pruned = 0.0

    def connect(self) -> sqlite3.Connection:
        if self._con is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
            con.execute("PRAGMA journal_mode=WAL")  # Admin UI đọc trong lúc ghi
            con.executescript(SCHEMA)
            con.execute(f"PRAGMA user_version = {VERSION}")
            con.commit()
            self._con = con
        return self._con

    def close(self) -> None:
        with self._lock:
            if self._con is not None:
                self._con.close()
                self._con = None

    def record(self, samples, at: float | None = None) -> None:
        """samples: [(service, status, latency_ms | None)]. Service / trạng thái lạ bị bỏ qua."""
        at = self.clock() if at is None else at
        with self._lock:
            try:
                con = self.connect()
                with con:
                    for service, status, latency in samples:
                        if service in SERVICES and status in STATUSES:
                            self._add(con, service, status, latency, at)
                    if at - self._pruned >= PRUNE_EVERY:
                        con.execute("DELETE FROM spans WHERE until < ?", (at - KEEP,))
                        con.execute("DELETE FROM events WHERE at < ?", (at - KEEP,))
                        self._pruned = at
            except (sqlite3.Error, OSError) as error:
                print(f"[health] không ghi được {self.path.name}: {type(error).__name__}", flush=True)

    def _add(self, con, service: str, status: str, latency, at: float) -> None:
        latency = latency if isinstance(latency, int) and not isinstance(latency, bool) and latency >= 0 else None
        lat_sum, lat_count = (latency, 1) if latency is not None else (0, 0)
        last = con.execute("SELECT id, status, until, step FROM spans WHERE service = ? ORDER BY until DESC LIMIT 1",
                           (service,)).fetchone()
        # Liền với đoạn trước: mẫu này tới trước khi đoạn trước hết hạn + (GAP - 1) × step.
        if last is not None and last[2] - last[3] <= at <= last[2] + (GAP - 1) * last[3]:
            if last[1] == status:
                con.execute("UPDATE spans SET until = ?, step = ?, samples = samples + 1, "
                            "latency_sum = latency_sum + ?, latency_count = latency_count + ? WHERE id = ?",
                            (at + self.step, self.step, lat_sum, lat_count, last[0]))
                return
            con.execute("UPDATE spans SET until = ? WHERE id = ?", (at, last[0]))
        con.execute("INSERT INTO spans (service, status, start, until, step, samples, latency_sum, latency_count) "
                    "VALUES (?, ?, ?, ?, ?, 1, ?, ?)", (service, status, at, at + self.step, self.step, lat_sum,
                                                         lat_count))

    def event(self, service: str, result: str, actor: str | None = None, action: str = "restart",
              at: float | None = None) -> None:
        if service not in TARGETS or action not in ACTIONS or result not in RESULTS:
            return
        actor = actor if isinstance(actor, str) and ACTOR.fullmatch(actor) else None
        with self._lock:
            try:
                con = self.connect()
                with con:
                    con.execute("INSERT INTO events (at, service, action, result, actor) VALUES (?, ?, ?, ?, ?)",
                                (self.clock() if at is None else at, service, action, result, actor))
            except (sqlite3.Error, OSError) as error:
                print(f"[health] không ghi được sự kiện: {type(error).__name__}", flush=True)


class Sampler:
    """Thread lấy mẫu mỗi step giây: probe() -> [(service, status, latency_ms)]. trigger() lấy mẫu ngay (sau
    restart). Probe lỗi thì bỏ lần đó (không ghi down: không biết trạng thái thật)."""

    def __init__(self, log: HealthLog, probe, step: float | None = None):
        self.log, self.probe = log, probe
        self.step = step or log.step
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread = None

    def start(self) -> "Sampler":
        self._thread = threading.Thread(target=self._run, name="health-sampler", daemon=True)
        self._thread.start()
        return self

    def trigger(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(10)

    def sample(self) -> None:
        try:
            samples = self.probe()
        except Exception as error:
            print(f"[health] lấy mẫu lỗi: {type(error).__name__}", flush=True)
            return
        self.log.record(samples)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.sample()
            self._wake.wait(self.step)
            self._wake.clear()


# --- đọc (Admin UI) ------------------------------------------------------------------------------------------------
def reader(path: Path = HEALTH_DB) -> sqlite3.Connection:
    """Kết nối CHỈ ĐỌC. Thư mục chứa DB vẫn phải ghi được (SQLite WAL cần file -shm)."""
    path = Path(path)
    if not path.is_file():
        raise NoHealth(str(path))
    con = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=5)
    try:
        con.execute("PRAGMA query_only = ON")
    except BaseException:
        con.close()
        raise
    return con


def _service_summary(rows, start: float, end: float, now: float, cells: int) -> dict:
    width = (end - start) / cells
    stop = min(end, now)
    grid = [{"up": 0.0, "down": 0.0, "disabled": 0.0} for _ in range(cells)]
    totals = {"up": 0.0, "down": 0.0, "disabled": 0.0}
    incidents, lat_sum, lat_count, last = [], 0, 0, None
    for status, s_start, s_until, step, lat_s, lat_c in rows:
        last = (status, s_start, s_until, step)
        lat_sum, lat_count = lat_sum + lat_s, lat_count + lat_c
        a, b = max(s_start, start), min(s_until, stop)
        if b > a:
            totals[status] += b - a
            first = int((a - start) // width)
            for i in range(max(0, first), min(cells, int((b - start) // width) + 1)):
                c0 = start + i * width
                part = min(b, c0 + width) - max(a, c0)
                if part > 0:
                    grid[i][status] += part
        if status == "down" and s_until > start and s_start < stop:
            ongoing = s_until >= now - (GAP - 1) * step
            begin, finish = max(s_start, start), None if ongoing else min(s_until, end)
            if incidents and incidents[-1]["_until"] is not None and s_start - incidents[-1]["_until"] <= GAP * step:
                incidents[-1].update(_until=finish)  # hai đoạn down sát nhau: một sự cố
            else:
                incidents.append({"_start": begin, "_until": finish})
    covered = []
    for i, cell in enumerate(grid):
        c0 = start + i * width
        span = max(0.0, min(c0 + width, stop) - c0)
        known = cell["up"] + cell["down"] + cell["disabled"]
        covered.append({"up": round(cell["up"]), "down": round(cell["down"]), "disabled": round(cell["disabled"]),
                        "none": round(max(0.0, span - known)), "future": span <= 0})
    current = "unknown"
    if last is not None and last[2] >= now - (GAP - 1) * last[3]:
        current = last[0]
    known = totals["up"] + totals["down"]
    elapsed = max(0.0, stop - start)
    out_incidents = []
    for item in reversed(incidents[-MAX_INCIDENTS:]):
        finish = item["_until"]
        out_incidents.append({"start": iso(item["_start"]), "end": iso(finish),
                              "seconds": round((finish if finish is not None else now) - item["_start"])})
    return {
        "current": current,
        "uptime": round(100 * totals["up"] / known, 3) if known else None,
        "up_seconds": round(totals["up"]), "down_seconds": round(totals["down"]),
        "disabled_seconds": round(totals["disabled"]),
        "none_seconds": round(max(0.0, elapsed - sum(totals.values()))),
        "incident_count": len(incidents), "incidents": out_incidents,
        "latency_ms": round(lat_sum / lat_count) if lat_count else None,
        "cells": covered,
    }


def summary(start: float, end: float, path: Path = HEALTH_DB, now: float | None = None, cells: int = CELLS) -> dict:
    """Số liệu của mọi service trong [start, end): các ô của thanh uptime, % uptime (chỉ tính thời gian có dữ liệu),
    tổng thời gian down / không có dữ liệu, sự cố (mới trước), restart."""
    now = time.time() if now is None else now
    if not end > start:
        raise ValueError("from phải trước to")
    con = reader(path)
    try:
        services = {}
        for service in SERVICES:
            rows = con.execute("SELECT status, start, until, step, latency_sum, latency_count FROM spans "
                               "WHERE service = ? AND until > ? AND start < ? ORDER BY start",
                               (service, start, end)).fetchall()
            services[service] = _service_summary(rows, start, end, now, cells)
        events = [{"at": iso(at), "service": service, "action": action, "result": result, "actor": actor}
                  for at, service, action, result, actor in con.execute(
                      "SELECT at, service, action, result, actor FROM events WHERE at >= ? AND at < ? "
                      "ORDER BY at DESC LIMIT ?", (start, end, MAX_EVENTS))]
    finally:
        con.close()
    return {"window": {"start": iso(start), "end": iso(end), "cells": cells, "cell_seconds": (end - start) / cells},
            "services": services, "events": events}
