"""Capacity > Machines shows the resource panel for loaded, displayed machines only (synthetic fixtures)."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from brigade import fleet_admin_pages, fleet_command_deck as deck, fleet_deck_pages_http, fleet_hub, fleet_hub_policy
from brigade import fleet_machine_resources as resources
from tests.test_fleet_command_deck import _bearer, _login_cookie, _request, _start_hub
from tests.test_fleet_deck_overview import NODE_A, NODE_B, NODE_C, NOW, _mixed_view
from tests.test_fleet_routing import NODE_CLOUD, NODE_LINUX, NODE_LINUX_2, NODE_WINDOWS, _document, _observe

CONFIG = {
    "stations": [
        {"node_id": NODE_LINUX, "name": "linux-a", "capacity": 10},
        {"node_id": NODE_LINUX_2, "name": "linux-b", "capacity": 8},
        {"node_id": NODE_CLOUD, "name": "cloud-c", "capacity": 4},
    ]
}


def _stamp(seconds_ago):
    return (NOW - timedelta(seconds=seconds_ago)).isoformat()


def _seed(db):
    """linux-a fresh, linux-b reported 2h ago, cloud-c never reported, windows reports but is not a station."""
    conn = fleet_hub.open_db(db)
    try:
        fleet_hub_policy.save_policy(conn, _document(), expected_version=1, actor="operator", reason="capacity")
        for node in (NODE_LINUX, NODE_LINUX_2, NODE_CLOUD):
            fleet_hub.add_node(conn, node)  # enrolled, so the page does not call them offline for that reason
        now = datetime.now(timezone.utc)
        fresh = (now - timedelta(seconds=10)).isoformat()
        old = (now - timedelta(hours=2)).isoformat()
        _observe(conn, NODE_LINUX, load=0.42, observed_at=fresh, memory_pressure=0.63, swap_pressure=0.05)
        _observe(conn, NODE_LINUX_2, load=0.91, observed_at=old, memory_pressure=0.97, swap_pressure=0.88)
        _observe(conn, NODE_WINDOWS, load=0.99, observed_at=fresh, memory_pressure=0.99, swap_pressure=0.99)
    finally:
        conn.close()


def _details(page):
    """Each machine's detail pane keyed by its display name, with whether it is the shown one."""
    found = {}
    for block in re.findall(r'<article id="[^"]+"[^>]*data-record-detail.*?</article>', page, re.S):
        name = re.search(r"<h2[^>]*>([^<]+)</h2>", block).group(1)
        found[name] = (" hidden" not in block.split(">", 1)[0], block)
    return found


def _panel(body):
    return body[body.index('<section class="resource-panel"') :].split("</section>")[0]


def _card(panel, metric):
    return panel.split(f'data-metric="{metric}"')[1].split("</div>")[0]


def test_authenticated_get_shows_fresh_stale_and_unknown_machines_with_scoped_fields(tmp_path):
    with _start_hub(tmp_path, CONFIG) as (hub, db):
        _seed(db)
        assert _request(hub, "GET", "/deck/capacity")[0] == 401
        cookie = _login_cookie(hub, "/deck/capacity")
        status, _headers, page = _request(
            hub, "GET", f"/deck/capacity?selected={NODE_LINUX}", headers={"Cookie": cookie}
        )
    assert status == 200
    assert "Resource telemetry: 1 fresh · 1 stale · 1 unknown of 3 machines shown" in page
    details = _details(page)
    assert {name: shown for name, (shown, _body) in details.items()} == {
        "linux-a": True,
        "linux-b": False,
        "cloud-c": False,
    }

    fresh, stale, unknown = (_panel(details[name][1]) for name in ("linux-a", "linux-b", "cloud-c"))
    assert 'data-state="fresh"' in fresh
    assert "<b>42%</b>" in _card(fresh, "cpu") and "Reported CPU load" in _card(fresh, "cpu")
    assert "<b>63% unavailable</b>" in _card(fresh, "memory") and "Swap in use 5%" in _card(fresh, "memory")
    assert "<b>Fresh</b>" in _card(fresh, "diagnostics")

    assert 'data-state="stale"' in stale
    for metric in ("cpu", "memory"):
        assert "<b>No reading</b>" in _card(stale, metric)
    assert "<b>Stale</b>" in _card(stale, "diagnostics")
    assert 'data-state="unknown"' in unknown and "No telemetry snapshot" in _card(unknown, "diagnostics")
    for metric in ("cpu", "memory"):
        assert "<b>No reading</b>" in _card(unknown, metric)

    # Fields stay with their own machine: another machine's values never appear in a panel.
    assert not re.search(r"9[179]%|88%|99%", stale + unknown)
    assert not re.search(r"\b(42|63|5)%", stale + unknown)
    assert not re.search(r"9[179]%|88%|99%", fresh)
    # A machine outside the configured stations is neither read nor shown, and nothing leaks into the page.
    assert "99%" not in page and "97%" not in page and "88%" not in page


