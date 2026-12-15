"""tree-sitter C# extraction."""

from __future__ import annotations

from eic.adapters.unity.csharp import parse_csharp

SRC = b"""using UnityEngine;
namespace Game.UI {
public class Panel : MonoBehaviour, IShow {
    [SerializeField] private HealthBar bar;
    public void Open(Item item) {
        bar.SetValue(1);
        item.Use();
        this.bar.Reset();
        var ui = GetComponent<GameOverUI>();
        ui.ShowGameOver();
        Debug.Log("x");
        Close();
        SendMessage("OnDeath");
        Invoke(nameof(Close), 1f);
        GameObject.Find("Canvas/HUD");
        foreach (var r in list) r.Refresh();
    }
    void Close() {}
    void Close(int x) {}
    public class Inner { }
}
public interface IShow { void Open(Item item); }
}
"""


def test_types_and_methods() -> None:
    f = parse_csharp(SRC)
    assert not f.has_errors
    names = [(t.qualname, t.kind, t.namespace) for t in f.types]
    assert names == [
        ("Panel", "class", "Game.UI"),
        ("Panel.Inner", "class", "Game.UI"),
        ("IShow", "interface", "Game.UI"),
    ]
    panel = f.types[0]
    assert panel.bases == ["MonoBehaviour", "IShow"]
    assert panel.fields == {"bar": "HealthBar"}
    assert [m.name for m in panel.methods] == ["Open", "Close", "Close"]
    assert panel.methods[0].signature == "public void Open(Item item)"
    assert (panel.line_start, panel.methods[0].line_start) == (3, 5)


def test_calls_and_dynamic() -> None:
    open_ = parse_csharp(SRC).types[0].methods[0]
    calls = {(c.name, c.receiver, c.on_type) for c in open_.calls}
    assert ("SetValue", "bar", "HealthBar") in calls
    assert ("Use", "item", "Item") in calls
    assert ("Reset", "this.bar", "HealthBar") in calls
    assert ("ShowGameOver", "ui", "GameOverUI") in calls
    assert ("Log", "Debug", "Debug") in calls
    assert ("Close", None, None) in calls
    assert ("Refresh", "r", None) in calls
    dyn = {(d.api, d.name) for d in open_.dynamic}
    assert dyn == {("SendMessage", "OnDeath"), ("Invoke", "Close"), ("Find", "Canvas/HUD")}
