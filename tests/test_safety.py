from __future__ import annotations

from app.safety import (
    is_abusive,
    is_asking_for_promise,
    is_stop_command,
    mask_pii,
    sanitize_agent_reply,
)


def test_pii_masking():
    text = "Call Kavya Sharma at +91 9876543210 or email kavya@example.com, address 108, Civil Lines"
    masked = mask_pii(
        text,
        customer_name="Kavya Sharma",
        customer_phone="9876543210",
        address_line1="108, Civil Lines",
    )
    assert "9876543210" not in masked
    assert "kavya@example.com" not in masked
    assert "Kavya Sharma" not in masked
    assert "108, Civil Lines" not in masked
    assert "[PHONE]" in masked
    assert "[EMAIL]" in masked
    assert "[NAME]" in masked
    assert "[ADDRESS]" in masked


def test_stop_and_abuse_and_promises():
    assert is_stop_command("STOP")
    assert is_stop_command("  stop ")
    assert is_abusive("You people are useless idiots")
    assert is_asking_for_promise("Give me 10% discount and I will buy")
    assert "unable to offer" in sanitize_agent_reply("We will give you a 10% discount!").lower()