def test_selected_machine_changes_the_shown_pane_and_disk_is_never_substituted(tmp_path):
    with _start_hub(tmp_path, CONFIG) as (hub, db):
        _seed(db)
        headers = {"Cookie": _login_cookie(hub, "/deck/capacity")}
        pages = {
            node: _request(hub, "GET", f"/deck/capacity?selected={node}", headers=headers)[2]
            for node in (NODE_LINUX, NODE_LINUX_2, NODE_CLOUD)
        }
    shown = {}
    for node, page in pages.items():
        details = _details(page)
        shown[node] = [name for name, (visible, _body) in details.items() if visible]
    assert shown == {NODE_LINUX: ["linux-a"], NODE_LINUX_2: ["linux-b"], NODE_CLOUD: ["cloud-c"]}
    disks = set()
    for page in pages.values():
        for _visible, body in _details(page).values():
            disk = _card(_panel(body), "disk")
            assert "<b>Unavailable</b>" in disk and "No node reports disk space to the Hub." in disk
            assert not re.search(r"\d", re.sub(r"<[^>]+>", " ", disk))  # text only: no figure on any machine's card
            disks.add(disk)
    assert len(disks) == 1  # every machine's disk card is identical: no value moves between machines


def test_bearer_and_cookie_reads_match_and_stay_read_only(tmp_path):
    with _start_hub(tmp_path, CONFIG) as (hub, db):
        _seed(db)
        by_bearer = _request(hub, "GET", f"/deck/capacity?selected={NODE_LINUX}", headers=_bearer())[2]
        by_cookie = _request(
            hub, "GET", f"/deck/capacity?selected={NODE_LINUX}", headers={"Cookie": _login_cookie(hub)}
        )[2]
    strip = lambda text: re.sub(r"Observed \d+s ago", "Observed Ns ago", text)  # noqa: E731
    assert strip(_panel(_details(by_bearer)["linux-a"][1])) == strip(_panel(_details(by_cookie)["linux-a"][1]))


def test_build_view_issues_one_bounded_read_for_the_displayed_stations(tmp_path):
    conn = fleet_hub.init_db(tmp_path / "hub.db")
    _seed(tmp_path / "hub.db")
    config = deck.DeckConfig(
        stations=tuple(
            deck.StationConfig(node, name, 4) for node, name in ((NODE_LINUX, "linux-a"), (NODE_CLOUD, "cloud-c"))
        )
    )
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    view, _runs, _sessions = fleet_deck_pages_http.build_view(conn, config, datetime.now(timezone.utc))
    conn.set_trace_callback(None)
    reads = [s for s in statements if "ids.value" in s and "t.memory_pressure" in s]
    assert len(reads) == 1
    assert NODE_LINUX in reads[0] and NODE_CLOUD in reads[0]
    assert NODE_LINUX_2 not in reads[0] and NODE_WINDOWS not in reads[0]
    assert not [s for s in reads if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    assert set(view.machine_resources) == {NODE_LINUX}  # cloud-c has no row, so it is absent (unknown)
    assert view.machine_resources[NODE_LINUX].state == resources.FRESH
    conn.close()


def _page(view):
    return fleet_admin_pages.render_capacity(
        view, NOW, nonce="n", worklore_enabled=False, tab="capacity", query=f"selected={NODE_A}"
    )


def test_panel_is_absent_until_readings_are_loaded():
    page = _page(_mixed_view())
    assert 'class="resource-panel"' not in page and "Resource telemetry:" not in page


def test_capacity_status_overrides_a_snapshot_that_is_fresh_by_its_own_ttl():
    # The fixture's linux-b and win-a are stale or offline on the page. A fresh-looking report must not
    # contradict that: the panel withholds it and says why, matching the page's own "not current" cue.
    fresh = resources.classify(_stamp(5), 300, "available", 0.77, 0.66, 0.1, now=NOW)
    view = replace(_mixed_view(), machine_resources={NODE_A: fresh, NODE_B: fresh, NODE_C: fresh})
    page = _page(view)
    assert page.count('class="resource-panel"') == 3
    assert "Resource telemetry: 1 fresh · 2 stale · 0 unknown of 3 machines shown" in page
    assert page.count("<b>77%</b>") == 1 and page.count("<b>66% unavailable</b>") == 1  # only linux-a
    assert "Capacity status is stale." in page and "Capacity status is offline." in page
