"""Interpret addition/remodel scopes and capture scopes requiring review.

Also translate saved legacy scopes into the current revision form fields.
"""
from decimal import Decimal
from math import isfinite

from pricing import AREA_FIELDS, area, fixed_services, price_remodel

WORK_TYPES = {
    "edits": "Modify existing plans",
    "existing": "Create existing-condition plans",
    "interior": "Remodel existing space",
    "addition": "Design an addition",
    "exterior": "Design a porch or deck",
    "unsure": "Something else / not sure",
}
LEGACY_DRAWING_SOURCES = {
    "cad": "Usable CAD",
    "pdf": "Accurate PDF",
    "partial": "Incomplete drawings or sketches",
    "none": "No usable drawings",
    "unsure": "Not sure",
}
COMPLEXITIES = {"simple": "Straightforward", "complex": "Complex", "unsure": "Not sure"}
MAX_SCOPE_LENGTH = 3000


def add_prior_scope_note(inputs, note):
    inputs["prior_scope_note"] = "\n".join(filter(None, (inputs.get("prior_scope_note"), note)))


def add_revision_context(inputs, note):
    updated_scope = "\n".join(part for part in (inputs["scope"], note) if part)
    if len(updated_scope) <= MAX_SCOPE_LENGTH:
        inputs["scope"] = updated_scope
    else:
        add_prior_scope_note(inputs, note)


def revision_scope_inputs(scope, *, include_area_values=True):
    """Translate a saved scope, keeping recorded context separate from editable prefill."""
    inputs = {"scope": scope.get("description", "")}
    quantities = scope.get("quantities", {})
    if scope.get("work_type") in ("edits", "existing"):
        summary = [WORK_TYPES[scope["work_type"]]]
        summary.extend(f"{q['label']}: {q['value']} {q['unit']}"
                       for q in quantities.values() if q["value"] is not None)
        add_revision_context(inputs, " · ".join(summary))
        inputs["project_type"] = "other"
        return inputs

    for current, former in (
        ("enclosed_sqft", ("addition_sqft", "garage_sqft")),
        ("affected_sqft", ()),
        ("porch_sqft", ("covered_sqft", "uncovered_sqft")),
    ):
        selected = [quantities[key] for key in (current, *former) if key in quantities]
        if selected:
            inputs[current + "_included"] = "on"
            known = [quantity for quantity in selected if quantity["value"] is not None]
            # HTML number inputs can only represent finite floating-point values.
            # Use Decimal below for the actual prefill, including legacy area sums.
            fits_field = isfinite(sum(float(quantity["value"]) for quantity in known))
            if len(known) < len(selected) or not fits_field:
                inputs[current] = ""
                if known:
                    recorded = " · ".join(f"{q['label']}: {q['value']} {q['unit']}" for q in known)
                    note = "Recorded area from prior estimate: " + recorded
                    if fits_field:
                        add_revision_context(inputs, note)
                    else:
                        add_prior_scope_note(inputs, note + ". Enter a corrected area for this revision.")
            elif include_area_values:
                inputs[current] = str(sum(Decimal(quantity["value"]) for quantity in selected))
    return inputs


def review_estimate(values):
    """Price selected areas or explain what is missing."""
    area_based = values["project_type"] == "remodel"
    description = values.get("scope", "").strip()
    if len(description) > MAX_SCOPE_LENGTH:
        raise ValueError("Keep the scope description to 3,000 characters or fewer.")
    quantities = {}
    reasons = []
    if area_based:
        for key, label, _ in AREA_FIELDS:
            if not values.get(key + "_included"):
                continue
            raw = values.get(key, "").strip()
            quantity = area(raw) if raw else None
            if quantity is not None and quantity <= 0:
                raise ValueError(f"Enter a square footage greater than zero for “{label}.”")
            quantities[key] = {"label": label, "unit": "sq ft", "value": str(quantity) if quantity is not None else None}
            if quantity is None:
                reasons.append(f"Enter approximate square footage for “{label}.”")
    elif not description:
        reasons.append("Describe the work you need.")

    site_plan = "site_plan" in values
    wsec = "wsec" in values
    partial_subtotal = None
    if area_based and quantities and all(quantity["value"] is not None for quantity in quantities.values()):
        areas = {key: Decimal(quantity["value"]) for key, quantity in quantities.items()}
        priced = price_remodel(areas, site_plan=site_plan, wsec=wsec)
    else:
        items = fixed_services(site_plan, wsec)
        priced = {"items": items, "estimate_range": None, "drafting_item_count": 0}
        if items:
            partial_subtotal = str(sum((amount for _, amount in items), Decimal(0)))
        if not area_based:
            reasons.append("Confirm the services needed before estimating the remaining work.")
        elif not quantities:
            reasons.append("Select at least one area and enter its approximate square footage.")
    return {
        **priced,
        "total": None,
        "notes": [],
        "review": {
            "scope": {"description": description, "quantities": quantities},
            "reasons": reasons,
            "partial_subtotal": partial_subtotal,
        },
    }
