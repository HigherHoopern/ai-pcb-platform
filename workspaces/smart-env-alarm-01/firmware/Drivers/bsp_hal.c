/**
 * @file    bsp_hal.c
 * @brief   基于 bsp_pinout.h (SSOT) 的 STM32G030F6P6 寄存器级硬件抽象层实现
 * @project Smart-Env-Alarm-01
 */
#include "bsp_hal.h"
#include "stm32g030xx_minimal.h"

/* 系统节拍与中断事件标志 */
static volatile uint32_t s_sys_tick_ms      = 0UL;
static volatile bool     s_exti_mq2_latched = false;
static volatile bool     s_exti_key_wakeup  = false;

/* TIM14 驱动 PA2 (BUZZER_PWM) 2.70kHz 10级占空比调制状态 */
static volatile uint16_t s_buzzer_duty_permille = 0U;
static volatile uint8_t  s_buzzer_phase_idx     = 0U;
static volatile uint8_t  s_buzzer_on_steps      = 0U;

#ifdef HOST_UNIT_TEST
RCC_TypeDef     g_mock_rcc;
EXTI_TypeDef    g_mock_exti;
GPIO_TypeDef    g_mock_gpioa = { .IDR = 0xFFFFFFFFUL };
GPIO_TypeDef    g_mock_gpiob = { .IDR = 0xFFFFFFFFUL };
ADC_TypeDef     g_mock_adc1  = { .ISR = 0x05UL, .DR = 1000UL };
TIM_TypeDef     g_mock_tim14;
I2C_TypeDef     g_mock_i2c1;
PWR_TypeDef     g_mock_pwr;
SysTick_TypeDef g_mock_systick;
SCB_TypeDef     g_mock_scb;
uint32_t        g_mock_nvic_iser = 0UL;
uint32_t        g_mock_nvic_icer = 0UL;
uint8_t         g_mock_sht30_rx[6] = { 0x66U, 0x7FU, 0x81U, 0x80U, 0x00U, 0xA2U };
#endif

/* ========================================================================== */
/* 1. Cortex-M0+ 中断服务例程 (SysTick / EXTI0_1 / EXTI4_15 / TIM14)          */
/* ========================================================================== */

void SysTick_Handler(void)
{
    s_sys_tick_ms++;
}

/* [PA1] MQ2_DO (LM393 比较器下降沿触发报警中断) */
void EXTI0_1_IRQHandler(void)
{
    if ((EXTI->FPR1_FALL & PIN_MQ2_DO_BIT_MASK) != 0UL) {
        EXTI->FPR1_FALL = PIN_MQ2_DO_BIT_MASK; /* 写 1 清除下降沿挂起标志 */
        s_exti_mq2_latched = true;
    }
}

/* [PA5] KEY1 与 [PA6] KEY2 下降沿唤醒与交互中断 */
void EXTI4_15_IRQHandler(void)
{
    const uint32_t key_mask = PIN_KEY1_BIT_MASK | PIN_KEY2_BIT_MASK;
    uint32_t pending = EXTI->FPR1_FALL & key_mask;
    if (pending != 0UL) {
        EXTI->FPR1_FALL = pending;
        s_exti_key_wakeup = true;
    }
}

/*
 * 软硬件协同设计要点：
 * STM32G030F6P6 (Value Line) 裁剪了 TIM2，PA2 无硬件 TIMx_CHy 复用通道；
 * 因此由硬件定时器 TIM14 以 27.027 kHz (ARR=591 @ 16MHz HSI) 产生精确时基，
 * 10 分频合成零抖动 2.70 kHz PWM 信号原子级写入 GPIOA->BSRR 控制低端 MOSFET Q2。
 */
void TIM14_IRQHandler(void)
{
    TIM14->SR = 0UL;
    uint8_t on_steps = s_buzzer_on_steps;
    if (on_steps == 0U) {
        GPIOA->BSRR = (PIN_BUZZER_PWM_BIT_MASK << 16U);
        s_buzzer_phase_idx = 0U;
        return;
    }
    if (s_buzzer_phase_idx < on_steps) {
        GPIOA->BSRR = PIN_BUZZER_PWM_BIT_MASK;
    } else {
        GPIOA->BSRR = (PIN_BUZZER_PWM_BIT_MASK << 16U);
    }
    s_buzzer_phase_idx++;
    if (s_buzzer_phase_idx >= 10U) {
        s_buzzer_phase_idx = 0U;
    }
}

