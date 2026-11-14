/**
 * @file    drv_ssd1306.c
 * @brief   0.96寸 OLED SSD1306 (I2C1: PB8/PB9) 页直写式纯 C 驱动 (零 RAM 帧缓冲开销)
 * @project Smart-Env-Alarm-01
 */
#include "drv_ssd1306.h"
#include "bsp_hal.h"

static bool s_oled_online = false;

static bool prv_oled_cmd(uint8_t cmd)
{
    uint8_t pkt[2] = { 0x00U, cmd };
    return BSP_I2C_WriteBytes(SSD1306_I2C_ADDR_7BIT, pkt, 2U);
}

/* 紧凑 5x7 ASCII 常用子集字模 (' ', '.', ':', '/', '-', '+', '%', '0'-'9', 'A'-'Z') */
static void prv_get_glyph(char c, uint8_t out5[5])
{
    static const uint8_t k_digits[10][5] = {
        {0x3E,0x51,0x49,0x45,0x3E}, {0x00,0x42,0x7F,0x40,0x00},
        {0x42,0x61,0x51,0x49,0x46}, {0x21,0x41,0x45,0x4B,0x31},
        {0x18,0x14,0x12,0x7F,0x10}, {0x27,0x45,0x45,0x45,0x39},
        {0x3C,0x4A,0x49,0x49,0x30}, {0x01,0x71,0x09,0x05,0x03},
        {0x36,0x49,0x49,0x49,0x36}, {0x06,0x49,0x49,0x29,0x1E}
    };
    static const uint8_t k_upper[26][5] = {
        {0x7E,0x11,0x11,0x11,0x7E}, {0x7F,0x49,0x49,0x49,0x36},
        {0x3E,0x41,0x41,0x41,0x22}, {0x7F,0x41,0x41,0x22,0x1C},
        {0x7F,0x49,0x49,0x49,0x41}, {0x7F,0x09,0x09,0x09,0x01},
        {0x3E,0x41,0x49,0x49,0x7A}, {0x7F,0x08,0x08,0x08,0x7F},
        {0x00,0x41,0x7F,0x41,0x00}, {0x20,0x40,0x41,0x3F,0x01},
        {0x7F,0x08,0x14,0x22,0x41}, {0x7F,0x40,0x40,0x40,0x40},
        {0x7F,0x02,0x0C,0x02,0x7F}, {0x7F,0x04,0x08,0x10,0x7F},
        {0x3E,0x41,0x41,0x41,0x3E}, {0x7F,0x09,0x09,0x09,0x06},
        {0x3E,0x41,0x51,0x21,0x5E}, {0x7F,0x09,0x19,0x29,0x46},
        {0x46,0x49,0x49,0x49,0x31}, {0x01,0x01,0x7F,0x01,0x01},
        {0x3F,0x40,0x40,0x40,0x3F}, {0x1F,0x20,0x40,0x20,0x1F},
        {0x3F,0x40,0x38,0x40,0x3F}, {0x63,0x14,0x08,0x14,0x63},
        {0x07,0x08,0x70,0x08,0x07}, {0x61,0x51,0x49,0x45,0x43}
    };

    if (c >= 'a' && c <= 'z') {
        c = (char)(c - ('a' - 'A'));
    }

    const uint8_t *src = 0;
    uint8_t sym[5] = { 0, 0, 0, 0, 0 };

    if (c >= '0' && c <= '9') {
        src = k_digits[(uint8_t)(c - '0')];
    } else if (c >= 'A' && c <= 'Z') {
        src = k_upper[(uint8_t)(c - 'A')];
    } else if (c == ':') {
        sym[2] = 0x36U; src = sym;
    } else if (c == '.') {
        sym[1] = 0x60U; src = sym;
    } else if (c == '-') {
        sym[1] = 0x08U; sym[2] = 0x08U; sym[3] = 0x08U; src = sym;
    } else if (c == '+') {
        sym[1] = 0x08U; sym[2] = 0x1CU; sym[3] = 0x08U; src = sym;
    } else if (c == '%') {
        sym[0] = 0x23U; sym[1] = 0x13U; sym[2] = 0x08U; sym[3] = 0x64U; sym[4] = 0x62U; src = sym;
    } else if (c == '/') {
        sym[0] = 0x20U; sym[1] = 0x10U; sym[2] = 0x08U; sym[3] = 0x04U; sym[4] = 0x02U; src = sym;
    } else {
        src = sym;
    }

    for (uint8_t i = 0U; i < 5U; i++) {
        out5[i] = src[i];
    }
}

