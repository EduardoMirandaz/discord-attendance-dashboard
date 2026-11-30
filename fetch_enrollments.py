"""Download the enrollment spreadsheet (tabs QA, DEV, DA/DS) and save a compact roster.

Uses the browser session cookie in GOOGLE_COOKIE (from .env), so it only runs locally,
on demand (same flow as extract_messages.py / DISCORD_TOKEN).

Output:
  enrollments.xlsx              raw download (not versioned)
  data/enrollments.csv.gz       course, discord, discord_key + the other sheet columns
"""

import os
import re
import sys
from io import BytesIO
from pathlib import Path

import pandas as pd
import requests

from config import ENROLLMENT_SHEET_ID, ENROLLMENT_TABS

RAW_FILE = Path("enrollments.xlsx")
OUTPUT_FILE = Path("data/enrollments.csv.gz")
DISCORD_COLUMN = "discord"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36"


def discord_key(value) -> str:
    """Normalize a Discord handle for matching: lowercase, no '@', no '#1234', no spaces."""
    if pd.isna(value):
        return ""
    text = str(value).strip().casefold().lstrip("@")
    text = re.sub(r"#\d{1,4}$", "", text)
    return re.sub(r"\s+", "", text)


def download() -> bytes:
    cookie = os.getenv("GOOGLE_COOKIE")
    if not cookie:
        raise RuntimeError("GOOGLE_COOKIE não definido. Adicione GOOGLE_COOKIE='...' ao .env.")
    url = f"https://docs.google.com/spreadsheets/d/{ENROLLMENT_SHEET_ID}/export"
    resp = requests.get(url, params={"format": "xlsx", "id": ENROLLMENT_SHEET_ID},
                        headers={"Cookie": cookie, "User-Agent": USER_AGENT}, timeout=60)
    resp.raise_for_status()
    if not resp.content.startswith(b"PK"):  # xlsx is a zip; anything else = login page
        raise RuntimeError("O Google não devolveu um .xlsx (cookie expirado ou sem acesso). "
                           "Copie um cookie novo do navegador para GOOGLE_COOKIE.")
    return resp.content


def find_header_row(raw: pd.DataFrame) -> int:
    for i, row in raw.head(20).iterrows():
        if any(str(v).strip().casefold() == DISCORD_COLUMN for v in row.values):
            return i
    raise ValueError("coluna 'Discord' não encontrada nas 20 primeiras linhas")


def main():
    content = download()
    RAW_FILE.write_bytes(content)
    sheets = pd.read_excel(BytesIO(content), sheet_name=None, header=None, dtype=str)
    by_name = {name.strip().casefold(): name for name in sheets}

    frames = []
    for tab, channel_id in ENROLLMENT_TABS.items():
        real = by_name.get(tab.casefold())
        if real is None:
            print(f"Aviso: aba '{tab}' não encontrada (abas: {list(sheets)})", file=sys.stderr)
            continue
        raw = sheets[real]
        h = find_header_row(raw)
        df = raw.iloc[h + 1:].copy()
        df.columns = [str(c).strip() if pd.notna(c) else f"col_{i}" for i, c in enumerate(raw.iloc[h])]
        df = df.loc[:, ~pd.Index(df.columns).duplicated()]
        dcol = next(c for c in df.columns if c.casefold() == DISCORD_COLUMN)
        df = df.dropna(how="all")
        df.insert(0, "course", tab)
        df.insert(1, "channel_id", channel_id)
        df.insert(2, "discord", df.pop(dcol))
        df.insert(3, "discord_key", df.discord.map(discord_key))
        frames.append(df)
        print(f"{tab}: {len(df)} linhas, {int((df.discord_key != '').sum())} com Discord")

    if not frames:
        raise RuntimeError("Nenhuma aba encontrada.")
    OUTPUT_FILE.parent.mkdir(exist_ok=True)
    pd.concat(frames, ignore_index=True).to_csv(OUTPUT_FILE, index=False, compression="gzip")
    print(f"Salvo em {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