/* ========================================================================== */
/* 2. GPIO 辅助配置与 SSOT 映射表审计                                          */
/* ========================================================================== */

static GPIO_TypeDef *prv_resolve_port_for_pin(uint8_t pin_idx)
{
    if (pin_idx == PIN_I2C1_SCL_PIN_INDEX || pin_idx == PIN_I2C1_SDA_PIN_INDEX) {
        return GPIOB;
    }
    return GPIOA;
}

static void prv_gpio_config(GPIO_TypeDef *port, uint8_t pin, uint32_t mode,
                            uint32_t otype, uint32_t speed, uint32_t pupd, uint32_t af)
{
    uint32_t pos2 = (uint32_t)pin * 2UL;
    port->MODER   = (port->MODER   & ~(3UL << pos2)) | ((mode  & 3UL) << pos2);
    port->OTYPER  = (port->OTYPER  & ~(1UL << pin))  | ((otype & 1UL) << pin);
    port->OSPEEDR = (port->OSPEEDR & ~(3UL << pos2)) | ((speed & 3UL) << pos2);
    port->PUPDR   = (port->PUPDR   & ~(3UL << pos2)) | ((pupd  & 3UL) << pos2);

    uint8_t afr_idx   = (pin >= 8U) ? 1U : 0U;
    uint32_t afr_pos4 = ((uint32_t)(pin & 7U)) * 4UL;
    port->AFR[afr_idx] = (port->AFR[afr_idx] & ~(0xFUL << afr_pos4)) | ((af & 0xFUL) << afr_pos4);
}

uint8_t BSP_AuditPinoutTable(void)
{
    uint8_t valid_cnt = 0U;
    for (uint32_t i = 0U; i < BSP_ASSIGNED_PIN_COUNT; i++) {
        if (g_bsp_pinout_table[i].pin_name != 0 && g_bsp_pinout_table[i].net_name != 0) {
            valid_cnt++;
        }
    }
    return valid_cnt;
}

static void prv_adc1_init(void)
{
    RCC->APBENR2 |= RCC_APBENR2_ADCEN;
    /* 1. 使能 ADC 内部稳压器 ADVREGEN (Bit 28) */
    ADC1->CR = (1UL << 28U);
    for (volatile uint32_t d = 0U; d < 400U; d++) { __NOP(); }

#ifndef HOST_UNIT_TEST
    /* 2. 执行硬件自校准 ADCAL (Bit 31) */
    ADC1->CR |= (1UL << 31U);
    uint32_t timeout = 20000UL;
    while (((ADC1->CR & (1UL << 31U)) != 0UL) && (--timeout > 0UL)) { }
#endif

    /* 3. 配置 16x 硬件过采样 + 右移 4 位保持 12-bit 精度，提升抗噪比 */
    ADC1->CFGR1  = 0UL;
    ADC1->CFGR2  = (1UL << 0U) | (3UL << 2U) | (4UL << 5U); /* OVSE=1, OVSR=16x, OVSS=4 */
    ADC1->SMPR   = 6UL; /* 79.5 ADC clock cycles 采样保持时间，适配 10k/20k 分压源阻抗 */
    ADC1->CHSELR = PIN_MQ2_AO_BIT_MASK; /* 绑定 PA0 -> ADC_IN0 */

    /* 4. 启动 ADC1 (ADEN Bit 0) 并等待 ADRDY (ISR Bit 0) */
    ADC1->ISR = 1UL;
    ADC1->CR |= 1UL;
#ifndef HOST_UNIT_TEST
    timeout = 10000UL;
    while (((ADC1->ISR & 1UL) == 0UL) && (--timeout > 0UL)) { }
#endif
}

