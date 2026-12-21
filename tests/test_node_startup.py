"""Exercise actual firmware initialization code against small RTOS/SDK substitutes.

The substitutes run a newly created receiver immediately, as a higher-priority task may run on hardware.
This tests ordering and allocation ownership without opening USB ports or requiring an ESP-IDF target.
"""

from pathlib import Path
import re
import shutil
import subprocess

import pytest

MAIN = Path(__file__).resolve().parents[1] / "firmware" / "quartermaster-node" / "main"


def function(file, signature):
    source = (MAIN / file).read_text()
    # Ignore braces inside comments and string literals while preserving offsets into the real function.
    code = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', lambda m: " " * len(m[0]), source, flags=re.S)
    start = code.index(signature)
    opening = code.index("{", start)
    depth = 1
    for pos in range(opening + 1, len(code)):
        depth += (code[pos] == "{") - (code[pos] == "}")
        if not depth:
            return source[start:pos + 1]
    raise AssertionError("Unclosed firmware function: " + signature)


def run_c(tmp_path, source):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required for firmware initialization checks")
    path, binary = tmp_path / "init.c", tmp_path / "init-test"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Werror", "-fsanitize=address,undefined", str(path),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True)


@pytest.mark.parametrize("usb,gpio", [(0, 0), (1, 0), (0, 1)], ids=["generic", "scout-usb", "scout-gpio-disarmed"])
def test_usb_commands_wait_for_hub_air_and_scanner_initialization(tmp_path, usb, gpio):
    startup = function("main.c", "void app_main(void)")
    # Stop before the permanent servicing loop; execute the actual complete startup sequence.
    startup = startup[:startup.index("    uint32_t last_status")] + "}\n"
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#define ESP_OK 0
#define ESP_ERR_NO_MEM 1
#define ESP_ERR_NVS_NO_FREE_PAGES 2
#define ESP_ERR_NVS_NEW_VERSION_FOUND 3
#define ESP_ERROR_CHECK(x) assert((x) == ESP_OK)
#define pdPASS 1
#define CHIP_LED_PINS 0xff
#define CHIP_PINS(a,b) ((1u << (a)) | (1u << (b)))
#define BAUD 921600
#define RX_BUF 512
#define UART_PORT 0
#define UART_DATA_8_BITS 8
#define UART_PARITY_DISABLE 0
#define UART_STOP_BITS_1 1
#define UART_HW_FLOWCTRL_DISABLE 0
#define UART_SCLK_DEFAULT 0
#define UART_TX 11
#define UART_RX 12
#define UART_PIN_NO_CHANGE -1
#define QUEUE_LEN 128
#define RINGBUF_TYPE_NOSPLIT 0
typedef int esp_err_t, proto_plan_t, proto_led_t, rec_t;
typedef void *TaskHandle_t;
typedef struct {int tx_buffer_size, rx_buffer_size;} usb_serial_jtag_driver_config_t;
typedef struct {int baud_rate, data_bits, parity, stop_bits, flow_ctrl, source_clk;} uart_config_t;
static TaskHandle_t receiver;
static void *queue, *raw;
static struct {proto_plan_t plan;} node;
static proto_led_t led_cfg;
static const char *board = "stamp-c5", *stored_cc = "01";
static unsigned psram_mb, led_pins;
static int hub_ready, air_ready, scan_ready, hello_queued, command_runs;
static int usb_calls, uart_calls, gpio_calls, led_calls, button_calls, tasks;
static uint32_t coordination;
static uint32_t esp_random(void) {return 17;}
static void coord_init(uint32_t *state, uint32_t boot) {*state = boot;}
static esp_err_t nvs_flash_init(void) {return ESP_OK;}
static void nvs_flash_erase(void) {}
static void identify(void) {}
static void proto_led_pins(unsigned pins) {led_pins = pins;}
static void load(proto_led_t *l) {*l = 0;}
static void proto_default_plan(proto_plan_t *p, const char *cc) {*p = 1;}
static int usb_serial_jtag_driver_install(const usb_serial_jtag_driver_config_t *cfg) {
    assert(cfg->tx_buffer_size == 4096 && cfg->rx_buffer_size == RX_BUF); ++usb_calls; return ESP_OK;
}
static int uart_driver_install(int a, int b, int c, int d, void *e, int f) {++uart_calls; return ESP_OK;}
static int uart_param_config(int a, const uart_config_t *cfg) {++uart_calls; return ESP_OK;}
static int uart_set_pin(int a, int b, int c, int d, int e) {++uart_calls; return ESP_OK;}
static void gpio_init(size_t count, const uart_config_t *cfg) {++gpio_calls;}
static void *xQueueCreate(int count, size_t size) {return &node;}
static void *xRingbufferCreate(size_t size, int kind) {return &node;}
static void tx_task(void *arg) {}
static void rx_task(void *arg) {
    assert(hub_ready && air_ready && scan_ready && hello_queued);
    ++command_runs;
}
static int xTaskCreate(void (*fn)(void *), const char *name, int size, void *arg, int priority, TaskHandle_t *out) {
    ++tasks;
    if (out) {*out = &node;}
    fn(arg);
    return pdPASS;
}
static void hub_init(void) {assert(!receiver); hub_ready = 1;}
static void air_init(size_t size) {assert(!receiver); air_ready = 1;}
static int esp_reset_reason(void) {return 0;}
static const char *crash_name(int reason) {return NULL;}
static void uplink_log(const char *format, const char *message) {}
static void led_init(proto_led_t *l) {++led_calls;}
static void button_setup(void) {++button_calls;}
static void scan_init(const char *country) {assert(!receiver); scan_ready = 1;}
static void uplink_hello(void) {assert(scan_ready && !receiver); hello_queued = 1;}
'''
    source = ("#define NODE_SCOUT_USB %d\n#define NODE_SCOUT_GPIO %d\n"
              "#define NODE_SCOUT_BOARD (NODE_SCOUT_USB || NODE_SCOUT_GPIO)\n"
              "#define NODE_SCOUT_GPIO_POLL_BENCH 0\n") % (usb, gpio) + source
    source += function("uplink.c", "void uplink_init(size_t tx_buf, bool gpio)")
    source += function("uplink.c", "void uplink_start(void)")
    source += startup
    source += r'''
