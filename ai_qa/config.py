"""
Configuration for Acquiral Independent AI Quality Assurance & Testing System.
Defines staging environment endpoints, database isolation, and test thresholds.
"""
import os
from pathlib import Path

# Paths
BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
EVIDENCE_DIR = BASE_DIR / "evidence" / "reports"
SCREENSHOTS_DIR = BASE_DIR / "evidence" / "screenshots"
UAT_MATRIX_PATH = BASE_DIR / "uat_matrix.json"

# Ensure evidence storage exists
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

# Environment Targets
TARGET_URL = os.environ.get("AI_QA_TARGET_URL", "http://127.0.0.1:5000")
STAGING_URL = "https://uat.acq.admiralsentinel.com"
IS_STAGING = bool(os.environ.get("AI_QA_STAGING", False))

# Isolation & Database
# Staging/UAT isolated DB URL or fallback to isolated SQLite QA database
QA_DATABASE_URL = os.environ.get(
    "AI_QA_DATABASE_URL",
    f"sqlite:///{BASE_DIR / 'ai_qa_isolated.db'}"
)

# AI-QA Metadata
SYSTEM_NAME = "Acquiral Independent AI-QA System"
VERSION = "1.0.0"
EVALUATION_PARTNERS = [
    "Acquiral Core Development Team",
    "Independent Accounting Consultant",
    "Social Action Institutional Evaluation Team"
]

# Classification Enums
TEST_STATUSES = ["Pass", "Fail", "Blocked", "Not implemented", "Not applicable"]
IMPLEMENTATION_STATUSES = [
    "Operational and available",
    "Available but requires improvement",
    "Under development",
    "Not developed",
    "Not applicable"
]
DEFECT_SEVERITIES = ["Critical", "High", "Medium", "Low"]
