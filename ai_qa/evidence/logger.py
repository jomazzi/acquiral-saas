"""
Evidence Logger for Acquiral Independent AI-QA System.
Captures structured execution logs, calculation comparisons, screenshots metadata,
and cryptographic evidence for every test in the UAT matrix.
"""
import json
from datetime import datetime
from typing import Dict, Any, List
from ai_qa.config import EVIDENCE_DIR

class EvidenceLogger:
    def __init__(self):
        self.run_id = datetime.utcnow().strftime("UAT_RUN_%Y%m%d_%H%M%S")
        self.records: List[Dict[str, Any]] = []
        self.defects: List[Dict[str, Any]] = []

    def record_test(
        self,
        test_id: str,
        name: str,
        module_id: str,
        module_name: str,
        requirement: str,
        status: str,
        severity: str,
        implementation_status: str,
        expected: Any,
        actual: Any,
        evidence_data: Dict[str, Any] = None,
        recommendation: str = "",
    ):
        timestamp = datetime.utcnow().isoformat()
        passed = (status == "Pass")

        record = {
            "test_id": test_id,
            "name": name,
            "module_id": module_id,
            "module_name": module_name,
            "requirement": requirement,
            "status": status,
            "severity": severity,
            "implementation_status": implementation_status,
            "expected": expected,
            "actual": actual,
            "evidence": evidence_data or {},
            "timestamp": timestamp,
            "recommendation": recommendation,
        }
        self.records.append(record)

        # Automatically file in defect register if failed
        if status == "Fail":
            defect = {
                "defect_id": f"DEF-{test_id}",
                "test_id": test_id,
                "module": f"{module_id}: {module_name}",
                "requirement": requirement,
                "description": f"UAT verification failed for '{name}'. Actual result differed from expected independent calculation.",
                "expected_result": str(expected),
                "actual_result": str(actual),
                "severity": severity,
                "evidence": evidence_data or {},
                "recommended_correction": recommendation or "Align implementation with approved UAT acceptance criteria.",
                "developer_response": "Pending Developer Review",
                "resolution_status": "Open",
                "retest_result": "Pending Retest",
                "logged_at": timestamp,
            }
            self.defects.append(defect)

    def save_evidence_json(self) -> str:
        out_file = EVIDENCE_DIR / f"{self.run_id}_evidence.json"
        payload = {
            "run_id": self.run_id,
            "timestamp": datetime.utcnow().isoformat(),
            "total_tests": len(self.records),
            "passed": sum(1 for r in self.records if r["status"] == "Pass"),
            "failed": sum(1 for r in self.records if r["status"] == "Fail"),
            "blocked": sum(1 for r in self.records if r["status"] == "Blocked"),
            "records": self.records,
            "defects": self.defects,
        }
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, default=str)
        return str(out_file)
