"""Busca individual de presença no Discord. Execute: streamlit run student_search_app.py"""
import json
import re
import os
import shlex
import subprocess
import sys
import requests
from io import BytesIO
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

from config import TUTORS_BY_CHANNEL
from fetch_enrollments import OUTPUT_FILE as ENROLLMENTS_FILE, discord_key
from voice_data import BRAZIL_TZ, DATA_FILE, RAW_MESSAGES_FILE, VOICE_CHANNELS, read_events, write_compact

# Discord user IDs of the tutors of the selected channel (filled after channel selection).
TUTOR_IDS: set[str] = set()
TUTOR_NAMES: dict[str, str] = {}

PARTICIPANTS_FILE = Path("discord_participants.json")
GUILD_ID = "100000000000000000"
TUTOR_ROLE_ID = "100000000000000010"
ROLE_LABELS = {
    "100000000000000010": "Tutor",
    "100000000000000011": "TURMA_QA_36",
}
MAX_SESSION = timedelta(hours=2)  # longer sessions are almost always a missing "left" event

st.set_page_config(page_title="Presença no Discord", page_icon="🎙️", layout="wide")
st.markdown("""
<style>
.block-container {padding-top: 1.4rem; padding-bottom: 2rem;}
div[data-testid="stMetric"] {background: rgba(128,128,128,0.06); border: 1px solid rgba(128,128,128,0.22); padding: 12px 16px; border-radius: 12px;}
div[data-testid="stMetricLabel"] p {font-size: 0.9rem;}
.pcard {display:flex;align-items:center;gap:22px;padding:18px 20px;margin:-4px 0 14px 0;border-radius:16px;
  background:linear-gradient(135deg, rgba(66,99,235,0.16), rgba(66,99,235,0.03));border:1px solid rgba(128,128,128,0.22);}
.pcard img, .pavatar {width:128px;height:128px;border-radius:50%;object-fit:cover;flex-shrink:0;
  border:4px solid rgba(255,255,255,0.85);box-shadow:0 4px 14px rgba(0,0,0,0.18);}
.pavatar {display:flex;align-items:center;justify-content:center;font-size:2.6rem;font-weight:700;color:#fff;background:#4263eb;}
.pname {font-size:1.7rem;font-weight:750;margin:0 0 8px 0;line-height:1.15;}
.pchips {display:flex;flex-wrap:wrap;gap:6px;}
.pchip {font-size:0.82rem;padding:3px 10px;border-radius:999px;background:rgba(128,128,128,0.14);border:1px solid rgba(128,128,128,0.2);}
.ptiles {display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:10px;margin:0 0 14px 0;}
.ptile {padding:10px 12px;border-radius:12px;border:1px solid rgba(128,128,128,0.22);background:rgba(128,128,128,0.05);min-width:0;}
.plabel {font-size:0.75rem;opacity:0.7;text-transform:uppercase;letter-spacing:0.03em;}
.pvalue {font-size:1rem;font-weight:600;margin-top:3px;overflow-wrap:anywhere;}
.pvalue small {font-weight:400;opacity:0.7;}
@media (max-width:640px){.pcard{flex-direction:column;text-align:center}.pchips{justify-content:center}}
.profile {display:flex;align-items:center;gap:16px;padding:8px 0 14px 0;}
.profile img {width:76px;height:76px;border-radius:50%;object-fit:cover;border:3px solid rgba(128,128,128,0.3);}
.profile .username {font-size:1.45rem;font-weight:700;margin:0;}
.profile .sub {opacity:0.75;margin-top:3px;}
.filters-bar {display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 12px;margin:0 0 14px 0;border-radius:12px;background:rgba(42,120,214,0.08);border:1px solid rgba(42,120,214,0.35);}
.filters-bar .lbl {font-weight:600;margin-right:4px;}
.chip {display:inline-flex;align-items:center;gap:6px;padding:4px 12px;border-radius:999px;background:rgba(42,120,214,0.14);border:1px solid rgba(42,120,214,0.4);font-size:0.92rem;}
.chip.muted {background:transparent;border-style:dashed;opacity:0.85;}
.st-key-missing_period {background: rgba(255,170,0,0.12); border-color: rgba(255,170,0,0.55) !important;}
.section-note {opacity:0.75;font-size:0.9rem;margin-top:-6px;}
</style>
""", unsafe_allow_html=True)


@st.cache_data(show_spinner="Lendo o histórico de mensagens...")
def load_events(file_path, modified_at):
    return read_events(file_path)


def pair_sessions(events):
    sessions, unmatched, pending = [], [], {}
    for row in events.sort_values("timestamp").to_dict("records"):
        key = (row["user_id"], row["channel_id"])
        if row["action"] == "joined":
            if key in pending:
                unmatched.append({**pending.pop(key), "issue": "Entrada sem saída correspondente"})
            pending[key] = row
        elif row["action"] == "left":
            if key not in pending:
                unmatched.append({**row, "issue": "Saída sem entrada correspondente"})
                continue
            joined = pending.pop(key)
            start, end = joined["timestamp"], row["timestamp"]
            end = min(end, start + MAX_SESSION)  # unclosed sessions (missing "left") are capped
            mins = (end - start).total_seconds() / 60
            if mins >= 0:
                sessions.append({
                    "user_id": row["user_id"], "username": joined["username"],
                    "avatar_url": joined.get("avatar_url") or row.get("avatar_url") or "",
                    "channel_id": row["channel_id"], "entry": start, "exit": end,
                    "duration_minutes": mins, "entry_date": start.date(),
                })
    for row in pending.values():
        unmatched.append({**row, "issue": "Entrada sem saída correspondente"})
    return pd.DataFrame(sessions), pd.DataFrame(unmatched)


def duration_label(minutes):
    total = max(0, int(round(minutes)))
    hours, mins = divmod(total, 60)
    return f"{hours}h {mins:02d}min" if hours else f"{mins} min"


def shift_for_hour(hour):
    if 5 <= hour <= 11:
        return "🌅 Manhã"
    if 12 <= hour <= 17:
        return "☀️ Tarde"
    return "🌙 Noite"


def preferred_patterns(sessions):
    if sessions.empty:
        return "—", "—", pd.Series(dtype="int64"), pd.Series(dtype="int64")
    weekday_names = {0: "segunda-feira", 1: "terça-feira", 2: "quarta-feira", 3: "quinta-feira", 4: "sexta-feira", 5: "sábado", 6: "domingo"}
    weekdays = sessions.entry.dt.dayofweek.map(weekday_names).value_counts()
    # Sort weekday counts in calendar order for charts.
    weekday_order = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
    weekdays = weekdays.reindex(weekday_order, fill_value=0)
    shifts = sessions.entry.dt.hour.map(shift_for_hour).value_counts()
    shift_order = ["🌅 Manhã", "☀️ Tarde", "🌙 Noite"]
    shifts = shifts.reindex(shift_order, fill_value=0)
    preferred_day = weekdays.idxmax() if weekdays.max() > 0 else "—"
    preferred_shift = shifts.idxmax() if shifts.max() > 0 else "—"
    return preferred_day, preferred_shift, weekdays, shifts


