"""Runs the stage player's pure logic (stage-core.js) under Node. Skipped when Node is missing."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "src" / "opsdesk" / "web" / "static" / "stage"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def test_the_player_logic_passes_its_node_tests():
    done = subprocess.run(
        ["node", str(Path(__file__).parent / "js" / "stage_core_test.js")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "stage core: ok" in done.stdout


def test_the_pixel_art_passes_its_node_tests():
    done = subprocess.run(
        ["node", str(Path(__file__).parent / "js" / "stage_art_test.js")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "stage art: ok" in done.stdout


def test_the_map_is_valid_json_and_names_a_home_for_every_cast_member():
    # Not Node-specific, but kept here with the other checks on the player's static files.
    stage_map = json.loads((STATIC / "stage-map.json").read_text(encoding="utf-8"))
    assert stage_map["fallback"] in stage_map["places"]
    for name in stage_map["cast"] + ["outbox"]:
        assert name in stage_map["places"], name
    assert {r["id"] for r in stage_map["rooms"]} == set(stage_map["places"])
