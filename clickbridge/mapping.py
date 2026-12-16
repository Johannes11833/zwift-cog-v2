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


def build_map(override: str = "", right_side_only: bool = False) -> dict[str, list[int]]:
    """override format: "plus=01;b=02,15" (button=hex ids separated by commas)."""
    mapping = {k: list(v) for k, v in DEFAULT_MAP.items()}
    if right_side_only:
        mapping["b"] = [0x02]  # without the left puck, B shifts down
    for part in filter(None, (p.strip() for p in override.split(";"))):
        button, _, ids = part.partition("=")
        button = button.strip()
        if button not in DEFAULT_MAP:
            raise ValueError(f"unknown button '{button}' in BUTTON_MAP; known: {', '.join(DEFAULT_MAP)}")
        mapping[button] = [int(x, 16) for x in ids.split(",") if x.strip()]
    return mapping
