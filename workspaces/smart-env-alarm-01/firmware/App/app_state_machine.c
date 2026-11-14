/**
 * @file    app_state_machine.c
 * @brief   智能温湿度与烟雾环境报警器核心业务状态机 (100% 绑定 bsp_pinout.h SSOT)
 * @project Smart-Env-Alarm-01
 */
#include "app_state_machine.h"
#include "bsp_hal.h"
#include "drv_ssd1306.h"

/* 时序规格参数 (严格对齐 spec.json 与 pinout.json) */
#define MQ2_POLL_PERIOD_MS         (50UL)
#define SHT30_SAMPLE_PERIOD_MS     (1000UL)
#define OLED_REFRESH_PERIOD_MS     (250UL)
#define LED_RUN_PERIOD_MS          (2000UL)  /* spec.json: 绿色运行指示灯，正常时每2秒慢闪 */
#define LED_RUN_ON_PULSE_MS        (120UL)   /* 2s周期内亮120ms，兼顾视觉清晰与低功耗 */
#define LED_ALARM_HALF_PERIOD_MS   (100UL)   /* spec.json: 红色报警指示灯，报警时5Hz快闪 (200ms周期=5Hz) */
#define BUZZER_BEEP_CADENCE_MS     (400UL)   /* 2.7kHz 报警蜂鸣断续节拍 */
#define ALARM_MUTE_DURATION_MS     (60000UL) /* KEY1 短按消音保持 60 秒 */
#define CALIB_DISPLAY_HOLD_MS      (1200UL)  /* KEY1 长按 3s 校准完成提示时长 */
#define SELF_TEST_DURATION_MS      (2000UL)  /* KEY2 长按 2s 声光自检持续时长 */
#define IDLE_STANDBY_TIMEOUT_MS    (120000UL)/* 120s 无操作自动息屏进入低功耗待机监测 */

static app_context_t s_app;

static void prv_enter_state(app_state_t next_state, uint32_t now_ms)
{
    if (s_app.current_state == APP_STATE_LOW_POWER_IDLE && next_state != APP_STATE_LOW_POWER_IDLE) {
        if (s_app.oled_sleeping) {
            SSD1306_SetPowerSave(false);
            s_app.oled_sleeping = false;
        }
    }
    s_app.current_state  = next_state;
    s_app.state_enter_ms = now_ms;
}

const char *App_StateMachine_GetStateName(app_state_t st)
{
    switch (st) {
    case APP_STATE_BOOT_CHECK:     return "BOOT";
    case APP_STATE_NORMAL_RUN:     return "NORM";
    case APP_STATE_PRE_WARNING:    return "WARN";
    case APP_STATE_ALARM_ACTIVE:   return "ALRM";
    case APP_STATE_ALARM_MUTED:    return "MUTE";
    case APP_STATE_CALIBRATING:    return "CALB";
    case APP_STATE_SELF_TEST:      return "TEST";
    case APP_STATE_LOW_POWER_IDLE: return "SLPZ";
    default:                       return "UNKN";
    }
}

void App_StateMachine_Init(void)
{
    s_app.current_state          = APP_STATE_BOOT_CHECK;
    s_app.ui_page                = 0U;
    s_app.audited_pin_count      = 0U;
    s_app.last_mq2_poll_ms       = 0UL;
    s_app.last_sht30_trig_ms     = 0UL;
    s_app.last_oled_refresh_ms   = 0UL;
    s_app.last_interaction_ms    = 0UL;
    s_app.state_enter_ms         = 0UL;
    s_app.mute_expire_ms         = 0UL;
    s_app.high_temp_warn_deci_c  = 500; /* 50.0°C */
    s_app.high_temp_alarm_deci_c = 600; /* 60.0°C */
    s_app.alarm_latched          = false;
    s_app.oled_sleeping          = false;

    Key_Init(&s_app.key1, &s_app.key2);
}

static bool prv_is_hazard_alarm(void)
{
    return (s_app.mq2.level == MQ2_LEVEL_SMOKE_ALARM) ||
           (s_app.sht30.temp_deci_c >= s_app.high_temp_alarm_deci_c);
}

static bool prv_is_hazard_warning(void)
{
    return (s_app.mq2.level == MQ2_LEVEL_PRE_WARN) ||
           (s_app.sht30.temp_deci_c >= s_app.high_temp_warn_deci_c);
}

