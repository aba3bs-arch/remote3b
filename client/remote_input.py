"""Map browser mouse and keyboard events onto a remote computer.

The functions here stay independent of pynput so they can be tested without a
display. The agent supplies the real mouse and keyboard controllers.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

KeyFactory = Callable[[str, str], object]
ButtonFactory = Callable[[str], object]

NAMED_KEYS = {
    "enter": "enter",
    "return": "enter",
    "tab": "tab",
    "escape": "esc",
    "esc": "esc",
    "backspace": "backspace",
    "delete": "delete",
    "del": "delete",
    "space": "space",
    "spacebar": "space",
    " ": "space",
    "shift": "shift",
    "control": "ctrl",
    "ctrl": "ctrl",
    "alt": "alt",
    "altgraph": "alt_r",
    "meta": "cmd",
    "os": "cmd",
    "cmd": "cmd",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "pageup": "page_up",
    "pagedown": "page_down",
    "capslock": "caps_lock",
    "insert": "insert",
    "printscreen": "print_screen",
    "scrolllock": "scroll_lock",
    "numlock": "num_lock",
    "contextmenu": "menu",
    "pause": "pause",
}

CODE_KEYS = {
    "Enter": "enter",
    "NumpadEnter": "enter",
    "Tab": "tab",
    "Escape": "esc",
    "Backspace": "backspace",
    "Delete": "delete",
    "Space": "space",
    "ShiftLeft": "shift",
    "ShiftRight": "shift_r",
    "ControlLeft": "ctrl",
    "ControlRight": "ctrl_r",
    "AltLeft": "alt",
    "AltRight": "alt_r",
    "MetaLeft": "cmd",
    "MetaRight": "cmd_r",
    "ArrowUp": "up",
    "ArrowDown": "down",
    "ArrowLeft": "left",
    "ArrowRight": "right",
    "Home": "home",
    "End": "end",
    "PageUp": "page_up",
    "PageDown": "page_down",
    "CapsLock": "caps_lock",
    "Insert": "insert",
    "PrintScreen": "print_screen",
    "ScrollLock": "scroll_lock",
    "NumLock": "num_lock",
    "ContextMenu": "menu",
    "Pause": "pause",
}

PHYSICAL_CHARS = {
    "Minus": "-",
    "Equal": "=",
    "BracketLeft": "[",
    "BracketRight": "]",
    "Backslash": "\\",
    "IntlBackslash": "\\",
    "Semicolon": ";",
    "Quote": "'",
    "Comma": ",",
    "Period": ".",
    "Slash": "/",
    "Backquote": "`",
}

MODIFIERS = ("shift", "shift_r", "ctrl", "ctrl_r", "alt", "alt_r", "cmd", "cmd_r")
IGNORED_KEYS = {"Dead", "Unidentified", "Process", "Compose"}


def special_names() -> Tuple[str, ...]:
    names = set(NAMED_KEYS.values()) | set(CODE_KEYS.values())
    names.update(f"f{number}" for number in range(1, 21))
    return tuple(sorted(names))


def pointer_position(rel_x, rel_y, monitor: Optional[dict]) -> Optional[Tuple[int, int]]:
    """Convert a 0..1 point on the captured screen into desktop pixels."""
    if rel_x is None or rel_y is None:
        return None
    try:
        x_ratio = min(1.0, max(0.0, float(rel_x)))
        y_ratio = min(1.0, max(0.0, float(rel_y)))
    except (TypeError, ValueError):
        return None

    screen = monitor or {}
    width = max(int(screen.get("width") or 1), 1)
    height = max(int(screen.get("height") or 1), 1)
    x = int(screen.get("left") or 0) + int(round(x_ratio * (width - 1)))
    y = int(screen.get("top") or 0) + int(round(y_ratio * (height - 1)))
    return x, y


def _function_key(name: str) -> Optional[str]:
    lowered = name.lower()
    if lowered.startswith("f") and lowered[1:].isdigit():
        number = int(lowered[1:])
        if 1 <= number <= 20:
            return f"f{number}"
    return None


def _special(key: str, code: str) -> Optional[str]:
    if code in CODE_KEYS:
        return CODE_KEYS[code]
    if code.startswith("F") and _function_key(code):
        return _function_key(code)
    named = NAMED_KEYS.get(key.lower())
    if named:
        return named
    return _function_key(key)


def _physical(code: str) -> Optional[str]:
    if len(code) == 4 and code.startswith("Key") and code[3].isalpha():
        return code[3].lower()
    if code.startswith("Digit") and len(code) == 6 and code[5].isdigit():
        return code[5]
    if code.startswith("Numpad") and len(code) == 7 and code[6].isdigit():
        return code[6]
    return PHYSICAL_CHARS.get(code)


def _is_altgr(key: str, code: str, ctrl: bool, alt: bool, meta: bool) -> bool:
    """AltGr on a Spanish keyboard arrives as Ctrl+Alt plus the typed character."""
    if meta or not (ctrl and alt) or len(key) != 1 or key == " ":
        return False
    physical = _physical(code)
    if physical is None:
        return True
    return key.lower() != physical.lower()


def resolve_key(
    key: Optional[str],
    code: Optional[str] = None,
    ctrl: bool = False,
    alt: bool = False,
    meta: bool = False,
) -> Optional[Tuple[str, str]]:
    """Return ('special'|'type'|'chord', value) for one browser key event."""
    key = "" if key is None else str(key)
    code = "" if code is None else str(code)
    if key in IGNORED_KEYS:
        return None
    if _is_altgr(key, code, bool(ctrl), bool(alt), bool(meta)):
        return ("type", key)

    special = _special(key, code)
    shortcut = bool(ctrl or alt or meta)
    if shortcut:
        if special in MODIFIERS:
            return ("special", special)
        physical = _physical(code)
        if physical and len(key) == 1 and key != " ":
            return ("chord", physical)
        if special:
            return ("special", special)
        if physical:
            return ("chord", physical)
        if len(key) == 1:
            return ("chord", key.lower() if key.isalpha() else key)
        return None

    if special:
        return ("special", special)
    if len(key) == 1:
        return ("type", key)
    return None


class RemoteInput:
    """Apply already-authorized input events to injected controllers."""

    def __init__(self, mouse, keyboard, key_for: KeyFactory, button_for: ButtonFactory):
        self.mouse = mouse
        self.keyboard = keyboard
        self.key_for = key_for
        self.button_for = button_for
        self._held_specials: List[str] = []
        self._held_by_token: Dict[str, Tuple[str, str]] = {}

    def handle(self, message: dict, monitor: Optional[dict] = None) -> None:
        event = message.get("event")
        if event in {"mouse_move", "mouse_down", "mouse_up", "click", "scroll"}:
            self._move(message, monitor)
        if event in {"mouse_down", "click"}:
            self.mouse.press(self.button_for(message.get("button") or "left"))
        if event in {"mouse_up", "click"}:
            self.mouse.release(self.button_for(message.get("button") or "left"))
        if event == "scroll":
            dx = int(message.get("dx") or 0)
            dy = int(message.get("dy") or 0)
            if dx or dy:
                self.mouse.scroll(dx, dy)
        if event in {"key_down", "key_up", "key"}:
            self._key(message, tap=event == "key")

    def _move(self, message: dict, monitor: Optional[dict]) -> None:
        point = pointer_position(message.get("x"), message.get("y"), monitor)
        if point is not None:
            self.mouse.position = point

    def _token(self, message: dict, resolved: Optional[Tuple[str, str]]) -> str:
        code = message.get("code") or ""
        key = message.get("key") or ""
        if code:
            return str(code)
        if key:
            return str(key)
        return resolved[1] if resolved else ""

    def _key(self, message: dict, tap: bool) -> None:
        resolved = resolve_key(
            message.get("key"),
            message.get("code"),
            ctrl=bool(message.get("ctrl")),
            alt=bool(message.get("alt")),
            meta=bool(message.get("meta")),
        )
        token = self._token(message, resolved)
        releasing = message.get("event") == "key_up"
        if releasing:
            self._release(token, resolved)
            return
        if not resolved:
            return
        kind, _value = resolved
        if message.get("repeat") and kind != "type":
            return
        self._press(token, resolved)
        if tap and kind != "type":
            self._release(token, resolved)

    def _press(self, token: str, resolved: Tuple[str, str]) -> None:
        kind, value = resolved
        if kind == "type":
            self._type_text(value)
            return
        if kind == "special":
            self._press_special(value)
        else:
            self.keyboard.press(self.key_for("chord", value))
        if token:
            self._held_by_token[token] = resolved

    def _release(self, token: str, resolved: Optional[Tuple[str, str]]) -> None:
        held = self._held_by_token.pop(token, None) if token else None
        target = held or resolved
        if not target or target[0] == "type":
            return
        kind, value = target
        if kind == "special":
            self._release_special(value)
            return
        self.keyboard.release(self.key_for("chord", value))

    def _press_special(self, name: str) -> None:
        self.keyboard.press(self.key_for("special", name))
        if name not in self._held_specials:
            self._held_specials.append(name)

    def _release_special(self, name: str) -> None:
        self.keyboard.release(self.key_for("special", name))
        self._held_specials = [item for item in self._held_specials if item != name]

    def _type_text(self, text: str) -> None:
        restore = list(self._held_specials)
        for name in restore:
            self.keyboard.release(self.key_for("special", name))
        self.keyboard.type(text)
        for name in restore:
            self.keyboard.press(self.key_for("special", name))
