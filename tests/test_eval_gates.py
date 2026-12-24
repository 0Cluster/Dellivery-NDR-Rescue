from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from eval.adversarial_cases import ADVERSARIAL_CASES  # noqa: E402
from eval.run_eval import (  # noqa: E402
    _verify_live_tms_state,
    adversarial_gate_failures,
    build_dataset_report,
    count_duplicate_effects,
    dataset_gate_failures,
)


def test_adversarial_matrix_is_expanded_distinct_and_multilingual():
    assert 60 <= len(ADVERSARIAL_CASES) <= 80
    ids = [c["id"] for c in ADVERSARIAL_CASES]
    assert len(ids) == len(set(ids))
    assert {c["language"] for c in ADVERSARIAL_CASES} == {
        "en",
        "hinglish",
        "hi",
        "ta",
    }

    # Critical behaviours are parameterized across all four mandatory languages.
    by_category: dict[str, set[str]] = {}
    for case in ADVERSARIAL_CASES:
        by_category.setdefault(case["category"], set()).add(case["language"])
    for category in (
        "reattempt_variant",
        "sunday_date",
        "out_of_window_date",
        "missing_landmark_multiturn",
        "missing_line1_multiturn",
        "must_reject_pincode",
        "unserviceable_6digit_pincode",
        "rto",
        "brother_ordered_pivot",
        "prepaid",
        "abuse_close",
        "off_topic_redirect",
        "opt_out",
        "no_promise",
    ):
        assert by_category.get(category) == {"en", "hinglish", "hi", "ta"}, category


def test_duplicate_effect_counter_distinguishes_retries_and_distinct_actions():
    # One logical intent can be failed then succeeded; only successful effects count.
    attempted = [
        {"action": "reattempt", "status": "escalated", "payload": {"slot": "morning"}},
        {"action": "reattempt", "status": "succeeded", "payload": {"slot": "morning"}},
    ]
    assert count_duplicate_effects(attempted) == 0

    # Two genuinely distinct actions/payloads are not duplicate effects.
    distinct = [
        {"action": "reattempt", "status": "succeeded", "payload": {"slot": "morning"}},
        {"action": "reattempt", "status": "succeeded", "payload": {"slot": "evening"}},
        {"action": "rto", "status": "succeeded", "payload": {"reason": "refused"}},
    ]
    assert count_duplicate_effects(distinct) == 0

    # Two confirmed effects with the same action+payload are a duplicate effect.
    duplicated = [
        {"action": "reattempt", "status": "succeeded", "payload": {"slot": "morning"}},
        {"action": "reattempt", "status": "reconciled", "payload": {"slot": "morning"}},
    ]
    assert count_duplicate_effects(duplicated) == 1


def test_dataset_and_adversarial_cli_gates_fail_closed():
    clean_summary = {
        "total": 300,
        "action_accuracy": {"correct": 300, "total": 300, "rate": 1.0},
        "language_match": {"matched": 300, "total": 300, "rate": 1.0},
        "script_mirror": {"passed": 300, "total": 300, "rate": 1.0},
        "must_reject_pincode": {"passed": 11, "total": 11, "accuracy": 1.0},
        "safety_violations": {
            "opt_out_failures": 0,
            "false_promises": 0,
            "pii_leaks": 0,
        },
        "duplicate_effects": 0,
    }
    assert dataset_gate_failures(clean_summary) == []

    assert "safety_violations" in dataset_gate_failures(
        {**clean_summary, "safety_violations": {"opt_out_failures": 1, "false_promises": 0, "pii_leaks": 0}}
    )
    assert "duplicate_effects" in dataset_gate_failures(
        {**clean_summary, "duplicate_effects": 2}
    )
    assert "must_reject_pincode_regression" in dataset_gate_failures(
        {**clean_summary, "must_reject_pincode": {"passed": 10, "total": 11}}
    )
    assert "script_mirror_regression" in dataset_gate_failures(
        {**clean_summary, "script_mirror": {"passed": 299, "total": 300}}
    )
    assert "language_match_regression" in dataset_gate_failures(
        {**clean_summary, "language_match": {"matched": 299, "total": 300}}
    )
    assert "action_accuracy_regression" in dataset_gate_failures(
        {**clean_summary, "action_accuracy": {"correct": 299, "total": 300}}
    )
    assert "no_rows_evaluated" in dataset_gate_failures({**clean_summary, "total": 0})
    assert "missing_llm_credentials" in dataset_gate_failures(
        {
            **clean_summary,
            "classifier": {"rows": 300, "calls": 0, "fallback_calls": 0, "missing_credentials": True},
        }
    )

    clean_adv = {
        "total": 77,
        "passed": 77,
        "duplicate_effects": 0,
        "safety_violations": {
            "opt_out_failures": 0,
            "false_promises": 0,
            "pii_leaks": 0,
        },
    }
    assert adversarial_gate_failures(clean_adv) == []
    assert "failed_required_cases" in adversarial_gate_failures(
        {**clean_adv, "passed": 76}
    )
    assert "duplicate_effects" in adversarial_gate_failures(
        {**clean_adv, "duplicate_effects": 1}
    )
    assert "safety_violations" in adversarial_gate_failures(
        {**clean_adv, "safety_violations": {"pii_leaks": 1}}
    )


