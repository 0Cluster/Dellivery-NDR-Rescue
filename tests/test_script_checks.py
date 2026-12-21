from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.script_checks import (  # noqa: E402
    check_script_mirror,
    check_script_mirror_messages,
    script_share,
)


def test_devanagari_reply_mirrors_devanagari_language():
    res = check_script_mirror(
        "hi",
        ["क्षमा करें, पिनकोड 999999 पर डिलीवरी उपलब्ध नहीं है। कृपया नया पिनकोड भेजें।"],
    )
    assert res["skipped"] is False
    assert res["ok"] is True
    assert res["target_script"] == "devanagari"
    assert res["share"] >= 0.9


def test_roman_hinglish_reply_fails_devanagari_target():
    res = check_script_mirror(
        "hi",
        ["Sorry, pincode 999999 par delivery available nahi hai. Please share another pincode."],
    )
    assert res["skipped"] is False
    assert res["ok"] is False
    assert res["target_script"] == "devanagari"
    assert res["share"] < 0.1


def test_tamil_reply_mirrors_tamil_language():
    res = check_script_mirror(
        "ta",
        ["மன்னிக்கவும், பின்கோடு 999999 க்கு டெலிவரி வசதி இல்லை. வேறு பின்கோடை அனுப்பவும்."],
    )
    assert res["ok"] is True
    assert res["target_script"] == "tamil"
    assert res["share"] >= 0.9


def test_english_reply_in_devanagari_fails_latin_target():
    res = check_script_mirror(
        "en",
        ["कृपया अपना पूरा पता और पिनकोड भेजें।"],
    )
    assert res["ok"] is False
    assert res["target_script"] == "latin"


def test_ignore_terms_strip_echoed_address_and_brand():
    msg = (
        "कृपया नया पता जांचें: Flat 302 Shanti Apartments, लैंडमार्क SBI ATM, "
        "पिनकोड 560038। पुष्टि के लिए 'हाँ, सही है' लिखें।"
    )
    without_ignore = check_script_mirror("hi", [msg])
    with_ignore = check_script_mirror(
        "hi", [msg], ignore_terms=["Flat 302 Shanti Apartments", "SBI ATM"]
    )
    assert with_ignore["share"] > without_ignore["share"]
    assert with_ignore["ok"] is True


def test_mid_conversation_language_switch_uses_per_message_language():
    tagged = [
        ("hinglish", "Namaste, aapka order deliver karne ki koshish ki gayi."),
        ("hi", "कृपया डिलीवरी का दिन और समय बताएं। धन्यवाद।"),
        ("hi", "आपकी डिलीवरी कल शाम के लिए तय कर दी गई है।"),
    ]
    res = check_script_mirror_messages(tagged)
    assert res["skipped"] is False
    assert res["ok"] is True
    assert set(res["by_language"]) == {"hinglish", "hi"}


def test_mixed_script_failure_detected_in_any_message_language():
    tagged = [
        ("hinglish", "Namaste, aapka order deliver karne ki koshish ki gayi."),
        ("hi", "Theek hai, hum aapko call karenge."),
    ]
    res = check_script_mirror_messages(tagged)
    assert res["ok"] is False
    assert res["by_language"]["hi"]["ok"] is False


def test_short_or_empty_text_is_skipped_not_failed():
    assert check_script_mirror("ta", [])["skipped"] is True
    assert check_script_mirror("ta", ["123456"])["skipped"] is True
    assert script_share("", "latin") == 0.0


def test_adversarial_suite_includes_script_mirroring_cases():
    from eval.adversarial_cases import ADVERSARIAL_CASES

    script_cases = [c for c in ADVERSARIAL_CASES if c.get("category") == "script_mirroring"]
    assert len(script_cases) >= 3
    assert {c.get("expect_script") for c in script_cases} >= {"devanagari", "tamil", "latin"}


def test_localized_dates_and_slots_render_natively():
    from app.templates import format_date_localized, render_date_options, render_msg

    assert format_date_localized("en", "2026-01-07") == "7 Jan 2026"
    assert format_date_localized("hinglish", "2026-01-07") == "7 Jan 2026"
    assert format_date_localized("hi", "2026-01-07") == "7 जनवरी 2026"
    assert format_date_localized("ta", "2026-01-07") == "7 ஜனவரி 2026"
    assert format_date_localized("hi", "not-a-date") == "not-a-date"

    hi_msg = render_msg("hi", "confirm_reattempt", date="2026-01-07", slot="evening")
    assert "7 जनवरी 2026" in hi_msg and "शाम" in hi_msg
    ta_msg = render_msg("ta", "done_reattempt", date="2026-01-06", slot="afternoon")
    assert "6 ஜனவரி 2026" in ta_msg and "மதியம்" in ta_msg
    options = render_date_options("hi", ["2026-01-05", "2026-01-06"])
    assert options == "5 जनवरी 2026, 6 जनवरी 2026"
