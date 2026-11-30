"""
Defect Register for Acquiral AI-QA System.
Enforces the governance rule:
'The developer should be allowed to respond to findings,
but should not be able to erase or unilaterally downgrade an independently recorded finding.'
"""
import json
from typing import List, Dict, Any
from pathlib import Path

class DefectRegister:
    def __init__(self, storage_path: Path):
        self.storage_path = storage_path
        self.defects: List[Dict[str, Any]] = self._load()

    def _load(self) -> List[Dict[str, Any]]:
        if self.storage_path.exists():
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def record_or_update(self, new_defects: List[Dict[str, Any]]):
        """Preserves history, developer responses, and prevents unilateral downgrading."""
        existing_map = {d["defect_id"]: d for d in self.defects}
        for nd in new_defects:
            d_id = nd["defect_id"]
            if d_id in existing_map:
                curr = existing_map[d_id]
                # Preserve developer response
                nd["developer_response"] = curr.get("developer_response", nd["developer_response"])
                nd["resolution_status"] = curr.get("resolution_status", nd["resolution_status"])
                # Disallow silent severity downgrade
                nd["severity"] = curr.get("severity", nd["severity"])
                existing_map[d_id] = nd
            else:
                existing_map[d_id] = nd
        self.defects = list(existing_map.values())
        self.save()

    def save(self):
        with open(self.storage_path, "w", encoding="utf-8") as f:
            json.dump(self.defects, f, indent=2, default=str)
