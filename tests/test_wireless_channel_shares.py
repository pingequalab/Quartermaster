"""Native wireless ownership requires bounded, correlated end-to-end receipts."""

from pathlib import Path
import shutil
import subprocess

import pytest

from quartermaster.nodes import esp32
from quartermaster.nodes.coordination import MAX_PENDING, REQUEST_SECONDS, REQUESTS_PER_SECOND
from quartermaster.radio import planner
from tests.fakes import Clock
from tests.test_nodes import ONE, TWO, THREE


def rig(boards=("c5",), modern=True):
    ids = ((TWO, THREE) + tuple("a0b1c2d3%04x" % i for i in range(15)))[:len(boards)]
    cfg = {"country": "US", "nodes": [{"id": ONE, "name": "Hub", "hub": True}] +
           [{"id": node_id, "name": "Leaf", "wireless": True, "ble": True} for node_id in ids]}
    clock = Clock()
    manager = esp32.NodeManager(cfg, threads=False, clock=clock, allow_scout=True)
    hub = esp32.NodeLink("hub", None, manager, clock)
    hub.hello = esp32.hello_record(["H", "1", ONE, "1.3.3-rc1", "1.2", "4", "0", "c5",
                                   "wifi24+wifi5+ble+espnow" + ("+coord1" if modern else ""), "US", "0", "idle"])
    hub.identity, hub.ready = {"factory": ONE, "legacy": ONE}, True
    manager.links[ONE] = hub
    owner = object()
    manager.attach(owner, lambda *_: None)
    manager.hub_ok = manager.hub_run = True
    leaves = []
    for node_id, board in zip(ids, boards):
        leaf = manager._air_link(node_id)
        leaf.hello = esp32.hello_record(["H", "1", node_id, "1.3.3-rc1", "1.2", "4", "0", board,
                                        "wifi24+wifi5+wifi6+ble+espnow" + ("+coord1" if modern else ""),
                                        "US", "0", "run"])
        leaf.identity, leaf.heard = {"factory": node_id, "legacy": node_id}, clock()
        leaves.append(leaf)
    manager._key = None
    manager._replan()
    return manager, owner, clock, hub, leaves


def reply(manager, link, clock, *, boot=None, plan=None, token=None, role=None,
          epoch=None, remaining=9000, generation=None, advance=0.15, corrupt=None):
    coord = manager._wireless_coord
    request = coord.pending[link]
    clock.now += advance
    plan = plan or manager.plans.get(link.node_id) or planner.Plan(0, "US", 1, 1, 30, 80, 110, False)
    row = ["Q", "1", token or request.token, boot or ("12345678" if link.AIR else "87654321"),
           epoch or request.epoch, str(plan.version), str(plan.ghz2), str(plan.ghz5), str(int(plan.ble)),
           plan.country, role or ("air" if link.AIR else "hub"), "1", "1" if link.AIR else "0",
           str(remaining if link.AIR and request.plan is not None else 0), str(int(clock() * 1000))]
    if corrupt is not None:
        row[corrupt[0]] = corrupt[1]
    if generation is not None:
        coord.received(link, row, clock(), generation)
    elif link.AIR:
        manager.relayed(link.hub, ["R", link.node_id, "@Q", *row[1:]], clock())
    else:
        link._fields(row, clock())
    return row


def establish(manager, clock, hub, leaves):
    manager._wireless_coord.tick()
    reply(manager, hub, clock)
    manager._wireless_coord.tick()
    for leaf in leaves:
        reply(manager, leaf, clock)  # Boot discovery is not ownership.
    clock.now += .6
    manager._wireless_coord.tick()
    for leaf in leaves:
        reply(manager, leaf, clock)


