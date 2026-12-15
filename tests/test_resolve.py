"""Confidence assignment for code references."""

from __future__ import annotations

from conftest import edges_from

from eic.store.db import Store

PC = "unity://script/Assets/Scripts/PlayerController.cs::PlayerController"
HB = "unity://script/Assets/Scripts/HealthBar.cs::HealthBar"
GO = "unity://script/Assets/Scripts/GameOverUI.cs::GameOverUI"


def test_typed_call_is_likely(unity_store: Store) -> None:
    calls = edges_from(unity_store, PC + ".ApplyDamage", "CALLS")
    assert (HB + ".SetValue", "likely") in calls
    assert (PC + ".OnDeath", "dynamic_suspect") in calls  # SendMessage("OnDeath")


def test_inferred_var_type(unity_store: Store) -> None:
    calls = edges_from(unity_store, PC + ".OnDeath", "CALLS")
    assert (GO + ".ShowGameOver", "likely") in calls


def test_ambiguous_call_is_guess(unity_store: Store) -> None:
    calls = [c for c in edges_from(unity_store, PC + ".RefreshAll", "CALLS") if c[0]]
    assert sorted(calls) == sorted(
        [
            (HB + ".Refresh", "guess"),
            (GO + ".Refresh", "guess"),
            ("unity://script/Assets/Scripts/IRefreshable.cs::IRefreshable.Refresh", "guess"),
        ]
    )


def test_external_not_counted(unity_store: Store) -> None:
    # MonoBehaviour bases and Debug.Log are external; only the dangling icon GUID counts.
    assert unity_store.counts()["unresolved_refs"] == 1
    assert edges_from(unity_store, HB, "INHERITS") == [
        (None, "unresolved"),
        ("unity://script/Assets/Scripts/IRefreshable.cs::IRefreshable", "likely"),
    ]


def test_unqualified_own_method(unity_store: Store) -> None:
    assert (HB + ".Refresh", "likely") in edges_from(unity_store, HB + ".SetValue", "CALLS")
