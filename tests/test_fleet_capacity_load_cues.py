"""Capacity Machines keeps CPU, placement session load, sessions and managed runs apart."""

from __future__ import annotations

import re
from dataclasses import replace

from brigade import fleet_admin_pages as pages
from brigade import fleet_deck_overview as overview
from brigade import fleet_deck_pages_http as http
from brigade.fleet_t3_unknown import T3_UNKNOWN_LABELS
from tests.test_fleet_deck_overview import NODE_A, NODE_B, NODE_C, NOW, _machine, _plane, _station, _stamp, _view

NODE_IDLE = "44444444-4444-4444-8444-444444444444"


def _fixture():
    """linux-a: CPU 42%, placement 110%, 18 sessions, no managed runs, 10 configured slots."""
    stations = (
        replace(_station(NODE_A, "linux-a", 10), sessions=18),
        _station(NODE_B, "linux-stale", 8),
        _station(NODE_C, "linux-unknown", 4),
        _station(NODE_IDLE, "linux-idle", 6),
    )
    machines = (
        _machine("linux-a", NODE_A, load="0.42"),
        _machine(
            "linux-stale",
            NODE_B,
            state="unknown",
            last_observed_at=_stamp(7200),
            available_slots="unknown",
            unused_reason="stale-telemetry",
            load="0.91",
        ),
        _machine("linux-unknown", NODE_C, load="unknown"),
        _machine("linux-idle", NODE_IDLE, load="0.03"),
    )
    view = _view(stations, plane=_plane(machines))
    return replace(view, machine_pressure={NODE_A: (None, 1.10), NODE_B: (None, 0.95), NODE_IDLE: (None, 0.0)})


def _capacity(selected: str) -> str:
    return http.render(
        "/deck/capacity",
        _fixture(),
        NOW,
        nonce="n",
        worklore_enabled=False,
        extras=http.AdminExtras(),
        board_options=None,
        query=f"selected={selected}",
    )


def _row(page: str, label: str) -> str:
    """The list row for one machine, as text."""
    start = page.index(f'<strong title="{label}">')
    return re.sub(r"<[^>]+>", " | ", page[start : page.index("</a>", start)])


def _bars(page: str, label: str) -> list[str]:
    start = page.index(f'<strong title="{label}">')
    return re.findall(r"<progress[^>]*>", page[start : page.index("</a>", start)])


def test_overview_and_capacity_report_the_same_cpu_and_placement_load():
    view = _fixture()
    home = overview.render_overview(view, NOW, worklore_enabled=False)
    capacity = _capacity(NODE_A)

    # Overview: its existing busy reason names the placement signal. CPU 42% is below the busy threshold.
    assert "Busy because: placement session load 110%" in home and "CPU 42%" not in home
    # Capacity: separate named signals on both the list row and the selected machine.
    for page_text in (_row(capacity, "linux-a"), capacity):
        assert "CPU utilization: 42%" in page_text or "CPU utilization</dt><dd>42%" in page_text
    assert "Placement session load</dt><dd>110% of configured slots (at or over capacity)</dd>" in capacity
    assert "Agent sessions</dt><dd>18</dd>" in capacity
    assert "Managed runs</dt><dd>0 of 10 configured slots</dd>" in capacity
    assert "Configured slots</dt><dd>10</dd>" in capacity
    assert "<dt>Load</dt>" not in capacity


def test_configured_slots_no_longer_render_a_full_idle_bar():
    capacity = _capacity(NODE_A)
    assert "capacity-bar" not in capacity and 'aria-label="Configured slots"' not in capacity
    bars = _bars(capacity, "linux-a")
    assert 'value="42" max="100" aria-label="CPU utilization 42%"' in bars[0]
    # 110% saturates the track but says so in text, in the label and with the warning class.
    assert 'class="load-bar load-bar--high" value="100" max="100" aria-label="Placement session load 110%"' in bars[1]
    assert 'value="0" max="10" aria-label="Managed runs"' in bars[2]
    assert len(bars) == 3


def test_stale_telemetry_is_unknown_not_a_last_known_reading():
    capacity = _capacity(NODE_B)
    row = _row(capacity, "linux-stale")
    assert "CPU utilization: not current (stale telemetry)" in re.sub(r"\s*\|\s*", "", row)
    assert "91%" not in capacity and "95%" not in capacity
    assert "CPU utilization</dt><dd>not current (stale telemetry)</dd>" in capacity
    assert "Placement session load</dt><dd>not current (stale telemetry)</dd>" in capacity
    assert _bars(capacity, "linux-stale") == ['<progress value="0" max="8" aria-label="Managed runs">']


def test_unknown_readings_stay_unknown_and_idle_machine_shows_real_low_load():
    unknown = _capacity(NODE_C)
    assert "CPU utilization</dt><dd>unknown</dd>" in unknown
    assert "Placement session load</dt><dd>unknown (no session count)</dd>" in unknown
    assert len(_bars(unknown, "linux-unknown")) == 1  # Managed runs only: nothing measured, nothing drawn.

    idle = _capacity(NODE_IDLE)
    assert "CPU utilization</dt><dd>3%</dd>" in idle
    assert "Placement session load</dt><dd>0% of configured slots</dd>" in idle
    assert "load-bar--high" not in _row(idle, "linux-idle") and "<dt>Load</dt>" not in idle


def test_session_observer_gap_reads_unknown_not_zero_sessions():
    view = _fixture()
    reason = next(iter(T3_UNKNOWN_LABELS))
    machines = tuple(
        replace(m, unused_reason=reason) if m.node_id == NODE_IDLE else m for m in view.control_plane.machines
    )
    view = replace(view, control_plane=replace(view.control_plane, machines=machines))
    page = pages.render_capacity(view, NOW, nonce="n", worklore_enabled=False, query=f"selected={NODE_IDLE}")
    assert "Agent sessions</dt><dd>unknown (session observer not reporting)</dd>" in page