def build_pdf_report(username, user_id, channel_label, channel_id, start_date, end_date, sessions, total_events):
    """Create a PDF report with simple charts and attach the complete data as JSON."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
    from pypdf import PdfWriter
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    pdf_buffer = BytesIO()
    doc = SimpleDocTemplate(pdf_buffer, pagesize=A4, rightMargin=1.7*cm, leftMargin=1.7*cm, topMargin=1.5*cm, bottomMargin=1.5*cm)
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="ReportTitle", parent=styles["Title"], alignment=TA_CENTER, textColor=colors.HexColor("#243b6b"), spaceAfter=12))
    story = [Paragraph("Relatório de presença no Discord", styles["ReportTitle"]),
             Paragraph(f"Participante: {username} · ID Discord: {user_id}", styles["Normal"]),
             Paragraph(f"Canal: {channel_label} (ID {channel_id})", styles["Normal"]),
             Paragraph(f"Período: {start_date.strftime('%d/%m/%Y')} a {end_date.strftime('%d/%m/%Y')}", styles["Normal"]), Spacer(1, 0.4*cm)]
    count = len(sessions)
    total_minutes = float(sessions.duration_minutes.sum()) if count else 0.0
    total_hours = total_minutes / 60
    avg = total_minutes / count if count else 0
    preferred_day, preferred_shift, weekday_counts, shift_counts = preferred_patterns(sessions)
    summary = [
        ["Indicador", "Resultado"],
        ["Acessou o Co-learning", f"{count} vezes"],
        ["Tempo total", f"{total_minutes:.0f} minutos ({total_hours:.1f} horas)"],
        ["Duração média por sessão", duration_label(avg)],
        ["Dia da semana preferido", preferred_day],
        ["Turno preferido", preferred_shift],
    ]
    t = Table(summary, colWidths=[7*cm, 9*cm], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#243b6b")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("GRID", (0,0), (-1,-1), 0.4, colors.HexColor("#d8deea")), ("BACKGROUND", (0,1), (-1,-1), colors.HexColor("#f7f8fc")), ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("LEFTPADDING", (0,0), (-1,-1), 8), ("TOPPADDING", (0,0), (-1,-1), 7), ("BOTTOMPADDING", (0,0), (-1,-1), 7)]))
    story.extend([t, Spacer(1, 0.5*cm), Paragraph("Padrões de acesso", styles["Heading2"])])

    chart_files = []
    for title, series, xlabel, filename in [
        ("Sessões por dia da semana", weekday_counts, "Dia da semana", "weekday.png"),
        ("Sessões por turno", shift_counts.rename(index={"🌅 Manhã": "Manhã", "☀️ Tarde": "Tarde", "🌙 Noite": "Noite"}), "Turno", "shift.png"),
    ]:
        fig, ax = plt.subplots(figsize=(7.2, 2.7))
        ax.bar([str(x) for x in series.index], series.values)
        ax.set_title(title)
        ax.set_ylabel("Número de sessões")
        ax.set_xlabel(xlabel)
        ax.tick_params(axis="x", labelrotation=20)
        ax.grid(axis="y", alpha=0.25)
        fig.tight_layout()
        image_buffer = BytesIO()
        fig.savefig(image_buffer, format="png", dpi=140, bbox_inches="tight")
        plt.close(fig)
        image_buffer.seek(0)
        chart_files.append(image_buffer)
        story.extend([Image(image_buffer, width=16*cm, height=6*cm), Spacer(1, 0.2*cm)])

    participant_cache = load_participants()
    tutor_flag = is_tutor(user_id, participant_cache)
    tutor_slots_json = []
    tutor_compliance_json = None
    if tutor_flag:
        story.extend([Spacer(1, 0.3*cm), Paragraph("Acompanhamento de tutor (estimativa)", styles["Heading2"])])
        slots, compliance_rows, compliance = tutor_compliance(sessions, start_date, end_date)
        tutor_compliance_json = compliance
        if slots.empty:
            story.append(Paragraph("Histórico insuficiente para inferir horários recorrentes com confiança. Recomenda-se acumular pelo menos quatro semanas de dados.", styles["Normal"]))
        else:
            story.append(Paragraph(f"Horários esperados estimados: {compliance['expected']} · Presenças compatíveis: {compliance['matched']} · Cumprimento estimado: {compliance['rate']:.1f}% · Atrasos prováveis: {compliance['late']} · Ausências aparentes: {compliance['missed']}", styles["Normal"]))
            slot_rows = [["Dia", "Horário", "Semanas", "Recorrência", "Confiança"]]
            day_labels = {0:"Segunda",1:"Terça",2:"Quarta",3:"Quinta",4:"Sexta",5:"Sábado",6:"Domingo"}
            for slot in slots.itertuples():
                slot_rows.append([day_labels.get(slot.weekday, str(slot.weekday)), f"{slot.hour:02d}:00", f"{slot.weeks_seen}/{slot.weeks_eligible}", f"{slot.recurrence*100:.0f}%", slot.confidence])
                tutor_slots_json.append({"weekday": int(slot.weekday), "hour": int(slot.hour), "weeks_seen": int(slot.weeks_seen), "weeks_eligible": int(slot.weeks_eligible), "recurrence": round(float(slot.recurrence), 3), "confidence": slot.confidence})
            stbl = Table(slot_rows, colWidths=[3*cm, 2.5*cm, 2.5*cm, 3*cm, 3*cm], repeatRows=1)
            stbl.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#243b6b")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("GRID", (0,0), (-1,-1), 0.3, colors.HexColor("#d8deea")), ("FONTSIZE", (0,0), (-1,-1), 8), ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#f7f8fc")])]))
            story.extend([Spacer(1, 0.2*cm), stbl, Spacer(1, 0.2*cm), Paragraph("A agenda é inferida da recorrência histórica, não uma escala oficial. ‘Atraso provável’ e ‘ausência aparente’ exigem validação humana.", styles["Italic"])])
            story.append(Paragraph("Conferência por horário esperado", styles["Heading3"]))
            if not compliance_rows.empty:
                detail_rows = [list(compliance_rows.columns)] + compliance_rows.fillna("").astype(str).values.tolist()
                dtbl = Table(detail_rows, repeatRows=1, colWidths=[2.0*cm, 2.5*cm, 2.2*cm, 2.2*cm, 2.0*cm, 3.1*cm, 2.0*cm])
                dtbl.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#243b6b")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("GRID", (0,0), (-1,-1), 0.25, colors.HexColor("#d8deea")), ("FONTSIZE", (0,0), (-1,-1), 6.5), ("VALIGN", (0,0), (-1,-1), "TOP")]))
                story.append(dtbl)

    story.append(Paragraph("Histórico completo de sessões", styles["Heading2"]))
    if sessions.empty:
        story.append(Paragraph("Nenhuma sessão completa corresponde aos filtros selecionados.", styles["Normal"]))
    else:
        rows = [["Data", "Entrada", "Saída", "Duração", "Minutos"]]
        for r in sessions.sort_values("entry").itertuples():
            rows.append([r.entry.strftime("%d/%m/%Y"), r.entry.strftime("%H:%M:%S"), r.exit.strftime("%H:%M:%S"), duration_label(r.duration_minutes), f"{r.duration_minutes:.1f}"])
        detail_table = Table(rows, colWidths=[3.0*cm, 2.5*cm, 2.5*cm, 3.2*cm, 2.5*cm], repeatRows=1)
        detail_table.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#243b6b")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("GRID", (0,0), (-1,-1), 0.3, colors.HexColor("#d8deea")), ("FONTSIZE", (0,0), (-1,-1), 8), ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#f7f8fc")])]))
        story.append(detail_table)
    story.extend([Spacer(1, 0.4*cm), Paragraph(f"Eventos de voz reconhecidos no histórico carregado: {total_events}.", styles["Italic"]), Paragraph("O arquivo JSON completo está anexado a este PDF como arquivo incorporado (dados_completos.json). Em leitores de PDF compatíveis, abra o painel de anexos para salvá-lo.", styles["Italic"])])
    doc.build(story)
    pdf_buffer.seek(0)

    json_payload = {
        "report": {"username": username, "user_id": str(user_id), "channel": channel_label, "channel_id": str(channel_id), "period_start": start_date.isoformat(), "period_end": end_date.isoformat(), "generated_at": datetime.now(BRAZIL_TZ).isoformat(), "source_event_count": int(total_events)},
        "summary": {"sessions": int(count), "total_minutes": round(total_minutes, 1), "total_hours": round(total_hours, 2), "average_minutes": round(avg, 1), "preferred_weekday": preferred_day, "preferred_shift": preferred_shift},
        "sessions": ([{"user_id": str(r.user_id), "username": str(r.username), "channel_id": str(r.channel_id), "entry": r.entry.isoformat(), "exit": r.exit.isoformat(), "duration_minutes": round(float(r.duration_minutes), 2)} for r in sessions.sort_values("entry").itertuples()] if not sessions.empty else []),
        "weekday_counts": {str(k): int(v) for k, v in weekday_counts.items()},
        "shift_counts": {str(k): int(v) for k, v in shift_counts.items()},
        "tutor_analysis": ({"is_tutor": True, "inferred_slots": tutor_slots_json, "compliance": tutor_compliance_json, "note": "Agenda inferida por recorrência; não equivale a escala oficial."} if tutor_flag else {"is_tutor": False}),
    }
    writer = PdfWriter(clone_from=pdf_buffer)
    writer.add_attachment("dados_completos.json", json.dumps(json_payload, ensure_ascii=False, indent=2).encode("utf-8"))
    final_pdf = BytesIO()
    writer.write(final_pdf)
    final_pdf.seek(0)
    return final_pdf.getvalue()


def load_participants():
    if not PARTICIPANTS_FILE.exists():
        return {}
    try:
        data = json.loads(PARTICIPANTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_participants(data):
    temp = PARTICIPANTS_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(PARTICIPANTS_FILE)


def fetch_member_profile(user_id, username, authorization_token, guild_id=GUILD_ID):
    """Fetch one participant profile on demand and cache it by Discord user ID."""
    cache = load_participants()
    user_id = str(user_id)
    headers = {"Authorization": authorization_token.strip()}
    response = requests.get(
        f"https://discord.com/api/v9/users/{user_id}/profile",
        headers=headers,
        params={
            "type": "popout",
            "with_mutual_guilds": "true",
            "with_mutual_friends": "true",
            "with_mutual_friends_count": "false",
            "guild_id": str(guild_id),
        },
        timeout=25,
    )
    if response.status_code in (401, 403):
        raise RuntimeError(f"Discord recusou a autorização (HTTP {response.status_code}); confira se o token está válido e autorizado para esse perfil.")
    if response.status_code == 404:
        raise RuntimeError("Perfil não encontrado ou indisponível (HTTP 404).")
    response.raise_for_status()
    payload = response.json()
    user = payload.get("user") or {}
    member = payload.get("guild_member") or {}
    role_ids = [str(x) for x in (member.get("roles") or [])]
    cache[user_id] = {
        **cache.get(user_id, {}),
        "user_id": user_id,
        "username": user.get("username") or username,
        "global_name": user.get("global_name"),
        "nickname": member.get("nick"),
        "guild_id": str((payload.get("guild_member_profile") or {}).get("guild_id") or guild_id),
        "joined_server_at": member.get("joined_at"),
        "avatar_hash": user.get("avatar"),
        "role_ids": role_ids,
        "roles": {rid: ROLE_LABELS.get(rid, rid) for rid in role_ids},
        "is_tutor": TUTOR_ROLE_ID in role_ids,
        "profile_source": "Discord /users/{id}/profile (undocumented endpoint)",
        "last_profile_sync": datetime.now(timezone.utc).isoformat(),
    }
    save_participants(cache)
    return cache


def is_tutor(user_id, cache=None):
    """A participant is a tutor when listed in config.TUTORS_BY_CHANNEL for the selected channel."""
    return str(user_id) in TUTOR_IDS


def infer_recurring_slots(sessions, min_weeks=4, recurrence_threshold=0.70, period_start=None, period_end=None):
    """Infer weekday/hour slots observed across distinct calendar weeks."""
    if sessions.empty:
        return pd.DataFrame(columns=["weekday", "hour", "weeks_seen", "weeks_eligible", "recurrence", "confidence"])
    data = sessions.copy()
    data["week_start"] = data.entry.map(lambda x: (x.date() - timedelta(days=x.weekday())))
    data["weekday"] = data.entry.dt.dayofweek
    data["hour"] = data.entry.dt.hour
    observed_weeks = sorted(data.week_start.unique())
    if period_start and period_end:
        first_week = period_start - timedelta(days=period_start.weekday())
        last_week = period_end - timedelta(days=period_end.weekday())
        eligible = ((last_week - first_week).days // 7) + 1
    else:
        eligible = len(observed_weeks)
    counts = data.drop_duplicates(["week_start", "weekday", "hour"]).groupby(["weekday", "hour"]).week_start.nunique()
    rows = []
    for (weekday, hour), weeks_seen in counts.items():
        recurrence = weeks_seen / eligible if eligible else 0
        if weeks_seen >= min(min_weeks, max(1, eligible)) and recurrence >= recurrence_threshold:
            rows.append({"weekday": int(weekday), "hour": int(hour), "weeks_seen": int(weeks_seen), "weeks_eligible": int(eligible), "recurrence": recurrence, "confidence": "Alta" if recurrence >= 0.85 and weeks_seen >= 6 else "Média"})
    return pd.DataFrame(rows).sort_values(["weekday", "hour"]) if rows else pd.DataFrame(columns=["weekday", "hour", "weeks_seen", "weeks_eligible", "recurrence", "confidence"])


def tutor_compliance(sessions, start_date, end_date, tolerance_minutes=10):
    """Compare inferred recurring slots to observed session starts; results are estimates, not official schedules."""
    slots = infer_recurring_slots(sessions, period_start=start_date, period_end=end_date)
    if slots.empty:
        return slots, pd.DataFrame(), {"expected": 0, "matched": 0, "rate": None, "late": 0, "missed": 0}
    weekdays = {0: "Segunda-feira", 1: "Terça-feira", 2: "Quarta-feira", 3: "Quinta-feira", 4: "Sexta-feira", 5: "Sábado", 6: "Domingo"}
    all_dates = []
    current = start_date
    while current <= end_date:
        all_dates.append(current)
        current += timedelta(days=1)
    expected = []
    for d in all_dates:
        for slot in slots.itertuples():
            if d.weekday() == slot.weekday:
                expected.append({"date": d, "weekday": slot.weekday, "hour": slot.hour, "expected_at": datetime.combine(d, datetime.min.time()).replace(tzinfo=BRAZIL_TZ) + timedelta(hours=slot.hour), "confidence": slot.confidence})
    observed = sessions.sort_values("entry").to_dict("records")
    used = set()
    details = []
    for exp in expected:
        candidates = []
        for i, session in enumerate(observed):
            if i in used or session["entry"].date() != exp["date"]:
                continue
            delta = (session["entry"] - exp["expected_at"]).total_seconds() / 60
            # Match session starts within a 90-minute window, preserving early arrivals.
            if -30 <= delta <= 90:
                candidates.append((abs(delta), i, delta, session))
        if candidates:
            _, idx, delta, session = min(candidates, key=lambda x: x[0])
            used.add(idx)
            status = "Presença compatível" if delta <= tolerance_minutes else ("Entrada antecipada" if delta < -tolerance_minutes else "Atraso provável")
            details.append({"Data": exp["date"].strftime("%d/%m/%Y"), "Dia": weekdays[exp["weekday"]], "Horário esperado": exp["expected_at"].strftime("%H:%M"), "Entrada observada": session["entry"].strftime("%H:%M"), "Diferença (min)": round(delta), "Status": status, "Confiança da agenda": exp["confidence"]})
        else:
            details.append({"Data": exp["date"].strftime("%d/%m/%Y"), "Dia": weekdays[exp["weekday"]], "Horário esperado": exp["expected_at"].strftime("%H:%M"), "Entrada observada": "—", "Diferença (min)": None, "Status": "Ausência aparente", "Confiança da agenda": exp["confidence"]})
    detail_df = pd.DataFrame(details)
    expected_n = len(expected)
    matched_n = int(detail_df["Status"].isin(["Presença compatível", "Atraso provável", "Entrada antecipada"]).sum()) if not detail_df.empty else 0
    late_n = int((detail_df["Status"] == "Atraso provável").sum()) if not detail_df.empty else 0
    missed_n = int((detail_df["Status"] == "Ausência aparente").sum()) if not detail_df.empty else 0
    summary = {"expected": expected_n, "matched": matched_n, "rate": (matched_n / expected_n * 100) if expected_n else None, "late": late_n, "missed": missed_n}
    return slots, detail_df, summary


# ============================================================
# UI
# ============================================================
import numpy as np
import plotly.graph_objects as go

MONTHS_PT = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho",
             "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
WEEKDAYS_PT = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
SHIFTS = ["🌅 Manhã", "☀️ Tarde", "🌙 Noite"]
# Categorical palette (fixed order) — validated colorblind-safe reference palette.
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
PRIMARY = SERIES[0]
SEQ_BLUES = [[0, "rgba(42,120,214,0.04)"], [0.15, "#cfe0f5"], [0.5, "#6fa3e6"], [1, "#1a4f94"]]
STATUS = {  # status -> (color, icon, marker symbol)
    "Presença compatível": ("#0ca30c", "✅", "circle"),
    "Entrada antecipada": ("#2a78d6", "⏩", "diamond"),
    "Atraso provável": ("#eda100", "⏰", "triangle-up"),
    "Ausência aparente": ("#e34948", "❌", "x"),
}
PLOTLY_CONFIG = {"displayModeBar": False, "locale": "pt-BR"}


@st.cache_data(show_spinner=False)
def load_enrollments(modified_at):
    return pd.read_csv(ENROLLMENTS_FILE, dtype=str, keep_default_na=False, compression="gzip")


def month_bounds(year, month):
    start = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return start, nxt - timedelta(days=1)


def period_label(start, end):
    if start.day == 1 and end == month_bounds(start.year, start.month)[1]:
        return f"{MONTHS_PT[start.month - 1]} de {start.year}"
    if start == end:
        return f"{start:%d/%m/%Y}"
    return f"{start:%d/%m/%Y} a {end:%d/%m/%Y}"


def style_fig(fig, height=320, legend=False):
    fig.update_layout(
        height=height, margin=dict(l=8, r=8, t=10, b=8),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        showlegend=legend, bargap=0.28, font=dict(size=13),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None),
        hoverlabel=dict(font_size=13), hovermode="closest",
    )
    fig.update_xaxes(showgrid=False, title=None, fixedrange=True)
    fig.update_yaxes(gridcolor="rgba(128,128,128,0.18)", zeroline=False, title=None, fixedrange=True)
    return fig


def show_chart(fig, table=None, key=None, height=320, legend=False):
    """Render a chart followed by an accessible table view of the same data."""
    st.plotly_chart(style_fig(fig, height, legend), width="stretch", config=PLOTLY_CONFIG, key=key)
    if table is not None and not table.empty:
        with st.expander("📋 Ver dados em tabela"):
            st.dataframe(table, hide_index=True, width="stretch")


def section(title, note=None):
    st.markdown(f"#### {title}")
    if note:
        st.markdown(f'<div class="section-note">{note}</div>', unsafe_allow_html=True)


@st.cache_data(show_spinner="Montando sessões do canal…")
def channel_sessions(file_path, modified_at, channel_id):
    ev = load_events(file_path, modified_at)
    ev = ev[ev.channel_id == channel_id]
    if ev.empty:
        return pd.DataFrame(), pd.DataFrame()
    return pair_sessions(ev)


def merged_intervals(df):
    if df.empty:
        return np.array([], dtype="int64"), np.array([], dtype="int64")
    pairs = sorted(zip(df.entry.map(lambda x: x.value), df.exit.map(lambda x: x.value)))
    starts, ends = [], []
    for a, b in pairs:
        if starts and a <= ends[-1]:
            ends[-1] = max(ends[-1], b)
        else:
            starts.append(a)
            ends.append(b)
    return np.array(starts), np.array(ends)


def tutor_overlap(sessions, tutor_sessions):
    """Minutes of each session during which at least one tutor was in the channel."""
    if sessions.empty:
        return pd.Series(dtype=float)
    starts, ends = merged_intervals(tutor_sessions)
    out = []
    for a, b in zip(sessions.entry.map(lambda x: x.value), sessions.exit.map(lambda x: x.value)):
        total = 0
        j = int(np.searchsorted(ends, a, side="right"))
        while j < len(starts) and starts[j] < b:
            total += min(b, ends[j]) - max(a, starts[j])
            j += 1
        out.append(total / 60e9)
    return pd.Series(out, index=sessions.index)


def hourly_presence(sessions):
    """One row per (user, date, hour) slot in which the user was present."""
    rows = []
    for r in sessions[["user_id", "entry", "exit"]].itertuples(index=False):
        for h in pd.date_range(r.entry.floor("h"), r.exit.floor("h"), freq="h"):
            rows.append((r.user_id, h.date(), h.weekday(), h.hour))
    return pd.DataFrame(rows, columns=["user_id", "date", "weekday", "hour"]).drop_duplicates()


def heatmap_fig(presence, n_days_by_weekday, value_label):
    grid = presence.groupby(["weekday", "hour"]).size().unstack(fill_value=0)
    if grid.empty:
        return None, pd.DataFrame()
    hours = list(range(int(grid.columns.min()), int(grid.columns.max()) + 1))
    grid = grid.reindex(index=range(7), columns=hours, fill_value=0)
    avg = grid.div(n_days_by_weekday.reindex(range(7)).replace(0, np.nan), axis=0).fillna(0).round(1)
    fig = go.Figure(go.Heatmap(
        z=avg.values, x=[f"{h:02d}h" for h in hours], y=WEEKDAYS_PT, colorscale=SEQ_BLUES,
        xgap=2, ygap=2, colorbar=dict(title=None, thickness=10),
        hovertemplate=f"%{{y}} · %{{x}}<br>{value_label}: <b>%{{z}}</b><extra></extra>",
    ))
    fig.update_yaxes(autorange="reversed", gridcolor="rgba(0,0,0,0)")
    table = avg.copy()
    table.index = WEEKDAYS_PT
    table.columns = [f"{h:02d}h" for h in hours]
    return fig, table.reset_index(names="Dia")


def render_compliance(detail, slots, compliance, key):
    a, b, c, d, e = st.columns(5)
    a.metric("Horários esperados", compliance["expected"])
    b.metric("Presenças compatíveis", compliance["matched"])
    c.metric("Cumprimento estimado", f'{compliance["rate"]:.0f}%' if compliance["rate"] is not None else "—")
    d.metric("⏰ Atrasos prováveis", compliance["late"])
    e.metric("❌ Ausências aparentes", compliance["missed"])
    if detail.empty:
        return
    data = detail.copy()
    data["dt"] = pd.to_datetime(data["Data"], format="%d/%m/%Y")
    data["slot"] = data["Dia"].str.replace("-feira", "") + " " + data["Horário esperado"]
    slot_order = (data.assign(wd=data.dt.dt.weekday).sort_values(["wd", "Horário esperado"]).slot.drop_duplicates().tolist())
    fig = go.Figure()
    for status, (color, icon, symbol) in STATUS.items():
        part = data[data.Status == status]
        if part.empty:
            continue
        diff = part["Diferença (min)"].map(lambda v: "—" if pd.isna(v) else f"{int(v):+d} min")
        fig.add_trace(go.Scatter(
            x=part.dt, y=part.slot, mode="markers", name=f"{icon} {status}",
            marker=dict(color=color, symbol=symbol, size=13, line=dict(width=2, color="rgba(255,255,255,0.9)")),
            customdata=np.stack([part["Data"], part["Horário esperado"], part["Entrada observada"], diff], axis=-1),
            hovertemplate=f"<b>%{{customdata[0]}}</b><br>Esperado: %{{customdata[1]}}<br>Entrada: %{{customdata[2]}} (%{{customdata[3]}})<br>{icon} {status}<extra></extra>",
        ))
    fig.update_yaxes(categoryorder="array", categoryarray=slot_order[::-1], showgrid=True)
    fig.update_xaxes(tickformat="%d/%m", showgrid=True, gridcolor="rgba(128,128,128,0.10)")
    section("Agenda × presença", "Cada ponto é um horário esperado (inferido pela recorrência). Cor e formato indicam o resultado.")
    show_chart(fig, None, key=f"comp_{key}", height=max(240, 46 * len(slot_order) + 90), legend=True)
    table = data.drop(columns=["dt", "slot"]).copy()
    table["Status"] = table["Status"].map(lambda s: f"{STATUS[s][1]} {s}")
    with st.expander("📋 Detalhe por horário esperado"):
        st.dataframe(table, hide_index=True, width="stretch")
    if not slots.empty:
        with st.expander("🗓️ Agenda recorrente inferida"):
            sv = slots.copy()
            st.dataframe(pd.DataFrame({
                "Dia": sv.weekday.map(lambda w: WEEKDAYS_PT[w]), "Horário": sv.hour.map(lambda h: f"{h:02d}:00"),
                "Semanas observado": sv.weeks_seen, "Semanas no período": sv.weeks_eligible,
                "Recorrência": (sv.recurrence * 100).round(0), "Confiança": sv.confidence,
            }), hide_index=True, width="stretch",
                column_config={"Recorrência": st.column_config.ProgressColumn("Recorrência", format="%d%%", min_value=0, max_value=100)})


def _secret(name):
    try:
        return st.secrets.get(name) or os.getenv(name)
    except Exception:  # no secrets.toml
        return os.getenv(name)


def admin_command(since=None, until=None, email=None, name=None):
    """Command the maintainer pastes in the terminal (see update_data.py)."""
    project_dir = _secret("ADMIN_PROJECT_DIR") or "~/Documents/discord_channel_attendance"
    return (f"cd {project_dir} && .venv/bin/python update_data.py" + (f" --since {since:%Y-%m-%d}" if since else "")
            + (f" --until {until:%Y-%m-%d}" if until else "") + " --push"
            + (f" --notify {shlex.quote(email)}" if email else "") + (f" --name {shlex.quote(name)}" if name else ""))


COVERAGE_FILE = Path("data/coverage.json")


def load_coverage(events):
    """Date ranges already fetched from Discord (written by extract_messages.py)."""
    try:
        return [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in json.loads(COVERAGE_FILE.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return [(events.timestamp.min().date(), events.timestamp.max().date())]


def missing_ranges(start, end, coverage):
    """Parts of [start, end] not covered by any fetched range."""
    gaps, cursor = [], start
    for a, b in sorted(coverage):
        if b < cursor:
            continue
        if a > end:
            break
        if a > cursor:
            gaps.append((cursor, a - timedelta(days=1)))
        cursor = b + timedelta(days=1)
        if cursor > end:
            break
    if cursor <= end:
        gaps.append((cursor, end))
    return gaps


EMAIL_DOMAINS = ["@gmail.com", "@example.com"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _complete_email(field, domain):
    local = (st.session_state.get(field) or "").split("@")[0].strip()
    st.session_state[field] = local + domain


def request_admin_popover(last_event, key, label="📣 Solicitar atualização de dados ao Administrador", since=None, until=None, period=None,
                          button_type="secondary"):
    """Cloud mode: send the maintainer (via Discord webhook) a request with the command to run."""
    webhook = _secret("DISCORD_WEBHOOK_URL")
    if not webhook:
        st.caption("Peça a atualização ao administrador (webhook não configurado).")
        return
    with st.popover(label, type=button_type, width="stretch"):
        if period:
            st.markdown(f"Pedir ao administrador os dados de **{period}**.")
        email_key = f"{key}_email"
        email = st.text_input("Seu e-mail(Apenas para te enviarmos quando finalizarmos a extração) * ", key=email_key, max_chars=120, placeholder="nome@example.com")
        for col, domain in zip(st.columns(len(EMAIL_DOMAINS)), EMAIL_DOMAINS):
            col.button(domain, key=f"{key}_dom{domain}", width="stretch", type="tertiary",
                       on_click=_complete_email, args=(email_key, domain))
        email = email.strip()
        valid = bool(EMAIL_RE.match(email))
        if email and not valid:
            st.caption("⚠️ Informe um e-mail válido.")
        who = st.text_input("Seu nome (opcional)", key=f"{key}_name", max_chars=60)
        note = st.text_area("Mensagem (opcional)", key=f"{key}_note", max_chars=300)
        if st.button("Enviar pedido", type="primary", disabled=not valid, key=f"{key}_send", width="stretch"):
            sent_key = f"{key}_sent_at:{since}:{until}"
            last_sent = st.session_state.get(sent_key)
            if last_sent and (datetime.now() - last_sent).total_seconds() < 600:
                st.info("Pedido já enviado há pouco. Obrigado!")
                return
            title = f"📅 **Pedido de dados de um período sem cobertura** ({period})" if period else \
                "📣 **Pedido de atualização dos dados de presença**"
            content = (f"{title}\nE-mail para avisar: {email}"
                       + (f"\nNome: {who.strip()}" if who.strip() else "")
                       + f"\nDados atuais até: {last_event:%d/%m/%Y %H:%M}"
                       + (f"\nMensagem: {note.strip()}" if note.strip() else "")
                       + f"\nRode no terminal:\n```bash\n{admin_command(since, until, email, who.strip())}\n```")
            try:
                resp = requests.post(webhook, json={"content": content[:1990], "allowed_mentions": {"parse": []}}, timeout=10)
                resp.raise_for_status()
                st.session_state[sent_key] = datetime.now()
                st.success(f"Pedido enviado! ✅ Avisaremos em {email} quando a extração terminar.")
            except requests.RequestException:
                st.error("Não foi possível enviar o pedido agora. Tente mais tarde.")


# ------------------------------------------------------------
# Header + data
# ------------------------------------------------------------
st.title("🎙️ Presença nos canais de voz")

# Local mode: the raw JSON exists (and the Discord token can refresh it).
# Cloud mode: only the compact dataset committed to the repo is available.
LOCAL_MODE = RAW_MESSAGES_FILE.exists() and os.getenv("APP_MODE") != "cloud"  # APP_MODE=cloud simulates the cloud app locally
SOURCE_FILE = RAW_MESSAGES_FILE if LOCAL_MODE else DATA_FILE
if not SOURCE_FILE.exists():
    st.error(f"Não encontrei `{RAW_MESSAGES_FILE}` nem `{DATA_FILE}`.")
    st.stop()

try:
    stat = SOURCE_FILE.stat()
    events = load_events(str(SOURCE_FILE.resolve()), stat.st_mtime)
except (OSError, json.JSONDecodeError, ValueError) as exc:
    st.error(f"Não consegui ler os dados: {exc}")
    st.stop()

if LOCAL_MODE and (not DATA_FILE.exists() or DATA_FILE.stat().st_mtime < stat.st_mtime):
    # Keep the compact dataset in sync with the raw archive; commit + push it to update the cloud app.
    write_compact(events)

if events.empty:
    st.warning("Nenhum evento de entrada/saída foi encontrado no JSON.")
    st.stop()

# ------------------------------------------------------------
# Sidebar filters
# ------------------------------------------------------------
today = datetime.now(BRAZIL_TZ).date()
with st.sidebar:
    st.header("Filtros")
    channel_label = st.selectbox("📚 Curso (canal de voz)", list(VOICE_CHANNELS), key="channel")
channel_id = VOICE_CHANNELS[channel_label]
channel_events = events[events.channel_id == channel_id].copy()
if channel_events.empty:
    st.warning(f"Não encontrei eventos para {channel_label} (ID {channel_id}). Confira VOICE_CHANNELS.")
    st.stop()
data_min = channel_events.timestamp.min().date()
data_max = channel_events.timestamp.max().date()

_ate = st.query_params.get("ate") or st.query_params.get("amp;ate")  # tolerate a link pasted with "&amp;"
if "period_mode" not in st.session_state and st.query_params.get("de") and _ate:
    try:  # link from the "data ready" e-mail: open the app on the requested period
        _qp = (date.fromisoformat(st.query_params["de"]), date.fromisoformat(_ate))
        if _qp[0] <= _qp[1]:
            st.session_state["period_mode"], st.session_state["period_range"] = "Personalizado", _qp
    except ValueError:
        pass

with st.sidebar:
    mode = st.segmented_control("📅 Período", ["Mês", "Atalhos", "Personalizado"], key="period_mode",
                                **({} if "period_mode" in st.session_state else {"default": "Mês"})) or "Mês"
    if mode == "Mês":
        months = [(p.year, p.month) for p in pd.period_range(data_min, data_max, freq="M")][::-1]
        ym = st.selectbox("Mês", months, format_func=lambda t: f"{MONTHS_PT[t[1] - 1]} de {t[0]}", key="period_month",
                          help="Escolha o mês inteiro com um clique. Os meses mais recentes aparecem primeiro.")
        start_date, end_date = month_bounds(*ym)
    elif mode == "Atalhos":
        this_month = month_bounds(today.year, today.month)
        prev_m = month_bounds(*(((today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1))))
        presets = {
            "Últimos 7 dias": (today - timedelta(days=6), today),
            "Últimos 30 dias": (today - timedelta(days=29), today),
            "Últimos 90 dias": (today - timedelta(days=89), today),
            "Este mês": this_month,
            "Mês anterior": prev_m,
            "Este ano": (date(today.year, 1, 1), date(today.year, 12, 31)),
            "Todo o histórico": (data_min, data_max),
        }
        preset = st.radio("Atalho", list(presets), index=1, key="period_preset", label_visibility="collapsed")
        start_date, end_date = presets[preset]
    else:
        picked = st.date_input("Intervalo (clique na data inicial e depois na final)",
                               format="DD/MM/YYYY", key="period_range",
                               **({} if "period_range" in st.session_state else
                                  {"value": (max(data_min, data_max - timedelta(days=29)), data_max)}))
        if isinstance(picked, (tuple, list)) and len(picked) == 2:
            start_date, end_date = picked
        else:
            start_date = end_date = picked[0] if isinstance(picked, (tuple, list)) and picked else data_max
            st.caption("Selecione também a data final no calendário.")
    st.caption(f"Dados disponíveis: {data_min:%d/%m/%Y} a {data_max:%d/%m/%Y}")
    minimum_minutes = st.number_input("⏱️ Duração mínima da sessão (min)", 0, 1440, 3, key="min_minutes",
                                      help="Sessões mais curtas que isso são ignoradas (entradas acidentais).")
    show_unmatched = st.checkbox("Mostrar eventos sem par", False)

    st.divider()
    if not LOCAL_MODE:
        st.caption(f"📦 Dados até **{events.timestamp.max():%d/%m/%Y %H:%M}**. A atualização é feita pelo administrador.")
        request_admin_popover(events.timestamp.max(), key="req_update")
    elif st.button("🔄 Atualizar dados do Discord", type="primary", width="stretch"):
        extractor = Path("extract_messages.py")
        if not extractor.exists():
            st.error(f"Não encontrei `{extractor}` na pasta atual.")
        elif not os.getenv("DISCORD_TOKEN"):
            st.error("A variável DISCORD_TOKEN não está definida no ambiente do Streamlit.")
        else:
            try:
                with st.spinner("Buscando novas mensagens…"):
                    result = subprocess.run([sys.executable, str(extractor.resolve())], cwd=str(Path.cwd()),
                                            capture_output=True, text=True, timeout=600, env=os.environ.copy(), check=False)
                if result.returncode == 0 and os.getenv("GOOGLE_COOKIE"):
                    with st.spinner("Baixando planilha de matriculados…"):
                        sheet = subprocess.run([sys.executable, "fetch_enrollments.py"], cwd=str(Path.cwd()),
                                               capture_output=True, text=True, timeout=120, env=os.environ.copy(), check=False)
                    if sheet.returncode != 0:
                        st.warning("Discord atualizado, mas a planilha falhou:")
                        st.code((sheet.stderr or sheet.stdout or "Sem detalhes.")[-2000:])
                        st.stop()
                    load_enrollments.clear()
                if result.returncode == 0:
                    load_events.clear()
                    channel_sessions.clear()
                    st.rerun()
                else:
                    st.error("A extração falhou.")
                    st.code((result.stderr or result.stdout or "Sem detalhes.")[-3000:])
            except subprocess.TimeoutExpired:
                st.error("A extração excedeu 10 minutos e foi interrompida.")
            except OSError as exc:
                st.error(f"Não foi possível executar extract_messages.py: {exc}")
    st.caption(f"Último evento registrado: {channel_events.timestamp.max():%d/%m/%Y %H:%M}. Horários em UTC−3.")

if start_date > end_date:
    st.error("A data inicial deve ser anterior ou igual à data final.")
    st.stop()

# Parts of the period never fetched from Discord: offer to ask the admin for exactly that range.
# (Days after the last update are not gaps: the regular update covers them.)
coverage = load_coverage(events)
gaps = missing_ranges(start_date, min(end_date, max(b for _, b in coverage)), coverage)
if gaps:
    gap_from, gap_to = gaps[0][0], gaps[-1][1]
    gap_text = " e ".join(f"{a:%d/%m/%Y} a {b:%d/%m/%Y}" for a, b in gaps[:3]) + (" …" if len(gaps) > 3 else "")
    with st.container(border=True, key="missing_period"):
        text_col, btn_col = st.columns([3, 1.3], vertical_alignment="center")
        text_col.markdown(f"⚠️ Ainda não temos dados de **{gap_text}**; esse trecho do período aparecerá vazio.")
        with btn_col:
            if LOCAL_MODE:
                st.code(admin_command(gap_from, gap_to).replace(" --push", ""), language="bash")
            else:
                request_admin_popover(events.timestamp.max(), key="req_period", label="📥 Solicitar dados deste período",
                                      since=gap_from, until=gap_to, period=f"{gap_from:%d/%m/%Y} a {gap_to:%d/%m/%Y}",
                                      button_type="primary")

# Tutors of this channel come from config.TUTORS_BY_CHANNEL (matched by username).
_channel_tutors = {u.casefold(): n for u, n in TUTORS_BY_CHANNEL.get(channel_id, {}).items()}
for _uid, _uname in channel_events[["user_id", "username"]].drop_duplicates().itertuples(index=False):
    if str(_uname).casefold() in _channel_tutors:
        TUTOR_IDS.add(str(_uid))
        TUTOR_NAMES[str(_uid)] = _channel_tutors[str(_uname).casefold()]

participants = load_participants()

all_sessions, all_unmatched = channel_sessions(str(SOURCE_FILE.resolve()), stat.st_mtime, channel_id)
if not all_sessions.empty:
    all_sessions = all_sessions[all_sessions.duration_minutes >= float(minimum_minutes)].copy()
    all_sessions["is_tutor"] = all_sessions.user_id.astype(str).isin(TUTOR_IDS)

span_days = (end_date - start_date).days + 1
# Compare against the previous window of the same *elapsed* length, so an
# in-progress month (e.g. 1–23) is compared with 1–23 of the previous span.
effective_days = (min(end_date, today) - start_date).days + 1 if start_date <= today else span_days
prev_start = start_date - timedelta(days=span_days)
if start_date.day == 1 and end_date == month_bounds(start_date.year, start_date.month)[1]:
    # Whole month selected: compare with the previous calendar month.
    prev_start = month_bounds(*((start_date.year - 1, 12) if start_date.month == 1 else (start_date.year, start_date.month - 1)))[0]
prev_end = min(prev_start + timedelta(days=max(effective_days, 1) - 1), start_date - timedelta(days=1))


def in_period(df, a, b):
    return df[df.entry_date.between(a, b)] if not df.empty else df


period_sessions = in_period(all_sessions, start_date, end_date)
prev_sessions = in_period(all_sessions, prev_start, prev_end)

st.markdown(
    f'<div class="filters-bar" role="status" aria-label="Filtros aplicados">'
    f'<span class="lbl">Filtros aplicados:</span>'
    f'<span class="chip">📚 Curso: <b>{channel_label}</b></span>'
    f'<span class="chip">📅 Período: <b>{period_label(start_date, end_date)}</b></span>'
    f'<span class="chip">⏱️ Sessões ≥ <b>{int(minimum_minutes)} min</b></span>'
    f'<span class="chip muted">↔️ Comparação: {prev_start:%d/%m/%Y} a {prev_end:%d/%m/%Y}</span>'
    f'</div>', unsafe_allow_html=True)

# ------------------------------------------------------------
# Enrollment roster (spreadsheet) + clickable profiles
# ------------------------------------------------------------
_avatars = (channel_events[channel_events.avatar_url.astype(str).str.len() > 0]
            .groupby(channel_events.user_id.astype(str)).avatar_url.last())
_usernames = channel_events.groupby(channel_events.user_id.astype(str)).username.last()
ROSTER = pd.DataFrame()
if ENROLLMENTS_FILE.exists():
    ROSTER = load_enrollments(ENROLLMENTS_FILE.stat().st_mtime)
    ROSTER = ROSTER[ROSTER.channel_id == channel_id].copy()
    _key_to_uid = {}
    for _uid, _uname in _usernames.items():
        _meta = participants.get(_uid, {}) if isinstance(participants, dict) else {}
        for _alias in (_meta.get("global_name"), _meta.get("nickname")):
            if _alias:
                _key_to_uid.setdefault(discord_key(_alias), _uid)
    for _uid, _uname in _usernames.items():  # exact usernames win over display names
        _key_to_uid[discord_key(_uname)] = _uid
    ROSTER["user_id"] = ROSTER.discord_key.map(lambda k: _key_to_uid.get(k) if k else None)

PROFILE_HIDDEN = {"course", "channel_id", "discord", "discord_key", "user_id"}


def _roster_row(uid=None, dkey=None):
    if ROSTER.empty:
        return None
    hit = ROSTER[ROSTER.user_id == uid] if uid else ROSTER[ROSTER.discord_key == dkey]
    return hit.iloc[0] if not hit.empty else None


def _kv_table(row):
    items = [(k, v) for k, v in row.items() if k not in PROFILE_HIDDEN and str(v).strip() not in ("", "nan")]
    return pd.DataFrame(items, columns=["Campo", "Valor"])


def _monthly_fig(sess):
    m = sess.assign(M=sess.entry.dt.strftime("%Y-%m")).groupby("M").duration_minutes.sum() / 60
    labels = [f"{MONTHS_PT[int(x[5:]) - 1][:3]}/{x[2:4]}" for x in m.index]
    fig = go.Figure(go.Bar(x=labels, y=m.round(1).values, marker=dict(color=PRIMARY, cornerradius=4),
                           text=m.round(1).values, textposition="outside", cliponaxis=False,
                           hovertemplate="%{x}: <b>%{y} h</b><extra></extra>"))
    return fig, pd.DataFrame({"Mês": labels, "Horas": m.round(1).values})


def _weekday_fig(sess):
    w = sess.groupby(sess.entry.dt.weekday).duration_minutes.sum().reindex(range(7), fill_value=0) / 60
    fig = go.Figure(go.Bar(x=WEEKDAYS_PT, y=w.round(1).values, marker=dict(color=PRIMARY, cornerradius=4),
                           hovertemplate="%{x}: <b>%{y} h</b><extra></extra>"))
    return fig, pd.DataFrame({"Dia": WEEKDAYS_PT, "Horas": w.round(1).values})


def _overlap_by(person_sessions, others, label_of):
    """Minutes person_sessions overlapped with each user in `others` (grouped by user_id)."""
    rows = []
    for ouid, osess in others.groupby(others.user_id.astype(str)):
        mins = tutor_overlap(person_sessions, osess).sum()
        if mins > 0:
            rows.append({"Pessoa": label_of(ouid), "Horas juntos": round(mins / 60, 1),
                         "Dias juntos": int(person_sessions.loc[tutor_overlap(person_sessions, osess) > 0, "entry_date"].nunique())})
    return pd.DataFrame(rows, columns=["Pessoa", "Horas juntos", "Dias juntos"]).sort_values("Horas juntos", ascending=False)


@st.dialog("Perfil", width="large")
def show_profile(uid=None, dkey=None):
    uid = str(uid) if uid else None
    row = _roster_row(uid, dkey)
    if uid is None and row is not None and pd.notna(row.get("user_id")):
        uid = row["user_id"]
    tutor = bool(uid) and uid in TUTOR_IDS
    username = _usernames.get(uid, row["discord"] if row is not None else dkey) if uid else (row["discord"] if row is not None else dkey)
    meta = participants.get(uid, {}) if uid and isinstance(participants, dict) else {}
    full_name = TUTOR_NAMES.get(uid) or (row.get("Aluno") if row is not None else None) or meta.get("global_name") or username
    avatar = _avatars.get(uid, "") if uid else ""

    sess = all_sessions[all_sessions.user_id.astype(str) == uid].sort_values("entry") if uid and not all_sessions.empty else pd.DataFrame()
    psess = in_period(sess, start_date, end_date) if not sess.empty else sess

    def _rank(df):
        if not uid or df.empty:
            return None, 0
        tot = df[~df.is_tutor].groupby(df.user_id.astype(str)).duration_minutes.sum()
        if uid not in tot.index:
            return None, len(tot)
        return int(tot.rank(ascending=False, method="min")[uid]), len(tot)

    chips = [f"@{username}", channel_label, "🧑‍🏫 Tutor(a)" if tutor else "🎓 Aluno(a)"]
    if row is not None and row.get("Turma atual"):
        chips.append(row["Turma atual"])
    if row is not None and row.get("Semáforo"):
        chips.append({"Verde": "🟢", "Amarelo": "🟡", "Vermelho": "🔴"}.get(row["Semáforo"], "⚪") + " " + row["Semáforo"])
    if meta.get("joined_server_at"):
        chips.append(f"no servidor desde {datetime.fromisoformat(meta['joined_server_at']):%d/%m/%Y}")
    initials = "".join(w[0] for w in str(full_name).split()[:2]).upper() or "?"
    img = (f'<img src="{avatar}" alt="" onerror="this.style.visibility=\'hidden\'">' if avatar else f'<div class="pavatar">{initials}</div>')
    chip_html = "".join(f'<span class="pchip">{c}</span>' for c in chips)
    st.markdown(f'<div class="pcard">{img}<div><p class="pname">{full_name}</p><div class="pchips">{chip_html}</div></div></div>',
                unsafe_allow_html=True)

    def _tiles(items):
        html = "".join(f'<div class="ptile"><div class="plabel">{k}</div><div class="pvalue">{v}</div></div>' for k, v in items if v not in (None, ""))
        st.markdown(f'<div class="ptiles">{html}</div>', unsafe_allow_html=True)

    def _fmt_date(v):
        try:
            return pd.to_datetime(v).strftime("%d/%m/%Y")
        except (ValueError, TypeError):
            return v or None

    last_cl = f"{sess.entry.max():%d/%m/%Y %H:%M}" if not sess.empty else "Nunca"
    last_tutor = None
    if not sess.empty and not tutor:
        last = sess.tail(1)
        tt = all_sessions[all_sessions.is_tutor]
        names = [TUTOR_NAMES.get(t, t) for t, ts in tt.groupby(tt.user_id.astype(str)) if tutor_overlap(last, ts).sum() > 0]
        last_tutor = ", ".join(sorted(names)) or "Nenhum tutor presente"
    first_cl = f"{sess.entry.min():%d/%m/%Y}" if not sess.empty else "—"
    if row is not None:
        try:
            delay = int(float(row.get("Sprints de atraso") or 0))
        except ValueError:
            delay = 0
        try:
            prog = f"{float(row.get('Progresso na sprint')) * 100:.0f}%"
        except (TypeError, ValueError):
            prog = None
        on_track = "✅ Na sprint ideal" if delay <= 0 else f"⚠️ {delay} sprint{'s' if delay > 1 else ''} atrasado(a)"
        sprint = f"Sprint {row.get('Sprint do aluno')}" + (
            f"<br><small>{row.get('Turma atual') or 'a turma'} está na sprint {row.get('Sprint da turma')} (planilha)</small>"
            if row.get("Sprint da turma") else "")
        _tiles([("Gestor (SM)", row.get("Gestor (SM)")), ("E-mail", row.get("E-mail")),
                ("Sprint atual", sprint), ("Em dia com a turma?", on_track),
                ("Progresso na sprint", prog), ("Status do projeto", row.get("Status do projeto")),
                ("Dias desde o início", row.get("Dias desde o início")),
                ("Último acesso à plataforma", _fmt_date(row.get("Última atividade"))),
                ("Última presença no Co-learning", last_cl), ("Tutor na última sessão", last_tutor)])
        if row.get("Alertas"):
            alerts = [a.strip() for a in str(row["Alertas"]).split("·") if a.strip()]
            box = st.error if any("reprovad" in a.casefold() for a in alerts) else st.warning
            box("  \n".join(f"**🚩 {a}**" for a in alerts))

    if sess.empty:
        st.info("Nenhuma presença no Co-learning registrada neste canal para este Discord."
                + (" Confira se o Discord na planilha está escrito igual ao do servidor." if row is not None else ""))
    else:
        plabel = period_label(start_date, end_date)
        st.markdown(f"**📅 Período analisado: {plabel}** <small>({start_date:%d/%m/%Y} a {end_date:%d/%m/%Y}, alterável no menu lateral)</small>", unsafe_allow_html=True)
        rp, np_ = _rank(period_sessions)
        ra, na = _rank(all_sessions)
        k = st.columns(4)
        if tutor:
            k[0].metric(f"Horas no Co-learning em {plabel}", f"{psess.duration_minutes.sum() / 60:.1f} h", help=period_label(start_date, end_date))
            k[1].metric(f"Dias no Co-learning em {plabel}", psess.entry_date.nunique() if not psess.empty else 0)
        else:
            k[0].metric(f"🏆 Ranking em {plabel}", f"{rp}º de {np_}" if rp else "—", help=f"Posição por horas no Co-learning em {period_label(start_date, end_date)}.")
            k[1].metric("🏆 Ranking geral (todo o histórico)", f"{ra}º de {na}" if ra else "—", help="Posição por horas no Co-learning em todo o histórico.")
        k[2].metric("Horas no Co-learning (todo o histórico)", f"{sess.duration_minutes.sum() / 60:.1f} h")
        k[3].metric("Sessões no Co-learning", len(sess))
        k = st.columns(4)
        if not tutor:
            k[0].metric(f"Horas no Co-learning em {plabel}", f"{psess.duration_minutes.sum() / 60:.1f} h", help=period_label(start_date, end_date))
            k[1].metric(f"Dias no Co-learning em {plabel}", psess.entry_date.nunique() if not psess.empty else 0)
        k[2].metric("Primeira presença (no Co-learning)", first_cl)
        k[3].metric("Última presença (no Co-learning)", f"{sess.entry.max():%d/%m/%Y}")

    tabs = [] if sess.empty else ["📈 Presença", "🧑‍🏫 Alunos atendidos" if tutor else "🧑‍🏫 Tutores", "🗓️ Sessões no Co-learning"]
    if row is not None:
        tabs.append("📋 Curso")
    if meta:
        tabs.append("💬 Discord")
    if not tabs:
        return
    t = st.tabs(tabs)
    if not sess.empty:
        with t[0]:
            c1, c2 = st.columns(2)
            with c1:
                section("Horas no Co-learning por mês", "Histórico completo.")
                show_chart(*_monthly_fig(sess), key=f"pf_m_{uid}", height=260)
            with c2:
                section("Horas no Co-learning por dia da semana", "Histórico completo.")
                show_chart(*_weekday_fig(sess), key=f"pf_w_{uid}", height=260)
        with t[1]:
            if tutor:
                section("Alunos que mais participaram com este tutor", "Tempo em que aluno e tutor estiveram juntos no canal (histórico completo).")
                students = all_sessions[~all_sessions.is_tutor]
                top = _overlap_by(sess, students, lambda u: _usernames.get(u, u))
                st.caption(f"{len(top)} alunos atendidos no histórico.")
                st.dataframe(top.rename(columns={"Pessoa": "Aluno"}), hide_index=True, width="stretch", height=320)
            else:
                section("Tutores com quem mais participou", "Tempo em que o aluno esteve no canal junto com cada tutor (histórico completo).")
                tutors = all_sessions[all_sessions.is_tutor]
                top = _overlap_by(sess, tutors, lambda u: TUTOR_NAMES.get(u, u))
                if top.empty:
                    st.info("Ainda não coincidiu com nenhum tutor no canal.")
                else:
                    tot = sess.duration_minutes.sum() / 60
                    top["% do tempo"] = (top["Horas juntos"] / tot * 100).round(0)
                    st.dataframe(top.rename(columns={"Pessoa": "Tutor"}), hide_index=True, width="stretch", column_config={
                        "% do tempo": st.column_config.ProgressColumn("% do tempo do aluno", format="%d%%", min_value=0, max_value=100)})
        with t[2]:
            h = sess.sort_values("entry", ascending=False)
            st.dataframe(pd.DataFrame({"Data": h.entry.dt.strftime("%d/%m/%Y"), "Dia": h.entry.dt.weekday.map(lambda d: WEEKDAYS_PT[d]),
                                       "Entrada": h.entry.dt.strftime("%H:%M"), "Saída": h.exit.dt.strftime("%H:%M"),
                                       "Duração": h.duration_minutes.map(duration_label)}),
                         hide_index=True, width="stretch", height=320)
    if row is not None:
        with t[tabs.index("📋 Curso")]:
            st.dataframe(_kv_table(row), hide_index=True, width="stretch", height=420)
    if meta:
        with t[tabs.index("💬 Discord")]:
            roles = ", ".join(ROLE_LABELS.get(r, r) for r in meta.get("role_ids", [])) if meta.get("role_ids") else ""
            info = {"User ID": uid, "Username": username, "Nome de exibição": meta.get("global_name"),
                    "Apelido no servidor": meta.get("nickname"), "Cargos": roles,
                    "No servidor desde": meta.get("joined_server_at", "")[:10]}
            st.dataframe(pd.DataFrame([(k, v) for k, v in info.items() if v], columns=["Campo", "Valor"]), hide_index=True, width="stretch")


def clickable_table(df, key, link_col, uid_col=None, dkey_col=None, column_config=None, **kwargs):
    """st.dataframe whose `link_col` cells are link-style buttons that open the profile."""
    hidden = [c for c in (uid_col, dkey_col) if c]
    df = df.reset_index(drop=True)
    shown = df.drop(columns=hidden).copy()
    shown[link_col] = ":material/account_circle: _" + shown[link_col].astype(str) + "_"
    cfg = dict(column_config or {})
    cfg[link_col] = st.column_config.ButtonColumn(link_col, type="tertiary", key=f"{key}_click", pinned=True, alignment="left",
                                                  help="Clique para abrir o perfil")
    st.dataframe(shown, key=key, hide_index=True, column_config=cfg, **kwargs)
    click = st.session_state.get(f"{key}_click")
    if click is not None:
        r = df.iloc[int(click["row"])]
        show_profile(uid=r[uid_col] if uid_col and pd.notna(r[uid_col]) else None, dkey=r[dkey_col] if dkey_col else None)


tab_overview, tab_students, tab_tutors, tab_enroll = st.tabs(["📊 Visão geral", "🎓 Busca individual", "🧑‍🏫 Tutores", "📋 Matriculados"])

# ------------------------------------------------------------
# Overview
# ------------------------------------------------------------
with tab_overview:
    S = period_sessions[~period_sessions.is_tutor].copy() if not period_sessions.empty else period_sessions
    P = prev_sessions[~prev_sessions.is_tutor] if not prev_sessions.empty else prev_sessions
    T = period_sessions[period_sessions.is_tutor] if not period_sessions.empty else period_sessions

    def _stats(df):
        if df.empty:
            return dict(students=0, sessions=0, hours=0.0, avg=0.0)
        return dict(students=df.user_id.nunique(), sessions=len(df), hours=df.duration_minutes.sum() / 60,
                    avg=df.duration_minutes.mean())

    cur, prv = _stats(S), _stats(P)
    first_seen = (all_sessions[~all_sessions.is_tutor].groupby("user_id").entry_date.min()
                  if not all_sessions.empty else pd.Series(dtype=object))
    new_ids = set(first_seen[(first_seen >= start_date) & (first_seen <= end_date)].index)
    prev_new = int(((first_seen >= prev_start) & (first_seen <= prev_end)).sum()) if not first_seen.empty else 0

    k = st.columns(5)
    k[0].metric("Alunos ativos", cur["students"], delta=cur["students"] - prv["students"], help="Alunos (sem tutores) com ao menos uma sessão no período. Variação em relação ao período anterior de mesmo tamanho.")
    k[1].metric("Sessões", cur["sessions"], delta=cur["sessions"] - prv["sessions"])
    k[2].metric("Horas de estudo", f'{cur["hours"]:.1f} h', delta=f'{cur["hours"] - prv["hours"]:+.1f} h')
    k[3].metric("Duração média", duration_label(cur["avg"]), delta=f'{cur["avg"] - prv["avg"]:+.0f} min' if prv["sessions"] else None)
    k[4].metric("Novos alunos", len(new_ids), delta=len(new_ids) - prev_new, help="Alunos cuja primeira sessão no canal aconteceu neste período.")

    if S.empty:
        st.info("Nenhuma sessão de aluno no período selecionado. Experimente outro mês ou um atalho maior.")
    else:
        S["tutor_min"] = tutor_overlap(S, T)
        covered = S.tutor_min.sum() / S.duration_minutes.sum() * 100 if S.duration_minutes.sum() else 0
        daily_students = S.groupby("entry_date").user_id.nunique()
        peak_day = daily_students.idxmax()
        k2 = st.columns(5)
        k2[0].metric("Tempo com tutor presente", f"{covered:.0f}%", help="Parcela do tempo total dos alunos em que havia pelo menos um tutor no canal.")
        k2[1].metric("Tutores ativos", T.user_id.nunique() if not T.empty else 0, help=f"De {len(TUTOR_IDS)} tutores configurados para {channel_label}.")
        k2[2].metric("Alunos por dia (média)", f"{daily_students.mean():.1f}", help="Média de alunos distintos nos dias que tiveram atividade.")
        k2[3].metric("Dia mais movimentado", f"{peak_day:%d/%m}", help=f"{daily_students.max()} alunos distintos")
        k2[4].metric("Sessões por aluno", f'{cur["sessions"] / cur["students"]:.1f}')

        # Activity over time
        section("Atividade ao longo do período")
        metric_choice = st.segmented_control("Métrica", ["Alunos distintos", "Horas de estudo", "Sessões"], default="Alunos distintos", key="ov_metric", label_visibility="collapsed") or "Alunos distintos"
        weekly = span_days > 92
        grp = S.assign(bucket=pd.to_datetime(S.entry_date))
        if weekly:
            grp["bucket"] = grp.bucket.dt.to_period("W-SUN").dt.start_time
        agg = grp.groupby("bucket").agg(alunos=("user_id", "nunique"), sessoes=("user_id", "size"), horas=("duration_minutes", lambda m: round(m.sum() / 60, 1)))
        full_idx = pd.date_range(start_date, end_date, freq="D")
        if weekly:
            full_idx = full_idx.to_period("W-SUN").start_time.unique()
        agg = agg.reindex(full_idx, fill_value=0)
        col = {"Alunos distintos": "alunos", "Horas de estudo": "horas", "Sessões": "sessoes"}[metric_choice]
        fig = go.Figure(go.Bar(
            x=agg.index, y=agg[col], marker=dict(color=PRIMARY, cornerradius=4),
            customdata=np.stack([agg.alunos, agg.sessoes, agg.horas], axis=-1),
            hovertemplate=("Semana de %{x|%d/%m/%Y}" if weekly else "%{x|%a, %d/%m/%Y}") + "<br>Alunos: <b>%{customdata[0]}</b><br>Sessões: %{customdata[1]}<br>Horas: %{customdata[2]}<extra></extra>",
        ))
        fig.update_xaxes(tickformat="%d/%m")
        table = agg.reset_index(names="Data")
        table["Data"] = table["Data"].dt.strftime("%d/%m/%Y")
        show_chart(fig, table.rename(columns={"alunos": "Alunos", "sessoes": "Sessões", "horas": "Horas"}), key="ov_activity", height=300)
        if weekly:
            st.caption("Período longo: valores agrupados por semana.")

        c1, c2 = st.columns([3, 2])
        with c1:
            section("Quando os alunos estão no canal", "Média de alunos presentes por hora em cada dia da semana.")
            presence = hourly_presence(S)
            days = pd.Series(pd.date_range(start_date, end_date, freq="D").weekday).value_counts()
            hfig, htable = heatmap_fig(presence, days, "Alunos (média)")
            if hfig is not None:
                show_chart(hfig, htable, key="ov_heat", height=330)
        with c2:
            section("Duração das sessões")
            bins = [0, 15, 30, 60, 120, 240, np.inf]
            labels = ["< 15 min", "15–30 min", "30–60 min", "1–2 h", "2–4 h", "4 h +"]
            dist = pd.cut(S.duration_minutes, bins=bins, labels=labels, right=False).value_counts().reindex(labels, fill_value=0)
            pct = (dist / dist.sum() * 100).round(0)
            dfig = go.Figure(go.Bar(x=dist.values, y=labels, orientation="h", marker=dict(color=PRIMARY, cornerradius=4),
                                    text=[f"{p:.0f}%" for p in pct], textposition="outside", cliponaxis=False,
                                    hovertemplate="%{y}: <b>%{x}</b> sessões<extra></extra>"))
            dfig.update_yaxes(autorange="reversed", showgrid=False)
            dfig.update_xaxes(showgrid=True, gridcolor="rgba(128,128,128,0.18)")
            show_chart(dfig, pd.DataFrame({"Duração": labels, "Sessões": dist.values, "%": pct.values}), key="ov_dur", height=330)

        c3, c4 = st.columns(2)
        with c3:
            section("Novos × recorrentes por semana", "Alunos novos fizeram sua primeira sessão naquela semana.")
            wk = S.assign(week=pd.to_datetime(S.entry_date).dt.to_period("W-SUN").dt.start_time,
                          first=S.user_id.map(first_seen).map(pd.Timestamp))
            wk["is_new"] = wk["first"].dt.to_period("W-SUN").dt.start_time == wk.week
            wk = wk.drop_duplicates(["week", "user_id"]).groupby(["week", "is_new"]).size().unstack(fill_value=0).reindex(columns=[False, True], fill_value=0)
            nfig = go.Figure()
            nfig.add_trace(go.Bar(x=wk.index, y=wk[False], name="Recorrentes", marker=dict(color=SERIES[0]),
                                  hovertemplate="Semana de %{x|%d/%m}<br>Recorrentes: <b>%{y}</b><extra></extra>"))
            nfig.add_trace(go.Bar(x=wk.index, y=wk[True], name="Novos", marker=dict(color=SERIES[1], cornerradius=4),
                                  hovertemplate="Semana de %{x|%d/%m}<br>Novos: <b>%{y}</b><extra></extra>"))
            nfig.update_layout(barmode="stack")
            nfig.update_traces(marker_line=dict(width=1, color="rgba(255,255,255,0.8)"))
            nfig.update_xaxes(tickformat="%d/%m")
            wt = wk.reset_index(names="Semana").rename(columns={False: "Recorrentes", True: "Novos"})
            wt["Semana"] = wt["Semana"].dt.strftime("%d/%m/%Y")
            show_chart(nfig, wt, key="ov_new", height=300, legend=True)
        with c4:
            section("Engajamento dos alunos", "Quantos dias diferentes cada aluno esteve presente no período.")
            days_active = S.groupby("user_id").entry_date.nunique()
            eb = [1, 2, 4, 8, 16, np.inf]
            el = ["1 dia", "2–3 dias", "4–7 dias", "8–15 dias", "16+ dias"]
            eng = pd.cut(days_active, bins=eb, labels=el, right=False).value_counts().reindex(el, fill_value=0)
            efig = go.Figure(go.Bar(x=el, y=eng.values, marker=dict(color=PRIMARY, cornerradius=4), text=eng.values,
                                    textposition="outside", cliponaxis=False,
                                    hovertemplate="%{x}: <b>%{y}</b> alunos<extra></extra>"))
            show_chart(efig, pd.DataFrame({"Dias ativos": el, "Alunos": eng.values}), key="ov_eng", height=300)

        # Ranking
        section("Ranking de alunos no período", "Clique nos cabeçalhos para ordenar. Use a lupa da tabela para buscar.")
        rk = S.groupby(["user_id"]).agg(Aluno=("username", "last"), Dias=("entry_date", "nunique"), Sessões=("entry", "size"),
                                         Minutos=("duration_minutes", "sum"), Tutor_min=("tutor_min", "sum"),
                                         Última=("entry", "max")).reset_index()
        rk["Horas"] = (rk.Minutos / 60).round(1)
        rk["Média por sessão"] = (rk.Minutos / rk.Sessões).map(duration_label)
        rk["Com tutor (%)"] = (rk.Tutor_min / rk.Minutos * 100).round(0)
        rk["Última presença"] = rk["Última"].dt.strftime("%d/%m/%Y %H:%M")
        rk["Novo?"] = rk.user_id.isin(new_ids).map({True: "🌱 Novo", False: ""})
        rk = rk.sort_values("Horas", ascending=False).reset_index(drop=True)
        rk.insert(0, "#", range(1, len(rk) + 1))
        ranking = rk[["#", "Aluno", "Novo?", "Horas", "Dias", "Sessões", "Média por sessão", "Com tutor (%)", "Última presença"]]
        st.caption("👆 Clique no nome do aluno para abrir o perfil.")
        clickable_table(rk[["user_id"] + ranking.columns.tolist()], "rank_tbl", "Aluno", uid_col="user_id", width="stretch", height=420, column_config={
            "Horas": st.column_config.ProgressColumn("Horas", format="%.1f h", min_value=0, max_value=float(rk.Horas.max() or 1)),
            "Com tutor (%)": st.column_config.ProgressColumn("Com tutor", format="%d%%", min_value=0, max_value=100),
            "Dias": st.column_config.NumberColumn("Dias ativos"),
        })
        st.download_button("⬇️ Exportar ranking (CSV)", ranking.to_csv(index=False).encode("utf-8-sig"),
                           f"ranking_{channel_label.lower()}_{start_date}_{end_date}.csv", "text/csv")

        # ---------------- Comparison settings ----------------
        st.divider()
        section("🔁 Configurar comparação", "Escolha com qual período o período atual será comparado para identificar quem deixou de vir e a retenção de alunos.")
        cmp_options = {
            "Período anterior equivalente": None, "Mês anterior": 1, "Bimestre anterior": 2,
            "Trimestre anterior": 3, "Semestre anterior": 6, "Personalizado": "custom",
        }
        cc1, cc2 = st.columns([3, 1])
        with cc1:
            cmp_mode = st.segmented_control("Comparar com", list(cmp_options), default="Período anterior equivalente", key="cmp_mode") or "Período anterior equivalente"
        with cc2:
            min_cmp_sessions = st.number_input("Mín. de sessões no período de comparação", 1, 50, 2, key="cmp_min_sessions",
                                               help="Só conta como ‘frequente’ quem teve pelo menos essa quantidade de sessões no período de comparação.")
        months_back = cmp_options[cmp_mode]
        if months_back is None:
            cmp_start, cmp_end = prev_start, prev_end
        elif months_back == "custom":
            default_cmp = (prev_start, prev_end)
            picked_cmp = st.date_input("Período de comparação (clique na data inicial e depois na final)", value=default_cmp,
                                       format="DD/MM/YYYY", key="cmp_range")
            if isinstance(picked_cmp, (tuple, list)) and len(picked_cmp) == 2:
                cmp_start, cmp_end = picked_cmp
            else:
                cmp_start, cmp_end = default_cmp
                st.caption("Selecione também a data final; usando o período anterior equivalente enquanto isso.")
        else:
            # The N full calendar months immediately before the month in which the period starts.
            first_of_month = start_date.replace(day=1)
            cmp_start = (pd.Timestamp(first_of_month) - pd.DateOffset(months=months_back)).date()
            cmp_end = first_of_month - timedelta(days=1)
        C = in_period(all_sessions, cmp_start, cmp_end)
        C = C[~C.is_tutor] if not C.empty else C

        cmp_label = period_label(cmp_start, cmp_end)
        st.markdown(
            f'<div class="filters-bar" role="status" aria-label="Comparação aplicada">'
            f'<span class="lbl">Comparando:</span>'
            f'<span class="chip">📅 Atual: <b>{period_label(start_date, end_date)}</b></span>'
            f'<span class="chip">↔️ Comparação: <b>{cmp_label}</b></span>'
            f'<span class="chip">🔢 Frequente = <b>{int(min_cmp_sessions)}+ sessões</b></span></div>', unsafe_allow_html=True)

        cur_ids = set(S.user_id)
        cmp_counts = C.groupby("user_id").size() if not C.empty else pd.Series(dtype=int)
        frequent_ids = set(cmp_counts[cmp_counts >= min_cmp_sessions].index)
        cmp_ids = set(cmp_counts.index)
        retained = frequent_ids & cur_ids
        returned = cur_ids - cmp_ids - new_ids
        m = st.columns(4)
        m[0].metric("Alunos na comparação", len(cmp_ids), help=f"Alunos com sessão em {cmp_label}.")
        m[1].metric("Retenção dos frequentes", f"{len(retained) / len(frequent_ids) * 100:.0f}%" if frequent_ids else "—",
                    help=f"Dos {len(frequent_ids)} alunos frequentes na comparação, {len(retained)} voltaram no período atual.")
        m[2].metric("Deixaram de vir", len(frequent_ids - cur_ids), help="Frequentes na comparação sem nenhuma sessão no período atual.")
        m[3].metric("Retornaram", len(returned), help="Já tinham vindo antes, não apareceram no período de comparação e voltaram no período atual.")

        c5, c6 = st.columns(2)
        with c5:
            section("⚠️ Alunos que deixaram de vir", f"Tinham {int(min_cmp_sessions)}+ sessões em {cmp_label} e nenhuma no período atual.")
            if C.empty:
                st.caption("Sem sessões de alunos no período de comparação.")
            else:
                pc = C.groupby("user_id").agg(Aluno=("username", "last"), Sessões_antes=("entry", "size"), Horas_antes=("duration_minutes", lambda m: round(m.sum() / 60, 1)))
                gone = pc[(pc.Sessões_antes >= min_cmp_sessions) & ~pc.index.isin(S.user_id)].copy()
                if gone.empty:
                    st.success("Todos os alunos frequentes da comparação voltaram. 🎉")
                else:
                    last_seen = all_sessions[all_sessions.user_id.isin(gone.index)].groupby("user_id").entry.max()
                    gone["Última presença"] = last_seen.reindex(gone.index).dt.strftime("%d/%m/%Y")
                    gone = gone.sort_values("Sessões_antes", ascending=False).rename(columns={"Sessões_antes": "Sessões antes", "Horas_antes": "Horas antes"})
                    st.dataframe(gone, hide_index=True, width="stretch", height=300)
        with c6:
            section("🌱 Novos alunos no período", "Primeira sessão no canal dentro do período.")
            if not new_ids:
                st.caption("Nenhum aluno novo no período.")
            else:
                nw = rk[rk.user_id.isin(new_ids)].copy()
                nw["Primeira presença"] = nw.user_id.map(first_seen).map(lambda d: d.strftime("%d/%m/%Y"))
                st.dataframe(nw[["Aluno", "Primeira presença", "Sessões", "Horas", "Dias"]].sort_values("Primeira presença"),
                             hide_index=True, width="stretch", height=300)

# ------------------------------------------------------------
# Individual search
# ------------------------------------------------------------
with tab_students:
    activity = (period_sessions.groupby("username").duration_minutes.sum() if not period_sessions.empty else pd.Series(dtype=float))
    all_names = sorted(channel_events.username.unique(), key=lambda n: (-activity.get(n, 0), n.casefold()))
    tutor_usernames = {u for u in _channel_tutors}

    def _label(n):
        tag = " · 🧑‍🏫 tutor" if n.casefold() in tutor_usernames else ""
        mins = activity.get(n, 0)
        return f"{n}{tag}" + (f"  —  {duration_label(mins)} no período" if mins else "")

    username = st.selectbox("🔎 Buscar aluno ou tutor", all_names, index=None, format_func=_label, key="student_select",
                            placeholder="Digite parte do username…",
                            help="Lista ordenada por tempo no período selecionado. Digite para filtrar.")
    if not username:
        st.info("Escolha um participante acima para ver o histórico, os gráficos e o relatório em PDF. "
                f"{int((activity > 0).sum())} participantes têm presença em {period_label(start_date, end_date)}.")
    else:
        participant_events = channel_events[channel_events.username == username]
        user_id = str(participant_events.iloc[0]["user_id"])
        sessions = (period_sessions[period_sessions.user_id == user_id].sort_values("entry").copy()
                    if not period_sessions.empty else pd.DataFrame())
        user_is_tutor = is_tutor(user_id)

        avatar_url = ""
        avatar_values = participant_events.loc[participant_events.avatar_url.astype(str).str.len() > 0, "avatar_url"]
        if not avatar_values.empty:
            avatar_url = avatar_values.iloc[-1]
        meta = participants.get(user_id, {})
        if not meta.get("profile_source"):
            authorization_token = os.getenv("DISCORD_TOKEN", "").strip()
            if authorization_token and LOCAL_MODE:
                try:
                    with st.spinner(f"Consultando perfil de {username}…"):
                        participants = fetch_member_profile(user_id, username, authorization_token)
                    meta = participants.get(user_id, {})
                except (requests.RequestException, RuntimeError, ValueError, TypeError) as exc:
                    st.caption(f"Perfil do Discord indisponível: {exc}")
        display = TUTOR_NAMES.get(user_id) or meta.get("global_name") or meta.get("nickname") or username
        sub = f"@{username} · {channel_label}" + (" · 🧑‍🏫 Tutor(a)" if user_is_tutor else "")
        if meta.get("joined_server_at"):
            sub += f" · no servidor desde {datetime.fromisoformat(meta['joined_server_at']).strftime('%d/%m/%Y')}"
        img = f'<img src="{avatar_url}" alt="Avatar de {username}" onerror="this.style.display=\'none\'">' if avatar_url else ""
        st.markdown(f'<div class="profile">{img}<div><p class="username">{display}</p><div class="sub">{sub}</div></div></div>', unsafe_allow_html=True)

        count = len(sessions)
        total = float(sessions.duration_minutes.sum()) if count else 0.0
        days_present = sessions.entry_date.nunique() if count else 0
        c = st.columns(5)
        c[0].metric("Sessões", count)
        c[1].metric("Tempo total", duration_label(total))
        c[2].metric("Duração média", duration_label(total / count if count else 0))
        c[3].metric("Dias com presença", f"{days_present} de {span_days}")
        c[4].metric("Última entrada", sessions.entry.max().strftime("%d/%m %H:%M") if count else "—")

        if not count:
            st.info(f"Nenhuma sessão completa em {period_label(start_date, end_date)}. Tente ampliar o período no menu lateral.")
        else:
            preferred_day, preferred_shift, weekday_counts, shift_counts = preferred_patterns(sessions)
            c = st.columns(4)
            c[0].metric("📆 Dia preferido", preferred_day.capitalize())
            c[1].metric("🕒 Turno preferido", preferred_shift)
            if not user_is_tutor:
                tut = period_sessions[period_sessions.is_tutor]
                ov = tutor_overlap(sessions, tut).sum()
                c[2].metric("Tempo com tutor presente", f"{ov / total * 100:.0f}%")
                students_rank = period_sessions[~period_sessions.is_tutor].groupby("user_id").duration_minutes.sum().rank(ascending=False, method="min")
                c[3].metric("Posição no ranking", f"{int(students_rank.get(user_id, 0))}º de {len(students_rank)}", help="Por horas totais no período, entre alunos.")

            # Daily presence chart (replaces the old table)
            section("Presença por dia")
            daily = sessions.groupby("entry_date").agg(sessoes=("entry", "size"), minutos=("duration_minutes", "sum"))
            daily = daily.reindex(pd.date_range(start_date, end_date, freq="D").date, fill_value=0)
            dfig = go.Figure(go.Bar(
                x=pd.to_datetime(daily.index), y=(daily.minutos / 60).round(2), marker=dict(color=PRIMARY, cornerradius=4),
                customdata=np.stack([daily.sessoes, daily.minutos.map(duration_label)], axis=-1),
                hovertemplate="%{x|%a, %d/%m/%Y}<br>Tempo: <b>%{customdata[1]}</b><br>Sessões: %{customdata[0]}<extra></extra>",
            ))
            dfig.update_yaxes(ticksuffix=" h")
            dfig.update_xaxes(tickformat="%d/%m")
            dtable = daily[daily.sessoes > 0].reset_index(names="Data")
            dtable["Data"] = dtable["Data"].map(lambda d: d.strftime("%d/%m/%Y"))
            dtable["Tempo total"] = dtable.minutos.map(duration_label)
            show_chart(dfig, dtable[["Data", "sessoes", "Tempo total"]].rename(columns={"sessoes": "Sessões"}), key="st_daily", height=280)

            # Session timeline
            section("Histórico de sessões", "Cada barra mostra quando a pessoa entrou e saiu do canal naquele dia.")
            tl = sessions.copy()
            tl["day"] = tl.entry.dt.strftime("%d/%m (%a)")
            tl["start_h"] = tl.entry.dt.hour + tl.entry.dt.minute / 60 + tl.entry.dt.second / 3600
            # Sessions crossing midnight are clipped at 24h for display.
            tl["len_h"] = np.minimum(tl.duration_minutes / 60, 24 - tl.start_h)
            order = tl.drop_duplicates("day").day.tolist()
            tfig = go.Figure(go.Bar(
                y=tl.day, x=tl.len_h, base=tl.start_h, orientation="h", marker=dict(color=PRIMARY, cornerradius=4),
                customdata=np.stack([tl.entry.dt.strftime("%H:%M"), tl.exit.dt.strftime("%H:%M"), tl.duration_minutes.map(duration_label)], axis=-1),
                hovertemplate="%{y}<br>%{customdata[0]} → %{customdata[1]}<br>Duração: <b>%{customdata[2]}</b><extra></extra>",
            ))
            lo = max(0, int(tl.start_h.min()) - 1)
            hi = min(24, int((tl.start_h + tl.len_h).max()) + 2)
            tfig.update_xaxes(range=[lo, hi], tickvals=list(range(lo, hi + 1)), ticktext=[f"{h:02d}h" for h in range(lo, hi + 1)],
                              showgrid=True, gridcolor="rgba(128,128,128,0.15)")
            tfig.update_yaxes(categoryorder="array", categoryarray=order[::-1], showgrid=False)
            show_chart(tfig, None, key="st_timeline", height=min(900, max(220, 26 * len(order) + 60)))
            hist = pd.DataFrame({"Data": sessions.entry.dt.strftime("%d/%m/%Y"), "Dia": sessions.entry.dt.weekday.map(lambda w: WEEKDAYS_PT[w]),
                                 "Entrada": sessions.entry.dt.strftime("%H:%M"), "Saída": sessions.exit.dt.strftime("%H:%M"),
                                 "Duração (min)": sessions.duration_minutes.round(0).astype(int)})
            with st.expander(f"📋 Tabela de sessões ({len(hist)})"):
                st.dataframe(hist, hide_index=True, width="stretch", column_config={
                    "Duração (min)": st.column_config.ProgressColumn("Duração", format="%d min", min_value=0, max_value=int(hist["Duração (min)"].max() or 1))})
                st.download_button("⬇️ Exportar sessões (CSV)", hist.to_csv(index=False).encode("utf-8-sig"),
                                   f"presenca_{username}_{channel_label.lower()}_{start_date}_{end_date}.csv", "text/csv")

            p1, p2 = st.columns(2)
            with p1:
                section("Sessões por dia da semana")
                wfig = go.Figure(go.Bar(x=WEEKDAYS_PT, y=weekday_counts.values, marker=dict(color=PRIMARY, cornerradius=4),
                                        hovertemplate="%{x}: <b>%{y}</b> sessões<extra></extra>"))
                show_chart(wfig, pd.DataFrame({"Dia": WEEKDAYS_PT, "Sessões": weekday_counts.values}), key="st_wd", height=240)
            with p2:
                section("Sessões por turno")
                sfig = go.Figure(go.Bar(x=SHIFTS, y=shift_counts.values, marker=dict(color=PRIMARY, cornerradius=4),
                                        hovertemplate="%{x}: <b>%{y}</b> sessões<extra></extra>"))
                show_chart(sfig, pd.DataFrame({"Turno": SHIFTS, "Sessões": shift_counts.values}), key="st_shift", height=240)

            if user_is_tutor:
                slots, compliance_rows, compliance = tutor_compliance(sessions, start_date, end_date)
                if slots.empty:
                    st.info("Ainda não há histórico suficiente para inferir uma agenda recorrente (mínimo: 4 semanas com 70% de recorrência). Tente um período maior.")
                else:
                    render_compliance(compliance_rows, slots, compliance, "individual")

        report_payload = build_pdf_report(username, user_id, channel_label, channel_id, start_date, end_date,
                                          sessions if count else pd.DataFrame(columns=["entry", "exit", "duration_minutes", "user_id", "username", "channel_id"]),
                                          len(channel_events))
        st.download_button("📄 Baixar relatório PDF", data=report_payload,
                           file_name=f"relatorio_presenca_{username}_{channel_label.lower()}_{start_date:%Y%m%d}_{end_date:%Y%m%d}.pdf",
                           mime="application/pdf", type="primary")

        if show_unmatched:
            u = all_unmatched[all_unmatched.user_id.astype(str) == user_id].copy() if not all_unmatched.empty else pd.DataFrame()
            if u.empty:
                st.success("Nenhum evento sem par para este participante.")
            else:
                u["Horário"] = u.timestamp.map(lambda x: x.strftime("%d/%m/%Y %H:%M:%S"))
                st.dataframe(u[["Horário", "action", "issue"]].rename(columns={"action": "Ação", "issue": "Problema"}), width="stretch", hide_index=True)

# ------------------------------------------------------------
# Tutors
# ------------------------------------------------------------
with tab_tutors:
    if not TUTOR_IDS:
        st.info(f"Nenhum tutor de {channel_label} configurado em config.TUTORS_BY_CHANNEL apareceu nos eventos deste canal.")
    else:
        T = period_sessions[period_sessions.is_tutor] if not period_sessions.empty else pd.DataFrame()
        S_all = period_sessions[~period_sessions.is_tutor] if not period_sessions.empty else pd.DataFrame()
        rows, details = [], {}
        for uid in sorted(TUTOR_IDS):
            ts = T[T.user_id == uid] if not T.empty else pd.DataFrame(columns=["duration_minutes", "entry"])
            slots, detail, comp = tutor_compliance(ts, start_date, end_date) if not ts.empty else (pd.DataFrame(), pd.DataFrame(), {"expected": 0, "matched": 0, "rate": None, "late": 0, "missed": 0})
            details[uid] = (slots, detail, comp)
            # Students who overlapped with this tutor.
            helped = 0
            if not ts.empty and not S_all.empty:
                helped = int((tutor_overlap(S_all, ts) > 0).groupby(S_all.user_id).any().sum())
            name = TUTOR_NAMES.get(uid, uid)
            rows.append({"uid": uid, "Tutor": name, "Sessões": len(ts),
                         "Horas": round(float(ts.duration_minutes.sum()) / 60, 1) if len(ts) else 0.0,
                         "Dias ativos": ts.entry_date.nunique() if len(ts) else 0,
                         "Alunos atendidos": helped,
                         "Cumprimento (%)": round(comp["rate"]) if comp["rate"] is not None else None,
                         "Atrasos": comp["late"], "Ausências": comp["missed"],
                         "Última presença": ts.entry.max().strftime("%d/%m/%Y %H:%M") if len(ts) else "—"})
        tdf = pd.DataFrame(rows).sort_values("Horas", ascending=False)
        st.caption(f"Tutores de {channel_label} definidos em config.py. ‘Alunos atendidos’ = alunos que estiveram no canal ao mesmo tempo que o tutor.")
        st.caption("👆 Clique no nome do tutor para abrir o perfil.")
        clickable_table(tdf, "tutor_tbl", "Tutor", uid_col="uid", width="stretch", column_config={
            "Horas": st.column_config.ProgressColumn("Horas", format="%.1f h", min_value=0, max_value=float(tdf.Horas.max() or 1)),
            "Cumprimento (%)": st.column_config.ProgressColumn("Cumprimento estimado", format="%d%%", min_value=0, max_value=100),
        })
        st.download_button("⬇️ Exportar painel de tutores (CSV)", tdf.drop(columns="uid").to_csv(index=False).encode("utf-8-sig"), "painel_tutores.csv", "text/csv")

        if not T.empty:
            section("Horas por semana", "Horas no canal por tutor em cada semana do período.")
            wk = T.assign(week=pd.to_datetime(T.entry_date).dt.to_period("W-SUN").dt.start_time)
            weeks = pd.date_range(start_date, end_date, freq="D").to_period("W-SUN").start_time.unique()
            wfig = go.Figure()
            wtab = pd.DataFrame({"Semana": weeks.strftime("%d/%m/%Y")})
            for i, uid in enumerate(sorted(TUTOR_IDS, key=lambda u: TUTOR_NAMES.get(u, u))):
                series = (wk[wk.user_id == uid].groupby("week").duration_minutes.sum() / 60).reindex(weeks, fill_value=0).round(1)
                name = TUTOR_NAMES.get(uid, uid)
                wtab[name] = series.values
                wfig.add_trace(go.Scatter(x=weeks, y=series.values, name=name, mode="lines+markers",
                                          line=dict(width=2, color=SERIES[i % len(SERIES)]), marker=dict(size=8),
                                          hovertemplate=f"{name}<br>Semana de %{{x|%d/%m}}: <b>%{{y}} h</b><extra></extra>"))
            wfig.update_yaxes(ticksuffix=" h")
            wfig.update_xaxes(tickformat="%d/%m")
            wfig.update_layout(hovermode="x unified")
            show_chart(wfig, wtab, key="tut_week", height=320, legend=True)

        section("Detalhar tutor")
        chosen = st.selectbox("Tutor", tdf.uid.tolist(), format_func=lambda u: TUTOR_NAMES.get(u, u), key="tutor_detail", label_visibility="collapsed")
        slots, detail, comp = details[chosen]
        if slots.empty:
            st.info("Histórico insuficiente no período para inferir horários fixos (mínimo: 4 semanas). Use um período maior, como ‘📅 Período’ -> ‘Atalhos’ -> ‘Últimos 90 dias’.")
        else:
            render_compliance(detail, slots, comp, "tutors")
        st.caption("A agenda é inferida automaticamente pela recorrência; valide com a escala oficial antes de usar para avaliação de desempenho.")

with st.expander("ℹ️ Como interpretar os dados"):
    st.markdown(
        "- **Entrada/saída** são os horários registrados pelo bot para eventos `joined` e `left` (UTC−3).\n"
        "- **Alunos** excluem os tutores configurados em `config.py` para o curso selecionado.\n"
        "- **Tempo com tutor presente** considera a sobreposição entre a sessão do aluno e as sessões dos tutores no mesmo canal.\n"
        "- A **comparação** usa o período imediatamente anterior, com o mesmo número de dias.\n"
        "- A agenda de tutores é inferida por recorrência em semanas distintas; ‘atraso provável’ e ‘ausência aparente’ são sinais para revisão, não conclusões.\n"
        "- Eventos sem par correspondente não recebem horários inventados.")
st.caption(f"Fonte: {SOURCE_FILE.name} · {len(events):,} eventos reconhecidos · perfis em {PARTICIPANTS_FILE.name}".replace(",", "."))


# ------------------------------------------------------------
# Enrollments (spreadsheet x Discord)
# ------------------------------------------------------------
with tab_enroll:
    if not ENROLLMENTS_FILE.exists():
        st.info("Planilha de matriculados ainda não baixada. Defina GOOGLE_COOKIE no .env e clique em "
                "“Atualizar dados do Discord” (ou rode `python fetch_enrollments.py`).")
    elif ROSTER.empty:
        st.info(f"Nenhuma aba da planilha está associada a {channel_label} (config.ENROLLMENT_TABS).")
    else:
        roster = ROSTER.copy()
        if "Progresso na sprint" in roster.columns:
            roster["Progresso na sprint"] = pd.to_numeric(roster["Progresso na sprint"], errors="coerce").map(lambda x: f"{x * 100:.0f}%" if pd.notna(x) else "")
        P = period_sessions[~period_sessions.is_tutor] if not period_sessions.empty else pd.DataFrame(columns=["user_id", "username", "entry", "entry_date", "duration_minutes"])
        A = all_sessions[~all_sessions.is_tutor] if not all_sessions.empty else P
        per = P.groupby(P.user_id.astype(str)).agg(Dias=("entry_date", "nunique"), Sessões=("entry", "size"), Minutos=("duration_minutes", "sum"))
        last_all = A.groupby(A.user_id.astype(str)).entry.max()

        roster["Horas"] = (roster.user_id.map(per.Minutos).fillna(0) / 60).round(1)
        roster["Dias"] = roster.user_id.map(per.Dias).fillna(0).astype(int)
        roster["Sessões"] = roster.user_id.map(per.Sessões).fillna(0).astype(int)
        roster["Última presença (geral)"] = roster.user_id.map(last_all).map(lambda t: t.strftime("%d/%m/%Y %H:%M") if pd.notna(t) else "—")
        roster["Situação"] = [
            "⚪ Sem Discord na planilha" if not k else
            "🔴 Não encontrado no canal" if pd.isna(u) else
            "🟢 Presente no período" if d > 0 else "🟡 Ausente no período"
            for k, u, d in zip(roster.discord_key, roster.user_id, roster.Dias)
        ]

        k = st.columns(4)
        k[0].metric("Matriculados", len(roster))
        k[1].metric("Encontrados no Discord", int(roster.user_id.notna().sum()), help="Já entraram neste canal alguma vez.")
        k[2].metric("Presentes no período", int((roster.Dias > 0).sum()))
        k[3].metric("Nunca vistos no canal", int((roster.discord_key != "").sum() - roster.user_id.notna().sum()))

        section("Matriculados × presença", f"Período {period_label(start_date, end_date)}. Cruzamento pela coluna Discord da(s) aba(s) {', '.join(roster.course.unique())}.")
        f1, f2 = st.columns([2, 1])
        q = f1.text_input("🔎 Buscar", key="enroll_q", placeholder="Nome, e-mail ou Discord…")
        filt = f2.multiselect("Situação", sorted(roster["Situação"].unique()), key="enroll_filter")
        view = roster
        if filt:
            view = view[view["Situação"].isin(filt)]
        if q.strip():
            needle = q.strip().casefold()
            hay = (view.get("Aluno", "").astype(str) + " " + view.get("E-mail", "").astype(str) + " " + view.discord.astype(str)).str.casefold()
            view = view[hay.str.contains(needle, regex=False) | view.discord_key.str.contains(discord_key(q), regex=False)]
        extra = [c for c in roster.columns if c not in {"course", "channel_id", "discord", "discord_key", "user_id", "Aluno",
                                                        "Horas", "Dias", "Sessões", "Última presença (geral)", "Situação"}]
        name_col = ["Aluno"] if "Aluno" in roster.columns else []
        view = view[["user_id", "discord_key", "Situação"] + name_col + ["discord", "Horas", "Dias", "Sessões", "Última presença (geral)"] + extra]
        view = view.rename(columns={"discord": "Discord"}).sort_values(["Horas", "Discord"], ascending=[False, True]).reset_index(drop=True)
        st.caption(f"{len(view)} de {len(roster)} alunos · 👆 clique no Discord para abrir o perfil.")
        clickable_table(view, "enroll_tbl", "Discord", uid_col="user_id", dkey_col="discord_key", width="stretch", height=460, column_config={
            "Horas": st.column_config.ProgressColumn("Horas", format="%.1f h", min_value=0, max_value=float(roster.Horas.max() or 1)),
        })
        st.download_button("⬇️ Exportar cruzamento (CSV)", view.drop(columns=["user_id", "discord_key"]).to_csv(index=False).encode("utf-8-sig"),
                           f"matriculados_{channel_label.lower()}_{start_date}_{end_date}.csv", "text/csv")

        enrolled = set(roster.user_id.dropna())
        outsiders = P[~P.user_id.astype(str).isin(enrolled)]
        if not outsiders.empty:
            section("Presentes no canal que não estão na planilha", "Podem ser alunos de outra turma ou com o Discord escrito diferente na planilha.")
            ox = outsiders.groupby(outsiders.user_id.astype(str)).agg(Discord=("username", "last"), Dias=("entry_date", "nunique"),
                                                                       Minutos=("duration_minutes", "sum")).reset_index()
            ox["Horas"] = (ox.pop("Minutos") / 60).round(1)
            clickable_table(ox.sort_values("Horas", ascending=False), "outsiders_tbl", "Discord", uid_col="user_id", width="stretch")
