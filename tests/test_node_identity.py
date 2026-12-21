"""Run the firmware's identity adapter with SDK substitutes, without hardware."""

import shutil
import subprocess

import pytest

from tests.test_node_startup import MAIN, function


@pytest.mark.parametrize("scout", [False, True])
def test_hello_uses_the_image_descriptor_version(tmp_path, scout):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required for firmware identity checks")
    headers = tmp_path / "sdk"
    (headers / "freertos").mkdir(parents=True)
    (headers / "freertos/FreeRTOS.h").write_text(
        "typedef int portMUX_TYPE;\ntypedef unsigned TickType_t;\n")
    (headers / "sdkconfig.h").write_text("#define CONFIG_IDF_TARGET_ESP32C5 1\n" +
                                        ("#define CONFIG_QM_SCOUT_USB 1\n" if scout else ""))
    (headers / "esp_app_desc.h").write_text(
        "typedef struct { char version[32]; } esp_app_desc_t;\n"
        "const esp_app_desc_t *esp_app_get_description(void);\n")
    source = r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "node.h"
#define CHIP_CAPS "wifi24+wifi5"
typedef struct { unsigned revision; } esp_chip_info_t;
static void esp_chip_info(esp_chip_info_t *info) { info->revision = 102; }
static esp_app_desc_t descriptor;
const esp_app_desc_t *esp_app_get_description(void) { return &descriptor; }
node_t node;
static char node_id[13] = "021122334455", legacy_node_id[13] = "021122a1b233";
static unsigned flash_mb = 4, psram_mb;
static const char *board = NODE_SCOUT_USB ? "scout-c5" : "c5";
void node_plan(proto_plan_t *plan) {
    memset(plan, 0, sizeof(*plan));
    memcpy(plan->country, "US", 3);
    plan->version = 11;
}
'''
    source += function("main.c", "void node_hello(")
    source += r'''
int main(void) {
    const char *versions[] = {"1.3.1", "1.3.1-scout.1", "2.0.0"};
    for (unsigned i = 0; i < sizeof(versions) / sizeof(versions[0]); ++i) {
        strcpy(descriptor.version, versions[i]);
        proto_hello_t hello;
        node_hello(&hello);
        assert(!strcmp(hello.fw, descriptor.version));
        assert(!strcmp(NODE_FW, descriptor.version));
        char line[PROTO_LINE_MAX + 1], field[40];
        assert(proto_hello(line, sizeof(line), &hello) > 0);
        snprintf(field, sizeof(field), ",%s,", descriptor.version);
        assert(strstr(line, field));
    }
    return 0;
}
'''
    path, binary = tmp_path / "firmware-version.c", tmp_path / "firmware-version-test"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Werror", "-fsanitize=address,undefined",
                    "-I", str(headers), "-I", str(MAIN), str(path), str(MAIN / "proto.c"), "-o", str(binary)],
                   check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True)


@pytest.mark.parametrize("ieee802154", [0, 1])
@pytest.mark.parametrize("checks_enabled", [0, 1])
def test_identity_uses_sized_factory_reads_and_stops_on_failure(tmp_path, ieee802154, checks_enabled):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required for firmware identity checks")
    source = r'''
