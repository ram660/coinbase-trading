"""Reads trade alerts from a Telegram channel into data/telegram/alerts.jsonl. Read-only: nothing here trades.

A bot can only read a channel whose admin added it, so for someone else's channel this logs in as Ram's own
Telegram account (Telethon, MTProto) and reads the channel he is a member of. One-time login on his own computer:

    pip install telethon
    set TG_API_ID / TG_API_HASH      (from https://my.telegram.org -> API development tools)
    cbagent tg login                 (asks for phone and the code Telegram sends; saves data/telegram/session)
    cbagent tg pull --channel <@name or t.me link or id> --limit 50

Alert text is untrusted data (CLAUDE.md rule 5): it is stored and parsed into fields, never followed.
The session file grants full access to the Telegram account: it lives in git-ignored data/, never in the repo.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

_NUM = r"\$?\s*([0-9]+(?:[.,][0-9]+)?)"
_SIDE = re.compile(r"\b(buy|long|sell|short)\b", re.I)
_PAIR = re.compile(r"(?:#|\$)?\b([A-Z0-9]{2,10})\s*[/\-]?\s*(USDT|USDC|USD|PERP)\b")
_TAG = re.compile(r"[#$]([A-Za-z][A-Za-z0-9]{1,9})\b")
_CAPS = re.compile(r"\b([A-Z][A-Z0-9]{1,9})\b")
_NOT_COINS = {"TP", "SL", "TP1", "TP2", "TP3", "TP4", "LONG", "SHORT", "BUY", "SELL", "USD", "USDT", "USDC", "ENTRY",
              "STOP", "TARGET", "NOW", "ALERT", "SIGNAL", "SPOT", "PERP", "CMP", "NEW", "UPDATE", "CLOSE", "RISK"}
_ENTRY = re.compile(r"\b(?:entry|entries|buy(?:\s+zone)?|enter|price)\b\s*(?:zone|price)?\s*[:@\-=]?\s*" + _NUM
                    + r"(?:\s*(?:-|to|–)\s*" + _NUM + r")?", re.I)
_AT = re.compile(r"\b(?:long|short|buy|sell)\s*@\s*" + _NUM + r"(?:\s*(?:-|to|–)\s*" + _NUM + r")?", re.I)
_TARGETS_LIST = re.compile(r"\btargets?\s*[:\-]?\s*([0-9.,\s]+[0-9])", re.I)
_STOP = re.compile(r"\b(?:sl|stop(?:\s*loss)?|stoploss)\b\s*[:@\-=]?\s*" + _NUM, re.I)
_TARGET = re.compile(r"\b(?:tp\s*\d*|target\s*\d*|take\s*profit\s*\d*)\b\s*[:@\-=]?\s*" + _NUM, re.I)
_LEVERAGE = re.compile(r"\b(\d{1,3})\s*x\b|\bx\s*(\d{1,3})\b|\bleverage\s*[:\-]?\s*(\d{1,3})", re.I)


def _f(value: str | None) -> float | None:
    return float(value.replace(",", ".")) if value else None


def parse_alert(text: str) -> dict | None:
    """Best-effort fields from one alert; None when it doesn't look like a trade call. Tune once real samples exist."""
    if not text:
        return None
    side_m = _SIDE.search(text)
    pair_m = _PAIR.search(text.upper())
    coin = pair_m.group(1) if pair_m else None
    if coin is None:
        tag = _TAG.search(text)
        coin = tag.group(1).upper() if tag else None
    if coin is None:  # a bare ticker such as "BTC buy"
        coin = next((w for w in _CAPS.findall(text) if w not in _NOT_COINS), None)
    if coin is None or side_m is None:
        return None
    side = "BUY" if side_m.group(1).lower() in ("buy", "long") else "SELL"
    entry_m = _ENTRY.search(text) or _AT.search(text)
    entry_lo, entry_hi = (_f(entry_m.group(1)), _f(entry_m.group(2))) if entry_m else (None, None)
    stop_m = _STOP.search(text)
    lev_m = _LEVERAGE.search(text)
    return {
        "coin": coin,
        "side": side,
        "entry": entry_lo if entry_hi is None else round((entry_lo + entry_hi) / 2, 10),
        "entry_range": [entry_lo, entry_hi] if entry_hi is not None else None,
        "stop": _f(stop_m.group(1)) if stop_m else None,
        "targets": _targets(text),
        "leverage": int(next(g for g in lev_m.groups() if g)) if lev_m else None,
    }


