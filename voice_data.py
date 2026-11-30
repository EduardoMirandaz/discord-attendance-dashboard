"""Parse the raw Discord archive into voice events and build the compact, versioned dataset.

Shared by app.py (Streamlit) and update_data.py (command line).
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

RAW_MESSAGES_FILE = Path("discord_raw_messages_2026.json")
# Compact, versioned dataset (only voice events of VOICE_CHANNELS). Regenerated
# from the raw JSON when running locally; used alone in the cloud.
DATA_FILE = Path("data/voice_events.csv.gz")
BRAZIL_TZ = timezone(timedelta(hours=-3))
VOICE_CHANNELS = {
    "Dados": "100000000000000002",
    "QA": "100000000000000001",
    "DEV": "100000000000000003",
}
EVENT_RE = re.compile(r"<@!?(\d+)>\s+(joined|left)\s+voice channel\s+<#(\d+)>", re.I)
COLUMNS = ["user_id", "username", "avatar_url", "channel_id", "action", "timestamp", "message_id"]


def parse_ts(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BRAZIL_TZ)
    except (TypeError, ValueError):
        return None


def read_events(file_path):
    """Voice join/leave events from the raw JSON archive or the compact CSV."""
    if str(file_path).endswith(".csv.gz"):
        df = pd.read_csv(file_path, dtype=str, keep_default_na=False)
        df["timestamp"] = pd.to_datetime(df["timestamp"], format="ISO8601").dt.tz_convert(BRAZIL_TZ)
        return df.sort_values("timestamp").reset_index(drop=True)
    with open(file_path, encoding="utf-8") as f:
        messages = json.load(f)
    rows = []
    for message in messages:
        message_ts = parse_ts(message.get("timestamp"))
        for embed in message.get("embeds", []) or []:
            match = EVENT_RE.search(embed.get("description") or "")
            if not match:
                continue
            user_id, action, channel_id = match.groups()
            ts = parse_ts(embed.get("timestamp")) or message_ts
            author = embed.get("author") or {}
            name = (author.get("name") or "").strip()
            if ts and name:
                rows.append({
                    "user_id": str(user_id), "username": name,
                    "avatar_url": author.get("icon_url") or author.get("proxy_icon_url") or "",
                    "channel_id": str(channel_id), "action": action.lower(),
                    "timestamp": ts, "message_id": str(message.get("id", "")),
                })
    if not rows:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.DataFrame(rows).drop_duplicates(
        subset=["user_id", "channel_id", "action", "timestamp", "message_id"]
    )
    df["avatar_url"] = df["avatar_url"].fillna("")
    return df.sort_values("timestamp").reset_index(drop=True)


def write_compact(events, path=DATA_FILE):
    """Save only the voice events of VOICE_CHANNELS as a small gzip CSV (commit it to update the cloud app)."""
    path.parent.mkdir(exist_ok=True)
    compact = events[events.channel_id.isin(VOICE_CHANNELS.values())].copy()
    compact["timestamp"] = compact.timestamp.map(lambda t: t.isoformat())
    compact.to_csv(path, index=False, compression="gzip")
    return compact
