# 🎙️ Discord Voice Attendance Dashboard

Painel em **Streamlit** que mede a presença de alunos e tutores em canais de voz do Discord usados como
salas de estudo ("co-learning"). Os dados vêm dos logs de entrada/saída que o bot **Dyno** publica num canal de texto;
o painel transforma esses eventos em sessões, métricas, rankings e relatórios.

> **Dados de demonstração:** todos os nomes, e-mails e IDs deste repositório são fictícios, gerados por
> [`scripts/generate_demo_data.py`](scripts/generate_demo_data.py). Nenhum dado real de alunos é publicado.

## Screenshots

| Visão geral | Busca individual |
|---|---|
| ![Visão geral](docs/screenshots/01-visao-geral.png) | ![Busca individual](docs/screenshots/02-busca-individual.png) |
| **Tutores** | **Matriculados × presença** |
| ![Tutores](docs/screenshots/03-tutores.png) | ![Matriculados](docs/screenshots/04-matriculados.png) |

## Funcionalidades

- **Visão geral** – alunos ativos, sessões, horas de estudo e comparação automática com o período anterior.
- **Busca individual** – histórico de cada pessoa (linha do tempo das sessões, dia/turno preferido, ranking, tempo com tutor) e **relatório em PDF**.
- **Tutores** – horas por semana, alunos atendidos e inferência da agenda recorrente de cada tutor.
- **Matriculados** – cruzamento da planilha de matrículas com a presença no Discord (quem nunca apareceu, quem está no canal mas fora da planilha).
- **Pipeline de dados incremental** – coleta paginada da API do Discord, controle de cobertura de períodos (`coverage.json`) e dataset compacto versionado (`csv.gz`) para o deploy em nuvem.
- **Pedidos de atualização** – no modo nuvem, o usuário solicita um período via webhook do Discord; o administrador recebe o comando pronto e um e-mail de aviso é gerado ao final.

## Como funciona

```
Canal de logs (Dyno) ──► extract_messages.py ──► JSON bruto ──► voice_data.py ──► data/voice_events.csv.gz ──┐
Planilha de matrículas ──► fetch_enrollments.py ──► data/enrollments.csv.gz ─────────────────────────────────┴──► app.py
```

Eventos `joined`/`left` são pareados por usuário e canal em sessões; sessões sem saída registrada são limitadas a 2 h.

| Arquivo | Função |
|---|---|
| `app.py` | Painel Streamlit |
| `voice_data.py` | Parsing dos eventos de voz e geração do dataset compacto |
| `extract_messages.py` | Coleta incremental das mensagens do canal de logs |
| `fetch_enrollments.py` | Download da planilha de matrículas |
| `update_data.py` | Orquestra a atualização completa (`--since`, `--push`, `--notify`) |
| `notify_email.py` | Gera o e-mail de "dados prontos" |
| `config.py` | Canais, tutores e abas da planilha |
| `scripts/generate_demo_data.py` | Gera o dataset fictício |

## Rodando localmente (dados de demonstração)

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/generate_demo_data.py   # opcional: os dados de demo já estão em data/
.venv/bin/streamlit run app.py
```

Para usar dados reais, ajuste os IDs em `config.py` / `voice_data.py` e defina `DISCORD_TOKEN`
(e opcionalmente `ENROLLMENT_SHEET_ID`, `GOOGLE_COOKIE`, `DISCORD_WEBHOOK_URL`, `APP_URL`) num `.env`.

## Stack

Python · Streamlit · pandas · Plotly · ReportLab · API REST do Discord
