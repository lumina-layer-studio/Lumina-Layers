"""Unit tests for custom 3MF template print-process metadata parsing."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from core.custom_3mf_templates import extract_print_process, list_templates


def test_extract_print_process_reads_percent_and_absolute_widths() -> None:
    process = extract_print_process(
        {
            "wall_generator": "arachne",
            "nozzle_diameter": ["0.4"],
            "initial_layer_line_width": "105%",
            "line_width": "0.42",
            "min_feature_size": "10%",
            "min_bead_width": "85%",
        }
    )
    assert process["wall_generator"] == "arachne"
    assert process["initial_layer_line_width_mm"] == 0.42
    assert process["min_feature_size_pct"] == 10.0
    assert process["min_bead_width_pct"] == 85.0


def test_extract_print_process_falls_back_to_line_width_and_classic() -> None:
    process = extract_print_process(
        {
            "wall_generator": ["classic"],
            "nozzle_diameter": ["0.4"],
            "line_width": "0.45",
            "min_feature_size": "25%",
        }
    )
    assert process["wall_generator"] == "classic"
    assert process["initial_layer_line_width_mm"] == 0.45
    assert process["min_feature_size_pct"] == 25.0
    assert process["min_bead_width_pct"] is None


def test_extract_print_process_keeps_literal_one_percent() -> None:
    process = extract_print_process({"min_feature_size": "1%", "min_bead_width": "1%"})
    assert process["min_feature_size_pct"] == 1.0
    assert process["min_bead_width_pct"] == 1.0


def test_list_templates_lazily_parses_legacy_json_without_print_process(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr("core.custom_3mf_templates._root", lambda: tmp_path)
    template_id = uuid4().hex
    (tmp_path / f"{template_id}.json").write_text(
        json.dumps(
            {
                "metadata": {
                    "id": template_id,
                    "name": "Legacy tuned template",
                    "printer_model": "Bambu Lab P1S",
                    "slicer": "BambuStudio",
                    "nozzle_diameter": ["0.4"],
                    "filament_count": 4,
                },
                "settings": {
                    "wall_generator": "arachne",
                    "nozzle_diameter": ["0.4"],
                    "initial_layer_line_width": "0.42",
                    "min_feature_size": "15%",
                    "min_bead_width": "80%",
                },
            }
        ),
        encoding="utf-8",
    )

    listed = list_templates()
    assert len(listed) == 1
    process = listed[0]["print_process"]
    assert process["wall_generator"] == "arachne"
    assert process["initial_layer_line_width_mm"] == 0.42
    assert process["min_feature_size_pct"] == 15.0
    assert process["min_bead_width_pct"] == 80.0
