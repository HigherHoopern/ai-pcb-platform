/**
 * @file    drv_key.c
 * @brief   基于 SSOT 引脚宏 (PA5 KEY1 / PA6 KEY2) 的非阻塞按键状态机实现
 * @project Smart-Env-Alarm-01
 */
#include "drv_key.h"
#include "bsp_hal.h"

#define KEY_DEBOUNCE_MS      (20UL)
#define KEY1_LONG_HOLD_MS    (3000U) /* spec.json: 按键1 长按3秒校准烟雾基准 */
#define KEY2_LONG_HOLD_MS    (2000U) /* spec.json: 按键2 长按2秒自检 */

static void prv_key_setup(key_fsm_t *ctx, uint8_t pin_idx, uint16_t long_ms)
{
    ctx->pin_idx           = pin_idx;
    ctx->long_press_ms     = long_ms;
    ctx->state_change_ms   = 0UL;
    ctx->press_start_ms    = 0UL;
    ctx->raw_pressed       = false;
    ctx->debounced_pressed = false;
    ctx->long_fired        = false;
}

void Key_Init(key_fsm_t *k1_ctx, key_fsm_t *k2_ctx)
{
    if (k1_ctx != 0) {
        prv_key_setup(k1_ctx, PIN_KEY1_PIN_INDEX, KEY1_LONG_HOLD_MS);
    }
    if (k2_ctx != 0) {
        prv_key_setup(k2_ctx, PIN_KEY2_PIN_INDEX, KEY2_LONG_HOLD_MS);
    }
}

key_event_t Key_PollOne(key_fsm_t *ctx, uint32_t now_ms)
{
    if (ctx == 0) {
        return KEY_EVT_NONE;
    }

    /* 硬件配置上拉电阻，按下接地为低电平 */
    bool cur_pressed = !BSP_GPIO_ReadPin(ctx->pin_idx);

    if (cur_pressed != ctx->raw_pressed) {
        ctx->raw_pressed     = cur_pressed;
        ctx->state_change_ms = now_ms;
    }

    if ((now_ms - ctx->state_change_ms) < KEY_DEBOUNCE_MS) {
        return KEY_EVT_NONE;
    }

    key_event_t evt = KEY_EVT_NONE;

    if (cur_pressed != ctx->debounced_pressed) {
        ctx->debounced_pressed = cur_pressed;
        if (cur_pressed) {
            /* 稳定按下边沿 */
            ctx->press_start_ms = now_ms;
            ctx->long_fired     = false;
        } else {
            /* 稳定释放边沿：若未触发过长按，则判定为有效短按 */
            if (!ctx->long_fired) {
                evt = KEY_EVT_SHORT_PRESS;
            }
        }
    } else if (ctx->debounced_pressed && !ctx->long_fired) {
        /* 持续按住期间检测精确长按阈值 */
        if ((now_ms - ctx->press_start_ms) >= (uint32_t)ctx->long_press_ms) {
            ctx->long_fired = true;
            evt = KEY_EVT_LONG_PRESS;
        }
    }

    return evt;
}
