"""Incrementally download Discord channel messages into a JSON archive.

First run: downloads the history from START_DATE onward.
Later runs: fetches only messages newer than the newest saved message ID,
then merges by message ID without replacing the existing archive.

Set DISCORD_TOKEN in the environment before running this script.
"""

import argparse
import json
import os
import time
from pathlib import Path
from datetime import datetime, timezone

import requests

# ============================================================
# CONFIGURATION
# ============================================================

# Text/log channel where the bot posts voice events.
# Channel de texto/logs onde o bot publica os eventos de voz.
# Este é o canal usado pelo JSON discord_raw_messages_2026.json.
CHANNEL_ID = "100000000000000099"  # info-co-learning-registration / logs

START_DATE = datetime(2026, 1, 1, tzinfo=timezone.utc)
OUTPUT_FILE = Path("discord_raw_messages_2026.json")
MESSAGES_PER_REQUEST = 100
REQUEST_TIMEOUT = 30

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError(
        'DISCORD_TOKEN não definido. Configure-o no terminal com: '
        'export DISCORD_TOKEN="seu_token_novo"'
    )

DISCORD_URL = f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages"
HEADERS = {"Authorization": DISCORD_TOKEN}


def get_message_timestamp(message):
    timestamp = message.get("timestamp")
    if not timestamp:
        return None
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def load_existing_messages():
    if not OUTPUT_FILE.exists():
        return []
    with OUTPUT_FILE.open("r", encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, list):
        raise ValueError(f"O arquivo {OUTPUT_FILE} não contém uma lista JSON.")
    return data


def request_messages(params):
    """GET with Discord rate-limit handling."""
    while True:
        response = requests.get(
            DISCORD_URL, headers=HEADERS, params=params, timeout=REQUEST_TIMEOUT
        )
        if response.status_code == 429:
            payload = response.json()
            retry_after = float(payload.get("retry_after", 1))
            print(f"Rate limit do Discord; aguardando {retry_after:.2f}s...")
            time.sleep(retry_after)
            continue
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, list):
            raise ValueError("Resposta inesperada da API do Discord.")
        return result


def download_full_history(before=None, stop_at=START_DATE):
    """Page backwards (from `before`, or from the newest message) until `stop_at`."""
    downloaded = []
    request_number = 0

    while True:
        params = {"limit": MESSAGES_PER_REQUEST}
        if before:
            params["before"] = before

        request_number += 1
        messages = request_messages(params)
        if not messages:
            break

        downloaded.extend(messages)
        oldest = min(messages, key=lambda m: int(m["id"]))
        oldest_ts = get_message_timestamp(oldest)
        print(f"Backfill request #{request_number}: {len(messages)} messages; total {len(downloaded)}")

        if oldest_ts and oldest_ts < stop_at:
            break

        next_before = oldest.get("id")
        if not next_before or next_before == before:
            break
        before = next_before

    return downloaded


def download_delta(last_saved_id):
    """Download only messages newer than the latest saved Discord message ID."""
    downloaded = []
    after = str(last_saved_id)
    request_number = 0

    while True:
        request_number += 1
        messages = request_messages({"limit": MESSAGES_PER_REQUEST, "after": after})
        if not messages:
            break

        # API ordering can vary; sorting makes cursor advancement deterministic.
        messages.sort(key=lambda m: int(m["id"]))
        downloaded.extend(messages)
        newest_id = str(messages[-1]["id"])
        print(f"Delta request #{request_number}: {len(messages)} messages; total new {len(downloaded)}")

        if newest_id == after:
            break
        after = newest_id

        if len(messages) < MESSAGES_PER_REQUEST:
            break

    return downloaded


