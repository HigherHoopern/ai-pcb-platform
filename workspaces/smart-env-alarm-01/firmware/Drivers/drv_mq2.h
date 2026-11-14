/**
 * @file    drv_mq2.h
 * @brief   MQ-2 烟雾传感器信号调理、中值+EMA双级滤波防误报与基准自校准驱动
 * @project Smart-Env-Alarm-01
 */
#ifndef __DRV_MQ2_H__
#define __DRV_MQ2_H__

#include <stdint.h>
#include <stdbool.h>

typedef enum {
    MQ2_LEVEL_CLEAN = 0,
    MQ2_LEVEL_PRE_WARN,
    MQ2_LEVEL_SMOKE_ALARM
} mq2_level_t;

typedef struct {
    uint16_t    raw_mv;             /* 当前传感器端还原电压 (0~5000mV) */
    uint16_t    filtered_mv;        /* 5点中值 + 一阶IIR(EMA)平滑后电压 */
    uint16_t    baseline_mv;        /* 洁净空气基准电压 (支持 KEY1 长按 3s 校准) */
    uint16_t    warn_delta_mv;      /* 预警增量阈值 (默认 +650mV) */
    uint16_t    alarm_delta_mv;     /* 报警增量阈值 (默认 +1200mV) */
    uint16_t    abs_alarm_mv;       /* 绝对报警上限电压 (默认 2500mV) */
    uint16_t    est_ppm;            /* 估算等效烟雾浓度 (ppm) */
    uint16_t    ring_buf[5];        /* 5点滑动中值滤波窗口 */
    uint8_t     ring_idx;
    uint8_t     confirm_cnt;        /* 连续超限确认计数 (防瞬态水汽/粉尘误报) */
    bool        do_comparator_low;  /* PA1 (MQ2_DO) LM393 硬件比较器触发态 */
    mq2_level_t level;
} mq2_filter_t;

void        MQ2_Init(mq2_filter_t *ctx);
mq2_level_t MQ2_SampleAndFilter(mq2_filter_t *ctx, bool exti_triggered);
void        MQ2_CalibrateBaseline(mq2_filter_t *ctx);

#endif /* __DRV_MQ2_H__ */