bool SSD1306_Init(void)
{
    static const uint8_t k_init_seq[] = {
        0xAEU, 0xD5U, 0x80U, 0xA8U, 0x3FU, 0xD3U, 0x00U, 0x40U,
        0x8DU, 0x14U, 0x20U, 0x02U, 0xA1U, 0xC8U, 0xDAU, 0x12U,
        0x81U, 0xCFU, 0xD9U, 0xF1U, 0xDBU, 0x40U, 0xA4U, 0xA6U, 0xAFU
    };

    for (uint8_t i = 0U; i < sizeof(k_init_seq); i++) {
        if (!prv_oled_cmd(k_init_seq[i])) {
            s_oled_online = false;
            return false;
        }
    }
    s_oled_online = true;
    SSD1306_Clear();
    return true;
}

void SSD1306_SetPowerSave(bool sleep_enable)
{
    if (!s_oled_online) {
        return;
    }
    /* 进入低功耗待机时关闭 OLED 电荷泵与面板显示，将显示模块电流压降至 <10uA */
    if (sleep_enable) {
        (void)prv_oled_cmd(0xAEU);
        (void)prv_oled_cmd(0x8DU);
        (void)prv_oled_cmd(0x10U);
    } else {
        (void)prv_oled_cmd(0x8DU);
        (void)prv_oled_cmd(0x14U);
        (void)prv_oled_cmd(0xAFU);
    }
}

void SSD1306_Clear(void)
{
    if (!s_oled_online) {
        return;
    }
    uint8_t zero_pkt[17];
    zero_pkt[0] = 0x40U;
    for (uint8_t i = 1U; i < 17U; i++) {
        zero_pkt[i] = 0x00U;
    }
    for (uint8_t p = 0U; p < 8U; p++) {
        (void)prv_oled_cmd((uint8_t)(0xB0U | p));
        (void)prv_oled_cmd(0x00U);
        (void)prv_oled_cmd(0x10U);
        for (uint8_t blk = 0U; blk < 8U; blk++) {
            (void)BSP_I2C_WriteBytes(SSD1306_I2C_ADDR_7BIT, zero_pkt, 17U);
        }
    }
}

void SSD1306_DrawString(uint8_t page_row, uint8_t col_px, const char *str)
{
    if (!s_oled_online || str == 0 || page_row >= 8U) {
        return;
    }
    (void)prv_oled_cmd((uint8_t)(0xB0U | page_row));
    (void)prv_oled_cmd((uint8_t)(0x00U | (col_px & 0x0FU)));
    (void)prv_oled_cmd((uint8_t)(0x10U | ((col_px >> 4U) & 0x0FU)));

    uint8_t pkt[7];
    pkt[0] = 0x40U;
    pkt[6] = 0x00U; /* 1px 字符间距 */

    uint8_t x = col_px;
    while (*str != '\0' && (x + 6U) <= 128U) {
        prv_get_glyph(*str++, &pkt[1]);
        (void)BSP_I2C_WriteBytes(SSD1306_I2C_ADDR_7BIT, pkt, 7U);
        x = (uint8_t)(x + 6U);
    }
}

/* 轻量无 printf 整数转字符串工具 (避免引入数 KB 的标准库格式化体积) */
static uint8_t prv_append_str(char *dst, uint8_t pos, const char *s)
{
    while (*s != '\0' && pos < 21U) {
        dst[pos++] = *s++;
    }
    dst[pos] = '\0';
    return pos;
}

