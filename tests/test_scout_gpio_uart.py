"""Run the real bench UART adapter with deterministic hardware/transport substitutes."""

import re

import pytest

from tests.test_node_startup import MAIN, function, run_c


@pytest.mark.parametrize("scenario", range(21))
@pytest.mark.parametrize("flow", [False, True], ids=["bench-v1", "flow-v2"])
def test_bench_uart_is_quiet_bounded_and_fails_closed(tmp_path, scenario, flow):
    prefix = '#include "%s"\n#include "%s"\n#define SCENARIO %d\n' % (
        (MAIN / "scout_gpio_uart.h").as_posix(), (MAIN / "scout_poll.h").as_posix(), scenario)
    prefix += '#include "%s"\n#define NODE_SCOUT_GPIO_FLOW %d\n#define REPLY_BYTES %d\n' % (
        (MAIN / "scout_flow/scout_poll_v2.h").as_posix(), int(flow), 31 if flow else 24)
    substitutes = r'''
#include <assert.h>
#include <string.h>
#define ESP_OK 0
#define UART_NUM_1 1
#define UART_DATA_8_BITS 8
#define UART_PARITY_DISABLE 0
#define UART_STOP_BITS_1 1
#define UART_HW_FLOWCTRL_DISABLE 0
#define UART_SCLK_DEFAULT 0
#define UART_PIN_NO_CHANGE -1
#define GPIO_MODE_INPUT 1
#define GPIO_FLOATING 0
#define pdTRUE 1
#define pdMS_TO_TICKS(x) (x)
typedef void *SemaphoreHandle_t;
typedef struct {int baud_rate,data_bits,parity,stop_bits,flow_ctrl,source_clk;} uart_config_t;
static int held, resets, attaches, writes, installs, deletes, queues, pin_attached;
static int active, command_ready, expire;
static uint32_t stub_generation;
static char input[2];
static unsigned input_size, input_at;
static int short_write, wait_failure, attach_failure, install_failure, config_failure;
static int mutex_failure, rx_pin_failure, reset_failure, direction_failure, pull_failure, read_failure, queue_full;
static int lock_failure;
static SemaphoreHandle_t xSemaphoreCreateMutex(void) {return mutex_failure ? NULL:&held;}
static int xSemaphoreTake(SemaphoreHandle_t p, int ticks) {assert(p && !held && ticks == 10); if(lock_failure) return 0; held=1; return 1;}
static void xSemaphoreGive(SemaphoreHandle_t p) {assert(p && held); held=0;}
static int gpio_reset_pin(int p) {assert(p==7); resets++; if(!reset_failure) pin_attached=0; return reset_failure ? -1:0;}
static int gpio_set_direction(int p,int mode) {assert(p==7 && mode==GPIO_MODE_INPUT); if(!direction_failure) pin_attached=0; return direction_failure ? -1:0;}
static int gpio_set_pull_mode(int p,int mode) {assert(p==7 && mode==GPIO_FLOATING); return pull_failure ? -1:0;}
static int uart_driver_install(int p,int rx,int tx,int q,void *h,int flags) {
    assert(p==1 && rx==512 && tx==256 && !q && !h && !flags); installs++; return install_failure ? -1:0;
}
static int uart_driver_delete(int p) {assert(p==1); deletes++; return 0;}
static int uart_param_config(int p,const uart_config_t *c) {
    assert(p==1 && c->baud_rate==(NODE_SCOUT_GPIO_FLOW ? 38400:115200));
    assert(c->data_bits==8 && c->parity==UART_PARITY_DISABLE && c->stop_bits==1 && !c->flow_ctrl);
    return config_failure ? -1:0;
}
static int uart_set_pin(int p,int tx,int rx,int rts,int cts) {
    assert(p==1 && rx==6 && rts==-1 && cts==-1 && (tx==-1 || tx==7));
    if(tx==7) {assert(held && active); attaches++; if(attach_failure) return -1; pin_attached=1;}
    return tx==-1 && rx_pin_failure ? -1:0;
}
static int uart_read_bytes(int p,void *out,int n,int ticks) {
    assert(p==1 && n==1 && !ticks && held);
    if(read_failure) return -1;
    if(input_at==input_size) return 0;
    *(char *)out=input[input_at++]; return 1;
}
static int uart_write_bytes(int p,const void *data,size_t n) {
    assert(p==1 && data && n==REPLY_BYTES && held && pin_attached); writes++; return short_write ? REPLY_BYTES-1:REPLY_BYTES;
}
static int uart_wait_tx_done(int p,int ticks) {assert(p==1 && ticks==50 && held); return wait_failure ? -1:0;}
void qm_sp_init(void) {active=command_ready=0;}
qm_sp_result qm_sp_abort(void) {qm_sp_result r={.release_tx=active}; active=command_ready=0; return r;}
qm_sp_result qm_sp_tick(uint32_t now) {(void)now; return expire ? qm_sp_abort() : (qm_sp_result){0};}
qm_sp_result qm_sp_feed(char b,uint32_t now) {
    assert(held); (void)now;
    if(b=='C') return qm_sp_abort();
    if(b!='V' && b!='X') return (qm_sp_result){0};
    if(!active) stub_generation++;
    active=1; return (qm_sp_result){.emit=true,.length=b=='V' ? 24:23};
}
bool qm_sp_active(void) {assert(held); return active;}
bool qm_sp_enqueue(const uint8_t *d,size_t n,uint32_t at,uint32_t now) {
    assert(held && active && d && n==6 && at<now); queues++; return !queue_full;
}
bool qm_sp_enqueue_reserved(const uint8_t *d,size_t n,uint32_t at,uint32_t now,size_t reserved) {
    assert(reserved==4 || reserved==0); return qm_sp_enqueue(d,n,at,now);
}
static int64_t esp_timer_get_time(void) {assert(held); return 2000000;}
bool qm_sp_take_command(uint8_t *out,size_t cap,size_t *n) {
    assert(held); *n=0; if(!command_ready) return false;
    assert(cap>=6); memcpy(out,"#HELLO",6); *n=6; command_ready=0; return true;
}
#if NODE_SCOUT_GPIO_FLOW
static unsigned reset_reason_reads, reset_metadata_calls;
static int esp_reset_reason(void) {reset_reason_reads++; return 9;}
static qm_sp2_result convert(qm_sp_result r) {
    return (qm_sp2_result){.emit=r.emit,.release_tx=r.release_tx,.length=r.length==24 ? 31:30};
}
qm_sp2_result qm_sp2_init(void) {qm_sp_init();return (qm_sp2_result){0};}
void qm_sp2_set_reset_reason(uint8_t reason) {assert(reason==9 && !held && !active); reset_metadata_calls++;}
qm_sp2_result qm_sp2_abort(void) {return convert(qm_sp_abort());}
qm_sp2_result qm_sp2_tick(uint32_t now) {return convert(qm_sp_tick(now));}
qm_sp2_result qm_sp2_feed(uint8_t b,uint32_t now) {return convert(qm_sp_feed((char)b,now));}
bool qm_sp2_active(void) {return qm_sp_active();}
uint32_t qm_sp2_generation(void) {return active ? stub_generation:0;}
qm_sp2_accepted qm_sp2_enqueue(const uint8_t *d,size_t n,uint32_t at,uint32_t now,bool control,uint32_t epoch,uint32_t uncertainty) {
    (void)control;(void)uncertainty;
    if(epoch!=stub_generation) return QM_SP2_INACTIVE;
    return qm_sp_enqueue(d,n,at,now) ? QM_SP2_OK:QM_SP2_FULL;
}
bool qm_sp2_take_command(uint8_t *out,size_t cap,size_t *n) {return qm_sp_take_command(out,cap,n);}
static bool scout_record_control(const char *s,size_t n) {(void)s;(void)n;return false;}
#endif
'''
    adapter = re.sub(r'^#include[^\n]*\n', '', (MAIN / "scout_gpio_uart.c").read_text(), flags=re.M)
    exercise = r'''
static int poll(char b,char *out,size_t *n) {
    input[0]=b; input_size=1; input_at=0;
    return scout_gpio_uart_poll(100,out,240,n);
}
int main(void) {
    install_failure=SCENARIO==5; config_failure=SCENARIO==6;
    mutex_failure=SCENARIO==9; rx_pin_failure=SCENARIO==10;
    reset_failure=SCENARIO==11; pull_failure=SCENARIO==13; direction_failure=SCENARIO==14;
    scout_gpio_uart_init();
#if NODE_SCOUT_GPIO_FLOW
    assert(reset_reason_reads==(SCENARIO==9 ? 0:1) && reset_metadata_calls==reset_reason_reads);
    scout_gpio_uart_init(); /* Already initialized: no repeat boot read or UART change. */
    assert(reset_reason_reads==(SCENARIO==9 ? 0:1) && reset_metadata_calls==reset_reason_reads);
#endif
    char out[241]; size_t n=0;
    if(SCENARIO==9 || SCENARIO==11 || SCENARIO==13 || SCENARIO==14) {
        assert(installs==0 && !attaches && !writes && !pin_attached);
        assert(poll('V',out,&n)==SCOUT_UART_IDLE && writes==0);
        if(SCENARIO==9) assert(scout_gpio_uart_abort());
        return 0;
    }
    assert(installs==1 && !attaches && !writes && !pin_attached && resets>=1);
    if(SCENARIO==5 || SCENARIO==6 || SCENARIO==10) {
        assert(poll('V',out,&n)==SCOUT_UART_IDLE && writes==0 && !pin_attached);
        assert(deletes==(SCENARIO==6 || SCENARIO==10)); return 0;
    }
    assert(scout_gpio_uart_enqueue("@test\n",6,10) && queues==0 && writes==0);
    assert(poll('N',out,&n)==SCOUT_UART_IDLE && !writes && !attaches);
    short_write=SCENARIO==2; wait_failure=SCENARIO==3; attach_failure=SCENARIO==4;
    if(SCENARIO==2 || SCENARIO==3 || SCENARIO==4 || SCENARIO==7) {
        command_ready=1;
        assert(poll(SCENARIO==7 ? 'X':'V',out,&n)==SCOUT_UART_CLOSED);
        assert(n==0 && !pin_attached && !command_ready);
        int prior=writes;
        assert(poll('V',out,&n)==SCOUT_UART_IDLE && writes==prior);
        return 0;
    }
    assert(poll('V',out,&n)==SCOUT_UART_IDLE && writes==1 && attaches==1 && pin_attached);
    if(SCENARIO==20) {
        uint32_t first=0,second=0;
        assert(scout_gpio_uart_epoch(&first)&&first);
        assert(scout_gpio_uart_enqueue_epoch("@test\n",6,20,first,50)==SCOUT_ENQUEUE_OK);
        lock_failure=1;
        assert(!scout_gpio_uart_epoch(&second));
        assert(scout_gpio_uart_enqueue_epoch("@test\n",6,20,first,50)==SCOUT_ENQUEUE_BUSY);
        lock_failure=0;queue_full=1;
        assert(scout_gpio_uart_enqueue_epoch("@test\n",6,20,first,50)==SCOUT_ENQUEUE_BUSY);
        queue_full=0;
        assert(poll('C',out,&n)==SCOUT_UART_CLOSED);
        assert(scout_gpio_uart_epoch(&second)&&second==0);
        assert(scout_gpio_uart_enqueue_epoch("@test\n",6,20,first,50)==SCOUT_ENQUEUE_STALE);
        assert(poll('V',out,&n)==SCOUT_UART_IDLE);
        assert(scout_gpio_uart_epoch(&second)&&second!=first&&second);
        int prior_queues=queues;
        assert(scout_gpio_uart_enqueue_epoch("@test\n",6,20,first,50)==SCOUT_ENQUEUE_STALE&&queues==prior_queues);
        assert(scout_gpio_uart_enqueue_epoch("@test\n",6,20,second,50)==SCOUT_ENQUEUE_OK);
        return 0;
    }
    int prior=resets;
    if(SCENARIO==19) {
        lock_failure=1;
        assert(!scout_gpio_uart_abort() && active && pin_attached && !held);
        assert(!scout_gpio_uart_enqueue("@test\n",6,20) && queues==0);
        assert(poll('V',out,&n)==SCOUT_UART_IDLE && writes==1);
        lock_failure=0;
        assert(scout_gpio_uart_abort() && !active && !pin_attached);
        return 0;
    }
    if(SCENARIO==15) {
        read_failure=1; assert(poll('V',out,&n)==SCOUT_UART_CLOSED && !active && !pin_attached);
        assert(poll('V',out,&n)==SCOUT_UART_IDLE && writes==1); return 0;
    }
    if(SCENARIO==16) {
        queue_full=1; assert(!scout_gpio_uart_enqueue("@test\n",6,20) && queues==1 && writes==1);
        queue_full=0;
    }
    assert(scout_gpio_uart_enqueue("@test\n",6,20) && queues==(SCENARIO==16 ? 2:1) && writes==1);
    command_ready=1;
    assert(poll('V',out,&n)==SCOUT_UART_COMMAND && n==6 && !memcmp(out,"#HELLO",6));
    assert(writes==2 && attaches==1 && resets==prior && pin_attached);
    if(SCENARIO==12 || SCENARIO==17 || SCENARIO==18) {
        reset_failure=SCENARIO!=17; wait_failure=SCENARIO==17;
        direction_failure=pull_failure=SCENARIO==18;
        assert(poll('C',out,&n)==SCOUT_UART_CLOSED && !active && writes==2);
        /* If every hardware cleanup operation fails, software cannot promise
         * physical Hi-Z. It must disarm and refuse all subsequent replies. */
        if(SCENARIO!=18) assert(!pin_attached);
        assert(poll('V',out,&n)==SCOUT_UART_IDLE && writes==2); return 0;
    }
    if(SCENARIO==1) {expire=1; assert(poll('N',out,&n)==SCOUT_UART_CLOSED);}
    else if(SCENARIO==8) assert(scout_gpio_uart_abort());
    else assert(poll('C',out,&n)==SCOUT_UART_CLOSED);
    assert(!active && !pin_attached && resets>prior && writes==2);
    return 0;
}
'''
    run_c(tmp_path, prefix + substitutes + adapter + exercise)


