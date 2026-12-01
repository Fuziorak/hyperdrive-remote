"""
Feux Anki : canaux, effets et presets (seule partie encore utile de l'ancien orchestrator.py).
"""

from __future__ import annotations

from typing import Any

LIGHT_CHANNELS = (
    "frontGreen",
    "frontRed",
    "tail",
    "engineRed",
    "engineGreen",
    "engineBlue",
)

LIGHT_EFFECTS = ("off", "steady", "fade", "pulse", "flash", "strobe")

LIGHT_PRESETS = ("off", "green", "red", "blue", "police", "tailFlash", "strobe")


def light(effect: str = "off", frequency: int = 10) -> dict[str, Any]:
    return {"effect": effect, "start": 0, "end": 15, "frequency": frequency}


def all_off() -> dict[str, dict[str, Any]]:
    return {ch: light("off") for ch in LIGHT_CHANNELS}


def strobe_without_tail() -> dict[str, dict[str, Any]]:
    """Accélération en course : strobe partout sauf feux arrière."""
    lights = all_off()
    for ch in LIGHT_CHANNELS:
        if ch != "tail":
            lights[ch] = light("strobe", 30)
    return lights


def preset_lights(preset: str) -> dict[str, dict[str, Any]]:
    """Payload `lights` complet (6 canaux) pour un preset nommé (insensible à la casse)."""
    lights = all_off()
    p = (preset or "off").lower()
    if p == "green":
        lights["frontGreen"] = light("steady")
        lights["engineGreen"] = light("steady")
    elif p == "red":
        lights["frontRed"] = light("steady")
        lights["engineRed"] = light("steady")
        lights["tail"] = light("steady")
    elif p == "blue":
        lights["engineBlue"] = light("steady")
    elif p == "police":
        lights["frontRed"] = light("flash", 20)
        lights["frontGreen"] = light("flash", 20)
        lights["engineBlue"] = light("flash", 15)
    elif p == "tailflash":
        lights["tail"] = light("flash", 12)
    elif p == "strobe":
        lights = {ch: light("strobe", 30) for ch in LIGHT_CHANNELS}
    return lights
