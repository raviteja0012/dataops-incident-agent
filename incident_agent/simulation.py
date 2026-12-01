"""Small, fixed transformations on fictional remediation inputs."""


def schema_preview() -> dict:
    quantities = ["12", "7", "unknown"]
    valid = [int(quantity) for quantity in quantities if quantity.isdecimal()]
    return {"input_rows": len(quantities), "parsed_quantities": valid, "rows_withheld": len(quantities) - len(valid)}


def warehouse_preview() -> dict:
    fixture_status = "PAUSED"
    next_status = "AVAILABLE" if fixture_status == "PAUSED" else fixture_status
    return {"before": fixture_status, "preview": next_status, "eligible_for_reviewed_retry": next_status == "AVAILABLE"}


def upstream_preview() -> dict:
    expected_files = 24
    received_files = 23
    received_if_arrival = received_files + 1
    return {"expected_files": expected_files, "received_files": received_files, "complete_if_missing_file_arrives": received_if_arrival == expected_files}


def access_preview() -> dict:
    fixture_grants = {"READ_STAGE"}
    missing = {"USAGE_STAGE"} - fixture_grants
    return {"current_fixture_grants": sorted(fixture_grants), "scoped_fixture_grants": sorted(fixture_grants | missing)}


def quality_preview() -> dict:
    incoming_keys = ["S1", "S2", "S1"]
    unique_keys = list(dict.fromkeys(incoming_keys))
    return {"input_rows": len(incoming_keys), "retained_keys": unique_keys, "duplicates_withheld": len(incoming_keys) - len(unique_keys)}


SIMULATIONS = {
    "SCHEMA_DRIFT": schema_preview,
    "WAREHOUSE_PAUSED": warehouse_preview,
    "UPSTREAM_INCOMPLETE": upstream_preview,
    "ROLE_GRANT_MISSING": access_preview,
    "DATA_QUALITY_RULE": quality_preview,
}


def simulate(diagnosis: str) -> dict:
    return {"mode": "synthetic_dry_run", "scenario": diagnosis, "outcome": SIMULATIONS[diagnosis]()}