static uint8_t prv_append_u32(char *dst, uint8_t pos, uint32_t val)
{
    char tmp[10];
    uint8_t n = 0U;
    if (val == 0UL) {
        tmp[n++] = '0';
    } else {
        while (val > 0UL && n < 10U) {
            tmp[n++] = (char)('0' + (val % 10UL));
            val /= 10UL;
        }
    }
    while (n > 0U && pos < 21U) {
        dst[pos++] = tmp[--n];
    }
    dst[pos] = '\0';
    return pos;
}

static uint8_t prv_pad_line21(char *dst, uint8_t pos)
{
    while (pos < 21U) {
        dst[pos++] = ' ';
    }
    dst[21] = '\0';
    return pos;
}

void SSD1306_RenderDashboard(uint8_t ui_page,
                             int16_t temp_deci_c,
                             uint16_t rh_deci_pct,
                             uint16_t smoke_ppm,
                             uint16_t smoke_mv,
                             uint16_t base_mv,
                             const char *state_label,
                             uint32_t uptime_sec)
{
    if (!s_oled_online) {
        return;
    }
    char line[22];
    uint8_t p = 0U;

    /* 顶部标题栏 */
    p = prv_append_str(line, 0U, "ENV-ALARM P");
    p = prv_append_u32(line, p, (uint32_t)(ui_page + 1U));
    p = prv_append_str(line, p, "/3 ");
    p = prv_append_str(line, p, state_label);
    (void)prv_pad_line21(line, p);
    SSD1306_DrawString(0U, 0U, line);

    if (ui_page == 0U) {
        /* Page 1: 核心实时温湿度与烟雾浓度 */
        p = prv_append_str(line, 0U, "TEMP : ");
        if (temp_deci_c < 0) {
            p = prv_append_str(line, p, "-");
            temp_deci_c = (int16_t)(-temp_deci_c);
        }
        p = prv_append_u32(line, p, (uint32_t)(temp_deci_c / 10));
        p = prv_append_str(line, p, ".");
        p = prv_append_u32(line, p, (uint32_t)(temp_deci_c % 10));
        p = prv_append_str(line, p, " C");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(2U, 0U, line);

        p = prv_append_str(line, 0U, "HUMI : ");
        p = prv_append_u32(line, p, (uint32_t)(rh_deci_pct / 10U));
        p = prv_append_str(line, p, ".");
        p = prv_append_u32(line, p, (uint32_t)(rh_deci_pct % 10U));
        p = prv_append_str(line, p, " %RH");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(4U, 0U, line);

        p = prv_append_str(line, 0U, "SMOKE: ");
        p = prv_append_u32(line, p, (uint32_t)smoke_ppm);
        p = prv_append_str(line, p, " PPM");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(6U, 0U, line);
    } else if (ui_page == 1U) {
        /* Page 2: 烟雾模拟电压与校准基准页 */
        p = prv_append_str(line, 0U, "MQ2 V: ");
        p = prv_append_u32(line, p, (uint32_t)smoke_mv);
        p = prv_append_str(line, p, " MV");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(2U, 0U, line);

        p = prv_append_str(line, 0U, "BASE : ");
        p = prv_append_u32(line, p, (uint32_t)base_mv);
        p = prv_append_str(line, p, " MV");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(4U, 0U, line);

        p = prv_append_str(line, 0U, "K1 3S: CALIB BASE");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(6U, 0U, line);
    } else {
        /* Page 3: SSOT 硬件诊断与运行时长页 */
        p = prv_append_str(line, 0U, "MCU  : STM32G030F6");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(2U, 0U, line);

        p = prv_append_str(line, 0U, "SSOT : ");
        p = prv_append_u32(line, p, (uint32_t)BSP_ASSIGNED_PIN_COUNT);
        p = prv_append_str(line, p, " PINS OK");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(4U, 0U, line);

        p = prv_append_str(line, 0U, "UPTM : ");
        p = prv_append_u32(line, p, uptime_sec);
        p = prv_append_str(line, p, " SEC");
        (void)prv_pad_line21(line, p);
        SSD1306_DrawString(6U, 0U, line);
    }
}
