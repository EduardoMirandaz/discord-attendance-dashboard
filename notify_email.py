"""Formatted "data ready" e-mail for whoever requested a data update (sent manually by the admin).

update_data.py --notify EMAIL saves it in outbox/:
  .html  open in the browser, select all, copy and paste into a new e-mail (keeps the formatting)
  .eml   or open it in a desktop mail client (Thunderbird/Outlook) and send
"""
import html
import os
import shutil
import subprocess
from datetime import date
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from urllib.parse import urlencode

import pandas as pd

from voice_data import VOICE_CHANNELS

OUTBOX = Path("outbox")
CHANNEL_LABELS = {cid: label for label, cid in VOICE_CHANNELS.items()}


def summarize(events, start: date, end: date):
    """Numbers for the e-mail preview: voice activity between start and end (inclusive)."""
    period = events[events.timestamp.dt.date.between(start, end) & events.channel_id.isin(CHANNEL_LABELS)]
    joins = period[period.action == "joined"]
    by_course = (joins.groupby("channel_id").agg(entradas=("user_id", "size"), pessoas=("user_id", "nunique"))
                 .rename(index=CHANNEL_LABELS).sort_values("entradas", ascending=False))
    busiest = joins.timestamp.dt.date.value_counts()
    return {
        "start": start, "end": end,
        "entries": len(joins), "people": joins.user_id.nunique(),
        "days": joins.timestamp.dt.date.nunique(),
        "busiest": (busiest.index[0], int(busiest.iloc[0])) if len(busiest) else None,
        "by_course": by_course,
        "data_until": events.timestamp.max() if len(events) else None,
    }


def app_link(start: date, end: date):
    base = (os.getenv("APP_URL") or "http://localhost:8501").rstrip("/")
    return f"{base}/?{urlencode({'de': start.isoformat(), 'ate': end.isoformat()})}"


