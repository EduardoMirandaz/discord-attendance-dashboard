"""Refresh all data in one go (the command the admin pastes from the Discord request).

  1. fetch new Discord messages (and, with --since, older history down to that date)
  2. download the enrollment spreadsheet and rebuild the roster (needs GOOGLE_COOKIE)
  3. rebuild data/voice_events.csv.gz from the raw archive
  4. with --push: commit data/ and push, so the cloud app picks up the new data
  5. with --notify EMAIL: build the requester's 'data ready' e-mail in outbox/ (see notify_email.py)

Reads DISCORD_TOKEN / GOOGLE_COOKIE from .env.

  python update_data.py [--since AAAA-MM-DD [--until AAAA-MM-DD]] [--push] [--notify EMAIL [--name NOME]]
"""
import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_dotenv(path=ROOT / ".env"):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip().removeprefix("export ").strip(), value.strip().strip("'\""))


def step(title):
    print(f"\n=== {title} ===", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", type=lambda v: datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=timezone.utc),
                        help="Buscar também mensagens antigas desde esta data (AAAA-MM-DD)")
    parser.add_argument("--until", type=lambda v: datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=timezone.utc),
                        help="Com --since: buscar só esse intervalo (AAAA-MM-DD, inclusive), sem atualizar o resto")
    parser.add_argument("--push", action="store_true", help="Commit + push de data/ para atualizar o app na nuvem")
    parser.add_argument("--notify", metavar="EMAIL", help="E-mail de quem pediu: gera o e-mail de aviso em outbox/ para você enviar")
    parser.add_argument("--name", default="", help="Nome de quem pediu (opcional, usado no e-mail)")
    args = parser.parse_args()
    if args.until and not args.since:
        parser.error("--until precisa de --since")

    os.chdir(ROOT)
    load_dotenv()

    from voice_data import DATA_FILE, RAW_MESSAGES_FILE, read_events, write_compact
    previous_until = read_events(DATA_FILE).timestamp.max() if DATA_FILE.exists() else None

    step("1/3 Mensagens do Discord")
    import extract_messages  # needs DISCORD_TOKEN at import time
    extract_messages.main(args.since, args.until)

    step("2/3 Planilha de matriculados")
    if os.getenv("GOOGLE_COOKIE"):
        import fetch_enrollments
        fetch_enrollments.main()
    else:
        print("GOOGLE_COOKIE não definido no .env; planilha não atualizada.")

    step("3/3 Dataset compacto")
    events = read_events(RAW_MESSAGES_FILE)
    compact = write_compact(events)
    if len(compact):
        print(f"{len(compact)} eventos de voz, de {compact.timestamp.min()[:10]} a {compact.timestamp.max()[:10]} -> {DATA_FILE}")

    if args.push:
        step("Publicando")
        subprocess.run(["git", "add", "data/"], check=True)
        if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
            print("Nada mudou em data/; nada a publicar.")
        else:
            msg = "Update attendance data" + (f" (since {args.since:%Y-%m-%d})" if args.since else "") \
                + (f" (until {args.until:%Y-%m-%d})" if args.until else "")
            subprocess.run(["git", "commit", "-m", msg], check=True)
            subprocess.run(["git", "push"], check=True)
    if args.notify:
        step("Avisando quem pediu")
        import notify_email
        today = datetime.now(timezone.utc).date()
        start = args.since.date() if args.since else (previous_until.date() if previous_until is not None else events.timestamp.min().date())
        end = args.until.date() if args.until else today
        summary = notify_email.summarize(events, start, end)
        print(notify_email.save(notify_email.build_message(args.notify, args.name, summary)))
        if not args.push:
            print("Atenção: sem --push o app na nuvem ainda não tem estes dados.")
    print("\nPronto ✅")


if __name__ == "__main__":
    sys.exit(main())