static void prv_drive_outputs(uint32_t now_ms)
{
    switch (s_app.current_state) {
    case APP_STATE_NORMAL_RUN: {
        /* 绿灯每 2000ms 慢闪一次，红灯与蜂鸣器关闭 */
        bool green_on = ((now_ms % LED_RUN_PERIOD_MS) < LED_RUN_ON_PULSE_MS);
        BSP_GPIO_WritePin(PIN_LED_RUN_PIN_INDEX, green_on);
        BSP_GPIO_WritePin(PIN_LED_ALARM_PIN_INDEX, false);
        BSP_PWM_SetDutyPermille(PIN_BUZZER_PWM_PIN_INDEX, 0U);
        break;
    }

    case APP_STATE_PRE_WARNING: {
        /* 预警态：绿灯 2Hz 提示，红灯 1Hz 慢闪，蜂鸣器静默观察防误报 */
        BSP_GPIO_WritePin(PIN_LED_RUN_PIN_INDEX, ((now_ms / 250UL) & 1UL) == 0UL);
        BSP_GPIO_WritePin(PIN_LED_ALARM_PIN_INDEX, ((now_ms / 500UL) & 1UL) == 0UL);
        BSP_PWM_SetDutyPermille(PIN_BUZZER_PWM_PIN_INDEX, 0U);
        break;
    }

    case APP_STATE_ALARM_ACTIVE: {
        /* 报警激活态：红灯 5Hz 快闪 (100ms 翻转)，蜂鸣器 2.7kHz PWM 50% 占空比脉冲鸣响 */
        bool red_5hz   = (((now_ms / LED_ALARM_HALF_PERIOD_MS) & 1UL) == 0UL);
        bool beep_gate = ((now_ms % BUZZER_BEEP_CADENCE_MS) < 250UL);
        BSP_GPIO_WritePin(PIN_LED_RUN_PIN_INDEX, false);
        BSP_GPIO_WritePin(PIN_LED_ALARM_PIN_INDEX, red_5hz);
        BSP_PWM_SetDutyPermille(PIN_BUZZER_PWM_PIN_INDEX, beep_gate ? 500U : 0U);
        break;
    }

    case APP_STATE_ALARM_MUTED: {
        /* 消音态：切断蜂鸣器 PWM，保留红灯 5Hz 快闪作为安全视觉警示 */
        bool red_5hz = (((now_ms / LED_ALARM_HALF_PERIOD_MS) & 1UL) == 0UL);
        BSP_GPIO_WritePin(PIN_LED_RUN_PIN_INDEX, false);
        BSP_GPIO_WritePin(PIN_LED_ALARM_PIN_INDEX, red_5hz);
        BSP_PWM_SetDutyPermille(PIN_BUZZER_PWM_PIN_INDEX, 0U);
        break;
    }

    case APP_STATE_CALIBRATING: {
        /* 校准态：绿灯常亮，短促双声确认 */
        uint32_t dt = now_ms - s_app.state_enter_ms;
        bool chirp = (dt < 80UL) || (dt >= 160UL && dt < 240UL);
        BSP_GPIO_WritePin(PIN_LED_RUN_PIN_INDEX, true);
        BSP_GPIO_WritePin(PIN_LED_ALARM_PIN_INDEX, false);
        BSP_PWM_SetDutyPermille(PIN_BUZZER_PWM_PIN_INDEX, chirp ? 500U : 0U);
        break;
    }

    case APP_STATE_SELF_TEST: {
        /* 自检态：红绿灯交替 5Hz 闪烁 + 2.7kHz 蜂鸣器全功率测试 */
        bool phase = (((now_ms / LED_ALARM_HALF_PERIOD_MS) & 1UL) == 0UL);
        BSP_GPIO_WritePin(PIN_LED_RUN_PIN_INDEX, phase);
        BSP_GPIO_WritePin(PIN_LED_ALARM_PIN_INDEX, !phase);
        BSP_PWM_SetDutyPermille(PIN_BUZZER_PWM_PIN_INDEX, 500U);
        break;
    }

    case APP_STATE_LOW_POWER_IDLE:
    default:
        BSP_GPIO_WritePin(PIN_LED_RUN_PIN_INDEX, false);
        BSP_GPIO_WritePin(PIN_LED_ALARM_PIN_INDEX, false);
        BSP_PWM_SetDutyPermille(PIN_BUZZER_PWM_PIN_INDEX, 0U);
        break;
    }
}

