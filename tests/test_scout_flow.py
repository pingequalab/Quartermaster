"""Exercise experimental GPIO flow at the real hub and retained-head boundaries."""

import shutil
import subprocess

import pytest

from tests.test_node_startup import MAIN, function


def run_flow(tmp_path, source):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required")
    path, binary = tmp_path / "flow.c", tmp_path / "flow"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    "-I", str(MAIN), str(path), str(MAIN / "proto.c"), str(MAIN / "wire.c"),
                    str(MAIN / "scout_backlog.c"), "-o", str(binary)],
                   check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=30)


def test_hub_commits_whole_batch_before_ack_and_busy_retains_sender(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "wire.h"
#include "scout_backlog.h"
#define NODE_SCOUT_GPIO_FLOW 1
typedef struct {uint8_t mac[6];int8_t rssi;uint16_t len;uint32_t received_at;uint8_t data[1400];} radio_rx_t;
static wire_peer_t peer;
static struct {bool running;} node={true};
static uint8_t frame[1400];
static char line[241];
typedef struct {wire_peer_t *peer;const wire_data_t *data;uint32_t received_at,now,epoch;unsigned records;} relay_source_t;
static scout_backlog_t backlog,control_backlog;
static uint32_t relayed;
static bool refuse,epoch_ok=true;
static unsigned attempts,sends;
static wire_ack_t last_ack;
static wire_peer_t *find(const uint8_t *mac) {return memcmp(mac,peer.mac,6)==0?&peer:NULL;}
static bool member(const wire_peer_t *p) {return p->state==PEER_UP;}
static uint32_t node_ms(void) {return 200;}
static bool uplink_raw_epoch(uint32_t *epoch) {*epoch=7;return epoch_ok;}
static bool uplink_raw_accept(scout_visit_fn visit,void *source,uint32_t epoch) {
    assert(epoch==7);attempts++;return !refuse&&scout_backlog_accept(&backlog,&control_backlog,visit,source);
}
static size_t radio_max(void) {return sizeof(frame);}
static int radio_send(const uint8_t *mac,const void *bytes,size_t n) {
    assert(mac==peer.mac && !wire_ack_get(bytes,n,&last_ack));sends++;
    if(last_ack.flags&WA_BUSY) assert(!peer.have_seq && !backlog.used);
    else assert(peer.have_seq && backlog.used); /* Commit must precede ACK. */
    return 1;
}
static int carry_for(wire_peer_t *p,int n) {(void)p;return n;}
static void relay(wire_peer_t *p,const wire_data_t *d,uint32_t now) {(void)p;(void)d;(void)now;}
static void drop_admit(const uint8_t *mac) {(void)mac;assert(0);}
static void shown(wire_peer_t *p,uint32_t now) {(void)p;(void)now;assert(0);}
'''
    source += function("hub.c", "static bool relay_visit(")
    source += function("hub.c", "static bool relay_accept(")
    source += function("hub.c", "static void data(")
    source += r'''
int main(void) {
    uint8_t mac[6]={1,2,3,4,5,6},store[2048];
    wire_peer_init(&peer,mac,PEER_UP,0);
    wire_out_t sender;wire_out_init(&sender,store,sizeof(store),1);
    const char *w="@W,1,10,AA:BB:CC:DD:EE:00,-50,36,5180,3,4,4,1c,";
    const char *b="@B,2,20,AA:BB:CC:DD:EE:00,1,-60,00,,";
    assert(!wire_out_add(&sender,50,w,strlen(w)));
    assert(!wire_out_add(&sender,60,b,strlen(b)));
    radio_rx_t r={.rssi=-40,.received_at=150};memcpy(r.mac,mac,6);
    wire_data_t header={.session=9,.now=100};
    r.len=(uint16_t)wire_out_frame(&sender,r.data,sizeof(r.data),&header);
    assert(r.len>18);
    refuse=true;data(&r,200);
    assert(attempts==1 && sends==1 && !peer.have_seq && !backlog.used && relayed==0);
    assert(last_ack.flags&(WA_BUSY|WA_POLL));
    size_t retained=sender.len;
    assert(!wire_out_ack(&sender,last_ack.seq,last_ack.flags) && sender.len==retained);
    refuse=false;data(&r,200);
    assert(attempts==2 && sends==2 && peer.have_seq && relayed==2);
    assert(!(last_ack.flags&WA_BUSY));
    assert(wire_out_ack(&sender,last_ack.seq,last_ack.flags) && !sender.len);
    scout_record_t item;assert(scout_backlog_peek(&backlog,&item));
    /* Original age10 + sender wait50 + receive queue wait50. */
    assert(strstr(item.line,",@W,1,110,") && item.at==200 && item.epoch==7);
    size_t used=backlog.used;data(&r,250);
    assert(attempts==2 && backlog.used==used && relayed==2); /* Duplicate ACK, never duplicate queue. */
    return 0;
}
'''
    run_flow(tmp_path, source)


def test_raw_head_retries_with_age_and_epoch_without_false_delivery(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "proto.h"
#include "scout_backlog.h"
#define USB_EPOCH UINT32_MAX
#define portMAX_DELAY 100
enum {ROLE_USB,ROLE_AIR};
enum {SCOUT_ENQUEUE_STALE=-1,SCOUT_ENQUEUE_BUSY=0,SCOUT_ENQUEUE_OK=1};
static struct {uint32_t dropped;int role;} node;
static scout_backlog_t backlog,control_backlog;
static int backlog_lock,held,accepted=SCOUT_ENQUEUE_BUSY,broadcasts,calls;
static uint32_t now=100;
static char captured[241];
static uint32_t captured_at,captured_epoch;
static void xSemaphoreTake(int lock,int wait) {(void)lock;assert(wait==100&&!held);held=1;}
static void xSemaphoreGive(int lock) {(void)lock;assert(held);held=0;}
static uint32_t node_ms(void) {return now;}
static int scout_gpio_uart_enqueue_epoch(const char *s,size_t n,uint32_t at,uint32_t epoch,uint32_t uncertainty) {
    assert(!held&&uncertainty==UINT32_MAX);calls++;memcpy(captured,s,n);captured[n]=0;captured_at=at;captured_epoch=epoch;return accepted;
}
static void broadcast(const char *s,int n) {assert(s&&n>0&&!held);broadcasts++;}
static void air_line(const char *s,int n) {(void)s;(void)n;assert(0);}
'''
    source += function("uplink.c", "static bool send_flow(")
    source += function("uplink.c", "static void drain_flow(")
    source += r'''
int main(void) {
    scout_batch_t batch={0};char line[241];
    const char *body="@R,010203040506,@W,1,110,AA:BB:CC:DD:EE:00,-50,36,5180,3,4,4,1c,";
    strcpy(line,body);int n=proto_end(line,sizeof(line),(int)strlen(line));
    assert(n>0 && scout_batch_add(&batch,line,(size_t)n,100,7));
    assert(scout_backlog_push(&backlog,&batch));size_t used=backlog.used;
    now=200;drain_flow();assert(backlog.used==used&&!broadcasts&&!node.dropped&&calls==1);
    assert(strstr(captured,",@W,1,210,")&&captured_at==200&&captured_epoch==7);
    now=1200;accepted=SCOUT_ENQUEUE_OK;drain_flow();
    assert(!backlog.used&&broadcasts==1&&!node.dropped&&calls==2);
    assert(strstr(captured,",@W,1,1210,")&&captured_at==1200);
    assert(scout_backlog_push(&backlog,&batch));accepted=SCOUT_ENQUEUE_STALE;drain_flow();
    assert(!backlog.used&&broadcasts==1&&node.dropped==1&&calls==3);
    assert(scout_backlog_push(&backlog,&batch));
    const char *hello="@H,1,010203040506,example,1.2,4,0,scout-c5,wifi5,01,0,idle";
    strcpy(line,hello);n=proto_end(line,sizeof(line),(int)strlen(line));
    batch.used=0;assert(scout_batch_add(&batch,line,(size_t)n,100,7));
    assert(scout_backlog_push(&control_backlog,&batch));
    accepted=SCOUT_ENQUEUE_OK;drain_flow();
    assert(backlog.used&&!control_backlog.used&&captured[1]=='H');
    drain_flow();assert(!backlog.used&&captured[1]=='R');
    /* Continued control traffic cannot starve the retained oldest data. */
    for(unsigned i=0;i<6;i++) assert(scout_backlog_push(&control_backlog,&batch));
    strcpy(line,body);n=proto_end(line,sizeof(line),(int)strlen(line));
    batch.used=0;assert(scout_batch_add(&batch,line,(size_t)n,100,7));
    assert(scout_backlog_push(&backlog,&batch));
    for(unsigned i=0;i<4;i++) {drain_flow();assert(captured[1]=='H'&&backlog.used);}
    drain_flow();assert(captured[1]=='R'&&!backlog.used&&control_backlog.used);
    return 0;
}
'''
    run_flow(tmp_path, source)


def test_mixed_batch_capacity_is_atomic_across_control_and_data(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "scout_backlog.h"
#define NODE_SCOUT_GPIO_FLOW 1
#define portMAX_DELAY 100
static scout_backlog_t backlog,control_backlog;
static int backlog_lock,held;
static uint32_t current_epoch=7;
static void xSemaphoreTake(int lock,int wait) {(void)lock;assert(wait==100&&!held);held=1;}
static void xSemaphoreGive(int lock) {(void)lock;assert(held);held=0;}
static bool uplink_raw_epoch(uint32_t *epoch) {*epoch=current_epoch;return true;}
'''
    source += function("uplink.c", "bool uplink_raw_accept(")
    source += r'''
typedef struct {unsigned pass;bool fail_second,omit_second,invalid;} source_t;
static bool visit(void *source,scout_emit_fn emit,void *context) {
    source_t *s=source;s->pass++;
    assert(held);
    if(!emit(context,"observation",s->invalid?241:11,100,7)) return false;
    if(s->pass==2&&s->fail_second) return false;
    if(s->pass==2&&s->omit_second) return true;
    return emit(context,"@H,identity",11,100,7);
}
int main(void) {
    source_t s={0};
    control_backlog.used=8192;
    assert(!uplink_raw_accept(visit,&s,7)&&!backlog.used&&control_backlog.used==8192&&s.pass==1);
    scout_backlog_init(&control_backlog);
    s=(source_t){.invalid=true};
    assert(!uplink_raw_accept(visit,&s,7)&&!backlog.used&&!control_backlog.used);
    s=(source_t){0};current_epoch=8;
    assert(!uplink_raw_accept(visit,&s,7)&&!backlog.used&&!control_backlog.used&&!s.pass);
    current_epoch=7;backlog.read=backlog.write=8190;
    s=(source_t){.fail_second=true};
    assert(!uplink_raw_accept(visit,&s,7)&&!backlog.used&&!control_backlog.used&&backlog.write==8190);
    s=(source_t){.omit_second=true};
    assert(!uplink_raw_accept(visit,&s,7)&&!backlog.used&&!control_backlog.used&&backlog.write==8190);
    s=(source_t){0};
    assert(uplink_raw_accept(visit,&s,7)&&backlog.used==21&&control_backlog.used==21&&s.pass==2);
    scout_record_t before,after;assert(scout_backlog_peek(&backlog,&before));
    size_t write=backlog.write;
    s=(source_t){.fail_second=true};
    assert(!uplink_raw_accept(visit,&s,7)&&backlog.used==21&&backlog.write==write);
    assert(scout_backlog_peek(&backlog,&after)&&after.ticket==before.ticket&&
           after.size==before.size&&!memcmp(before.line,after.line,before.size));
    assert(scout_record_control("@R,010203040506,@H,",19));
    assert(!scout_record_control("@R,010203040506,@W,",19));
    assert(scout_record_control("@A,",3)&&!scout_record_control("",0));
    return 0;
}
'''
    run_flow(tmp_path, source)


def test_local_scan_interval_has_explicit_radius_and_wrap_safe_midpoint(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include "proto.h"
typedef int TickType_t;
typedef struct {char kind;uint32_t t,uncertainty;proto_wifi_t w;} rec_t;
static rec_t captured;
static bool put(const rec_t *r,TickType_t wait) {assert(wait==17);captured=*r;return true;}
'''
    source += function("uplink.c", "bool uplink_wifi_interval(")
    source += r'''
int main(void) {
    proto_wifi_t w={.channel=36};
    assert(uplink_wifi_interval(&w,100,201,17));
    assert(captured.kind=='W'&&captured.t==150&&captured.uncertainty==52&&captured.w.channel==36);
    assert(uplink_wifi_interval(&w,UINT32_MAX-20,30,17));
    assert(captured.t==4&&captured.uncertainty==27);
    assert(uplink_wifi_interval(&w,100,100,17)&&captured.uncertainty==1);
    assert(uplink_wifi_interval(&w,100,90,17)&&captured.uncertainty==UINT32_MAX);
    return 0;
}
'''
    run_flow(tmp_path, source)


def test_flow_scanner_bounds_each_batch_and_stops_on_role_or_plan_change(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include "wire.h"
enum {ROLE_USB,ROLE_HUB};
static struct {bool running;int role;uint32_t gen;} node;
static unsigned calls,stop_after,change_after;
static uint16_t seen2;
static uint32_t seen5;
static void part(const proto_plan_t *p,uint16_t c2,uint32_t c5,bool passive,uint32_t gen) {
    assert(p&&passive&&gen==7&&((c2!=0)^(c5!=0)));
    assert(!(seen2&c2)&&!(seen5&c5));seen2|=c2;seen5|=c5;
    uint32_t bits=c2?c2:c5;assert((bits&(bits-1))==0);
    calls++;if(calls==stop_after) node.running=false;if(calls==change_after) node.gen++;
}
'''
    source += function("scan.c", "static void flow_chunks(")
    source += r'''
int main(void) {
    proto_plan_t plan={0};node.running=true;node.gen=7;
    flow_chunks(&plan,(1u<<1)|(1u<<11),(1u<<1)|(1u<<31),true,7);
    assert(calls==4&&seen2==((1u<<1)|(1u<<11))&&seen5==((1u<<1)|(1u<<31)));
    calls=seen2=seen5=0;stop_after=2;
    flow_chunks(&plan,(1u<<1)|(1u<<11),(1u<<1)|(1u<<31),true,7);assert(calls==2);
    calls=seen2=seen5=0;stop_after=0;node.running=true;node.role=ROLE_HUB;
    flow_chunks(&plan,2,2,true,7);assert(!calls);
    node.role=ROLE_USB;change_after=1;
    flow_chunks(&plan,2,2,true,7);assert(calls==1&&node.gen==8);
    return 0;
}
'''
    run_flow(tmp_path, source)


@pytest.mark.parametrize("stop_ok,late_done", [(False, False), (True, False), (False, True), (True, True)])
def test_scan_timeout_never_claims_a_proven_interval_or_retrusts_late_completion(tmp_path, stop_ok, late_done):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "proto.h"
#define NODE_SCOUT_GPIO_FLOW 1
#define ESP_OK 0
#define WIFI_SCAN_TYPE_PASSIVE 1
#define WIFI_SCAN_TYPE_ACTIVE 0
#define pdMS_TO_TICKS(x) (x)
typedef int esp_err_t;
typedef struct {bool show_hidden;int scan_type;struct {struct {unsigned min,max;} active;unsigned passive;} scan_time;
                struct {uint16_t ghz_2_channels;uint32_t ghz_5_channels;} channel_bitmap;} wifi_scan_config_t;
static int done,step,mode,stops,records,logs;
static bool scan_timing_ambiguous,last_known;
static uint32_t now;
enum {ROLE_USB, ROLE_HUB, ROLE_AIR};
static struct {unsigned role;uint32_t gen;bool running;} node={ROLE_USB,7,true};
static bool node_wifi_allowed(void) {return true;}
static bool node_scan_begin(uint32_t gen) {return gen==7;}
static void node_scan_end(void) {}
static uint32_t node_ms(void) {now+=100;return now;}
static int xSemaphoreTake(int semaphore,uint32_t wait) {
    (void)semaphore;if(!wait)return 0;
    step++;if(mode==0)return 1;
    return step==2?LATE_DONE:0;
}
static esp_err_t esp_wifi_scan_start(const wifi_scan_config_t *cfg,bool block) {assert(cfg&&!block);step=0;return ESP_OK;}
static esp_err_t esp_wifi_scan_stop(void) {stops++;return STOP_OK?ESP_OK:1;}
static const char *esp_err_to_name(int code) {(void)code;return "synthetic";}
static void uplink_log(const char *format,...) {assert(format);logs++;}
static void vTaskDelay(int delay) {(void)delay;assert(0);}
static void results(uint32_t midpoint,uint32_t gen,uint32_t started,uint32_t finished,bool known) {
    assert(gen==7&&finished>=started&&midpoint==started+(finished-started)/2);records++;last_known=known;
}
'''
    source = "#define STOP_OK %d\n#define LATE_DONE %d\n" % (stop_ok, late_done) + source
    source += function("scan.c", "static void part(")
    source += r'''
int main(void) {
    proto_plan_t plan={.active_min=30,.active_max=80,.passive=110};
    part(&plan,2,0,false,7);assert(records==1&&last_known&&!scan_timing_ambiguous&&!stops);
    mode=1;part(&plan,2,0,false,7);
    assert(records==2&&!last_known&&scan_timing_ambiguous&&stops==1&&logs==2);
    mode=0;part(&plan,2,0,false,7);
    assert(records==3&&!last_known&&scan_timing_ambiguous&&stops==1);
    return 0;
}
'''
    run_flow(tmp_path, source)
