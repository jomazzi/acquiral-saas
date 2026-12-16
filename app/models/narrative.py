"""Financial & Narrative Report Studio model (Organisation plan feature).

Stores saved financial + narrative report drafts and finalized reports for both
NGOs (donor grant reports, quarterly programme reports, annual trustees' reports)
and SMEs (management packs, board/investor summaries, bank/lender packs).

Strictly tenant-scoped (RLS-enforced via TenantScopedMixin + scripts/setup_rls.sql).
Financial numbers are always computed live from the General Ledger on render and
Word (.docx) export so reports stay 100% ledger-accurate.
"""
import json
import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db
from app.models.tenant import TenantScopedMixin


REPORT_STATUSES = ("draft", "in_review", "finalized")


class NarrativeReport(TenantScopedMixin, db.Model):
    __tablename__ = "narrative_reports"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = db.Column(db.String(200), nullable=False)
    report_type = db.Column(db.String(40), nullable=False, default="donor_grant")
    audience = db.Column(db.String(150), nullable=True)

    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)

    project_id = db.Column(UUID(as_uuid=True), db.ForeignKey("projects.id"), nullable=True)
    funder_id = db.Column(UUID(as_uuid=True), db.ForeignKey("funders.id"), nullable=True)

    status = db.Column(db.String(20), nullable=False, default="draft", server_default="draft")

    # Financial statements included in the Word (.docx) package
    include_income_statement = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text("true"))
    include_balance_sheet = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text("true"))
    include_cash_flow = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text("true"))
    include_project_summary = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text("true"))

    # Structured narrative chapters (editable by users, optionally AI-drafted)
    executive_summary = db.Column(db.Text, nullable=True)
    activities_achievements = db.Column(db.Text, nullable=True)
    financial_commentary = db.Column(db.Text, nullable=True)
    challenges_risks = db.Column(db.Text, nullable=True)
    governance_compliance = db.Column(db.Text, nullable=True)
    outlook_next_steps = db.Column(db.Text, nullable=True)

    # Optional impact / operational KPIs stored as JSON list of {label, target, actual, notes}
    kpis_json = db.Column(db.Text, nullable=True)

    # Sign-off / declaration block for Word document
    prepared_by = db.Column(db.String(120), nullable=True)
    prepared_title = db.Column(db.String(120), nullable=True)
    approved_by = db.Column(db.String(120), nullable=True)
    approved_title = db.Column(db.String(120), nullable=True)

    created_by_user_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    finalized_at = db.Column(db.DateTime, nullable=True)

    project = db.relationship("Project", foreign_keys=[project_id])
    funder = db.relationship("Funder", foreign_keys=[funder_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])

    @property
    def kpis(self) -> list[dict]:
        if not self.kpis_json:
            return []
        try:
            data = json.loads(self.kpis_json)
            if isinstance(data, list):
                return [
                    {
                        "label": str(item.get("label") or "").strip(),
                        "target": str(item.get("target") or "").strip(),
                        "actual": str(item.get("actual") or "").strip(),
                        "notes": str(item.get("notes") or "").strip(),
                    }
                    for item in data
                    if isinstance(item, dict) and str(item.get("label") or "").strip()
                ]
        except (ValueError, TypeError):
            pass
        return []

    @kpis.setter
    def kpis(self, rows: list[dict]):
        cleaned = []
        for item in rows or []:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()[:140]
            if not label:
                continue
            cleaned.append({
                "label": label,
                "target": str(item.get("target") or "").strip()[:60],
                "actual": str(item.get("actual") or "").strip()[:60],
                "notes": str(item.get("notes") or "").strip()[:180],
            })
        self.kpis_json = json.dumps(cleaned[:12]) if cleaned else None

    @property
    def is_finalized(self) -> bool:
        return (self.status or "").lower() == "finalized"