def test_wireless_requires_hub_and_leaf_proofs_not_queued_to_ack_or_status():
    manager, owner, clock, hub, leaves = rig()
    leaf = leaves[0]
    assert manager.channel_participants(owner) == ()
    plan = manager.plans[leaf.node_id]
    leaf._fields(["A", "1", "PLAN", "ok", str(plan.version)], clock())
    leaf._fields(["S", "2", "100", "5", "500", "1", "1", "0", str(plan.version), "10000", "run"], clock())
    assert manager.channel_participants(owner) == ()
    establish(manager, clock, hub, leaves)
    row, = manager.channel_participants(owner)
    assert row["transport_kind"] == "wireless" and row["operational_claim"]
    assert row["frequencies"] == row["legal_frequencies"]
    assert leaf.seq == 2  # New receipt never disturbs observation ordering.
    assert ONE not in manager.plans  # Hub scans nothing.


@pytest.mark.parametrize("problem", ["wrong-token", "late", "generation", "old-hub", "boot", "plan", "bitmap",
                                      "epoch", "idle", "expired", "capability"])
def test_wrong_delayed_or_retired_receipt_cannot_qualify_a_wireless_share(problem):
    manager, owner, clock, hub, leaves = rig()
    leaf = leaves[0]
    establish(manager, clock, hub, leaves)
    manager._wireless_coord.proofs.pop(leaf)
    clock.now += .6
    manager._wireless_coord.tick()
    args = {}
    if problem == "wrong-token":
        args["token"] = "0" * 16
    elif problem == "late":
        args["advance"] = REQUEST_SECONDS + .1
    elif problem == "generation":
        args["generation"] = manager.recording_generation - 1
    elif problem == "old-hub":
        manager.hub_link = esp32.NodeLink("replacement", None, manager, clock)
    elif problem == "boot":
        args["boot"] = "11223344"
    elif problem == "plan":
        args["plan"] = manager.plans[leaf.node_id]._replace(version=999)
    elif problem == "bitmap":
        args["plan"] = manager.plans[leaf.node_id]._replace(ghz5=1)
    elif problem == "epoch":
        args["epoch"] = "ffffffff"
    elif problem == "idle":
        args["corrupt"] = (11, "0")
    elif problem == "expired":
        args["remaining"] = 0
    elif problem == "capability":
        leaf.hello["capabilities"] = ("wifi24", "wifi5")
    reply(manager, leaf, clock, **args)
    assert not any(row["operational_claim"] for row in manager.channel_participants(owner))


def test_duplicate_receipt_does_not_refresh_lease_and_new_activity_requires_new_proof():
    manager, owner, clock, hub, leaves = rig()
    establish(manager, clock, hub, leaves)
    leaf, coord = leaves[0], manager._wireless_coord
    clock.now += 3.1
    coord.tick()
    row = reply(manager, leaf, clock)
    accepted = coord.proofs[leaf]["at"]
    clock.now += 1
    leaf._fields(row, clock())
    assert coord.proofs[leaf]["at"] == accepted
    manager.detach(owner)
    manager.attach(owner, lambda *_: None)
    leaf._fields(row, clock())
    assert not any(item["operational_claim"] for item in manager.channel_participants(owner))


def test_mixed_leaf_capability_and_saved_bands_never_assign_unsupported_channels():
    manager, owner, clock, hub, leaves = rig(("c3", "c5"))
    establish(manager, clock, hub, leaves)
    rows = manager.channel_participants(owner)
    assert len(rows) == 2 and all(row["operational_claim"] for row in rows)
    first, second = (next(row for row in rows if row["participant_id"] == leaf._shared_participant) for leaf in leaves)
    assert first["legal_frequencies"] and max(first["legal_frequencies"]) < 2500
    assert any(value > 5000 for value in second["legal_frequencies"])
    assert max(second["legal_frequencies"]) < 6000
    for node_id in (TWO, THREE):
        manager._entry(node_id)["wifi_band"] = "2.4"
    manager._replan()
    assert all(max(row["legal_frequencies"]) < 2500 for row in manager.channel_participants(owner))
    assert all(plan.ble for plan in manager.plans.values())


