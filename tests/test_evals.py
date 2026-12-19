from evals.run import _read_cases, _run_case


def test_fixture_benchmark_cases_have_declared_inputs_and_pass_acceptance():
    cases = _read_cases()
    assert len(cases) == 30
    records = [row for case in cases for row in _run_case(case)]
    assert len(records) == 60
    failures = [
        f"{row['variant']}:{row['case_id']}"
        for row in records
        if row["success"] != 1
    ]
    assert failures == []
    assert all(row["data_mode"] == "fixture" for row in records)
    assert all(row["max_stage_calls"] == 6 for row in records)
    assert all(row["max_repair_attempts"] == 1 for row in records)
    assert all(row["stage_calls"] <= row["max_stage_calls"] for row in records)
    assert all(row["repair_attempts"] <= row["max_repair_attempts"] for row in records)