static void prv_i2c1_init(void)
{
    RCC->APBENR1 |= RCC_APBENR1_I2C1EN;
    I2C1->CR1 &= ~1UL; /* PE = 0 */
    /* 16MHz HSI16 下 100kHz 标准模式时序参数 (PRESC=3, SCLDEL=4, SDADEL=2, SCLH=0xF, SCLL=0x13) */
    I2C1->TIMINGR = 0x30420F13UL;
    I2C1->CR1     = 1UL; /* PE = 1 */
}

static void prv_tim14_pwm_init(void)
{
    RCC->APBENR2 |= RCC_APBENR2_TIM14EN;
    TIM14->CR1  = 0UL;
    TIM14->PSC  = 0UL;
    /* 16,000,000 / 592 = 27,027 Hz -> 10 步调制 = 2.7027 kHz 蜂鸣器谐振频率 */
    TIM14->ARR  = 591UL;
    TIM14->CNT  = 0UL;
    TIM14->DIER = 1UL; /* UIE = 1 */
    NVIC_ISER_REG = (1UL << TIM14_IRQn);
}

static void prv_exti_init(void)
{
    /*EXTICR1/2 默认值为 0x00 (全部映射至 Port A: PA1, PA5, PA6) */
    EXTI->EXTICR[0] &= ~(0xFFUL << 8U);  /* EXTI1 -> PA1 (MQ2_DO) */
    EXTI->EXTICR[1] &= ~(0xFFFFUL << 8U);/* EXTI5 -> PA5 (KEY1), EXTI6 -> PA6 (KEY2) */

    const uint32_t exti_mask = PIN_MQ2_DO_BIT_MASK | PIN_KEY1_BIT_MASK | PIN_KEY2_BIT_MASK;
    EXTI->RTSR1    &= ~exti_mask;
    EXTI->FTSR1    |= exti_mask;   /* 下降沿触发 */
    EXTI->FPR1_FALL = exti_mask;   /* 清除初始挂起标志 */
    EXTI->IMR1     |= exti_mask;   /* 开启中断与低功耗唤醒掩码 */

    NVIC_ISER_REG = (1UL << EXTI0_1_IRQn) | (1UL << EXTI4_15_IRQn);
}

/* ========================================================================== */
/* 3. 公共 BSP 接口实现                                                        */
/* ========================================================================== */

