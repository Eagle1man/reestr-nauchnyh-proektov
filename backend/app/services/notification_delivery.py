# -*- coding: utf-8 -*-
"""M9: доставка уведомлений по SMTP и Telegram.

Жёсткие правила:

* доступы берутся ТОЛЬКО из окружения (SMTP_PASSWORD, TELEGRAM_BOT_TOKEN);
  в таблице канала секретов нет;
* если канал не настроен — возвращаем ``skipped`` и НИЧЕГО не отправляем;
* любое исключение превращается в безопасную строку: пароль, токен и ключ
  вырезаются из текста ошибки до записи в БД и ответа API (SEC-05).

Модуль не бросает исключений наружу: диспетчер должен продолжить работу,
даже если один канал сломан.
"""
from __future__ import annotations

import re
import smtplib
import urllib.parse
import urllib.request
from email.message import EmailMessage

from ..config import env, env_bool

SMTP_TIMEOUT_SECONDS = 15
TELEGRAM_TIMEOUT_SECONDS = 10
MAX_ERROR_LEN = 500

_SECRET_ENV_NAMES = (
    "SMTP_PASSWORD", "TELEGRAM_BOT_TOKEN", "NOTIFICATIONS_ICS_SECRET", "SECRET_KEY",
)
_SECRET_PATTERN = re.compile(
    r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|authorization)"
    r"\s*([=:]\s*)(\S+)"
)


def _secret_values() -> list[str]:
    values = []
    for name in _SECRET_ENV_NAMES:
        value = env(name)
        if value and len(value) >= 4:
            values.append(value)
    return values


def sanitize(value: object) -> str:
    """Убрать из текста секреты и служебные заголовки авторизации."""
    text = str(value or "")
    for secret in _secret_values():
        text = text.replace(secret, "***")
    text = _SECRET_PATTERN.sub(r"\1\2***", text)
    return text[:MAX_ERROR_LEN]


def _config(channel: dict) -> dict:
    config = channel.get("config")
    return config if isinstance(config, dict) else {}


def smtp_settings(channel: dict | None = None) -> dict:
    """Несекретные параметры SMTP: канал дополняет окружение."""
    config = _config(channel or {})
    host = env("SMTP_HOST") or str(config.get("smtp_host") or "")
    port_raw = env("SMTP_PORT") or config.get("smtp_port") or 587
    try:
        port = int(port_raw)
    except (TypeError, ValueError):
        port = 587
    from_address = env("SMTP_FROM") or str(config.get("from_address") or "")
    user = env("SMTP_USER")
    use_tls = env_bool("SMTP_USE_TLS", bool(config.get("use_tls", True)))
    return {
        "host": host.strip(),
        "port": port,
        "from_address": from_address.strip(),
        "user": user,
        "password": env("SMTP_PASSWORD"),
        "use_tls": use_tls,
    }


def telegram_settings(channel: dict | None = None) -> dict:
    config = _config(channel or {})
    chat_id = str(config.get("chat_id") or env("TELEGRAM_CHAT_ID") or "").strip()
    return {
        "token": env("TELEGRAM_BOT_TOKEN"),
        "chat_id": chat_id,
    }


def email_ready(channel: dict | None = None) -> tuple[bool, str]:
    settings = smtp_settings(channel)
    if not settings["host"]:
        return False, "SMTP_HOST не задан"
    if not settings["from_address"]:
        return False, "адрес отправителя не задан"
    if settings["user"] and not settings["password"]:
        return False, "SMTP_USER задан, а SMTP_PASSWORD — нет"
    return True, ""


def telegram_ready(channel: dict | None = None) -> tuple[bool, str]:
    settings = telegram_settings(channel)
    if not settings["token"]:
        return False, "TELEGRAM_BOT_TOKEN не задан"
    if not settings["chat_id"]:
        return False, "chat_id не задан"
    return True, ""


def channel_status(channel: dict) -> dict:
    """Состояние канала без раскрытия секретов — для настроек в интерфейсе."""
    kind = channel.get("kind")
    if kind == "email":
        ready, reason = email_ready(channel)
        settings = smtp_settings(channel)
        return {
            "configured": ready,
            "reason": reason,
            "host": settings["host"],
            "port": settings["port"],
            "from_address": settings["from_address"],
            "auth_configured": bool(settings["user"] and settings["password"]),
        }
    if kind == "telegram":
        ready, reason = telegram_ready(channel)
        settings = telegram_settings(channel)
        return {
            "configured": ready,
            "reason": reason,
            "chat_id_set": bool(settings["chat_id"]),
            "token_set": bool(settings["token"]),
        }
    return {"configured": False, "reason": "неизвестный канал"}


def _send_email(outbox: dict, channel: dict) -> dict:
    ready, reason = email_ready(channel)
    if not ready:
        return {"status": "skipped", "detail": reason}
    recipient = str(outbox.get("recipient_email") or "").strip()
    if not recipient:
        return {"status": "skipped", "detail": "у получателя нет адреса электронной почты"}
    settings = smtp_settings(channel)
    message = EmailMessage()
    message["From"] = settings["from_address"]
    message["To"] = recipient
    message["Subject"] = str(outbox.get("title") or "Напоминание реестра")
    body = str(outbox.get("body") or "")
    message.set_content(
        body + "\n\n--\nРеестр научных проектов. Сообщение сформировано автоматически."
    )
    with smtplib.SMTP(settings["host"], settings["port"],
                      timeout=SMTP_TIMEOUT_SECONDS) as server:
        if settings["use_tls"]:
            server.starttls()
        if settings["user"]:
            server.login(settings["user"], settings["password"] or "")
        server.send_message(message)
    return {"status": "sent", "detail": "SMTP"}


def _send_telegram(outbox: dict, channel: dict) -> dict:
    ready, reason = telegram_ready(channel)
    if not ready:
        return {"status": "skipped", "detail": reason}
    settings = telegram_settings(channel)
    text = f"{outbox.get('title') or 'Напоминание'}\n\n{outbox.get('body') or ''}"
    payload = urllib.parse.urlencode({
        "chat_id": settings["chat_id"],
        "text": text[:4000],
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    url = f"https://api.telegram.org/bot{settings['token']}/sendMessage"
    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=TELEGRAM_TIMEOUT_SECONDS) as response:
        response.read(1024)
    return {"status": "sent", "detail": "Telegram"}


def deliver(outbox: dict, channel: dict) -> dict:
    """Доставить одну строку outbox. Всегда возвращает dict, не бросает."""
    kind = outbox.get("channel_kind") or channel.get("kind")
    try:
        if not channel.get("enabled"):
            return {"status": "skipped", "detail": "канал выключен"}
        if kind == "email":
            return _send_email(outbox, channel)
        if kind == "telegram":
            return _send_telegram(outbox, channel)
        return {"status": "skipped", "detail": f"неизвестный канал: {kind}"}
    except Exception as exc:  # noqa: BLE001 — один канал не должен ронять запуск
        return {"status": "failed",
                "detail": sanitize(f"{type(exc).__name__}: {exc}")}
