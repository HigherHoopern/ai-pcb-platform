/**
 * @file    drv_ssd1306.h
 * @brief   0.96寸 OLED SSD1306 (128x64 I2C) 超轻量无帧缓冲字符界面与低功耗息屏驱动
 * @project Smart-Env-Alarm-01
 */
#ifndef __DRV_SSD1306_H__
#define __DRV_SSD1306_H__

#include <stdint.h>
#include <stdbool.h>

#define SSD1306_I2C_ADDR_7BIT    (0x3CU)
#define OLED_UI_PAGE_COUNT       (3U)

bool SSD1306_Init(void);
void SSD1306_SetPowerSave(bool sleep_enable);
void SSD1306_Clear(void);
void SSD1306_DrawString(uint8_t page_row, uint8_t col_px, const char *str);
void SSD1306_RenderDashboard(uint8_t ui_page,
                             int16_t temp_deci_c,
                             uint16_t rh_deci_pct,
                             uint16_t smoke_ppm,
                             uint16_t smoke_mv,
                             uint16_t base_mv,
                             const char *state_label,
                             uint32_t uptime_sec);

#endif /* __DRV_SSD1306_H__ */