#include <assert.h>
#include <setjmp.h>
#include <string.h>
#include "identity.h"
#define ESP_OK 0
#define ESP_ERR_INVALID_ARG 2
#define ESP_ERR_INVALID_SIZE 3
#define ESP_ERR_INVALID_MAC 4
#define ESP_ERROR_CHECK(expression) do { \
    int error = (expression); \
    if (error) { caught_error = error; if (CHECKS_ENABLED) longjmp(failure, 1); } \
} while (0)
typedef enum { ESP_MAC_EFUSE_FACTORY, ESP_MAC_EFUSE_EXT } esp_mac_type_t;
static jmp_buf failure;
static int scenario, caught_error, factory_calls, extension_calls, flash_calls;
static char node_id[13];
static char legacy_node_id[13];
static unsigned flash_mb;
static void esp_system_abort(const char *reason) {
    assert(!strcmp(reason, "Cannot read node identity"));
    assert(caught_error);
    longjmp(failure, 1);
}
static size_t esp_mac_addr_len_get(esp_mac_type_t type) {
    if (type == ESP_MAC_EFUSE_FACTORY) return scenario == 4 ? 8 : 6;
    return scenario == 5 ? 0 : 2;
}
static int esp_read_mac(uint8_t *out, esp_mac_type_t type) {
    if (type == ESP_MAC_EFUSE_FACTORY) {
        ++factory_calls;
        const uint8_t mac[6] = {0x02, 0x11, 0x22, 0x33, 0x44, 0x55};
        memcpy(out, mac, sizeof(mac));
        if (scenario == 3) memset(out, 0, sizeof(mac));
        return scenario == 1 ? 0x101 : ESP_OK;
    }
    ++extension_calls;
    const uint8_t extension[2] = {0xa1, 0xb2};
    memcpy(out, extension, sizeof(extension));
    return scenario == 2 ? 0x102 : ESP_OK;
}
static int esp_flash_get_physical_size(void *chip, uint32_t *size) {
    ++flash_calls;
    *size = 4u << 20;
    return ESP_OK;
}
'''
    source = f"#define SOC_IEEE802154_SUPPORTED {ieee802154}\n#define CHECKS_ENABLED {checks_enabled}\n" + source
    source += function("main.c", "static int read_identity_mac(")
    source += function("main.c", "static void identify(void)")
    source += r'''
