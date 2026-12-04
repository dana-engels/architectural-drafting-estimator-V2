"""Build and read the recorded estimate format used by the price breakdown."""
import json


def _line_item(description, amount):
    return {"description": description, "amount": amount}


def build_snapshot(result):
    """Project a fresh calculation into the existing JSON-compatible format."""
    snapshot = {
        "items": [_line_item(description, str(amount)) for description, amount in result["items"]],
        "total": str(result["total"]) if result["total"] is not None else None,
        "notes": result["notes"],
        "drafting_item_count": result["drafting_item_count"],
    }
    if "pricing_basis" in result:
        snapshot["pricing_basis"] = result["pricing_basis"]
    if "review" in result:
        snapshot["review"] = result["review"]
    if result.get("estimate_range"):
        snapshot["estimate_range"] = result["estimate_range"]
    return snapshot


def read_snapshot(record):
    """Read an estimate for the breakdown, expanding older line-item pairs."""
    snapshot = json.loads(record)
    if snapshot.get("items"):
        snapshot["items"] = [
            _line_item(item[0], item[1]) if isinstance(item, list) else item
            for item in snapshot["items"]
        ]
    return snapshot
