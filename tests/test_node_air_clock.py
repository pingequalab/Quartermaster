"""Exercise actual clock admission and AIR handover control with bounded RTOS substitutes."""

from tests.test_node_startup import MAIN, function, run_c


def test_clock_queue_priority_preserves_every_observation_and_fails_without_eviction(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#define pdTRUE 1
#define ROLE_AIR 2
typedef struct {uint32_t at; char token[17];} observation_sample_t;
typedef struct {char kind; observation_sample_t clock;} rec_t;
static struct {int role; uint32_t dropped;} node;
static rec_t rows[128];
static unsigned count, notifications;
static void *queue=rows;
static int xQueueSendToFront(void *q,const rec_t *r,int wait) {
    assert(q==rows && wait==0);
    if(count==128) return 0;
    memmove(rows+1,rows,count*sizeof(*rows)); rows[0]=*r; count++; return pdTRUE;
}
static void air_clock_queued(void) {notifications++;}
'''
    source += function("uplink.c", "void uplink_clock(")
    source += r'''
int main(void) {
    observation_sample_t sample={.at=1234,.token="0123456789abcdef"};
    node.role=ROLE_AIR;
    for(unsigned i=0;i<128;i++) rows[i]=(rec_t){.kind='W',.clock.at=i};
    count=128;
    uplink_clock(&sample);
    assert(count==128 && node.dropped==1 && notifications==0);
    for(unsigned i=0;i<128;i++) assert(rows[i].kind=='W' && rows[i].clock.at==i);
    count=127;
    uplink_clock(&sample);
    assert(count==128 && node.dropped==1 && notifications==1);
    assert(rows[0].kind=='T' && rows[0].clock.at==1234 && !strcmp(rows[0].clock.token,sample.token));
    sample.at=9999; sample.token[0]='f';
    assert(rows[0].clock.at==1234 && rows[0].clock.token[0]=='0');
    for(unsigned i=1;i<128;i++) assert(rows[i].kind=='W' && rows[i].clock.at==i-1);
    /* USB also gets prompt admission, without waking an AIR exchange. */
    node.role=0; count=0;
    uplink_clock(&sample);
    assert(count==1 && notifications==1 && node.dropped==1);
    return 0;
}
'''
    run_c(tmp_path, source)


def test_native_clock_replies_use_same_bounded_handover_without_changing_ordinary_polls(tmp_path):
    source = '#include "%s"\n' % (MAIN / "wire.h").as_posix()
    source += r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#define NODE_OBSERVATION_CLOCK 1
#define ROLE_AIR 2
#define ACK_WAIT_MS 40
#define CLOCK_REPLY_GRACE_MS 10
#define RETRY_SEND_MS 10
#define portMAX_DELAY 100000
#define pdMS_TO_TICKS(x) (x)
static struct {int role; bool running; uint32_t dropped;} node;
static bool paired, hub_run, parent_relays, via_relay, next_known, ack_clock_reply;
static uint32_t now, session, last_answer, next_at, clock_admissions;
static uint8_t answer, frame[WIRE_FRAME_MAX];
static char cmd[WIRE_CMD_MAX+1];
static wire_seen_t cmds;
static wire_air_t st;
static wire_out_t out;
static int out_lock;
static unsigned sends, delays, accepts, wakes;
static bool issue_clock, accepted_clock, respond_immediately, frozen, change_role, lose_pair;
static uint32_t ready_at, stop_at, command_cost;
static uint8_t ack_flags;
static bool reply_pending;
static uint32_t node_ms(void) {return now;}
static int xSemaphoreTake(int lock,int wait) {(void)lock; (void)wait; return 1;}
static void xSemaphoreGive(int lock) {(void)lock;}
static void vTaskDelay(unsigned ticks) {
    assert(ticks==1 || ticks==10); delays++; now+=ticks;
    if(reply_pending && !frozen && (int32_t)(now-ready_at)>=0) {out.len++; reply_pending=false;}
    if(stop_at && now>=stop_at) {node.running=false; answer&=~WA_RUN;}
    if(change_role) node.role=0;
    if(lose_pair) paired=false;
}
static bool empty(void) {return out.len==0;}
static void unpair(void) {paired=false;}
static void uplink_log(const char *s) {(void)s;}
static void carried_in(const wire_ack_t *a,uint32_t at) {(void)a;(void)at;}
static int wire_out_ack_stub(wire_out_t *o,uint32_t seq,uint8_t flags) {
    (void)seq;
    if(!o->sent || (flags&WA_POLL)) return 0;
    o->len-=o->sent; o->sent=0; o->seq++; return 1;
}
#define wire_out_ack wire_out_ack_stub
static void wire_air_answer_stub(wire_air_t *s,uint8_t flags) {(void)s;(void)flags;}
#define wire_air_answer wire_air_answer_stub
'''
    source += function("wire.c", "int wire_seen_fresh(")
    source += function("air.c", "void air_clock_queued(")
    source += r'''
static void node_remote(const char *s,size_t n) {
    assert(n==strlen(s)); now+=command_cost;
    if(!strncmp(s,"#CLOCK,",7) && accepted_clock) {
        air_clock_queued(); accepts++; reply_pending=true;
        if(respond_immediately) {out.len++; reply_pending=false;}
    }
}
'''
    source += function("air.c", "static void acked(")
    source += function("air.c", "static bool clock_response_ready(")
    source += r'''
static bool radio_channel(uint8_t ch) {assert(ch==6); return true;}
static unsigned radio_max(void) {return sizeof(frame);}
static int frame_make(wire_out_t *o,uint8_t *bytes,const wire_data_t *h,bool poll) {
    assert(h->now==now); memset(bytes,0,WIRE_DATA_HEAD);
    if(poll || !o->len) bytes[16]=WD_POLL;
    else o->sent=o->len;
    return WIRE_DATA_HEAD;
}
static int wire_out_frame_stub(wire_out_t *o,uint8_t *bytes,size_t cap,const wire_data_t *h) {
    assert(cap>=WIRE_DATA_HEAD); return frame_make(o,bytes,h,false);
}
#define wire_out_frame wire_out_frame_stub
static int wire_out_poll_stub(const wire_out_t *o,uint8_t *bytes,size_t cap,const wire_data_t *h) {
    assert(cap>=WIRE_DATA_HEAD); return frame_make((wire_out_t *)o,bytes,h,true);
}
#define wire_out_poll wire_out_poll_stub
static bool radio_send(const uint8_t *to,const void *data,size_t n) {
    (void)to; assert(data==frame && n==WIRE_DATA_HEAD); sends++; return true;
}
static bool wait_ack(const uint8_t *to,uint32_t wait) {
    (void)to; assert(wait==ACK_WAIT_MS); now++;
    wire_ack_t a={.flags=ack_flags | ((frame[16]&WD_POLL)?WA_POLL:0),.seq=out.seq};
    if(issue_clock) {
        a.ncmd=1; a.cmd[0].id=1;
        a.cmd[0].line="#CLOCK,0123456789abcdef,1111111111111111";
        a.cmd[0].len=strlen(a.cmd[0].line);
    }
    acked(&a); return true;
}
static void wire_air_linked_stub(wire_air_t *s,uint8_t ch,uint32_t at) {(void)s;(void)ch;(void)at;}
#define wire_air_linked wire_air_linked_stub
static void wire_out_missed_stub(wire_out_t *o) {(void)o; assert(0);}
#define wire_out_missed wire_out_missed_stub
static int wire_air_run_stub(const wire_air_t *s) {(void)s; return -1;}
#define wire_air_run wire_air_run_stub
static void node_run(bool run) {node.running=run; wakes++;}
'''
    source += function("air.c", "static bool exchange_with(")
    source += r'''
static void reset(void) {
    memset(&out,0,sizeof(out)); memset(&cmds,0,sizeof(cmds)); out.buf=frame;
    now=100; node.role=ROLE_AIR; node.running=true; paired=true;
    sends=delays=accepts=wakes=0; clock_admissions=0; ack_clock_reply=false;
    issue_clock=accepted_clock=respond_immediately=frozen=change_role=lose_pair=false;
    reply_pending=false; ready_at=104; stop_at=command_cost=0; ack_flags=WA_RUN;
}
static void exchange(uint32_t budget) {uint8_t to[6]={0}; assert(exchange_with(to,6,budget,false,false));}
int main(void) {
    reset(); exchange(150); assert(sends==1 && delays==0 && now==101);
    reset(); out.len=1; exchange(150); assert(sends==1 && delays==0);
    /* Empty poll with a newly accepted CLOCK yields to equal-priority TX and
       sends the resulting T without waiting for another scan chunk. */
    reset(); issue_clock=accepted_clock=true; exchange(150);
    assert(sends==2 && delays==3 && accepts==1 && !out.len && now==105);
    /* A priority-5 TX can preempt priority-4 scan before admission returns. */
    reset(); issue_clock=accepted_clock=respond_immediately=true; exchange(150);
    assert(sends==2 && delays==0 && accepts==1 && !out.len);
    reset(); out.len=1; issue_clock=accepted_clock=true; exchange(150);
    assert(sends==2 && delays==3 && accepts==1 && !out.len);
    /* Duplicate carried commands do not grant another grace window. */
    assert(cmds.have && cmds.last==1 && accepts==1);
    /* Invalid command or saturated queue gives no admission and no delay. */
    reset(); issue_clock=true; exchange(150); assert(sends==1 && delays==0 && accepts==0);
    reset(); issue_clock=accepted_clock=frozen=true; exchange(150);
    assert(sends==1 && delays==10 && now==111);
    reset(); issue_clock=accepted_clock=true; exchange(3);
    assert(sends==1 && now==103 && delays==2);
    reset(); issue_clock=accepted_clock=true; command_cost=151; exchange(150);
    assert(sends==1 && delays==0);
    reset(); issue_clock=accepted_clock=true; ack_flags=WA_RUN|WA_BUSY; exchange(150);
    assert(sends==1 && delays==0);
    reset(); issue_clock=accepted_clock=true; ack_flags=0; exchange(150);
    assert(sends==1 && delays==0); /* running -> STOP in ACK */
    reset(); issue_clock=accepted_clock=true; stop_at=102; exchange(150);
    assert(sends==1 && delays==1); /* stop during yield */
    reset(); issue_clock=accepted_clock=true; change_role=true; exchange(150);
    assert(sends==1 && delays==1);
    reset(); issue_clock=accepted_clock=true; lose_pair=true; exchange(150);
    assert(sends==1 && delays==1);
    /* An already idle leaf can still return a fresh clock sample promptly. */
    reset(); node.running=false; ack_flags=0; issue_clock=accepted_clock=true; exchange(150);
    assert(sends==2 && accepts==1 && !out.len);
    /* Counter rollover must not make a fresh admission look unchanged. */
    reset(); clock_admissions=UINT32_MAX; issue_clock=accepted_clock=true; exchange(150);
    assert(sends==2 && accepts==1 && clock_admissions==0);
    return 0;
}
'''
    run_c(tmp_path, source)


def test_clock_grace_respects_ten_millisecond_rtos_ticks_and_uint32_wrap(tmp_path):
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define ROLE_AIR 2
#define WA_RUN 1
#define WA_BUSY 8
#define WA_BYE 2
#define CLOCK_REPLY_GRACE_MS 10
#define pdMS_TO_TICKS(x) ((x)/10)
static struct {int role; bool running;} node={ROLE_AIR,true};
static bool paired=true, data;
static unsigned answer=WA_RUN, delays;
static uint32_t now;
static uint32_t node_ms(void) {return now;}
static bool empty(void) {return !data;}
static void vTaskDelay(unsigned ticks) {assert(ticks==1); delays++; now+=10;}
'''
    source += function("air.c", "static bool clock_response_ready(")
    source += r'''
int main(void) {
    now=100;
    assert(!clock_response_ready(100,9,true) && now==100 && delays==0);
    assert(!clock_response_ready(100,10,true) && now==110 && delays==1);
    now=100; delays=0;
    assert(!clock_response_ready(100,150,true) && now==110 && delays==1);
    now=UINT32_MAX-4; delays=0;
    assert(!clock_response_ready(UINT32_MAX-4,150,true) && now==5 && delays==1);
    data=true;
    assert(clock_response_ready(UINT32_MAX-4,150,true));
    assert(!clock_response_ready(UINT32_MAX-4,10,true));
    return 0;
}
'''
    run_c(tmp_path, source)