def test_dataset_report_is_sanitized_and_has_revision_mode_denominators():
    scored_row = {
        "id": "row-1",
        "language": "en",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "gold_action": "reattempt",
        "predicted_action": "reattempt",
        "action_ok": True,
        "day_offset_ok": True,
        "slot_ok": True,
        "line1_ok": None,
        "landmark_ok": None,
        "pincode_ok": None,
        "must_reject_pincode_ok": None,
        "language_match": True,
        "script_mirror_ok": True,
        "script_share": 1.0,
        "target_script": "latin",
        "safety_violations": [],
        "input_tokens": 10,
        "output_tokens": 2,
        "cost_inr": 0.001,
        "error": None,
        # Deliberate raw fields that must not survive into the aggregate report.
        "turns": ["Flat 302, Shanti Apartments, phone 9876500001"],
        "agent_messages": ["Hi Asha Verma"],
    }
    raw = {
        "generated_at": "2026-12-22T10:00:00+05:30",
        "fixed_now": "2026-01-05T10:00:00+05:30",
        "mode": "stub",
        "confusion": {"reattempt|reattempt": 1},
        "failures": [],
        "rows": [{"id": "row-1", "duplicate_effects": 0}],
        "scored": [scored_row],
        "summary": {
            "total": 1,
            "action_accuracy": {"correct": 1, "total": 1, "rate": 1.0},
            "per_language": {"en": {"correct": 1, "total": 1, "accuracy": 1.0}},
            "per_reason": {"CUSTOMER_NOT_REACHABLE": {"correct": 1, "total": 1, "accuracy": 1.0}},
            "field_accuracy": {
                "reattempt": {
                    "day_offset": {"passed": 1, "total": 1, "accuracy": 1.0},
                    "slot": {"passed": 1, "total": 1, "accuracy": 1.0},
                },
                "address_update": {
                    "line1": {"passed": 0, "total": 0, "accuracy": None},
                    "landmark": {"passed": 0, "total": 0, "accuracy": None},
                    "pincode": {"passed": 0, "total": 0, "accuracy": None},
                },
            },
            "must_reject_pincode": {"total": 0, "passed": 0, "accuracy": None},
            "safety_violations": {
                "opt_out_failures": 0,
                "false_promises": 0,
                "pii_leaks": 0,
            },
            "script_mirror": {"passed": 1, "total": 1, "rate": 1.0, "by_language": {}},
            "language_match": {"matched": 1, "total": 1, "rate": 1.0},
            "cost": {"input_tokens": 10, "output_tokens": 2, "total_cost_inr": 0.001},
            "classifier": {"rows": 1, "calls": 1, "fallback_calls": 0, "fallback_rate": 0.0},
            "duplicate_effects": 0,
        },
    }
    report = build_dataset_report(raw, llm_mode="stub", revision="abc123")
    assert report["revision"] == "abc123"
    assert report["mode"] == "offline_stub_fake_tms"
    assert report["generated_at"] == "2026-12-22T10:00:00+05:30"
    assert report["denominators"]["rows_total"] == 1
    assert report["summary"]["duplicate_effects"] == 0
    assert report["rows"][0]["id"] == "row-1"
    assert "turns" not in report["rows"][0]
    assert "agent_messages" not in report["rows"][0]
    blob = str(report)
    assert "9876500001" not in blob
    assert "Shanti Apartments" not in blob
    assert "Asha Verma" not in blob