def _targets(text: str) -> list[float]:
    found = [_f(m.group(1)) for m in _TARGET.finditer(text)]
    listed = _TARGETS_LIST.search(text)  # "targets 0.0405, 0.0397, 0.038"
    if listed:
        many = [_f(x) for x in re.split(r"[,\s]+", listed.group(1).strip()) if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", x)]
        if len(many) > len(found):
            return many
    return found


class AlertStore:
    """Append-only JSONL of raw messages plus parsed fields, deduped by (channel, message id)."""

    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir) / "telegram"
        self.path = self.dir / "alerts.jsonl"

    def load(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def last_id(self, channel: str) -> int:
        return max((r["id"] for r in self.load() if r["channel"] == channel), default=0)

    def add(self, channel: str, messages: list[dict]) -> list[dict]:
        seen = {(r["channel"], r["id"]) for r in self.load()}
        new = []
        for m in sorted(messages, key=lambda m: m["id"]):
            if (channel, m["id"]) in seen or not m.get("text"):
                continue
            new.append({"channel": channel, "id": m["id"], "date": m["date"], "text": m["text"],
                        "parsed": parse_alert(m["text"]),
                        "pulled_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        if new:
            self.dir.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                for r in new:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return new


def _credentials(env: dict) -> tuple[int, str]:
    api_id = os.environ.get("TG_API_ID") or env.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH") or env.get("TG_API_HASH")
    if not api_id or not api_hash:
        raise SystemExit("Set TG_API_ID and TG_API_HASH (from my.telegram.org) in the environment or config/.env")
    return int(api_id), api_hash


def _client(data_dir: Path, env: dict):
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except ImportError as exc:  # optional dependency
        raise SystemExit("Telegram reading needs Telethon: pip install telethon") from exc
    api_id, api_hash = _credentials(env)
    session_str = os.environ.get("TG_SESSION") or env.get("TG_SESSION")
    if session_str:  # for CI: a StringSession kept as a secret
        return TelegramClient(StringSession(session_str), api_id, api_hash)
    session_dir = Path(data_dir) / "telegram"
    session_dir.mkdir(parents=True, exist_ok=True)
    return TelegramClient(str(session_dir / "session"), api_id, api_hash)


def _channel_ref(channel: str):
    channel = channel.strip()
    channel = re.sub(r"^(?:https?://)?t\.me/", "", channel).lstrip("@")
    return int(channel) if re.fullmatch(r"-?\d+", channel) else channel


def login(data_dir: Path, env: dict) -> None:
    client = _client(data_dir, env)
    with client:  # .start() runs inside the context and prompts for phone and code on first use
        me = client.loop.run_until_complete(client.get_me())
        print(f"Logged in as {me.first_name}. Session saved under {Path(data_dir) / 'telegram'} (keep it private).")


def list_channels(data_dir: Path, env: dict) -> list[tuple[str, str]]:
    client = _client(data_dir, env)

    async def go():
        out = []
        async for d in client.iter_dialogs():
            if d.is_channel:
                out.append((str(d.id), d.name))
        return out

    with client:
        return client.loop.run_until_complete(go())


def fetch_messages(data_dir: Path, env: dict, channel: str, limit: int, min_id: int = 0) -> list[dict]:
    client = _client(data_dir, env)

    async def go():
        entity = await client.get_entity(_channel_ref(channel))
        out = []
        async for msg in client.iter_messages(entity, limit=limit, min_id=min_id):
            out.append({"id": msg.id, "date": msg.date.isoformat() if msg.date else None, "text": msg.message or ""})
        return out

    with client:
        return client.loop.run_until_complete(go())


# --- Bot route: works once the channel or group admin adds Ram's bot (as admin, so it sees every post). ---

def _bot_token(env: dict) -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in the environment or config/.env")
    return token


def bot_get_updates(token: str, offset: int = 0, timeout: int = 0) -> list[dict]:
    import urllib.parse
    import urllib.request

    query = urllib.parse.urlencode({"offset": offset, "timeout": timeout,
                                    "allowed_updates": json.dumps(["channel_post", "message"])})
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates?{query}", timeout=timeout + 20) as r:
        body = json.load(r)
    if not body.get("ok"):
        raise SystemExit(f"Telegram getUpdates failed: {body.get('description')}")
    return body["result"]


def updates_to_messages(updates: list[dict]) -> list[dict]:
    """Flatten bot updates to {chat_id, chat_title, id, date, text}. Captions count as text (image alerts)."""
    out = []
    for u in updates:
        m = u.get("channel_post") or u.get("message")
        if not m:
            continue
        chat = m.get("chat", {})
        out.append({"chat_id": str(chat.get("id")), "chat_title": chat.get("title") or chat.get("username") or "",
                    "id": m["message_id"],
                    "date": datetime.fromtimestamp(m.get("date", 0), timezone.utc).isoformat(timespec="seconds"),
                    "text": m.get("text") or m.get("caption") or ""})
    return out


def bot_pull(data_dir: Path, env: dict, chat_id: str | None, get_updates=bot_get_updates) -> tuple[list[dict], dict]:
    """Saves new posts from chat_id (all chats when None); returns (new rows, {chat_id: title} seen).

    getUpdates only keeps about 24 hours, so this needs to run at least daily. The offset is stored so each
    update is consumed once.
    """
    store = AlertStore(data_dir)
    offset_path = store.dir / "bot_offset.json"
    offset = json.loads(offset_path.read_text())["offset"] if offset_path.exists() else 0
    updates = get_updates(_bot_token(env), offset)
    msgs = updates_to_messages(updates)
    seen = {m["chat_id"]: m["chat_title"] for m in msgs}
    new = []
    for cid in seen:
        if chat_id is None or cid == str(chat_id):
            new += store.add(cid, [m for m in msgs if m["chat_id"] == cid])
    if updates:
        store.dir.mkdir(parents=True, exist_ok=True)
        offset_path.write_text(json.dumps({"offset": updates[-1]["update_id"] + 1}))
    return new, seen
