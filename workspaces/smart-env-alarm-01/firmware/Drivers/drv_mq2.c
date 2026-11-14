/**
 * @file    drv_mq2.c
 * @brief   MQ-2 烟雾传感器中值+一阶EMA双级抗干扰滤波与报警判据实现
 * @project Smart-Env-Alarm-01
 */
#include "drv_mq2.h"
#include "bsp_hal.h"

#define MQ2_CONFIRM_SAMPLES_REQ   (4U)   /* 连续 4 次 (4 x 50ms = 200ms) 超限才触发报警，彻底抑制瞬态尖峰 */
#define MQ2_HYSTERESIS_MV         (150U) /* 150mV 施密特回差防止临界抖动 */

static uint16_t prv_median5(const uint16_t v[5])
{
    uint16_t a[5] = { v[0], v[1], v[2], v[3], v[4] };
    for (uint8_t i = 0U; i < 4U; i++) {
        for (uint8_t j = (uint8_t)(i + 1U); j < 5U; j++) {
            if (a[j] < a[i]) {
                uint16_t tmp = a[i];
                a[i] = a[j];
                a[j] = tmp;
            }
        }
    }
    return a[2];
}

void MQ2_Init(mq2_filter_t *ctx)
{
    if (ctx == 0) {
        return;
    }
    uint16_t init_mv = BSP_ADC_ReadMillivolts(PIN_MQ2_AO_PIN_INDEX);
    if (init_mv < 300U || init_mv > 1800U) {
        init_mv = 850U;
    }
    for (uint8_t i = 0U; i < 5U; i++) {
        ctx->ring_buf[i] = init_mv;
    }
    ctx->raw_mv            = init_mv;
    ctx->filtered_mv       = init_mv;
    ctx->baseline_mv       = init_mv;
    ctx->warn_delta_mv     = 650U;
    ctx->alarm_delta_mv    = 1200U;
    ctx->abs_alarm_mv      = 2400U;
    ctx->est_ppm           = 0U;
    ctx->ring_idx          = 0U;
    ctx->confirm_cnt       = 0U;
    ctx->do_comparator_low = false;
    ctx->level             = MQ2_LEVEL_CLEAN;
}

void MQ2_CalibrateBaseline(mq2_filter_t *ctx)
{
    if (ctx == 0) {
        return;
    }
    uint32_t acc = 0UL;
    for (uint8_t i = 0U; i < 8U; i++) {
        acc += BSP_ADC_ReadMillivolts(PIN_MQ2_AO_PIN_INDEX);
    }
    uint16_t avg = (uint16_t)(acc >> 3U);
    /* 限制合理洁净空气基准区间 [250mV, 1800mV]，防止在高浓烟下误校准导致漏报 */
    if (avg < 250U)  { avg = 250U; }
    if (avg > 1800U) { avg = 1800U; }

    ctx->baseline_mv = avg;
    ctx->filtered_mv = avg;
    for (uint8_t i = 0U; i < 5U; i++) {
        ctx->ring_buf[i] = avg;
    }
    ctx->confirm_cnt = 0U;
    ctx->level       = MQ2_LEVEL_CLEAN;
}

mq2_level_t MQ2_SampleAndFilter(mq2_filter_t *ctx, bool exti_triggered)
{
    if (ctx == 0) {
        return MQ2_LEVEL_CLEAN;
    }

    /* 1. 读取 PA0 (MQ2_AO) 12位ADC电压与 PA1 (MQ2_DO) LM393比较器电平 */
    uint16_t sample_mv = BSP_ADC_ReadMillivolts(PIN_MQ2_AO_PIN_INDEX);
    bool do_pin_low    = !BSP_GPIO_ReadPin(PIN_MQ2_DO_PIN_INDEX);
    ctx->raw_mv            = sample_mv;
    ctx->do_comparator_low = do_pin_low || exti_triggered;

    /* 2. 第一级滤波：5点滑动中值滤波剔除脉冲电磁干扰 */
    ctx->ring_buf[ctx->ring_idx] = sample_mv;
    ctx->ring_idx = (uint8_t)((ctx->ring_idx + 1U) % 5U);
    uint16_t med_mv = prv_median5(ctx->ring_buf);

    /* 3. 第二级滤波：一阶 IIR 指数滑动平均 (EMA, alpha = 0.25) 平滑水汽/气流波动 */
    ctx->filtered_mv = (uint16_t)(((uint32_t)ctx->filtered_mv * 3UL + (uint32_t)med_mv + 2UL) >> 2U);

    /* 4. 计算相对洁净空气基准的温漂补偿增量与等效 PPM */
    uint16_t delta_mv = (ctx->filtered_mv > ctx->baseline_mv)
                      ? (uint16_t)(ctx->filtered_mv - ctx->baseline_mv)
                      : 0U;
    ctx->est_ppm = (uint16_t)((uint32_t)delta_mv * 2UL); /* 近似分段线性映射 0~6000 ppm */

    uint16_t alarm_thr = ctx->baseline_mv + ctx->alarm_delta_mv;
    if (alarm_thr > ctx->abs_alarm_mv) {
        alarm_thr = ctx->abs_alarm_mv;
    }
    uint16_t warn_thr = ctx->baseline_mv + ctx->warn_delta_mv;

    /* 5. 多模态防误报确认状态转移 (带施密特回差) */
    bool over_alarm = (ctx->filtered_mv >= alarm_thr) ||
                      (do_pin_low && (ctx->filtered_mv >= warn_thr));

    if (over_alarm) {
        if (ctx->confirm_cnt < MQ2_CONFIRM_SAMPLES_REQ) {
            ctx->confirm_cnt++;
        }
        if (ctx->confirm_cnt >= MQ2_CONFIRM_SAMPLES_REQ) {
            ctx->level = MQ2_LEVEL_SMOKE_ALARM;
        } else {
            ctx->level = MQ2_LEVEL_PRE_WARN;
        }
    } else {
        if (ctx->confirm_cnt > 0U) {
            ctx->confirm_cnt--;
        }
        if (ctx->level == MQ2_LEVEL_SMOKE_ALARM) {
            /* 施密特回差退出报警 */
            if (ctx->filtered_mv + MQ2_HYSTERESIS_MV < alarm_thr && !do_pin_low) {
                ctx->level = (ctx->filtered_mv >= warn_thr) ? MQ2_LEVEL_PRE_WARN : MQ2_LEVEL_CLEAN;
            }
        } else if (ctx->filtered_mv >= warn_thr) {
            ctx->level = MQ2_LEVEL_PRE_WARN;
        } else if (ctx->filtered_mv + (MQ2_HYSTERESIS_MV / 2U) < warn_thr) {
            ctx->level = MQ2_LEVEL_CLEAN;
        }
    }

    return ctx->level;
}