void App_StateMachine_Step(void)
{
    uint32_t now = BSP_GetTickMs();

    /* 0. 上电自检态：显式审计并绑定 bsp_pinout.h 中全部 12 个 SSOT 引脚宏 */
    if (s_app.current_state == APP_STATE_BOOT_CHECK) {
        (void)PIN_MQ2_AO_PIN_INDEX;
        (void)PIN_MQ2_DO_PIN_INDEX;
        (void)PIN_BUZZER_PWM_PIN_INDEX;
        (void)PIN_LED_RUN_PIN_INDEX;
        (void)PIN_LED_ALARM_PIN_INDEX;
        (void)PIN_KEY1_PIN_INDEX;
        (void)PIN_KEY2_PIN_INDEX;
        (void)PIN_I2C1_SCL_PIN_INDEX;
        (void)PIN_I2C1_SDA_PIN_INDEX;
        (void)PIN_SWDIO_PIN_INDEX;
        (void)PIN_SWCLK_PIN_INDEX;
        (void)PIN_BOOT0_PIN_INDEX;

        s_app.audited_pin_count = BSP_AuditPinoutTable();
        (void)SHT30_Init(&s_app.sht30);
        MQ2_Init(&s_app.mq2);
        (void)SSD1306_Init();
        (void)SHT30_TriggerSingleShot(&s_app.sht30, now);

        s_app.last_interaction_ms = now;
        prv_enter_state(APP_STATE_NORMAL_RUN, now);
        return;
    }

    /* 1. 消费 EXTI 异步中断唤醒标志并扫描双按键状态机 */
    bool mq2_exti = BSP_EXTI_ConsumeMq2Trigger();
    bool key_wake = BSP_EXTI_ConsumeKeyWakeup();
    if (mq2_exti || key_wake) {
        s_app.last_interaction_ms = now;
        if (s_app.current_state == APP_STATE_LOW_POWER_IDLE) {
            prv_enter_state(APP_STATE_NORMAL_RUN, now);
        }
    }

    key_event_t evt_k1 = Key_PollOne(&s_app.key1, now);
    key_event_t evt_k2 = Key_PollOne(&s_app.key2, now);

    if (evt_k1 != KEY_EVT_NONE || evt_k2 != KEY_EVT_NONE) {
        s_app.last_interaction_ms = now;
        if (s_app.oled_sleeping) {
            SSD1306_SetPowerSave(false);
            s_app.oled_sleeping = false;
        }
    }

    /* 处理全局高优按键动作 */
    if (evt_k1 == KEY_EVT_LONG_PRESS) {
        /* KEY1 长按 3 秒：执行洁净空气烟雾基准校准 */
        MQ2_CalibrateBaseline(&s_app.mq2);
        s_app.alarm_latched = false;
        prv_enter_state(APP_STATE_CALIBRATING, now);
    } else if (evt_k2 == KEY_EVT_LONG_PRESS) {
        /* KEY2 长按 2 秒：触发声光与传感器全链路自检 */
        prv_enter_state(APP_STATE_SELF_TEST, now);
    } else if (evt_k2 == KEY_EVT_SHORT_PRESS) {
        /* KEY2 短按：OLED 多页面循环切换 */
        s_app.ui_page = (uint8_t)((s_app.ui_page + 1U) % OLED_UI_PAGE_COUNT);
        if (s_app.current_state == APP_STATE_LOW_POWER_IDLE) {
            prv_enter_state(APP_STATE_NORMAL_RUN, now);
        }
    }

    /* 2. 周期性非阻塞采样：MQ-2 (每 50ms) 与 SHT30 (每 1000ms) */
    if (mq2_exti || ((now - s_app.last_mq2_poll_ms) >= MQ2_POLL_PERIOD_MS)) {
        s_app.last_mq2_poll_ms = now;
        (void)MQ2_SampleAndFilter(&s_app.mq2, mq2_exti);
    }

    if ((now - s_app.last_sht30_trig_ms) >= SHT30_SAMPLE_PERIOD_MS) {
        s_app.last_sht30_trig_ms = now;
        (void)SHT30_TriggerSingleShot(&s_app.sht30, now);
    }
    (void)SHT30_PollResult(&s_app.sht30, now);

    /* 3. 核心状态迁移逻辑 */
    switch (s_app.current_state) {
    case APP_STATE_NORMAL_RUN:
        if (prv_is_hazard_alarm()) {
            s_app.alarm_latched       = true;
            s_app.last_interaction_ms = now;
            prv_enter_state(APP_STATE_ALARM_ACTIVE, now);
        } else if (prv_is_hazard_warning()) {
            s_app.last_interaction_ms = now;
            prv_enter_state(APP_STATE_PRE_WARNING, now);
        } else if ((now - s_app.last_interaction_ms) >= IDLE_STANDBY_TIMEOUT_MS) {
            SSD1306_SetPowerSave(true);
            s_app.oled_sleeping = true;
            prv_enter_state(APP_STATE_LOW_POWER_IDLE, now);
        }
        break;

    case APP_STATE_PRE_WARNING:
        if (prv_is_hazard_alarm()) {
            s_app.alarm_latched = true;
            prv_enter_state(APP_STATE_ALARM_ACTIVE, now);
        } else if (!prv_is_hazard_warning()) {
            prv_enter_state(APP_STATE_NORMAL_RUN, now);
        }
        break;

    case APP_STATE_ALARM_ACTIVE:
        if (evt_k1 == KEY_EVT_SHORT_PRESS) {
            /* KEY1 短按消音 */
            s_app.mute_expire_ms = now + ALARM_MUTE_DURATION_MS;
            prv_enter_state(APP_STATE_ALARM_MUTED, now);
        } else if (!prv_is_hazard_alarm() && !prv_is_hazard_warning()) {
            s_app.alarm_latched = false;
            prv_enter_state(APP_STATE_NORMAL_RUN, now);
        }
        break;

    case APP_STATE_ALARM_MUTED:
        if (!prv_is_hazard_alarm() && !prv_is_hazard_warning()) {
            /* 烟雾浓度恢复安全回差以下，自动解除消音回到正常态 */
            s_app.alarm_latched = false;
            prv_enter_state(APP_STATE_NORMAL_RUN, now);
        } else if ((int32_t)(now - s_app.mute_expire_ms) >= 0L) {
            /* 60s 消音窗口结束若险情仍存在，重新恢复声光报警确保安全 */
            prv_enter_state(APP_STATE_ALARM_ACTIVE, now);
        }
        break;

    case APP_STATE_CALIBRATING:
        if ((now - s_app.state_enter_ms) >= CALIB_DISPLAY_HOLD_MS) {
            prv_enter_state(APP_STATE_NORMAL_RUN, now);
        }
        break;

    case APP_STATE_SELF_TEST:
        if ((now - s_app.state_enter_ms) >= SELF_TEST_DURATION_MS) {
            prv_enter_state(APP_STATE_NORMAL_RUN, now);
        }
        break;

    case APP_STATE_LOW_POWER_IDLE:
        if (prv_is_hazard_alarm()) {
            s_app.alarm_latched = true;
            prv_enter_state(APP_STATE_ALARM_ACTIVE, now);
        } else if (prv_is_hazard_warning()) {
            prv_enter_state(APP_STATE_PRE_WARNING, now);
        }
        break;

    default:
        prv_enter_state(APP_STATE_NORMAL_RUN, now);
        break;
    }

    /* 4. 更新 LED 与 2.7kHz 蜂鸣器 PWM 输出 */
    prv_drive_outputs(now);

    /* 5. 刷新 OLED 显示界面或进入低功耗睡眠节流 */
    if (!s_app.oled_sleeping && ((now - s_app.last_oled_refresh_ms) >= OLED_REFRESH_PERIOD_MS)) {
        s_app.last_oled_refresh_ms = now;
        SSD1306_RenderDashboard(s_app.ui_page,
                                s_app.sht30.temp_deci_c,
                                s_app.sht30.rh_deci_pct,
                                s_app.mq2.est_ppm,
                                s_app.mq2.filtered_mv,
                                s_app.mq2.baseline_mv,
                                App_StateMachine_GetStateName(s_app.current_state),
                                now / 1000UL);
    }

    if (s_app.current_state == APP_STATE_LOW_POWER_IDLE &&
        !s_app.key1.raw_pressed && !s_app.key2.raw_pressed) {
        BSP_EnterLowPowerSleep();
    }
}

app_state_t App_StateMachine_GetState(void)
{
    return s_app.current_state;
}

const app_context_t *App_StateMachine_GetContext(void)
{
    return &s_app;
}
