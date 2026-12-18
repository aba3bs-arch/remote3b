import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))

import remote_input


class FakeMouse:
    def __init__(self):
        self.position = (0, 0)
        self.actions = []

    def press(self, button):
        self.actions.append(("press", button))

    def release(self, button):
        self.actions.append(("release", button))

    def scroll(self, dx, dy):
        self.actions.append(("scroll", dx, dy))


class FakeKeyboard:
    def __init__(self):
        self.actions = []

    def press(self, key):
        self.actions.append(("press", key))

    def release(self, key):
        self.actions.append(("release", key))

    def type(self, text):
        self.actions.append(("type", text))


def controller():
    mouse = FakeMouse()
    keyboard = FakeKeyboard()

    def key_for(kind, value):
        return f"{kind}:{value}"

    remote = remote_input.RemoteInput(mouse, keyboard, key_for, lambda name: name or "left")
    return remote, mouse, keyboard


def test_pointer_maps_into_the_captured_monitor():
    monitor = {"left": 100, "top": 50, "width": 1000, "height": 500}
    assert remote_input.pointer_position(0, 0, monitor) == (100, 50)
    assert remote_input.pointer_position(1, 1, monitor) == (1099, 549)
    assert remote_input.pointer_position(None, 0.2, monitor) is None


def test_browser_keys_map_to_remote_keys():
    assert remote_input.resolve_key("ArrowLeft", "ArrowLeft") == ("special", "left")
    assert remote_input.resolve_key("Enter", "Enter") == ("special", "enter")
    assert remote_input.resolve_key(" ", "Space") == ("special", "space")
    assert remote_input.resolve_key("a", "KeyA") == ("type", "a")
    assert remote_input.resolve_key("Ñ", "KeyN") == ("type", "Ñ")
    assert remote_input.resolve_key("a", "KeyA", ctrl=True) == ("chord", "a")
    assert remote_input.resolve_key("F5", "F5") == ("special", "f5")
    assert remote_input.resolve_key("@", "KeyQ", ctrl=True, alt=True) == ("type", "@")
    assert remote_input.resolve_key("Dead") is None


def test_click_types_and_shortcuts_without_a_display():
    remote, mouse, keyboard = controller()
    monitor = {"left": 0, "top": 0, "width": 200, "height": 100}

    remote.handle({"event": "mouse_down", "button": "left", "x": 0.5, "y": 0}, monitor)
    remote.handle({"event": "mouse_up", "button": "left", "x": 0.5, "y": 0}, monitor)
    assert mouse.position == (100, 0)
    assert mouse.actions == [("press", "left"), ("release", "left")]

    remote.handle({"event": "key_down", "key": "Shift", "code": "ShiftLeft"})
    remote.handle({"event": "key_down", "key": "A", "code": "KeyA", "shift": True})
    remote.handle({"event": "key_up", "key": "A", "code": "KeyA"})
    remote.handle({"event": "key_up", "key": "Shift", "code": "ShiftLeft"})
    assert ("type", "A") in keyboard.actions
    assert keyboard.actions[0] == ("press", "special:shift")
    assert keyboard.actions[-1] == ("release", "special:shift")

    remote.handle({"event": "key_down", "key": "Control", "code": "ControlLeft", "ctrl": True})
    remote.handle({"event": "key_down", "key": "c", "code": "KeyC", "ctrl": True})
    remote.handle({"event": "key_up", "key": "c", "code": "KeyC", "ctrl": True})
    remote.handle({"event": "key_up", "key": "Control", "code": "ControlLeft"})
    assert ("press", "chord:c") in keyboard.actions
    assert ("release", "chord:c") in keyboard.actions


def test_arrow_repeat_does_not_press_again():
    remote, _mouse, keyboard = controller()
    remote.handle({"event": "key_down", "key": "ArrowDown", "code": "ArrowDown"})
    remote.handle({"event": "key_down", "key": "ArrowDown", "code": "ArrowDown", "repeat": True})
    assert keyboard.actions == [("press", "special:down")]


def test_special_names_exist_when_pynput_is_installed():
    pytest = __import__("pytest")
    pytest.importorskip("pynput")
    pynput_keyboard = __import__("pynput.keyboard", fromlist=["Key"])
    for name in remote_input.special_names():
        assert hasattr(pynput_keyboard.Key, name), name