void BSP_System_Init(void)
{
    /* 1. 开启 GPIOA, GPIOB 与 PWR 外设时钟 */
    RCC->IOPENR  |= (RCC_IOPENR_GPIOAEN | RCC_IOPENR_GPIOBEN);
    RCC->APBENR1 |= RCC_APBENR1_PWREN;

    /* 2. 依据 bsp_pinout.h (SSOT) 逐引脚配置物理模式 */
    /* [PA0] MQ2_AO -> Analog (MODER=3) */
    prv_gpio_config(GPIOA, PIN_MQ2_AO_PIN_INDEX,     3UL, 0UL, 0UL, 0UL, 0UL);
    /* [PA1] MQ2_DO -> Input + Pull-Up (MODER=0, PUPD=1) */
    prv_gpio_config(GPIOA, PIN_MQ2_DO_PIN_INDEX,     0UL, 0UL, 1UL, 1UL, 0UL);
    /* [PA2] BUZZER_PWM -> Push-Pull Output, 初始低电平关断蜂鸣器 */
    GPIOA->BSRR = (PIN_BUZZER_PWM_BIT_MASK << 16U);
    prv_gpio_config(GPIOA, PIN_BUZZER_PWM_PIN_INDEX, 1UL, 0UL, 2UL, 2UL, 0UL);
    /* [PA3] LED_RUN -> Push-Pull Output */
    GPIOA->BSRR = (PIN_LED_RUN_BIT_MASK << 16U);
    prv_gpio_config(GPIOA, PIN_LED_RUN_PIN_INDEX,    1UL, 0UL, 1UL, 0UL, 0UL);
    /* [PA4] LED_ALARM -> Push-Pull Output */
    GPIOA->BSRR = (PIN_LED_ALARM_BIT_MASK << 16U);
    prv_gpio_config(GPIOA, PIN_LED_ALARM_PIN_INDEX,  1UL, 0UL, 1UL, 0UL, 0UL);
    /* [PA5] KEY1 & [PA6] KEY2 -> Input + Pull-Up */
    prv_gpio_config(GPIOA, PIN_KEY1_PIN_INDEX,       0UL, 0UL, 1UL, 1UL, 0UL);
    prv_gpio_config(GPIOA, PIN_KEY2_PIN_INDEX,       0UL, 0UL, 1UL, 1UL, 0UL);
    /* [PB8] I2C1_SCL & [PB9] I2C1_SDA -> AF6 Open-Drain + Pull-Up */
    prv_gpio_config(GPIOB, PIN_I2C1_SCL_PIN_INDEX,   2UL, 1UL, 2UL, 1UL, 6UL);
    prv_gpio_config(GPIOB, PIN_I2C1_SDA_PIN_INDEX,   2UL, 1UL, 2UL, 1UL, 6UL);
    /* [PA13] SWDIO & [PA14] SWCLK -> 保持默认 AF0 调试功能 (PA13 上拉, PA14/BOOT0 下拉) */
    prv_gpio_config(GPIOA, PIN_SWDIO_PIN_INDEX,      2UL, 0UL, 3UL, 1UL, 0UL);
    prv_gpio_config(GPIOA, PIN_SWCLK_PIN_INDEX,      2UL, 0UL, 1UL, 2UL, 0UL);

    /* 3. 初始化外设子系统 (ADC1, I2C1, TIM14, EXTI) */
    prv_adc1_init();
    prv_i2c1_init();
    prv_tim14_pwm_init();
    prv_exti_init();

    /* 4. 配置 1ms SysTick 系统心跳 (16MHz HSI16) */
    SysTick->LOAD = 16000UL - 1UL;
    SysTick->VAL  = 0UL;
    SysTick->CTRL = 0x07UL;

    __CPSIE_I();
}

uint32_t BSP_GetTickMs(void)
{
    return s_sys_tick_ms;
}

void BSP_DelayMs(uint32_t delay_ms)
{
    uint32_t start = BSP_GetTickMs();
    while ((BSP_GetTickMs() - start) < delay_ms) {
        __NOP();
    }
}

void BSP_GPIO_WritePin(uint8_t pin_idx, bool level)
{
    GPIO_TypeDef *port = prv_resolve_port_for_pin(pin_idx);
    uint32_t mask = (1UL << (pin_idx & 0x0FU));
    if (level) {
        port->BSRR = mask;
        port->ODR |= mask;
    } else {
        port->BSRR = (mask << 16U);
        port->ODR &= ~mask;
    }
}

bool BSP_GPIO_ReadPin(uint8_t pin_idx)
{
    GPIO_TypeDef *port = prv_resolve_port_for_pin(pin_idx);
    uint32_t mask = (1UL << (pin_idx & 0x0FU));
    return (port->IDR & mask) != 0UL;
}

void BSP_GPIO_TogglePin(uint8_t pin_idx)
{
    GPIO_TypeDef *port = prv_resolve_port_for_pin(pin_idx);
    uint32_t mask = (1UL << (pin_idx & 0x0FU));
    if ((port->ODR & mask) != 0UL) {
        BSP_GPIO_WritePin(pin_idx, false);
    } else {
        BSP_GPIO_WritePin(pin_idx, true);
    }
}

bool BSP_EXTI_ConsumeMq2Trigger(void)
{
    bool triggered = s_exti_mq2_latched;
    s_exti_mq2_latched = false;
    return triggered;
}

bool BSP_EXTI_ConsumeKeyWakeup(void)
{
    bool woken = s_exti_key_wakeup;
    s_exti_key_wakeup = false;
    return woken;
}

uint16_t BSP_ADC_ReadPinMillivolts(uint8_t pin_idx)
{
    ADC1->CHSELR = (1UL << (pin_idx & 0x1FU));
    ADC1->ISR    = (1UL << 2U); /* 清除 EOC */
    ADC1->CR    |= (1UL << 2U); /* ADSTART = 1 */

#ifndef HOST_UNIT_TEST
    uint32_t timeout = 8000UL;
    while (((ADC1->ISR & (1UL << 2U)) == 0UL) && (--timeout > 0UL)) { }
#endif

    uint32_t raw_12b = ADC1->DR & 0x0FFFUL;
    return (uint16_t)((raw_12b * 3300UL) / 4095UL);
}