def save_merged_messages(existing, incoming, cutoff=START_DATE):
    """Merge by Discord message ID and atomically replace the JSON archive."""
    by_id = {}
    for message in existing + incoming:
        message_id = message.get("id")
        if message_id is not None:
            by_id[str(message_id)] = message

    filtered = []
    for message in by_id.values():
        timestamp = get_message_timestamp(message)
        if timestamp and timestamp >= cutoff:
            filtered.append(message)

    # Discord snowflake IDs are chronological; use timestamp for readable order.
    filtered.sort(key=lambda m: get_message_timestamp(m) or datetime.min.replace(tzinfo=timezone.utc))

    temp_path = OUTPUT_FILE.with_suffix(OUTPUT_FILE.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as file:
        json.dump(filtered, file, indent=4, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    temp_path.replace(OUTPUT_FILE)
    return filtered


def main(since=None, until=None):
    """since: also backfill history older than the archive down to it.
    since + until: fetch only that date range (inclusive), skipping the delta of new messages."""
    existing = load_existing_messages()
    coverage = load_coverage(existing)
    if since and until:
        from datetime import timedelta
        end = until + timedelta(days=1)
        print(f"Buscando somente {since:%d/%m/%Y} a {until:%d/%m/%Y}...")
        incoming = [m for m in download_full_history(before=snowflake_at(end), stop_at=since)
                    if (t := get_message_timestamp(m)) and since <= t < end]
        merged = save_merged_messages(existing, incoming, min([START_DATE, since] + [t for t in map(get_message_timestamp, existing) if t]))
        save_coverage(coverage, (since.date().isoformat(), until.date().isoformat()))
        print(f"Mensagens no período: {len(incoming)} | no arquivo agora: {len(merged)}")
        return

    existing_ids = [int(m["id"]) for m in existing if m.get("id") is not None]
    stamps = [t for t in map(get_message_timestamp, existing) if t]
    # Never drop what is already archived; extend the window back to `since` when asked.
    cutoff = min([START_DATE] + stamps + ([since] if since else []))

    if existing_ids:
        latest_id = max(existing_ids)
        print(f"Arquivo existente: {len(existing)} mensagens.")
        print(f"Executando delta após a mensagem ID {latest_id}...")
        incoming = download_delta(latest_id)
        if since and since < min(stamps):
            print(f"Buscando histórico antigo até {since:%d/%m/%Y}...")
            incoming += download_full_history(before=str(min(existing_ids)), stop_at=since)
    else:
        print("Nenhum histórico existente encontrado; iniciando extração completa...")
        incoming = download_full_history(stop_at=cutoff)

    old_count = len(existing)
    merged = save_merged_messages(existing, incoming, cutoff)
    first = since if since and stamps and since < min(stamps) else (min(stamps) if stamps else cutoff)
    save_coverage(coverage, (first.date().isoformat(), datetime.now(timezone.utc).date().isoformat()))
    new_ids = {str(m["id"]) for m in incoming if m.get("id") is not None}
    old_ids = {str(m["id"]) for m in existing if m.get("id") is not None}
    added_count = len(new_ids - old_ids)

    print("\n" + "=" * 60)
    print("SINCRONIZAÇÃO CONCLUÍDA")
    print("=" * 60)
    print(f"Mensagens recebidas nesta execução: {len(incoming)}")
    print(f"Mensagens novas adicionadas: {added_count}")
    print(f"Mensagens no arquivo antes: {old_count}")
    print(f"Mensagens no arquivo agora: {len(merged)}")
    print(f"Arquivo: {OUTPUT_FILE.resolve()}")


COVERAGE_FILE = Path("data/coverage.json")
DISCORD_EPOCH_MS = 1420070400000


def snowflake_at(moment):
    """Smallest Discord message ID created at `moment` (IDs encode their timestamp)."""
    return str((int(moment.timestamp() * 1000) - DISCORD_EPOCH_MS) << 22)


def load_coverage(existing):
    """Date ranges [from, to] already fetched; derived from the archive the first time."""
    if COVERAGE_FILE.exists():
        return [tuple(r) for r in json.loads(COVERAGE_FILE.read_text(encoding="utf-8"))]
    stamps = [t for t in map(get_message_timestamp, existing) if t]
    return [(min(stamps).date().isoformat(), max(stamps).date().isoformat())] if stamps else []


def save_coverage(ranges, added):
    """Merge `added` (from, to) into the fetched ranges (adjacent days are joined)."""
    from datetime import date, timedelta
    spans = sorted((date.fromisoformat(a), date.fromisoformat(b)) for a, b in list(ranges) + [added])
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    COVERAGE_FILE.parent.mkdir(exist_ok=True)
    COVERAGE_FILE.write_text(json.dumps([[a.isoformat(), b.isoformat()] for a, b in merged], indent=1), encoding="utf-8")
    return merged


def parse_date(value):
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=parse_date, help="Buscar também mensagens desde esta data (AAAA-MM-DD)")
    parser.add_argument("--until", type=parse_date, help="Com --since: buscar só até esta data (AAAA-MM-DD), inclusive")
    args = parser.parse_args()
    main(args.since, args.until)