"""Unity YAML subset parser."""

from __future__ import annotations

from eic.adapters.unity.yaml_doc import is_null_ref, parse_documents, parse_inline

SAMPLE = """%YAML 1.1
%TAG !u! tag:unity3d.com,2011:
--- !u!1 &100
GameObject:
  m_Component:
  - component: {fileID: 4}
  - component: {fileID: 5}
  m_Name: 'It''s a name'
--- !u!114 &5
MonoBehaviour:
  m_Script: {fileID: 11500000, guid: abc, type: 3}
  m_OnClick:
    m_PersistentCalls:
      m_Calls:
      - m_Target: {fileID: 9}
        m_MethodName: Go
        m_Arguments:
          m_StringArgument:
  list:
  - 1
  - 2
  m_Text: first line
    second line
--- !u!4 &7 stripped
Transform:
  m_PrefabInstance: {fileID: 500}
"""


def test_documents() -> None:
    docs = parse_documents(SAMPLE)
    assert [(d.class_id, d.file_id, d.type_name, d.stripped) for d in docs] == [
        (1, "100", "GameObject", False),
        (114, "5", "MonoBehaviour", False),
        (4, "7", "Transform", True),
    ]
    go, mb, _ = docs
    assert go.body["m_Name"] == "It's a name"
    assert go.body["m_Component"][1] == {"component": {"fileID": "5"}}
    calls = mb.body["m_OnClick"]["m_PersistentCalls"]["m_Calls"]
    assert calls[0]["m_MethodName"] == "Go"
    assert calls[0]["m_Arguments"]["m_StringArgument"] == ""
    assert mb.body["list"] == ["1", "2"]
    assert mb.body["m_Text"] == "first line second line"
    assert go.line_start == 3


def test_inline() -> None:
    assert parse_inline("{x: 1, y: {a: b}, s: 'q, r'}") == {"x": "1", "y": {"a": "b"}, "s": "q, r"}
    assert parse_inline("[]") == []
    assert parse_inline("[{fileID: 1}, {fileID: 2}]") == [{"fileID": "1"}, {"fileID": "2"}]
    assert is_null_ref({"fileID": "0"})
    assert not is_null_ref({"fileID": "0", "guid": "x"})
