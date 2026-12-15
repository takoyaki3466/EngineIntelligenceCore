"""Intent routing (requirements 5.2)."""

from __future__ import annotations

import pytest

from eic.search.router import classify, is_single_identifier, route


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("unity://scene/Assets/Scenes/Main.unity::Player", "inspect"),
        ("PlayerController", "locate"),
        ("PlayerController.ApplyDamage", "locate"),
        ("Assets/Scripts/HealthBar.cs", "locate"),
        ("NullReferenceException in ApplyDamage", "debug"),
        (
            "Boom\n  at PlayerController.ApplyDamage (System.Int32 amount) "
            "[0x0001] in Assets/Scripts/PlayerController.cs:20",
            "debug",
        ),
        ("ゲームオーバーで落ちる", "debug"),
        ("HealthBar を変更したら何に影響する？", "impact"),
        ("what is affected by HealthBar", "impact"),
        ("ジャンプ機能を追加したい", "prepare"),
        ("where is the player moved", "search"),
        ("プレイヤーの移動処理", "search"),
    ],
)
def test_classify(text: str, intent: str) -> None:
    assert classify(text)[0] == intent


def test_explicit_intent_wins() -> None:
    r = route("PlayerController", "impact")
    assert r.intent == "impact" and r.reason == "--intent"
    with pytest.raises(ValueError):
        route("x", "nonsense")


def test_single_identifier() -> None:
    assert is_single_identifier("HealthBar.SetValue")
    assert is_single_identifier("Assets/Scenes/Main.unity")
    assert not is_single_identifier("health bar")