int main(void) {
    app_main();
    assert(command_runs == 1 && tasks == 2 && usb_calls == 1);
    assert(coordination == 17);
    assert(uart_calls == (NODE_SCOUT_BOARD ? 0 : 3));
    assert(gpio_calls == !NODE_SCOUT_BOARD && led_calls == !NODE_SCOUT_BOARD && button_calls == !NODE_SCOUT_BOARD);
    assert(NODE_SCOUT_BOARD ? led_pins == 0 : led_pins != 0);
    uplink_start();
    assert(command_runs == 1 && tasks == 2);
    return 0;
}
'''
    run_c(tmp_path, source)


@pytest.mark.parametrize("failure", [1, 2, 3])
def test_failed_radio_initialization_can_retry_without_losing_heap(tmp_path, failure):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#define RX_RING 8192
#define RINGBUF_TYPE_NOSPLIT 0
#define MALLOC_CAP_SPIRAM 1
#define MALLOC_CAP_INTERNAL 2
#define ESP_OK 0
#define WIFI_IF_STA 0
typedef struct {int ifidx; uint8_t peer_addr[6];} esp_now_peer_info_t;
static void *rx, *sent;
static bool started, listening;
static int fail_at = FAILURE, rings, semaphores, allocations, logs, starts;
static const uint8_t broadcast[6] = {255,255,255,255,255,255};
static int heap_caps_get_total_size(int caps) {return 0;}
static void *xRingbufferCreateWithCaps(int size, int kind, int caps) {
    if (fail_at == 1) return NULL;
    ++rings; ++allocations; return malloc(1);
}
static void *xSemaphoreCreateBinary(void) {
    if (fail_at == 2) return NULL;
    ++semaphores; ++allocations; return malloc(1);
}
static void vRingbufferDeleteWithCaps(void *p) {assert(p); --rings; free(p);}
static void vSemaphoreDelete(void *p) {assert(p); --semaphores; free(p);}
static int esp_now_init(void) {++starts; return fail_at == 3 ? -1 : ESP_OK;}
static void uplink_log(const char *message) {++logs;}
static void on_recv(void) {}
static void on_sent(void) {}
static void esp_now_register_recv_cb(void (*fn)(void)) {assert(fn == on_recv);}
static void esp_now_register_send_cb(void (*fn)(void)) {assert(fn == on_sent);}
static void esp_now_add_peer(const esp_now_peer_info_t *p) {assert(!memcmp(p->peer_addr, broadcast, 6));}
static void radio_drain(void) {assert(started && rx && sent);}
'''
    source = "#define FAILURE %d\n" % failure + source
    source += function("radio.c", "bool radio_start(void)")
    source += function("radio.c", "void radio_stop(void)")
    source += r'''
int main(void) {
    for (int i = 0; i < 100; ++i) {
        assert(!radio_start());
        assert(!rx && !sent && !started && !listening);
        assert(rings == 0 && semaphores == 0);
    }
    assert(logs == 100 && starts == (FAILURE == 3 ? 100 : 0));
    fail_at = 0;
    assert(radio_start() && started && listening && rings == 1 && semaphores == 1);
    int previous = allocations;
    for (int i = 0; i < 100; ++i) {
        radio_stop();
        assert(!listening);
        assert(radio_start() && listening);
    }
    assert(allocations == previous);
    vRingbufferDeleteWithCaps(rx);
    vSemaphoreDelete(sent);
    return 0;
}
'''
    run_c(tmp_path, source)