def test_wireless_staged_reduction_requires_new_exact_receipt_and_old_receipt_cannot_commit():
    manager, owner, clock, hub, leaves = rig()
    establish(manager, clock, hub, leaves)
    row, = manager.channel_participants(owner)
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {row["participant_id"]: (5180,)}, 1)
    assert not manager.commit_channel_shares(ticket, 1)
    assert manager.commit_channel_shares(ticket, 1, set(row["frequencies"]) - {5180})
    assert not manager.channel_participants(owner)[0]["operational_claim"]
    clock.now += .6
    manager._wireless_coord.tick()
    reply(manager, leaves[0], clock)
    current, = manager.channel_participants(owner)
    assert current["operational_claim"] and current["frequencies"] == (5180,)
    assert manager.plans[TWO].ble


def test_legacy_wireless_reports_remain_independent_and_no_coord_command_is_sent():
    manager, owner, clock, hub, leaves = rig(modern=False)
    assert manager.channel_participants(owner) == ()
    assert not manager._wireless_coord.pending
    assert manager.plans and all(b"COORD" not in command for command in hub._outbox)


@pytest.mark.parametrize("board,expected", [("c3", False), ("c6", False), ("s3", False), ("unknown", False),
                                            ("", False), ("c5-s3", False), ("c5", True), ("stamp-c5", True)])
def test_strict_native_band_boundary_does_not_use_led_fallback(board, expected):
    manager, _, _, _, leaves = rig((board,))
    caps = manager.scan_capabilities(leaves[0].node_id)
    assert ("wifi5" in caps) == expected
    assert "wifi6" not in caps


@pytest.mark.parametrize("latency", [.2, 1.0])
def test_seventeen_mixed_leaves_fit_bounded_fair_control_budget(latency):
    manager, owner, clock, hub, leaves = rig(tuple(("c5", "c3", "c6", "s3")[i % 4] for i in range(17)))
    coord = manager._wireless_coord
    sent, observed, peak_pending, all_operational = set(), {}, 0, 0
    commands = []
    for _ in range(900):
        clock.now += .1
        coord.tick()
        commands.extend(item for item in hub._outbox if b"COORD" in item)
        hub._outbox.clear()  # A functioning serial writer consumes the queued requests.
        for link, request in tuple(coord.pending.items()):
            if request.token not in sent:
                sent.add(request.token)
                observed[request.token] = (link, request.sent)
            if clock() - request.sent >= latency:
                remaining = max(0, request.deadline - int(clock() * 1000)) if request.plan else 0
                reply(manager, link, clock, advance=0, remaining=remaining)
        peak_pending = max(peak_pending, len(coord.pending))
        rows = manager.channel_participants(owner)
        if len(rows) == 17 and all(row["operational_claim"] for row in rows):
            all_operational += 1
        assert len(coord.known) <= 18
    assert all_operational >= 200, "All supported leaves must remain usable under a realistic stable hub load"
    assert peak_pending <= MAX_PENDING
    assert len(sent) <= int(clock() * REQUESTS_PER_SECOND) + 4
    assert {link for link, _ in observed.values()} == {hub, *leaves}
    # Maximum command count and bytes at the host serial boundary remain
    # bounded; queueing does not discard Wi-Fi/BLE observations to make room.
    assert all(len(item) <= 96 for item in commands)
    assert sum(map(len, commands)) / clock() < 400


def test_unresponsive_replacement_links_do_not_accumulate_requests_or_receipts():
    manager, owner, clock, hub, leaves = rig()
    coord = manager._wireless_coord
    coord.tick()
    reply(manager, hub, clock)
    for _ in range(200):
        previous = manager.air[TWO]
        replacement = esp32.AirLink(TWO, hub, manager, clock)
        replacement.hello, replacement.identity, replacement.heard = previous.hello, previous.identity, clock()
        manager.air[TWO] = replacement
        clock.now += .7
        hub._outbox.clear()
        coord.tick()
        if hub in coord.pending:
            reply(manager, hub, clock, advance=0)
        for mapping in (coord.pending, coord.proofs, coord.known, coord.last):
            assert len(mapping) <= 2 and previous not in mapping
        assert not any(row["operational_claim"] for row in manager.channel_participants(owner))


