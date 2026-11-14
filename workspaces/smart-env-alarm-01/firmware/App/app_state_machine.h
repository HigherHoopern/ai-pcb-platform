/**
 * @file    app_state_machine.h
 * @brief   智能温湿度与烟雾环境报警器协作式非阻塞业务状态机接口
 * @project Smart-Env-Alarm-01
 */
#ifndef __APP_STATE_MACHINE_H__
#define __APP_STATE_MACHINE_H__

#include <stdint.h>
#include <stdbool.h>
#include "drv_sht30.h"
#include "drv_mq2.h"
#include "drv_key.h"

typedef enum {
    APP_STATE_BOOT_CHECK = 0,     /* 上电 SSOT 引脚审计与传感器初始化 */
    APP_STATE_NORMAL_RUN,         /* 常规监测态 (绿灯每2s慢闪，OLED多页显示) */
    APP_STATE_PRE_WARNING,        /* 烟雾/高温预警确认态 (滤波防误报窗口) */
    APP_STATE_ALARM_ACTIVE,       /* 声光报警激活态 (红灯5Hz快闪 + 2.7kHz PWM蜂鸣) */
    APP_STATE_ALARM_MUTED,        /* 手动消音态 (KEY1短按消音60s，红灯保持5Hz警示) */
    APP_STATE_CALIBRATING,        /* 烟雾洁净空气基准校准态 (KEY1长按3s触发) */
    APP_STATE_SELF_TEST,          /* 声光与传感器全链路自检态 (KEY2长按2s触发) */
    APP_STATE_LOW_POWER_IDLE      /* 超低功耗息屏待机态 (OLED休眠 + Stop/Sleep EXTI唤醒) */
} app_state_t;

typedef struct {
    app_state_t  current_state;
    uint8_t      ui_page;                /* OLED 页面索引 (0..2, KEY2短按翻页) */
    uint8_t      audited_pin_count;      /* SSOT 审计通过引脚数 (预期 12) */

    uint32_t     last_mq2_poll_ms;       /* 50ms MQ-2 ADC+滤波周期 */
    uint32_t     last_sht30_trig_ms;     /* 1000ms SHT30 采样周期 */
    uint32_t     last_oled_refresh_ms;   /* 250ms OLED 刷新周期 */
    uint32_t     last_interaction_ms;    /* 最近一次按键/报警活动时间 (用于低功耗息屏判据) */
    uint32_t     state_enter_ms;         /* 当前状态进入时间戳 */
    uint32_t     mute_expire_ms;         /* 消音到期时间戳 */

    int16_t      high_temp_warn_deci_c;  /* 高温预警阈值 (默认 50.0°C = 500) */
    int16_t      high_temp_alarm_deci_c; /* 高温报警阈值 (默认 60.0°C = 600) */
    bool         alarm_latched;
    bool         oled_sleeping;

    sht30_data_t sht30;
    mq2_filter_t mq2;
    key_fsm_t    key1;
    key_fsm_t    key2;
} app_context_t;

void                 App_StateMachine_Init(void);
void                 App_StateMachine_Step(void);
app_state_t          App_StateMachine_GetState(void);
const app_context_t *App_StateMachine_GetContext(void);
const char          *App_StateMachine_GetStateName(app_state_t st);

#endif /* __APP_STATE_MACHINE_H__ */