def test_gpio_command_allowlist_preserves_only_scan_and_hub_controls(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
'''
    source += '#include "%s"\n' % (MAIN / "proto.h").as_posix()
    source += '#include "%s"\n' % (MAIN / "coordination.h").as_posix()
    for signature in ("static bool hex(", "static bool decimal(", "void coord_init(",
                      "uint32_t coord_remaining(", "bool coord_wifi_allowed(", "const char *coord_request(",
                      "bool coord_args("):
        source += function("coordination.c", signature)
    source += function("proto.c", "uint8_t proto_xor(")
    source += function("proto.c", "static int hexval(")
    source += function("proto.c", "proto_parse_t proto_parse(")
    source += function("uplink.c", "static bool scout_command_ok(")
    source += r'''
static bool accepts(const char *body) {
    char line[PROTO_LINE_MAX+1];
    int n=snprintf(line,sizeof(line),"#%s*%02X\n",body,proto_xor(body,strlen(body)));
    return scout_command_ok(line,(size_t)n);
}
int main(void) {
    const char *good[]={"HELLO","PLAN","START","STOP","HUB","USB","PAIR","ADMIT","FORGET",
                        "TO,001122334455,HELLO","TO,001122334455,PLAN",
                        "COORD,0123456789abcdef,12345678,12345678,7,1000",
                        "TO,001122334455,COORD,0123456789abcdef,12345678,12345678,7,1000"};
    const char *bad[]={"STATUS","BOOTLOADER","REBOOT","AIR","UNPAIR","LED","IDENT",
                       "TO,001122334455,REBOOT","TO,001122334455,LED","HELLO\nSTOP",
                       "COORD", "COORD,0123456789abcdef,12345678,12345678,7,4294967296",
                       "TO,001122334455,COORD,short,12345678,12345678,7,1000"};
    for(size_t i=0;i<sizeof(good)/sizeof(good[0]);i++) assert(accepts(good[i]));
    for(size_t i=0;i<sizeof(bad)/sizeof(bad[0]);i++) assert(!accepts(bad[i]));
    assert(!scout_command_ok("#HELLO\n",7));
    assert(!scout_command_ok("#HELLO*00\n",10));
    return 0;
}
'''
    run_c(tmp_path, source)


def test_usb_takeover_stops_only_gpio_owner_and_defers_on_abort_failure(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
enum {PORT_USB,PORT_SCOUT=-2,PORT_UNKNOWN=-1};
static int host_port,stops,aborts;
static bool abort_ok;
static void node_run(bool run) {assert(!run); stops++;}
static bool scout_gpio_uart_abort(void) {aborts++; return abort_ok;}
'''
    source += function("uplink.c", "static bool scout_usb_takeover(")
    source += r'''
int main(void) {
    host_port=PORT_SCOUT;
    assert(!scout_usb_takeover() && stops==1 && host_port==PORT_UNKNOWN && aborts==1);
    abort_ok=true;
    assert(scout_usb_takeover() && stops==1 && aborts==2);
    host_port=PORT_USB;
    assert(scout_usb_takeover() && stops==1 && host_port==PORT_USB);
    return 0;
}
'''
    run_c(tmp_path, source)


@pytest.mark.parametrize("prior_usb", [0, 1])
def test_rx_loop_retains_usb_bytes_until_gpio_abort_completes(tmp_path, prior_usb):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <setjmp.h>
#define NODE_SCOUT_GPIO_POLL_BENCH 1
#define NODE_SCOUT_BOARD 1
#define PROTO_LINE_MAX 240
#define UART_PORT 0
#define GPIO_PORT 1
#define pdMS_TO_TICKS(x) (x)
enum {PORT_USB,PORT_UART,PORT_GPIO,PORTS,PORT_UNKNOWN=-1,PORT_SCOUT=-2};
enum {SCOUT_UART_IDLE,SCOUT_UART_COMMAND,SCOUT_UART_CLOSED};
typedef struct {char buf[241];} rx_line_t;
static int host_port,stops,aborts,reads,dispatches,polls;
static bool gpio_link,running=true;
static jmp_buf finished;
static void node_run(bool run) {assert(!run); running=false; stops++;}
static bool scout_gpio_uart_abort(void) {return ++aborts>=2;}
static int usb_serial_jtag_read_bytes(uint8_t *b,size_t cap,int ticks) {
    assert(cap==64 && !ticks); reads++;
    if(reads==1) {b[0]='#';b[1]='X';b[2]='\n';return 3;}
    return 0;
}
static int uart_read_bytes(int port,uint8_t *b,size_t cap,int ticks) {
    (void)port;(void)b;(void)cap;(void)ticks; assert(0); return 0;
}
static void rx_bytes(int port,rx_line_t *line,const uint8_t *b,int n) {
    assert(port==PORT_USB && line && n==3 && b[0]=='#' && b[1]=='X' && b[2]=='\n');
    assert(aborts==2 && reads==1 && !dispatches); dispatches++; host_port=PORT_USB;
}
static uint32_t node_ms(void) {return 100;}
static int scout_gpio_uart_poll(uint32_t now,char *out,size_t cap,size_t *n) {
    assert(now==100 && out && cap==240 && n && dispatches==1); polls++; *n=0; return SCOUT_UART_IDLE;
}
static bool scout_command_ok(const char *s,size_t n) {(void)s;(void)n; assert(0); return false;}
static void node_line(const char *s,size_t n) {(void)s;(void)n; assert(0);}
static void uplink_ack(const char *c,bool ok,const char *detail) {(void)c;(void)ok;(void)detail; assert(0);}
static void vTaskDelay(int ticks) {
    if(ticks==1) {assert(aborts==1 && !dispatches && !polls && reads==1);return;}
    assert(ticks==10 && dispatches==1 && reads==2 && polls==2); longjmp(finished,1);
}
'''
    source += function("uplink.c", "static bool scout_usb_takeover(")
    source += function("uplink.c", "static void rx_task(")
    source += r'''
int main(void) {
    host_port=PRIOR_USB ? PORT_USB:PORT_SCOUT;
    if(!setjmp(finished)) rx_task(NULL);
    assert(stops==(PRIOR_USB ? 0:1) && running==(bool)PRIOR_USB && dispatches==1 && aborts==2);
    return 0;
}
'''
    run_c(tmp_path, "#define PRIOR_USB %d\n" % prior_usb + source)