uint16_t BSP_ADC_ReadMillivolts(uint8_t pin_idx)
{
    /*
     * 硬件端对 5V 供电的 MQ-2 AO 配置了 R1=10kΩ / R15=20kΩ (2/3 分压比)，
     * 此处既保护 PA0 不超 3.3V，也在软件端还原真实传感器毫伏电压 (x 3 / 2)。
     */
    uint32_t pin_mv = (uint32_t)BSP_ADC_ReadPinMillivolts(pin_idx);
    uint32_t sensor_mv = (pin_mv * 3UL) / 2UL;
    return (sensor_mv > 5000UL) ? 5000U : (uint16_t)sensor_mv;
}

void BSP_PWM_SetDutyPermille(uint8_t pin_idx, uint16_t duty_0_to_1000)
{
    (void)pin_idx;
    uint16_t clamped = (duty_0_to_1000 > 1000U) ? 1000U : duty_0_to_1000;
    s_buzzer_duty_permille = clamped;

    uint8_t steps = (uint8_t)((clamped + 50U) / 100U);
    if (clamped > 0U && steps == 0U) {
        steps = 1U;
    }
    s_buzzer_on_steps = steps;

    if (steps == 0U) {
        TIM14->CR1 &= ~1UL; /* 关闭定时器以降低待机功耗 */
        BSP_GPIO_WritePin(PIN_BUZZER_PWM_PIN_INDEX, false);
    } else {
        TIM14->CR1 |= 1UL;  /* CEN = 1 启动 2.7kHz 载波 */
    }
}

uint16_t BSP_PWM_GetDutyPermille(void)
{
    return s_buzzer_duty_permille;
}

void BSP_I2C_BusRecover(void)
{
    I2C1->CR1 &= ~1UL;
    /* 切换 PB8 为推挽输出发送 9 个恢复时钟脉冲解除从机死锁 */
    prv_gpio_config(GPIOB, PIN_I2C1_SCL_PIN_INDEX, 1UL, 1UL, 2UL, 1UL, 0UL);
    for (uint8_t i = 0U; i < 9U; i++) {
        GPIOB->BSRR = (PIN_I2C1_SCL_BIT_MASK << 16U);
        for (volatile uint32_t d = 0U; d < 80U; d++) { __NOP(); }
        GPIOB->BSRR = PIN_I2C1_SCL_BIT_MASK;
        for (volatile uint32_t d = 0U; d < 80U; d++) { __NOP(); }
    }
    prv_gpio_config(GPIOB, PIN_I2C1_SCL_PIN_INDEX, 2UL, 1UL, 2UL, 1UL, 6UL);
    I2C1->CR1 |= 1UL;
}

bool BSP_I2C_WriteBytes(uint8_t dev_addr7, const uint8_t *tx_buf, uint16_t len)
{
    if (tx_buf == 0 || len == 0U || len > 255U) {
        return false;
    }
#ifdef HOST_UNIT_TEST
    (void)dev_addr7;
    return true;
#else
    uint32_t timeout = 12000UL;
    while (((I2C1->ISR & (1UL << 15U)) != 0UL) && (--timeout > 0UL)) { } /* BUSY */
    if (timeout == 0UL) {
        BSP_I2C_BusRecover();
        return false;
    }

    I2C1->ICR = 0x3F38UL;
    /* SADD = addr<<1, NBYTES = len, AUTOEND = 1 (Bit 25), START = 1 (Bit 13) */
    I2C1->CR2 = (((uint32_t)dev_addr7 & 0x7FUL) << 1U)
              | (((uint32_t)len & 0xFFUL) << 16U)
              | (1UL << 25U)
              | (1UL << 13U);

    for (uint16_t i = 0U; i < len; i++) {
        timeout = 12000UL;
        while (((I2C1->ISR & (1UL << 1U)) == 0UL) && (--timeout > 0UL)) { /* TXIS */
            if ((I2C1->ISR & (1UL << 4U)) != 0UL) { /* NACKF */
                I2C1->ICR = (1UL << 4U);
                return false;
            }
        }
        if (timeout == 0UL) {
            BSP_I2C_BusRecover();
            return false;
        }
        I2C1->TXDR = tx_buf[i];
    }

    timeout = 12000UL;
    while (((I2C1->ISR & (1UL << 5U)) == 0UL) && (--timeout > 0UL)) { } /* STOPF */
    I2C1->ICR = (1UL << 5U);
    return (timeout > 0UL);
#endif
}

