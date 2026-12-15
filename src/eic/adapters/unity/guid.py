"""``.meta`` files: GUIDs, and Unity's built-in script GUIDs."""

from __future__ import annotations

import re

GUID_LINE = re.compile(r"^guid:\s*([0-9a-fA-F]{32})\s*$", re.M)

# Scripts that ship with Unity packages (not under Assets/). guid -> class name.
BUILTIN_SCRIPT_GUIDS: dict[str, str] = {
    "4e29b1a8efbd4b44bb3f3716e73f07ff": "UnityEngine.UI.Button",
    "fe87c0e1cc204ed48ad3b37840f39efc": "UnityEngine.UI.Image",
    "5f7201a12d95ffc409449d95f23cf332": "UnityEngine.UI.Text",
    "0cd44c1031e13a943bb63640046fad76": "UnityEngine.UI.CanvasScaler",
    "dc42784cf147c0c48a680349fa168899": "UnityEngine.UI.GraphicRaycaster",
    "67db9e8f0e2ae9c40bc1e2b64352a6b4": "UnityEngine.UI.Slider",
    "76c392e42b5098c458856cdf6ecaaaa1": "UnityEngine.EventSystems.EventSystem",
    "4f231c4fb786f3946a6b90b886c48677": "UnityEngine.EventSystems.StandaloneInputModule",
    "f4688fdb7df04437aeb418b961361dc5": "TMPro.TextMeshProUGUI",
}

# GUIDs of Unity's built-in resources start with sixteen zeros.
BUILTIN_PREFIXES = ("0000000000000000",)

EXTERNAL_TYPES = {
    "MonoBehaviour",
    "ScriptableObject",
    "Component",
    "Behaviour",
    "Object",
    "UnityEngine.MonoBehaviour",
    "UnityEngine.ScriptableObject",
    "Editor",
    "EditorWindow",
    "PropertyDrawer",
    "StateMachineBehaviour",
    "NetworkBehaviour",
    "UIBehaviour",
    "Selectable",
    "Graphic",
    "MaskableGraphic",
    "IPointerClickHandler",
    "IPointerDownHandler",
    "IPointerUpHandler",
    "IPointerEnterHandler",
    "IPointerExitHandler",
    "IDragHandler",
    "IBeginDragHandler",
    "IEndDragHandler",
    "ISerializationCallbackReceiver",
    "IDisposable",
    "IEnumerable",
    "IEnumerator",
    "IComparable",
    "IEquatable",
    "Exception",
    "Attribute",
    "PropertyAttribute",
    "EventArgs",
}


def read_guid(meta_text: str) -> str | None:
    """Return the GUID of a ``.meta`` file, lower-cased."""
    m = GUID_LINE.search(meta_text)
    return m.group(1).lower() if m else None
