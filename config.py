import os

# ============================================================
# Configuration
# ============================================================

# Tutors per voice channel (Discord username -> real name).
# Used by student_search_app.py to identify tutors in each channel.
TUTORS_BY_CHANNEL: dict[str, dict[str, str]] = {
    # QA
    "100000000000000001": {"ana.tutora": "Ana Ribeiro", "bruno_qa": "Bruno Lima"},
    # Dados
    "100000000000000002": {"carla.dados": "Carla Mendes", "diego_data": "Diego Rocha"},
    # DEV
    "100000000000000003": {"eduardo.dev": "Eduardo Nunes", "fernanda_web": "Fernanda Alves"},
}

# Enrollment spreadsheet (fetch_enrollments.py): tab name -> voice channel ID.
ENROLLMENT_SHEET_ID = os.getenv("ENROLLMENT_SHEET_ID", "")
ENROLLMENT_TABS: dict[str, str] = {
    "QA": "100000000000000001",
    "Web": "100000000000000003",  # DEV
    "DA": "100000000000000002",   # Dados
    "DS": "100000000000000002",   # Dados
}