bool BSP_I2C_ReadBytes(uint8_t dev_addr7, uint8_t *rx_buf, uint16_t len)
{
    if (rx_buf == 0 || len == 0U || len > 255U) {
        return false;
    }
#ifdef HOST_UNIT_TEST
    (void)dev_addr7;
    for (uint16_t i = 0U; i < len; i++) {
        rx_buf[i] = (i < 6U) ? g_mock_sht30_rx[i] : 0U;
    }
    return true;
#else
    uint32_t timeout = 12000UL;
    while (((I2C1->ISR & (1UL << 15U)) != 0UL) && (--timeout > 0UL)) { }
    if (timeout == 0UL) {
        BSP_I2C_BusRecover();
        return false;
    }

    I2C1->ICR = 0x3F38UL;
    /* SADD = addr<<1, RD_WRN = 1 (Bit 10), NBYTES = len, AUTOEND = 1, START = 1 */
    I2C1->CR2 = (((uint32_t)dev_addr7 & 0x7FUL) << 1U)
              | (1UL << 10U)
              | (((uint32_t)len & 0xFFUL) << 16U)
              | (1UL << 25U)
              | (1UL << 13U);

    for (uint16_t i = 0U; i < len; i++) {
        timeout = 12000UL;
        while (((I2C1->ISR & (1UL << 2U)) == 0UL) && (--timeout > 0UL)) { /* RXNE */
            if ((I2C1->ISR & (1UL << 4U)) != 0UL) {
                I2C1->ICR = (1UL << 4U);
                return false;
            }
        }
        if (timeout == 0UL) {
            BSP_I2C_BusRecover();
            return false;
        }
        rx_buf[i] = (uint8_t)(I2C1->RXDR & 0xFFUL);
    }

    timeout = 12000UL;
    while (((I2C1->ISR & (1UL << 5U)) == 0UL) && (--timeout > 0UL)) { }
    I2C1->ICR = (1UL << 5U);
    return (timeout > 0UL);
#endif
}

bool BSP_I2C_ReadReg(uint8_t dev_addr7, uint8_t reg_addr, uint8_t *buf, uint16_t len)
{
    if (!BSP_I2C_WriteBytes(dev_addr7, &reg_addr, 1U)) {
        return false;
    }
    return BSP_I2C_ReadBytes(dev_addr7, buf, len);
}

void BSP_EnterLowPowerSleep(void)
{
    SCB->SCR &= ~(1UL << 2U); /* SLEEPDEEP = 0 (CPU Sleep, SysTick & EXTI 均可唤醒) */
    __WFI();
}

void BSP_EnterLowPowerStop(void)
{
    /* 配置 STM32G030 Stop 1 低功耗模式 (<5uA MCU 核心待机)，由 EXTI1/5/6 (MQ2_DO/KEY1/KEY2) 硬件异步唤醒 */
    PWR->CR1 = (PWR->CR1 & ~0x07UL) | 0x01UL; /* LPMS = 001 (Stop 1) */
    SCB->SCR |= (1UL << 2U);                  /* SLEEPDEEP = 1 */
    SysTick->CTRL &= ~1UL;                    /* 暂停 SysTick 避免 1ms 周期唤醒 */
    __WFI();
    SysTick->CTRL |= 1UL;                     /* 唤醒后立即恢复 1ms 系统节拍 */
    SCB->SCR &= ~(1UL << 2U);
}