def test_delayed_saturated_hub_never_reuses_expired_ownership():
    manager, owner, clock, hub, leaves = rig()
    establish(manager, clock, hub, leaves)
    old = manager._wireless_coord.proofs[leaves[0]].copy()
    clock.now += 20
    manager._wireless_coord.tick()
    assert not any(row["operational_claim"] for row in manager.channel_participants(owner))
    assert manager._wireless_coord.proofs[leaves[0]]["at"] == old["at"]


def test_stalled_serial_writer_bounds_coord_queue_and_stop_still_revokes_activity():
    manager, owner, clock, hub, leaves = rig()
    establish(manager, clock, hub, leaves)
    for _ in range(300):
        clock.now += .2
        manager._wireless_coord.tick()
    assert sum(b"COORD" in item for item in hub._outbox) <= 8
    manager.detach(owner)
    assert manager.owner is None and not manager._wireless_coord.pending
    assert sum(b"COORD" in item for item in hub._outbox) <= 8
    assert any(item.startswith(b"#STOP") for item in hub._outbox)


@pytest.mark.parametrize("nested", [False, True])
def test_scout_transport_admits_only_bounded_coordination_command(nested):
    from quartermaster.nodes.scout_poll import ProtocolError, validate_command
    prefix = ("TO", ONE, "COORD") if nested else ("COORD",)
    args = ("0123456789abcdef", "12345678", "12345678", "12", "4294967295")
    assert validate_command(esp32.command(*prefix, *args))
    for index, value in ((0, "bad"), (1, "123"), (2, "-1"), (3, "4294967296"), (4, "0,START")):
        invalid = list(args)
        invalid[index] = value
        with pytest.raises(ProtocolError):
            validate_command(esp32.command(*prefix, *invalid))


@pytest.mark.parametrize("relay", [False, True])
def test_scout_coord_receipts_are_opaque_control_without_gps_age_rewriting(relay):
    from quartermaster.nodes.scout_port import translate
    from tests.test_scout_port import fixture
    body = b"Q,1,0123456789abcdef,12345678,23456789,7,1,2,1,US,air,1,1,9000,123456"
    if relay:
        body = b"R,aabbccddeeff,@" + body
    record, anchor, now = fixture(body)
    converted = translate(record, now, anchor)
    assert converted.line == record.opaque and converted.native_age_ms is None
    assert converted.observation_age_lower_ms is None and converted.observation_age_upper_ms is None


def test_leaf_reboot_and_new_hub_session_require_new_incarnation_receipts():
    manager, owner, clock, hub, leaves = rig()
    establish(manager, clock, hub, leaves)
    leaf = leaves[0]
    old_participant = manager.channel_participants(owner)[0]["participant_id"]
    old_ticket = manager.begin_channel_shares(owner)
    clock.now += 3.1
    manager._wireless_coord.tick()
    reply(manager, leaf, clock, boot="99887766")
    assert not manager.renew_channel_shares(old_ticket)
    assert not any(row["operational_claim"] for row in manager.channel_participants(owner))
    clock.now += .6
    manager._wireless_coord.tick()
    reply(manager, leaf, clock, boot="99887766")  # New-boot discovery.
    clock.now += .6
    manager._wireless_coord.tick()
    reply(manager, leaf, clock, boot="99887766")
    current, = manager.channel_participants(owner)
    assert current["operational_claim"] and current["participant_id"] != old_participant
    manager.restarted(hub)
    assert not any(row["operational_claim"] for row in manager.channel_participants(owner))


@pytest.mark.parametrize("change", ["hub-role", "hub-idle", "leaf-board", "leaf-capability", "leaf-firmware"])
def test_explicit_current_role_or_identity_change_revokes_old_proof_immediately(change):
    manager, owner, clock, hub, leaves = rig()
    establish(manager, clock, hub, leaves)
    leaf = leaves[0]
    clock.now += 3.1
    manager._wireless_coord.tick()
    if change == "hub-role":
        reply(manager, hub, clock, role="usb")
    elif change == "hub-idle":
        reply(manager, hub, clock, corrupt=(11, "0"))
    else:
        field, value = {"leaf-board": ("board", "c3"), "leaf-capability": ("capabilities", ("wifi24", "coord1")),
                        "leaf-firmware": ("firmware", "1.3.3-rc2")}[change]
        leaf.hello[field] = value
    assert not any(row["operational_claim"] for row in manager.channel_participants(owner))


