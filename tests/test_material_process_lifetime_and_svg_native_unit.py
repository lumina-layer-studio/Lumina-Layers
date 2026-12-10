"""Regression tests for MaterialProcessLifetime cleanup safety and native SVG metadata handling."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

import psutil
import pytest

from core import material_process_lifetime as lifetime_mod
from core.material_process_lifetime import MaterialProcessLifetime, _process_alive, _watch_parent
from core.native_svg_adapter import NativeSvgFallback, NativeSvgGeometry, analyze_native_svg


def test_material_process_lifetime_close_tolerates_predeleted_temp_directory() -> None:
    """close() must not raise FileNotFoundError if the ownership temp directory was already removed."""
    lifetime = MaterialProcessLifetime()
    lifetime.open()
    assert lifetime.name is not None
    owner_dir = Path(lifetime.name)
    assert owner_dir.is_dir()

    # Simulate macOS temp cleanup or monitor cleanup removing the owner directory early.
    shutil.rmtree(owner_dir)
    assert not owner_dir.exists()

    lifetime.close()

    assert lifetime._directory is None
    assert lifetime._monitor is None
    # A second close() call must remain an idempotent no-op.
    lifetime.close()


def test_watch_parent_exits_cleanly_if_owner_directory_disappears(tmp_path: Path) -> None:
    """The monitor helper must exit cleanly instead of raising FileNotFoundError when directory disappears."""
    owner_dir = tmp_path / "lumina-material-owner-gone"
    owner_dir.mkdir()
    pid = os.getpid()
    created = psutil.Process(pid).create_time()

    # Delete the directory on the first sleep; fail fast if _watch_parent keeps spinning.
    sleep_calls = 0

    def remove_on_first_sleep(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 1:
            shutil.rmtree(owner_dir, ignore_errors=True)
        elif sleep_calls >= 3:
            raise AssertionError("_watch_parent kept spinning after owner directory disappeared")

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(lifetime_mod.time, "sleep", remove_on_first_sleep)
        _watch_parent(str(owner_dir), pid, created)
    finally:
        monkeypatch.undo()

    assert not owner_dir.exists()


def test_process_alive_tolerates_subsecond_create_time_clock_jitter() -> None:
    """Sub-second NTP/sleep create_time jitter must not look like a dead parent."""
    pid = os.getpid()
    created = psutil.Process(pid).create_time()
    assert _process_alive(pid, created + 0.05) is True
    assert _process_alive(pid, created - 0.05) is True
    # Large timestamps still clearly distinguish PID reuse.
    assert _process_alive(pid, created + 30.0) is False


def test_native_svg_keeps_vtracer_title_and_desc_on_native_path(tmp_path: Path) -> None:
    """VTracer-style SVGs with <title>, <desc>, and translate transforms must stay native."""
    pytest.importorskip("lumina_svg_core")
    svg_path = tmp_path / "vtracer_style.svg"
    svg_path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!-- Generator: visioncortex VTracer 0.6.12 -->\n'
        '<svg version="1.1" xmlns="http://www.w3.org/2000/svg" '
        'width="100" height="100" viewBox="0 0 100 100">\n'
        '<title>Synthetic vector test</title>\n'
        '<desc>Editable colored Bezier paths; no embedded bitmap.</desc>\n'
        '<path d="M0 0 C33 0 66 0 100 0 C100 33 100 66 100 100 '
        'C66 100 33 100 0 100 C0 66 0 33 0 0 Z" fill="#341018" transform="translate(0,0)"/>\n'
        '<path d="M20 20 H80 V80 H20 Z" fill="#d4a020" transform="translate(0,0)"/>\n'
        '</svg>\n',
        encoding="utf-8",
    )

    outcome = analyze_native_svg(str(svg_path), 100.0, 0.05, expand_stroke_to_fill=False)

    assert isinstance(outcome, NativeSvgGeometry), outcome
    assert len(outcome.shape_data) == 2
    assert len(outcome.clipped_shapes) == 2


@pytest.mark.parametrize(
    ("fixture_name", "svg_content"),
    [
        (
            "inkscape_namedview.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
            'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            'width="20" height="20" viewBox="0 0 20 20">'
            '<sodipodi:namedview id="namedview1" pagecolor="#ffffff"/>'
            '<defs><inkscape:path-effect effect="bspline"/></defs>'
            '<g inkscape:groupmode="layer" inkscape:label="Layer 1">'
            '<rect x="2" y="2" width="16" height="16" fill="#cc3322"/>'
            '</g></svg>',
        ),
        (
            "illustrator_pgf.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:i="http://ns.adobe.com/AdobeIllustrator/10.0/" '
            'width="20" height="20" viewBox="0 0 20 20">'
            '<i:pgf id="adobe_illustrator_pgf">eJxL</i:pgf>'
            '<path d="M0 0 H20 V20 H0 Z" fill="#114488"/>'
            '</svg>',
        ),
    ],
)
def test_native_svg_strips_non_rendering_authoring_metadata_namespaces(
    tmp_path: Path, fixture_name: str, svg_content: str,
) -> None:
    """Inkscape/Illustrator authoring metadata elements must not force a slow legacy fallback."""
    pytest.importorskip("lumina_svg_core")
    svg_path = tmp_path / fixture_name
    svg_path.write_text(svg_content, encoding="utf-8")

    outcome = analyze_native_svg(str(svg_path), 40.0, 0.05, expand_stroke_to_fill=False)

    assert isinstance(outcome, NativeSvgGeometry), outcome
    assert len(outcome.clipped_shapes) == 1
    # Original user file on disk must remain completely untouched.
    assert svg_path.read_text(encoding="utf-8") == svg_content


def test_native_svg_still_falls_back_for_unknown_custom_namespace_elements(tmp_path: Path) -> None:
    """Unknown non-authoring XML namespaces must continue to fail closed to legacy."""
    pytest.importorskip("lumina_svg_core")
    svg_path = tmp_path / "unknown_ns.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:custom="urn:unknown-render" '
        'width="20" height="20" viewBox="0 0 20 20">'
        '<custom:widget width="10" height="10"/>'
        '<rect x="0" y="0" width="20" height="20" fill="#123456"/>'
        '</svg>',
        encoding="utf-8",
    )

    outcome = analyze_native_svg(str(svg_path), 40.0, 0.05, expand_stroke_to_fill=False)

    assert isinstance(outcome, NativeSvgFallback)
    assert outcome.reason_code == "unsupported_namespace"


def test_native_svg_rejects_dtd_after_large_comment_and_in_utf16(tmp_path: Path) -> None:
    """DTD/ENTITY declarations at any offset or encoding must never be stripped or bypassed."""
    from core.native_svg_adapter import _strip_non_rendering_authoring_elements

    long_comment = "<!-- " + ("x" * 5000) + " -->"
    delayed_dtd = tmp_path / "delayed_dtd.svg"
    delayed_dtd.write_bytes(
        (
            f"{long_comment}\n"
            '<!DOCTYPE svg [<!ENTITY fillc "#ff0000">]>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
            'width="20" height="20" viewBox="0 0 20 20">'
            '<sodipodi:namedview id="nv1"/>'
            '<rect width="20" height="20" fill="&fillc;"/></svg>'
        ).encode("utf-8")
    )
    assert _strip_non_rendering_authoring_elements(str(delayed_dtd)) is None

    utf16_dtd = tmp_path / "utf16_dtd.svg"
    utf16_dtd.write_bytes(
        (
            '<?xml version="1.0" encoding="utf-16"?>'
            '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
            '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">'
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
            'width="20" height="20" viewBox="0 0 20 20">'
            '<sodipodi:namedview id="nv1"/>'
            '<rect width="20" height="20" fill="#ff0000"/></svg>'
        ).encode("utf-16")
    )
    assert _strip_non_rendering_authoring_elements(str(utf16_dtd)) is None


def test_native_svg_stripping_does_not_mutate_global_namespace_map(tmp_path: Path) -> None:
    """Stripping authoring metadata must not mutate ElementTree global _namespace_map."""
    import xml.etree.ElementTree as ET
    from core.native_svg_adapter import _strip_non_rendering_authoring_elements

    svg_path = tmp_path / "inkscape_isolated.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
        'width="20" height="20" viewBox="0 0 20 20">'
        '<sodipodi:namedview id="nv1"/>'
        '<rect width="20" height="20" fill="#336699"/></svg>',
        encoding="utf-8",
    )
    before_map = dict(ET._namespace_map)
    # Remove svg/xlink temporarily if already registered to detect any mutation.
    removed_entries = {
        k: ET._namespace_map.pop(k)
        for k in ("http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink")
        if k in ET._namespace_map
    }
    try:
        snapshot_before = dict(ET._namespace_map)
        sanitized = _strip_non_rendering_authoring_elements(str(svg_path))
        assert sanitized is not None
        assert dict(ET._namespace_map) == snapshot_before
    finally:
        ET._namespace_map.clear()
        ET._namespace_map.update(before_map)
        ET._namespace_map.update(removed_entries)


def test_native_svg_preserves_specific_retry_fallback_reason(tmp_path: Path) -> None:
    """When stripping authoring metadata exposes a real unsupported feature, return the new reason."""
    pytest.importorskip("lumina_svg_core")
    svg_path = tmp_path / "inkscape_with_foreign_object.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
        'width="20" height="20" viewBox="0 0 20 20">'
        '<sodipodi:namedview id="nv1"/>'
        '<foreignObject width="10" height="10"/>'
        '<rect width="20" height="20" fill="#336699"/></svg>',
        encoding="utf-8",
    )

    outcome = analyze_native_svg(str(svg_path), 40.0, 0.05, expand_stroke_to_fill=False)

    assert isinstance(outcome, NativeSvgFallback)
    assert outcome.reason_code == "unsupported_element"


def test_clean_abandoned_work_verifies_process_fingerprint_before_kill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_clean_abandoned_work must refuse to kill a reused PID whose fingerprint mismatches."""
    import json
    from core.material_process_lifetime import _clean_abandoned_work

    killed_pids: list[int] = []

    class _FakeProcess:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def create_time(self) -> float:
            return 1000.0

        def exe(self) -> str:
            return "/usr/bin/unrelated-app" if self.pid == 42424 else "/usr/bin/python3"

        def cmdline(self) -> list[str]:
            return ["/usr/bin/unrelated-app"] if self.pid == 42424 else ["/usr/bin/python3", "-c", "worker"]

        def uids(self):
            return type("Uids", (), {"real": 501})()

        def status(self) -> str:
            return psutil.STATUS_RUNNING

        def kill(self) -> None:
            killed_pids.append(self.pid)

    monkeypatch.setattr(lifetime_mod.psutil, "Process", _FakeProcess)
    monkeypatch.setattr(lifetime_mod.psutil, "wait_procs", lambda procs, timeout=5: (procs, []))

    owner_dir = tmp_path / "lumina-material-owner-fp"
    owner_dir.mkdir()
    # Record 1: same PID creation window but mismatched executable -> MUST NOT kill.
    (owner_dir / "child-42424.json").write_text(
        json.dumps({
            "pid": 42424,
            "created": 1000.1,
            "exe": "/usr/bin/python3",
            "cmdline": ["/usr/bin/python3", "-c", "worker"],
            "uid": 501,
        }),
        encoding="utf-8",
    )
    # Record 2: matching executable + cmdline + uid -> MUST kill.
    (owner_dir / "child-42425.json").write_text(
        json.dumps({
            "pid": 42425,
            "created": 1000.1,
            "exe": "/usr/bin/python3",
            "cmdline": ["/usr/bin/python3", "-c", "worker"],
            "uid": 501,
        }),
        encoding="utf-8",
    )

    _clean_abandoned_work(owner_dir)
    assert killed_pids == [42425]