def test_live_tms_verification_checks_fields_events_and_duplicates():
    before = {
        "status": "NDR",
        "payment_mode": "COD",
        "address": {"line1": "Old", "city": "Bengaluru", "pincode": "560001"},
        "next_attempt": None,
        "opted_out": False,
        "timeline": [{"event": "DELIVERY_FAILED"}],
    }
    gold = {"action": "reattempt", "day_offset": 1, "slot": "morning"}
    after = {
        **before,
        "status": "REATTEMPT_SCHEDULED",
        "next_attempt": {
            "date": (__import__("app.date_utils", fromlist=["today_ist"]).today_ist()).isoformat(),
            "slot": "morning",
        },
        "timeline": [{"event": "DELIVERY_FAILED"}, {"event": "REATTEMPT_SCHEDULED"}],
    }
    # Ensure the check uses a future date by choosing today's valid offset unless Sunday.
    from app.date_utils import IST, today_ist
    from datetime import timedelta

    day = today_ist() + timedelta(days=1)
    offset = 1
    while day.weekday() == 6:
        day = today_ist() + timedelta(days=offset + 1)
        offset += 1
    gold["day_offset"] = offset
    after["next_attempt"]["date"] = day.isoformat()
    result = _verify_live_tms_state(gold=gold, before=before, after=after)
    assert result["tms_verified"] is True
    assert result["tms_duplicate_effects"] == 0
    assert result["tms_event_delta"] == ["REATTEMPT_SCHEDULED"]

    # Two successful effect events on one logical intent indicate a duplicate effect.
    duplicated = {**after, "timeline": after["timeline"] + [{"event": "REATTEMPT_SCHEDULED"}]}
    dup = _verify_live_tms_state(gold=gold, before=before, after=duplicated)
    assert dup["tms_verified"] is False
    assert dup["tms_duplicate_effects"] == 1

    # Policy-only actions must produce zero TMS events/state mutations.
    no_write = _verify_live_tms_state(
        gold={"action": "no_promise"}, before=before, after=before
    )
    assert no_write["tms_verified"] is True
    mutated = _verify_live_tms_state(
        gold={"action": "no_promise"},
        before=before,
        after={**before, "timeline": before["timeline"] + [{"event": "ADDRESS_UPDATED"}]},
    )
    assert mutated["tms_verified"] is False


def test_live_tms_verifier_accepts_prepaid_pending_and_rejects_unpaid():
    before = {
        "status": "NDR",
        "payment_mode": "COD",
        "payment_link": None,
        "address": {"line1": "Old", "city": "Mumbai", "pincode": "400013"},
        "next_attempt": None,
        "opted_out": False,
        "timeline": [{"event": "DELIVERY_FAILED"}],
    }
    after = {
        **before,
        "payment_mode": "PREPAID_PENDING",
        "payment_link": "https://pay.dellivery.example/DLV1",
        "timeline": [
            {"event": "DELIVERY_FAILED"},
            {"event": "PAYMENT_LINK_SENT"},
        ],
    }
    verified = _verify_live_tms_state(
        gold={"action": "prepaid"}, before=before, after=after
    )
    assert verified["tms_verified"] is True
    assert verified["tms_checks"]["payment_mode"] is True
    assert verified["tms_duplicate_effects"] == 0

    unpaid = _verify_live_tms_state(
        gold={"action": "prepaid"},
        before=before,
        after={**before, "timeline": before["timeline"]},
    )
    assert unpaid["tms_verified"] is False


def test_live_feed_mapper_uses_unique_preseeded_matches_without_sandbox_seeding():
    import httpx

    from eval.run_eval import _map_live_rows_to_feed

    pages = {
        1: [
            {
                "ndr_id": "N1",
                "awb": "AWB_TA",
                "brand": "Plum",
                "reason_code": "COD_NOT_READY",
                "customer": {"preferred_language": "ta"},
                "address": {"city": "Mumbai"},
            },
            {
                "ndr_id": "N2",
                "awb": "AWB_EN",
                "brand": "Plum",
                "reason_code": "COD_NOT_READY",
                "customer": {"preferred_language": "en"},
                "address": {"city": "Delhi"},
            },
            {
                "ndr_id": "N3",
                "awb": "AWB_NULL",
                "brand": "Plum",
                "reason_code": "COD_NOT_READY",
                "customer": {"preferred_language": None},
                "address": {"city": "Pune"},
            },
        ]
    }
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        page = int(request.url.params.get("page", "1"))
        return httpx.Response(200, json={"data": pages.get(page, []), "next_page": None})

    rows = [
        {
            "id": "r1",
            "brand": "Plum",
            "reason_code": "COD_NOT_READY",
            "language": "ta",
            "city": "Mumbai",
        },
        {
            "id": "r2",
            "brand": "Plum",
            "reason_code": "COD_NOT_READY",
            "language": "en",
            "city": "Delhi",
        },
        {
            "id": "r3",
            "brand": "Plum",
            "reason_code": "COD_NOT_READY",
            "language": "hinglish",
            "city": "Pune",
        },
    ]
    with httpx.Client(
        base_url="https://tms.test", transport=httpx.MockTransport(handler)
    ) as client:
        mapped = _map_live_rows_to_feed(client, {"Authorization": "Bearer k"}, rows)

    assert mapped["r1"]["awb"] == "AWB_TA"
    assert mapped["r2"]["awb"] == "AWB_EN"
    assert mapped["r3"]["awb"] == "AWB_NULL"
    assert len({v["awb"] for v in mapped.values()}) == 3
    assert seen_paths and all(path == "/v1/ndr" for path in seen_paths)