def test_portable_scan_snapshot_and_batch_generation_fence(tmp_path):
    from tests.test_node_startup import MAIN, function
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("Native C compiler required")
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <string.h>
#include "coordination.h"
enum {ROLE_USB,ROLE_HUB,ROLE_AIR};
static unsigned held;
#define portENTER_CRITICAL(lock) do {(void)(lock);assert(!held);held=1;} while(0)
#define portEXIT_CRITICAL(lock) do {(void)(lock);assert(held);held=0;} while(0)
static struct {proto_plan_t plan;uint32_t gen,plan_gen,wifi_generation;unsigned role;bool running,wifi_active;int lock;} node;
static coord_t coordination;
static uint32_t node_ms(void) {return 1000;}
'''
    for signature in ("void node_scan_plan(", "bool node_scan_begin(", "void node_scan_end(", "int node_coord_line("):
        source += function("main.c", signature)
    source += r'''
int main(void) {
    coord_init(&coordination, 0x12345678);
    coordination.epoch=0x11223344;coordination.armed=true;coordination.deadline=9000;
    node.plan=(proto_plan_t){.version=7,.country="US",.ch2=1,.ch5=2,.ble=1};
    node.gen=3;node.plan_gen=8;node.running=true;node.role=ROLE_AIR;
    proto_plan_t copied;uint32_t generation,plan_generation;char line[241];
    node_scan_plan(&copied,&generation,&plan_generation);
    assert(copied.version==7&&generation==3&&plan_generation==8);
    node.plan.version=8;node.plan.ch5=4;node.gen=4;node.plan_gen=9;
    assert(!node_scan_begin(generation)); /* Old bitmap cannot borrow new generation. */
    assert(node_scan_begin(4));
    assert(node_coord_line(line,sizeof(line),"0123456789abcdef")>0);
    assert(strstr(line,",8,1,4,1,US,air,1,1,8000,1000*")); /* Same active batch is valid. */
    node.plan.version=9;node.plan.ch5=8;node.gen=5;
    assert(node_coord_line(line,sizeof(line),"0123456789abcdef")>0);
    assert(strstr(line,",9,1,8,1,US,air,1,0,8000,1000*")); /* Old batch cannot prove new plan. */
    node_scan_end();
    assert(node_coord_line(line,sizeof(line),"0123456789abcdef")>0);
    assert(strstr(line,",9,1,8,1,US,air,1,1,8000,1000*"));
    assert(node.running&&node.plan.ble==1);
    return 0;
}
'''
    path, binary = tmp_path / "batch.c", tmp_path / "batch"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    "-I" + str(MAIN), str(path), str(MAIN / "coordination.c"), str(MAIN / "proto.c"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True)


def test_portable_air_lease_expiry_stops_batch_without_stopping_ble_or_contact(tmp_path):
    from tests.test_node_startup import function
    from tests.test_scout_flow import run_flow
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "proto.h"
#define ESP_OK 0
#define WIFI_SCAN_TYPE_PASSIVE 1
#define WIFI_SCAN_TYPE_ACTIVE 0
#define pdMS_TO_TICKS(x) (x)
enum {ROLE_USB,ROLE_HUB,ROLE_AIR};
typedef int esp_err_t;
typedef struct {bool show_hidden;int scan_type;struct {struct {unsigned min,max;} active;unsigned passive;} scan_time;
                struct {uint16_t ghz_2_channels;uint32_t ghz_5_channels;} channel_bitmap;} wifi_scan_config_t;
static struct {bool running;unsigned role;uint32_t gen;} node={true,ROLE_AIR,7};
static int done,stops,ended;static uint32_t now,stopped_at;
static uint32_t node_ms(void) {return now;}
static bool node_wifi_allowed(void) {return now<200;}
static bool node_scan_begin(uint32_t gen) {return gen==7;}
static void node_scan_end(void) {ended++;}
static int xSemaphoreTake(int semaphore,uint32_t wait) {(void)semaphore;now+=wait;return 0;}
static esp_err_t esp_wifi_scan_start(const wifi_scan_config_t *cfg,bool block) {assert(cfg&&!block);return ESP_OK;}
static esp_err_t esp_wifi_scan_stop(void) {stops++;stopped_at=now;return ESP_OK;}
static const char *esp_err_to_name(int code) {(void)code;return "synthetic";}
static void uplink_log(const char *format,...) {(void)format;assert(0);}
static void vTaskDelay(int delay) {(void)delay;assert(0);}
static void results(uint32_t midpoint,uint32_t gen) {(void)midpoint;assert(gen==7);}
'''
    source += function("scan.c", "static void part(")
    source += r'''
int main(void) {
    proto_plan_t p={.active_min=30,.active_max=80,.passive=110,.ble=1};
    part(&p,0x7ffe,0,false,7);
    assert(stops==1&&ended==1&&stopped_at>=200&&stopped_at<=250);
    assert(node.running&&node.role==ROLE_AIR&&p.ble==1);
    return 0;
}
'''
    run_flow(tmp_path, source)


