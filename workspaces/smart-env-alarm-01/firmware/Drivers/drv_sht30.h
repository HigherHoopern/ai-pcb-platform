/**
 * @file    drv_sht30.h
 * @brief   Sensirion SHT30-DIS 数字温湿度传感器驱动 (含 CRC-8 完整性校验与非阻塞状态转换)
 * @project Smart-Env-Alarm-01
 */
#ifndef __DRV_SHT30_H__
#define __DRV_SHT30_H__

#include <stdint.h>
#include <stdbool.h>

#define SHT30_I2C_ADDR_7BIT      (0x44U) /* ADDR 引脚接 GND */

typedef struct {
    int16_t  temp_deci_c;       /* 温度 (单位 0.1°C，例如 256 表示 25.6°C) */
    uint16_t rh_deci_pct;       /* 相对湿度 (单位 0.1%RH，例如 542 表示 54.2%RH) */
    uint32_t ok_count;          /* 成功通过 CRC-8 校验的采样次数 */
    uint32_t crc_err_count;     /* CRC 或总线通信异常计数 */
    bool     online;            /* 传感器在线状态 */
    bool     meas_in_progress;  /* 单次转换进行中标志 */
    uint32_t meas_start_ms;     /* 转换触发时间戳 */
} sht30_data_t;

bool    SHT30_Init(sht30_data_t *ctx);
bool    SHT30_TriggerSingleShot(sht30_data_t *ctx, uint32_t now_ms);
bool    SHT30_PollResult(sht30_data_t *ctx, uint32_t now_ms);
uint8_t SHT30_CalcCrc8(const uint8_t *data, uint8_t len);

#endif /* __DRV_SHT30_H__ */