int main(void) {
    for (scenario = 0; scenario < 6; scenario++) {
        factory_calls = extension_calls = flash_calls = caught_error = 0;
        memset(node_id, 0, sizeof(node_id));
        memset(legacy_node_id, 0, sizeof(legacy_node_id));
        if (!setjmp(failure)) identify();
        const int expected[] = {0, 0x101, SOC_IEEE802154_SUPPORTED ? 0x102 : 0,
                                ESP_ERR_INVALID_MAC, ESP_ERR_INVALID_SIZE,
                                SOC_IEEE802154_SUPPORTED ? ESP_ERR_INVALID_SIZE : 0};
        assert(caught_error == expected[scenario]);
        assert(factory_calls == (scenario != 4));
        assert(extension_calls == (SOC_IEEE802154_SUPPORTED && (scenario == 0 || scenario == 2)));
        if (caught_error) {
            assert(!node_id[0] && !legacy_node_id[0] && !flash_calls);
        } else {
            assert(!strcmp(node_id, "021122334455"));
            assert(!strcmp(legacy_node_id, SOC_IEEE802154_SUPPORTED ? "021122a1b233" : "021122334455"));
            assert(flash_calls == 1 && flash_mb == 4);
        }
    }
    scenario = 0;
    factory_calls = extension_calls = 0;
    uint8_t untouched[8];
    memset(untouched, 0x5a, sizeof(untouched));
    assert(read_identity_mac(NODE_MAC_FACTORY, untouched, 8, NULL) == ESP_ERR_INVALID_SIZE);
    assert(read_identity_mac(NODE_MAC_EXTENSION, untouched, 6, NULL) == ESP_ERR_INVALID_SIZE);
    assert(read_identity_mac((node_mac_field_t)99, untouched, 6, NULL) == ESP_ERR_INVALID_ARG);
    assert(!factory_calls && !extension_calls);
    for (size_t i = 0; i < sizeof(untouched); i++) assert(untouched[i] == 0x5a);
    return 0;
}
'''
    path, binary = tmp_path / "identity.c", tmp_path / "identity-test"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Werror", "-fsanitize=address,undefined",
                    "-I", str(MAIN), str(path), str(MAIN / "identity.c"), "-o", str(binary)],
                   check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True)


def test_identity_metadata_precedes_hello_without_consuming_sequence(tmp_path):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required for firmware identity checks")
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <string.h>
#include "proto.h"
#include "wire.h"
#define DETAIL_MAX 32
#define LOG_MAX 64
enum { ROLE_USB, ROLE_HUB, ROLE_AIR };
static struct { int role; } node;
static uint32_t seq;
static proto_hello_t hello;
static unsigned emitted, radio_emitted;
static char frames[2][PROTO_LINE_MAX + 1];
static void record(const char *line, int length) {
    assert(emitted < 2 && length > 0 && length <= PROTO_LINE_MAX);
    assert((size_t)length == strlen(line));
    memcpy(frames[emitted++], line, length + 1);
}
static void emit(const char *line, int length) { record(line, length); }
static void air_line(const char *line, int length) { ++radio_emitted; record(line, length); }
static uint32_t node_ms(void) { return 0; }
static void node_hello(proto_hello_t *h) { *h = hello; }
static void node_status(proto_status_t *s) { memset(s, 0, sizeof(*s)); }
static int node_coord_line(char *out, size_t cap, const char *token) {return -1;}
'''
    uplink = (MAIN / "uplink.c").read_text()
    record_start = uplink.index("typedef struct {")
    record_end = uplink.index("} rec_t;", record_start) + len("} rec_t;")
    source += uplink[record_start:record_end]
    source += function("uplink.c", "static void deliver(")
    source += function("uplink.c", "static void write_rec(")
    source += r'''
int main(void) {
    hello = (proto_hello_t){ .id = "021122334455", .fw = "1.3.0", .board = "c5",
        .caps = "wifi24+wifi5+ble+espnow", .country = "US" };
    const rec_t record = { .kind = 'H' };
    for (node.role = ROLE_USB; node.role <= ROLE_AIR; node.role++) {
        for (unsigned changed = 0; changed < 2; changed++) {
            strcpy(hello.legacy_id, changed ? "021122a1b233" : hello.id);
            seq = 71;
            emitted = radio_emitted = 0;
            write_rec(&record);
            assert(seq == 71);
            assert(emitted == 1 + changed);
            assert(radio_emitted == (node.role == ROLE_AIR ? emitted : 0));
            if (changed) {
                const char *body = "I,1,021122334455,021122a1b233,efuse6";
                char expected[PROTO_LINE_MAX + 1];
                int n = proto_put(expected, sizeof(expected), 0, "@%s", body);
                proto_end(expected, sizeof(expected), n);
                assert(!strcmp(frames[0], expected));
            }
            char expected[PROTO_LINE_MAX + 1];
            proto_hello(expected, sizeof(expected), &hello);
            assert(!strcmp(frames[emitted - 1], expected));
            unsigned commas = 0;
            for (const char *p = frames[emitted - 1]; *p; p++) commas += *p == ',';
            assert(commas == 11);
        }
    }
    char complete[PROTO_LINE_MAX + 1];
    int length = proto_identity(complete, sizeof(complete), &hello);
    assert(length > 0);
    for (size_t capacity = 0; capacity <= (size_t)length + 1; capacity++) {
        unsigned char guarded[PROTO_LINE_MAX + 3];
        memset(guarded, 0x5a, sizeof(guarded));
        int result = proto_identity((char *)guarded + 1, capacity, &hello);
        assert(result == (capacity > (size_t)length ? length : -1));
        if (result > 0) assert(!strcmp((char *)guarded + 1, complete));
        assert(guarded[0] == 0x5a);
        for (size_t i = capacity + 1; i < sizeof(guarded); i++) assert(guarded[i] == 0x5a);
    }
    return 0;
}
'''
    path, binary = tmp_path / "identity-tx.c", tmp_path / "identity-tx-test"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Werror", "-fsanitize=address,undefined",
                    "-I", str(MAIN), str(path), str(MAIN / "proto.c"), str(MAIN / "wire.c"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True)