def test_portable_firmware_lease_delays_duplicates_revoke_wrap_and_fresh_serialization(tmp_path):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("Native C compiler required for portable node lease checks")
    main = Path(__file__).resolve().parents[1] / "firmware" / "quartermaster-node" / "main"
    source = tmp_path / "coord_test.c"
    source.write_text(r'''
#include <assert.h>
#include <string.h>
#include "coordination.h"
static const char *request(coord_t *s, uint32_t now, const char *boot, const char *epoch,
                           const char *plan, const char *deadline) {
    proto_cmd_t c = {.argc = 5, .argv = {"0123456789abcdef", (char *)boot, (char *)epoch,
                                       (char *)plan, (char *)deadline}};
    char token[17];
    return coord_request(s, &c, now, 7, true, token);
}
int main(void) {
    coord_t s; coord_init(&s, 0x12345678);
    assert(coord_wifi_allowed(&s, 100));
    assert(!request(&s, 100, "00000000", "00000000", "0", "0"));
    assert(!s.armed);
    assert(request(&s, 100, "87654321", "11223344", "7", "5000"));
    assert(request(&s, 100, "12345678", "11223344", "8", "5000"));
    assert(!request(&s, 100, "12345678", "11223344", "7", "5000"));
    assert(coord_remaining(&s, 100) == 4900);
    assert(!request(&s, 900, "12345678", "11223344", "7", "5000"));
    assert(coord_remaining(&s, 900) == 4100); /* Retry never adds time. */
    assert(request(&s, 900, "12345678", "55667788", "7", "6000"));
    assert(!coord_wifi_allowed(&s, 5000));
    assert(request(&s, 5001, "12345678", "11223344", "7", "5000"));
    assert(!request(&s, 5001, "12345678", "55667788", "7", "9000"));
    assert(!request(&s, 5002, "12345678", "55667788", "0", "0"));
    assert(!coord_wifi_allowed(&s, 5002));
    assert(request(&s, 5003, "12345678", "55667788", "7", "9500"));
    assert(!request(&s, 0xfffffff0u, "12345678", "11223344", "7", "100"));
    assert(coord_remaining(&s, 0xfffffff0u) == 116);
    assert(coord_remaining(&s, 101) == 0);
    proto_plan_t p = {.version=7, .country="US", .ch2=1, .ch5=2, .ble=1};
    char line[241];
    assert(coord_line(line, sizeof(line), &s, "0123456789abcdef", &p, 2, true, true, 101) > 0);
    assert(strstr(line, ",7,1,2,1,US,air,1,0,0,101*"));
    assert(p.ble == 1); /* The lease does not own BLE or the running flag. */
    return 0;
}
''')
    binary = tmp_path / "coord_test"
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    "-I" + str(main), str(source), str(main / "coordination.c"), str(main / "proto.c"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True)
