"""Generate a synthetic (fake) dataset so the dashboard can run without Discord access.

Writes data/voice_events.csv.gz, data/enrollments.csv.gz and data/coverage.json
with the same schema produced by update_data.py. All names, e-mails and IDs are fictional.

    python scripts/generate_demo_data.py
"""
import json
import random
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from config import TUTORS_BY_CHANNEL  # noqa: E402
from voice_data import BRAZIL_TZ, VOICE_CHANNELS  # noqa: E402

random.seed(42)
START, END = date(2026, 1, 5), date(2026, 11, 27)
FIRST = ["Ana", "Bruno", "Camila", "Daniel", "Eduarda", "Felipe", "Gabriela", "Hugo", "Isabela", "João",
         "Larissa", "Marcos", "Natália", "Otávio", "Paula", "Rafael", "Sofia", "Tiago", "Vitória", "Lucas",
         "Beatriz", "Caio", "Débora", "Enzo", "Flávia", "Gustavo", "Helena", "Igor", "Júlia", "Kauê"]
LAST = ["Silva", "Souza", "Oliveira", "Pereira", "Costa", "Ferreira", "Almeida", "Carvalho", "Gomes",
        "Martins", "Barbosa", "Ribeiro", "Araújo", "Cardoso", "Teixeira", "Moreira", "Correia", "Pinto"]
COURSE = {"QA": "qa-engineer", "Dados": "data-analyst", "DEV": "web-developer"}
TAB = {"QA": "QA", "Dados": "DA", "DEV": "Web"}

_next_id = iter(range(200000000000000000, 300000000000000000, 7919))
events, roster = [], []


def emit(uid, name, cid, start, minutes):
    end = start + timedelta(minutes=minutes)
    for action, ts in (("joined", start), ("left", end)):
        events.append({"user_id": uid, "username": name, "avatar_url": "", "channel_id": cid,
                       "action": action, "timestamp": ts.isoformat(), "message_id": str(next(_next_id))})


def days():
    d = START
    while d <= END:
        yield d
        d += timedelta(days=1)


for label, cid in VOICE_CHANNELS.items():
    # Tutors: on duty most weekdays, long evening shifts.
    for handle in TUTORS_BY_CHANNEL.get(cid, {}):
        uid = str(next(_next_id))
        for d in days():
            if d.weekday() < 5 and random.random() < 0.7:
                start = datetime(d.year, d.month, d.day, random.choice([14, 18, 19]), random.randint(0, 20), tzinfo=BRAZIL_TZ)
                emit(uid, handle, cid, start, random.randint(70, 115))
    # Students: varied engagement profiles.
    for i in range(random.randint(45, 70)):
        first, last = random.choice(FIRST), random.choice(LAST)
        handle = f"{first.lower()}{random.choice(['', '_', '.'])}{last.lower()}{random.randint(1, 99)}"
        handle = unicodedata.normalize("NFKD", handle).encode("ascii", "ignore").decode()
        uid = str(next(_next_id))
        engagement = random.choice([0, 0.02, 0.05, 0.08, 0.15, 0.3])  # 0 = enrolled but never joined
        joined_at = START + timedelta(days=random.randint(0, 200))
        last_day = joined_at
        for d in days():
            if d < joined_at or not engagement:
                continue
            p = engagement * (1.4 if d.weekday() < 5 else 0.5)
            if random.random() < p:
                hour = random.choices([9, 14, 19, 20, 21], weights=[1, 2, 4, 3, 2])[0]
                start = datetime(d.year, d.month, d.day, hour, random.randint(0, 59), tzinfo=BRAZIL_TZ)
                emit(uid, handle, cid, start, random.randint(10, 110))
                last_day = d
        if random.random() < 0.85:  # most students also appear in the enrollment sheet
            inactive = (END - last_day).days
            sprint = random.randint(1, 10)
            behind = max(0, random.randint(-1, 4))
            roster.append({
                "course": TAB[label], "channel_id": cid, "discord": handle, "discord_key": handle,
                "Semáforo": "Vermelho" if inactive > 14 else "Amarelo" if inactive > 6 else "Verde",
                "Aluno": f"{first} {last}", "Dias sem acessar": inactive,
                "Última atividade": f"{last_day} 00:00:00", "Gestor (SM)": random.choice(["Equipe A", "Equipe B"]),
                "Turma atual": f"{COURSE[label]}_cohort_{random.randint(30, 38)}", "Turma inicial": "",
                "Situação da turma": "Ativa", "Fim da turma": "2027-03-01 00:00:00",
                "E-mail": f"{handle}@example.com", "Sprint do aluno": sprint, "Sprint da turma": sprint + behind,
                "Sprints de atraso": behind, "Progresso na sprint": round(random.random(), 2),
                "Status do projeto": random.choice(["Não iniciado", "Em andamento", "Entregue"]),
                "Ritmo": random.choice(["Baixo", "Médio", "Alto"]), "Alertas": "",
                "Status (Traffic Light)": "", "Dias ativos (7d)": random.randint(0, 7),
                "Dias desde o início": (END - joined_at).days, "Acesso pago": True,
                "Curso": COURSE[label], "LMS": "Abrir",
            })

data = ROOT / "data"
data.mkdir(exist_ok=True)
pd.DataFrame(events).to_csv(data / "voice_events.csv.gz", index=False, compression="gzip")
pd.DataFrame(roster).to_csv(data / "enrollments.csv.gz", index=False, compression="gzip")
(data / "coverage.json").write_text(json.dumps([[START.isoformat(), END.isoformat()]], indent=1))
print(f"{len(events)} voice events, {len(roster)} enrolled students -> {data}")
