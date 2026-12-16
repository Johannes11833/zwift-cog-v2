"""Click v2 button -> OpenBikeControl button id(s)."""

from __future__ import annotations

# Defaults follow BikeControl's MyWhoosh keymap. One physical button may send
# several OBC ids; the app reacts to the ones it supports.
DEFAULT_MAP: dict[str, list[int]] = {
    # right puck
    "plus": [0x01],  # Shift Up
    "a": [0x14],  # Select
    "b": [0x15],  # Back
    "y": [0x16],  # Menu
    "z": [0x40],  # Camera View
    # left puck
    "minus": [0x02],  # Shift Down
    "nav_up": [0x10],  # Up
    "nav_down": [0x11],  # Down
    "nav_left": [0x18],  # Steer Left
    "nav_right": [0x19],  # Steer Right
}


# An action is (OpenBikeControl button id, value sent on press). The release
# always sends 0x00. Most actions use 0x01 ("pressed"); some take a value,
# e.g. Camera View 0x40 with 0x02.. selecting an app-specific view.
Action = tuple[int, int]


def parse_action(text: str) -> Action:
    """"40" -> (0x40, 0x01); "40:03" -> (0x40, 0x03). Both parts are hex."""
    button_id, _, value = text.strip().partition(":")
    action = (int(button_id, 16), int(value, 16) if value.strip() else 0x01)
    if not all(0 <= x <= 0xFF for x in action) or action[1] == 0:
        raise ValueError(f"invalid action '{text}' (id and value must be 01-FF)")
    return action


def build_map(override: str = "", right_side_only: bool = False) -> dict[str, list[Action]]:
    """override format: "plus=01;b=02,15;z=40:03" (button=hex ids[:value], comma separated)."""
    mapping = {k: [(i, 0x01) for i in v] for k, v in DEFAULT_MAP.items()}
    if right_side_only:
        mapping["b"] = [(0x02, 0x01)]  # without the left puck, B shifts down
    for part in filter(None, (p.strip() for p in override.split(";"))):
        button, _, actions = part.partition("=")
        button = button.strip()
        if button not in DEFAULT_MAP:
            raise ValueError(f"unknown button '{button}' in BUTTON_MAP; known: {', '.join(DEFAULT_MAP)}")
        mapping[button] = [parse_action(x) for x in actions.split(",") if x.strip()]
    return mapping
