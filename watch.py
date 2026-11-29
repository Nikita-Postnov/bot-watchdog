#!/usr/bin/env python3
"""Внешний сторож для бота. Запускается GitHub Actions каждые 10 минут.

Стучится на сервер (/api/health/watch через публичный адрес). Если сервер не
отвечает или что-то красное — пишет владельцу в Telegram и VK НАПРЯМУЮ через
их API (серверы GitHub за границей, Telegram доступен). Поэтому тревога дойдёт,
даже если сам сервер мёртв.

Без спама: тревога только при смене состояния (или напоминание раз в 6 ч, пока
не починено), и только если плохо 2 проверки подряд — разовые сбои сети не будят.
Все адреса и токены — в Secrets репозитория, в код и логи не попадают.
"""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

E = os.environ.get
WATCH_URL = E("WATCH_URL", "")
TG_TOKEN, TG_CHAT = E("TG_TOKEN", ""), E("TG_CHAT", "")
VK_TOKEN, VK_PEER = E("VK_TOKEN", ""), E("VK_PEER", "")
STATE = E("STATE_FILE", "state/state.json")
TG_API = E("TG_API", "https://api.telegram.org")
VK_API = E("VK_API", "https://api.vk.com/method")
REMIND_EVERY = int(E("REMIND_EVERY", str(6 * 3600)))
CONFIRM_RUNS = int(E("CONFIRM_RUNS", "2"))
RETRY_GAP = float(E("RETRY_GAP", "20"))


def http(url, data=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "bot-watchdog/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def configured_channels():
    return [name for name, enabled in (
        ("TG", bool(TG_TOKEN and TG_CHAT)),
        ("VK", bool(VK_TOKEN and VK_PEER)),
    ) if enabled]


def notify(text, channels=None):
    sent = []
    requested = configured_channels() if channels is None else channels
    for channel in requested:
        try:
            if channel == "TG" and TG_TOKEN and TG_CHAT:
                status, body = http(f"{TG_API}/bot{TG_TOKEN}/sendMessage", urllib.parse.urlencode(
                    {"chat_id": TG_CHAT, "text": text, "disable_web_page_preview": "true"}).encode())
                ok = status == 200 and json.loads(body).get("ok") is True
            elif channel == "VK" and VK_TOKEN and VK_PEER:
                status, body = http(f"{VK_API}/messages.send", urllib.parse.urlencode(
                    {"peer_id": VK_PEER, "message": text, "random_id": random.randint(1, 2**31 - 1),
                     "access_token": VK_TOKEN, "v": "5.199"}).encode())
                result = json.loads(body)
                ok = status == 200 and "error" not in result and type(result.get("response")) is int and result["response"] > 0
            else:
                ok = False
            if ok:
                sent.append(channel)
            else:
                print(channel + ": API не подтвердил отправку")
        except Exception as e:
            print(channel + ": не отправлено:", type(e).__name__)
    print("уведомление ->", ", ".join(sent) or "НИКУДА")
    return sent


def update_incident(st, status, reasons, now, channels, send):
    """Track confirmation separately for each channel and retry failed sends."""
    # Existing caches lack delivery receipts. Preserve their reported incident
    # for recovery, but allow a fresh confirmed alert on the next bad run.
    if "channels" not in st:
        st["channels"] = {
            c: {"alerted": True, "since": st.get("since") or now}
            for c in channels if st.get("alerted")
        }
    records = st["channels"]
    st["bad_runs"] = 0 if status == "ok" else st.get("bad_runs", 0) + 1
    if status == "ok":
        st["since"] = None
        for c in channels:
            record = records.get(c, {})
            if record.get("alerted"):
                mins = max(0, (now - (record.get("since") or now)) // 60)
                message = f"✅ Бот восстановился (с первого наблюдения сбоя ~{mins} мин)."
                if c in send(message, [c]):
                    records.pop(c, None)
    else:
        if not st.get("since"):
            st["since"] = now
        if st["bad_runs"] >= CONFIRM_RUNS:
            key = status if status != "fail" else "fail:" + "|".join(sorted(reasons))
            for c in channels:
                record = records.get(c, {})
                changed = key != record.get("last_key")
                stale = now - record.get("last_alert", 0) >= REMIND_EVERY
                if not record.get("alerted") or changed or stale:
                    head = "🚨 Сервер бота недоступен" if status == "down" else "🚨 Проблема с ботом"
                    if record.get("alerted") and not changed:
                        head += " — всё ещё не починено"
                    message = head + ":\n• " + "\n• ".join(reasons[:8]) + "\n\n(внешний сторож GitHub; интервалы могут отличаться от расписания)"
                    if c in send(message, [c]):
                        records[c] = {"alerted": True, "last_alert": now, "last_key": key,
                                      "since": record.get("since") or st["since"]}
    # Legacy keys are no longer authoritative.
    for name in ("alerted", "last_key", "last_alert"):
        st.pop(name, None)
    return st


def probe():
    """(status, reasons): ok | fail | down. Две попытки — Funnel иногда моргает."""
    last = ""
    for attempt in range(2):
        try:
            st, body = http(WATCH_URL, timeout=30)
            d = json.loads(body)
            if d.get("ok"):
                return "ok", []
            return "fail", [str(x) for x in d.get("fails", [])] or ["сервер сообщил о проблеме"]
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}" + (" — неверный ключ или dashboard без эндпоинта" if e.code == 404 else "")
        except Exception as e:
            last = type(e).__name__ + (f": {e.reason}" if hasattr(e, "reason") else "")
        if attempt == 0:
            time.sleep(RETRY_GAP)
    return "down", [f"сервер не отвечает ({last})"]


def main():
    if not WATCH_URL:
        print("нет секрета WATCH_URL")
        return 1
    try:
        st = json.load(open(STATE, encoding="utf-8"))
    except Exception:
        st = {}
    now = int(time.time())

    channels = configured_channels()
    test_failed = False
    if E("TEST_ALERT") == "1":
        sent = notify("🧪 Тест внешнего сторожа: если ты это читаешь — тревоги дойдут, даже если сервер умрёт.")
        test_failed = set(sent) != {"TG", "VK"}

    status, reasons = probe()
    update_incident(st, status, reasons, now, channels, notify)
    print(f"статус: {status}, подряд плохих: {st['bad_runs']}")
    os.makedirs(os.path.dirname(STATE) or ".", exist_ok=True)
    json.dump(st, open(STATE, "w", encoding="utf-8"))
    return 1 if test_failed or not channels else 0


if __name__ == "__main__":
    sys.exit(main())
