"""Check, in a Hyprland source tree, the behaviour the ink surfaces rely on. Exits 1 if any check fails.

    python scripts/hypr_source_probe.py path/to/Hyprland-0.57.2

The ink is a layer surface with an empty input region and no keyboard interactivity (linux/app/ink.py).
It is click-through and never focused only while these hold.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CHECKS = [
    ("a pointer lookup over layer surfaces passes allowsInput=true",
     "src/desktop/state/ViewHitTester.cpp",
     r"layerSurfaceAt\(.*?m_surface->at\(pos - ls->m_geometry\.pos\(\), true\)"),
    ("a layer surface with an empty input region is skipped",
     "src/desktop/state/ViewHitTester.cpp",
     r"if \(!surf->m_current\.inputIsInfinite && surf->m_current\.input\.empty\(\)\)\s*continue;"),
    ("with allowsInput, a surface is hit only inside its input region",
     "src/protocols/core/Compositor.cpp",
     r"CWLSurfaceResource::at\(.*?\} else \{\s*const auto REGION = surf->m_current\.effectiveInputRegion\(\)"),
    ("an empty wl_region gives an empty (not infinite) input region",
     "src/protocols/types/SurfaceState.cpp",
     r"if \(inputIsInfinite\)\s*return CBox\{\{\}, size\};\s*return input\.copy\(\)\.intersect"),
    ("a surface that was hidden and is shown again keeps its input region",
     "src/protocols/types/SurfaceState.cpp",
     r"void SSurfaceState::reset\(\) \{(?:(?!input|\n\}).)*\n\}.*?if \(ref\.updated\.bits\.input\) \{\s*input "),
    ("overlay layers are hit-tested before windows",
     "src/managers/input/InputManager.cpp",
     r"layerSurfaceAt\(mouseCoords, &PMONITOR->m_layerSurfaceLayers\[ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY\]"),
    ("a mapped layer takes the keyboard only with keyboard interactivity",
     "src/desktop/view/LayerSurface.cpp",
     r"GRABS_KEYBOARD = KEYBOARD_EXCLUSIVE \|\|\s*\(m_layerSurface->m_current\.keyboardInteractivity != "
     r"ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_NONE"),
]


def main(root: str) -> int:
    failed = 0
    for what, rel, pattern in CHECKS:
        path = Path(root) / rel
        ok = path.exists() and re.search(pattern, path.read_text(), re.S) is not None
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {what} ({rel})")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