def build_message(to, name, s):
    period = f"{s['start']:%d/%m/%Y} a {s['end']:%d/%m/%Y}"
    link = app_link(s["start"], s["end"])
    hello = f"Olá, {name.split()[0]}!" if name else "Olá!"
    busiest = f"{s['busiest'][0]:%d/%m/%Y} ({s['busiest'][1]} entradas)" if s["busiest"] else "—"
    until = f"{s['data_until']:%d/%m/%Y %H:%M}" if s["data_until"] is not None else "—"
    preheader = (f"Dados de {period} disponíveis: {s['entries']} entradas de {s['people']} pessoas."
                 if s["entries"] else f"Dados de {period} processados.")

    text = "\n".join([
        hello, "",
        f"A atualização que você pediu foi concluída. Os dados de presença de {period} já estão no painel.", "",
        f"- Entradas em canais de voz: {s['entries']}",
        f"- Pessoas diferentes: {s['people']}",
        f"- Dias com atividade: {s['days']}",
        f"- Dia mais movimentado: {busiest}",
        *[f"- {c}: {r.entradas} entradas, {r.pessoas} pessoas" for c, r in s["by_course"].iterrows()],
        f"- Dados disponíveis até: {until}", "",
        f"Conferir no painel: {link}",
    ])

    def tile(label, value):
        return (f'<td style="padding:12px 14px;background:#f4f6fb;border-radius:10px;text-align:center;width:33%">'
                f'<div style="font-size:22px;font-weight:700;color:#1f2a44">{value}</div>'
                f'<div style="font-size:12px;color:#5b6478;margin-top:2px">{label}</div></td>')

    rows = "".join(
        f'<tr><td style="padding:8px 10px;border-top:1px solid #e6e9f0">{html.escape(str(c))}</td>'
        f'<td style="padding:8px 10px;border-top:1px solid #e6e9f0;text-align:right">{r.entradas}</td>'
        f'<td style="padding:8px 10px;border-top:1px solid #e6e9f0;text-align:right">{r.pessoas}</td></tr>'
        for c, r in s["by_course"].iterrows())
    table = (f'<table role="presentation" width="100%" cellspacing="0" style="border-collapse:collapse;font-size:14px;margin:18px 0 6px">'
             f'<tr style="color:#5b6478;font-size:12px;text-transform:uppercase"><td style="padding:6px 10px">Curso</td>'
             f'<td style="padding:6px 10px;text-align:right">Entradas</td><td style="padding:6px 10px;text-align:right">Pessoas</td></tr>'
             f'{rows}</table>') if rows else \
        '<p style="color:#5b6478;font-size:14px">Não houve atividade nos canais de voz neste período.</p>'

    body = f"""<!doctype html><html><body style="margin:0;background:#eef1f7;font-family:Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1f2a44">
<span style="display:none;max-height:0;overflow:hidden">{html.escape(preheader)}</span>
<table role="presentation" width="100%" cellspacing="0"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="100%" cellspacing="0" style="max-width:560px;background:#fff;border-radius:16px;overflow:hidden">
<tr><td style="background:#4263eb;color:#fff;padding:22px 26px">
  <div style="font-size:13px;opacity:.85">🎙️ Presença nos canais de voz</div>
  <div style="font-size:21px;font-weight:700;margin-top:4px">Seus dados estão prontos ✅</div></td></tr>
<tr><td style="padding:24px 26px">
  <p style="margin:0 0 10px;font-size:15px">{html.escape(hello)}</p>
  <p style="margin:0 0 18px;font-size:15px;line-height:1.5">A atualização que você pediu foi concluída. Os dados de presença de
    <b>{period}</b> já estão no painel.</p>
  <table role="presentation" width="100%" cellspacing="6"><tr>
    {tile("entradas", s["entries"])}{tile("pessoas", s["people"])}{tile("dias com atividade", s["days"])}</tr></table>
  {table}
  <p style="margin:6px 0 0;font-size:13px;color:#5b6478">Dia mais movimentado: {busiest} · Dados até {until}</p>
  <p style="text-align:center;margin:26px 0 8px"><a href="{link}" style="background:#4263eb;color:#fff;text-decoration:none;
    padding:13px 26px;border-radius:10px;font-weight:600;font-size:15px;display:inline-block">Conferir no painel →</a></p>
  <p style="text-align:center;margin:0;font-size:12px;color:#8a93a6">O link já abre o painel filtrado em {period}.</p>
</td></tr></table>
<p style="font-size:11px;color:#8a93a6;margin:14px 0 0">Você recebeu este e-mail porque pediu esta atualização no painel.</p>
</td></tr></table></body></html>"""

    msg = EmailMessage()
    msg["Subject"] = f"✅ Dados de presença atualizados ({period})"
    msg["To"] = to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(text)
    msg.add_alternative(body, subtype="html")
    return msg


def copy_html_to_clipboard(html_text):
    """Put the e-mail on the clipboard as rich text (paste with Ctrl+V straight into Gmail). Linux/X11 via xclip."""
    if not shutil.which("xclip"):
        return False
    try:
        subprocess.run(["xclip", "-selection", "clipboard", "-t", "text/html", "-i"], input=html_text.encode("utf-8"),
                       check=True, timeout=5)
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def save(msg):
    """Write the e-mail to outbox/, copy it formatted to the clipboard and return instructions for the terminal."""
    OUTBOX.mkdir(exist_ok=True)
    path = OUTBOX / f"{pd.Timestamp.now():%Y%m%d-%H%M%S}-{msg['To'].split('@')[0]}.eml"
    path.write_bytes(bytes(msg))
    html_path = path.with_suffix(".html")
    html_text = msg.get_body(("html",)).get_content()
    html_path.write_text(html_text, encoding="utf-8")
    how = ("✅ E-mail formatado copiado: abra um novo e-mail no Gmail e cole com Ctrl+V no corpo."
           if copy_html_to_clipboard(html_text) else
           "Abra o .html NO NAVEGADOR (não no editor), Ctrl+A, Ctrl+C e cole no corpo de um novo e-mail.")
    return (f"Para:    {msg['To']}\nAssunto: {msg['Subject']}\n{how}\n"
            f"Prévia: {html_path.resolve()}")
