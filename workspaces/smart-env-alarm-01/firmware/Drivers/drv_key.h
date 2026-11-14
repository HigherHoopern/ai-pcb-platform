/**
 * @file    drv_key.h
 * @brief   双轻触按键非阻塞消抖、短按与精确长按事件识别状态机 (KEY1 & KEY2)
 * @project Smart-Env-Alarm-01
 */
#ifndef __DRV_KEY_H__
#define __DRV_KEY_H__

#include <stdint.h>
#include <stdbool.h>

typedef enum {
    KEY_EVT_NONE = 0,
    KEY_EVT_SHORT_PRESS,   /* KEY1: 短按消音 | KEY2: 短按翻页 */
    KEY_EVT_LONG_PRESS     /* KEY1: 长按3s校准烟雾基准 | KEY2: 长按2s全系统自检 */
} key_event_t;

typedef struct {
    uint8_t  pin_idx;
    uint16_t long_press_ms;
    uint32_t state_change_ms;
    uint32_t press_start_ms;
    bool     raw_pressed;
    bool     debounced_pressed;
    bool     long_fired;
} key_fsm_t;

void        Key_Init(key_fsm_t *k1_ctx, key_fsm_t *k2_ctx);
key_event_t Key_PollOne(key_fsm_t *ctx, uint32_t now_ms);

#endif /* __DRV_KEY_H__ */
