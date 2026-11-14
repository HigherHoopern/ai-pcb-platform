/**
 * @file    drv_sht30.c
 * @brief   Sensirion SHT30-DIS 数字温湿度传感器纯 C 驱动实现
 * @project Smart-Env-Alarm-01
 */
#include "drv_sht30.h"
#include "bsp_hal.h"

/* SHT30 标准命令字 */
#define SHT30_CMD_SOFT_RESET_MSB     (0x30U)
#define SHT30_CMD_SOFT_RESET_LSB     (0xA2U)
#define SHT30_CMD_MEAS_HIGH_NOCS_MSB (0x24U) /* 单次高重复性测量，关闭时钟拉伸 */
#define SHT30_CMD_MEAS_HIGH_NOCS_LSB (0x00U)
#define SHT30_CONV_WAIT_MS           (16UL)  /* 高重复性典型转换耗时 12.5~15.5ms */

uint8_t SHT30_CalcCrc8(const uint8_t *data, uint8_t len)
{
    /* Sensirion CRC-8 多项式: x^8 + x^5 + x^4 + 1 (0x31), 初始值 0xFF */
    uint8_t crc = 0xFFU;
    for (uint8_t i = 0U; i < len; i++) {
        crc ^= data[i];
        for (uint8_t b = 0U; b < 8U; b++) {
            if ((crc & 0x80U) != 0U) {
                crc = (uint8_t)((crc << 1U) ^ 0x31U);
            } else {
                crc <<= 1U;
            }
        }
    }
    return crc;
}

bool SHT30_Init(sht30_data_t *ctx)
{
    if (ctx == 0) {
        return false;
    }
    ctx->temp_deci_c      = 250;
    ctx->rh_deci_pct      = 500U;
    ctx->ok_count         = 0UL;
    ctx->crc_err_count    = 0UL;
    ctx->meas_in_progress = false;
    ctx->meas_start_ms    = 0UL;

    /* 显式绑定校验 SSOT 引脚宏: PB8(I2C1_SCL) & PB9(I2C1_SDA) */
    (void)PIN_I2C1_SCL_PIN_INDEX;
    (void)PIN_I2C1_SDA_PIN_INDEX;

    const uint8_t reset_cmd[2] = { SHT30_CMD_SOFT_RESET_MSB, SHT30_CMD_SOFT_RESET_LSB };
    ctx->online = BSP_I2C_WriteBytes(SHT30_I2C_ADDR_7BIT, reset_cmd, 2U);
    return ctx->online;
}

bool SHT30_TriggerSingleShot(sht30_data_t *ctx, uint32_t now_ms)
{
    if (ctx == 0) {
        return false;
    }
    const uint8_t meas_cmd[2] = { SHT30_CMD_MEAS_HIGH_NOCS_MSB, SHT30_CMD_MEAS_HIGH_NOCS_LSB };
    if (BSP_I2C_WriteBytes(SHT30_I2C_ADDR_7BIT, meas_cmd, 2U)) {
        ctx->meas_in_progress = true;
        ctx->meas_start_ms    = now_ms;
        ctx->online           = true;
        return true;
    }
    ctx->online = false;
    ctx->crc_err_count++;
    return false;
}

bool SHT30_PollResult(sht30_data_t *ctx, uint32_t now_ms)
{
    if (ctx == 0 || !ctx->meas_in_progress) {
        return false;
    }
    if ((now_ms - ctx->meas_start_ms) < SHT30_CONV_WAIT_MS) {
        return false;
    }

    ctx->meas_in_progress = false;
    uint8_t raw[6] = {0};
    if (!BSP_I2C_ReadBytes(SHT30_I2C_ADDR_7BIT, raw, 6U)) {
        ctx->crc_err_count++;
        ctx->online = false;
        return false;
    }

    /* 校验温度与湿度双字 CRC-8 */
    if (SHT30_CalcCrc8(&raw[0], 2U) != raw[2] ||
        SHT30_CalcCrc8(&raw[3], 2U) != raw[5]) {
        ctx->crc_err_count++;
        return false;
    }

    uint32_t s_t  = ((uint32_t)raw[0] << 8U) | (uint32_t)raw[1];
    uint32_t s_rh = ((uint32_t)raw[3] << 8U) | (uint32_t)raw[4];

    /* 定点换算: T(0.1°C) = -450 + 1750 * S_T / 65535; RH(0.1%) = 1000 * S_RH / 65535 */
    int32_t t_deci = -450L + (int32_t)((1750UL * s_t + 32767UL) / 65535UL);
    uint32_t rh_deci = (1000UL * s_rh + 32767UL) / 65535UL;
    if (rh_deci > 1000UL) {
        rh_deci = 1000UL;
    }

    ctx->temp_deci_c = (int16_t)t_deci;
    ctx->rh_deci_pct = (uint16_t)rh_deci;
    ctx->ok_count++;
    ctx->online = true;
    return true;
}
