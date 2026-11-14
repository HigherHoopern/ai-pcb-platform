/**
 * @file    stm32g030xx_minimal.h
 * @brief   STM32G030F6P6 (Cortex-M0+) 寄存器级硬件映射定义 (CMSIS-Lite)
 * @project Smart-Env-Alarm-01
 */

#ifndef __STM32G030XX_MINIMAL_H__
#define __STM32G030XX_MINIMAL_H__

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define __IO volatile
#define __I  volatile const
#define __O  volatile

/* ========================================================================== */
/* 1. 外设寄存器结构体定义 (STM32G0x0 Reference Manual RM0454)                  */
/* ========================================================================== */

typedef struct {
    __IO uint32_t CR;          /* 0x00 Clock control register */
    __IO uint32_t ICSCR;       /* 0x04 Internal clock sources calibration */
    __IO uint32_t CFGR;        /* 0x08 Clock configuration register */
    __IO uint32_t PLLCFGR;     /* 0x0C PLL configuration register */
    uint32_t      RESERVED0;   /* 0x10 */
    uint32_t      RESERVED1;   /* 0x14 */
    __IO uint32_t CIER;        /* 0x18 Clock interrupt enable */
    __IO uint32_t CIFR;        /* 0x1C Clock interrupt flag */
    __IO uint32_t CICR;        /* 0x20 Clock interrupt clear */
    __IO uint32_t IOPRSTR;     /* 0x24 I/O port reset register */
    __IO uint32_t AHBRSTR;     /* 0x28 AHB peripheral reset */
    __IO uint32_t APBRSTR1;    /* 0x2C APB peripheral reset 1 */
    __IO uint32_t APBRSTR2;    /* 0x30 APB peripheral reset 2 */
    __IO uint32_t IOPENR;      /* 0x34 GPIO clock enable register */
    __IO uint32_t AHBENR;      /* 0x38 AHB clock enable */
    __IO uint32_t APBENR1;     /* 0x3C APB peripheral clock enable 1 */
    __IO uint32_t APBENR2;     /* 0x40 APB peripheral clock enable 2 */
} RCC_TypeDef;

typedef struct {
    __IO uint32_t MODER;       /* 0x00 Port mode register */
    __IO uint32_t OTYPER;      /* 0x04 Port output type register */
    __IO uint32_t OSPEEDR;     /* 0x08 Port output speed register */
    __IO uint32_t PUPDR;       /* 0x0C Port pull-up/pull-down register */
    __IO uint32_t IDR;         /* 0x10 Port input data register */
    __IO uint32_t ODR;         /* 0x14 Port output data register */
    __IO uint32_t BSRR;        /* 0x18 Port bit set/reset register */
    __IO uint32_t LCKR;        /* 0x1C Port configuration lock register */
    __IO uint32_t AFR[2];      /* 0x20-0x24 Alternate function registers */
    __IO uint32_t BRR;         /* 0x28 Port bit reset register */
} GPIO_TypeDef;

typedef struct {
    __IO uint32_t RTSR1;       /* 0x00 Rising trigger selection 1 */
    __IO uint32_t FTSR1;       /* 0x04 Falling trigger selection 1 */
    __IO uint32_t SWIER1;      /* 0x08 Software interrupt event 1 */
    __IO uint32_t FPR1;        /* 0x0C Rising edge pending 1 (RPR1) */
    __IO uint32_t FPR1_FALL;   /* 0x10 Falling edge pending 1 (FPR1) */
    uint32_t      RESERVED0[19];
    __IO uint32_t EXTICR[4];   /* 0x60-0x6C External interrupt selection */
    uint32_t      RESERVED1[4];
    __IO uint32_t IMR1;        /* 0x80 CPU wakeup with interrupt mask 1 */
    __IO uint32_t EMR1;        /* 0x84 CPU wakeup with event mask 1 */
} EXTI_TypeDef;

typedef struct {
    __IO uint32_t ISR;         /* 0x00 Interrupt and status register */
    __IO uint32_t IER;         /* 0x04 Interrupt enable register */
    __IO uint32_t CR;          /* 0x08 Control register */
    __IO uint32_t CFGR1;       /* 0x0C Configuration register 1 */
    __IO uint32_t CFGR2;       /* 0x10 Configuration register 2 */
    __IO uint32_t SMPR;        /* 0x14 Sampling time register */
    uint32_t      RESERVED1;   /* 0x18 */
    uint32_t      RESERVED2;   /* 0x1C */
    __IO uint32_t AWD1TR;      /* 0x20 Watchdog threshold 1 */
    __IO uint32_t AWD2TR;      /* 0x24 Watchdog threshold 2 */
    __IO uint32_t CHSELR;      /* 0x28 Channel selection register */
    __IO uint32_t AWD3TR;      /* 0x2C Watchdog threshold 3 */
    uint32_t      RESERVED3[4];
    __IO uint32_t DR;          /* 0x40 Data register */
} ADC_TypeDef;

typedef struct {
    __IO uint32_t CR1;         /* 0x00 Control register 1 */
    __IO uint32_t CR2;         /* 0x04 Control register 2 */
    __IO uint32_t OAR1;        /* 0x08 Own address 1 */
    __IO uint32_t OAR2;        /* 0x0C Own address 2 */
    __IO uint32_t TIMINGR;     /* 0x10 Timing register */
    __IO uint32_t TIMEOUTR;    /* 0x14 Timeout register */
    __IO uint32_t ISR;         /* 0x18 Interrupt and status register */
    __IO uint32_t ICR;         /* 0x1C Interrupt clear register */
    __IO uint32_t PECR;        /* 0x20 PEC register */
    __IO uint32_t RXDR;        /* 0x24 Receive data register */
    __IO uint32_t TXDR;        /* 0x28 Transmit data register */
} I2C_TypeDef;

typedef struct {
    __IO uint32_t CR1;         /* 0x00 Control register 1 */
    uint32_t      RESERVED0;   /* 0x04 */
    uint32_t      RESERVED1;   /* 0x08 */
    __IO uint32_t DIER;        /* 0x0C DMA/interrupt enable register */
    __IO uint32_t SR;          /* 0x10 Status register */
    __IO uint32_t EGR;         /* 0x14 Event generation register */
    __IO uint32_t CCMR1;       /* 0x18 Capture/compare mode 1 */
    uint32_t      RESERVED2;   /* 0x1C */
    __IO uint32_t CCER;        /* 0x20 Capture/compare enable */
    __IO uint32_t CNT;         /* 0x24 Counter */
    __IO uint32_t PSC;         /* 0x28 Prescaler */
    __IO uint32_t ARR;         /* 0x2C Auto-reload register */
    uint32_t      RESERVED3;   /* 0x30 */
    __IO uint32_t CCR1;        /* 0x34 Capture/compare register 1 */
} TIM_TypeDef;

typedef struct {
    __IO uint32_t CR1;         /* 0x00 Power control register 1 */
    __IO uint32_t CR2;         /* 0x04 Power control register 2 */
    __IO uint32_t CR3;         /* 0x08 Power control register 3 */
    __IO uint32_t CR4;         /* 0x0C Power control register 4 */
    __IO uint32_t SR1;         /* 0x10 Power status register 1 */
    __IO uint32_t SR2;         /* 0x14 Power status register 2 */
    __IO uint32_t SCR;         /* 0x18 Power status clear register */
} PWR_TypeDef;

typedef struct {
    __IO uint32_t CTRL;        /* 0x00 SysTick Control and Status */
    __IO uint32_t LOAD;        /* 0x04 SysTick Reload Value */
    __IO uint32_t VAL;         /* 0x08 SysTick Current Value */
    __I  uint32_t CALIB;       /* 0x0C SysTick Calibration */
} SysTick_TypeDef;

typedef struct {
    __I  uint32_t CPUID;       /* 0x00 */
    __IO uint32_t ICSR;        /* 0x04 */
    __IO uint32_t VTOR;        /* 0x08 */
    __IO uint32_t AIRCR;       /* 0x0C */
    __IO uint32_t SCR;         /* 0x10 System Control Register */
} SCB_TypeDef;

/* ========================================================================== */
/* 2. 物理基地址映射与主机单元测试兼容层                                        */
/* ========================================================================== */
#ifndef HOST_UNIT_TEST

#define RCC_BASE            (0x40021000UL)
#define EXTI_BASE           (0x40021800UL)
#define GPIOA_BASE          (0x50000000UL)
#define GPIOB_BASE          (0x50000400UL)
#define ADC1_BASE           (0x40012400UL)
#define TIM14_BASE          (0x40002000UL)
#define I2C1_BASE           (0x40005400UL)
#define PWR_BASE            (0x40007000UL)
#define SYSTICK_BASE        (0xE000E010UL)
#define SCB_BASE            (0xE000ED00UL)
#define NVIC_ISER_REG       (*((__IO uint32_t *)0xE000E100UL))
#define NVIC_ICER_REG       (*((__IO uint32_t *)0xE000E180UL))

#define RCC                 ((RCC_TypeDef *)RCC_BASE)
#define EXTI                ((EXTI_TypeDef *)EXTI_BASE)
#define GPIOA               ((GPIO_TypeDef *)GPIOA_BASE)
#define GPIOB               ((GPIO_TypeDef *)GPIOB_BASE)
#define ADC1                ((ADC_TypeDef *)ADC1_BASE)
#define TIM14               ((TIM_TypeDef *)TIM14_BASE)
#define I2C1                ((I2C_TypeDef *)I2C1_BASE)
#define PWR                 ((PWR_TypeDef *)PWR_BASE)
#define SysTick             ((SysTick_TypeDef *)SYSTICK_BASE)
#define SCB                 ((SCB_TypeDef *)SCB_BASE)

#define __WFI()             __asm volatile ("wfi")
#define __NOP()             __asm volatile ("nop")
#define __CPSIE_I()         __asm volatile ("cpsie i")

#else /* HOST_UNIT_TEST */

extern RCC_TypeDef     g_mock_rcc;
extern EXTI_TypeDef    g_mock_exti;
extern GPIO_TypeDef    g_mock_gpioa;
extern GPIO_TypeDef    g_mock_gpiob;
extern ADC_TypeDef     g_mock_adc1;
extern TIM_TypeDef     g_mock_tim14;
extern I2C_TypeDef     g_mock_i2c1;
extern PWR_TypeDef     g_mock_pwr;
extern SysTick_TypeDef g_mock_systick;
extern SCB_TypeDef     g_mock_scb;
extern uint32_t        g_mock_nvic_iser;
extern uint32_t        g_mock_nvic_icer;

#define RCC                 (&g_mock_rcc)
#define EXTI                (&g_mock_exti)
#define GPIOA               (&g_mock_gpioa)
#define GPIOB               (&g_mock_gpiob)
#define ADC1                (&g_mock_adc1)
#define TIM14               (&g_mock_tim14)
#define I2C1                (&g_mock_i2c1)
#define PWR                 (&g_mock_pwr)
#define SysTick             (&g_mock_systick)
#define SCB                 (&g_mock_scb)
#define NVIC_ISER_REG       (g_mock_nvic_iser)
#define NVIC_ICER_REG       (g_mock_nvic_icer)

#define __WFI()             do { } while (0)
#define __NOP()             do { } while (0)
#define __CPSIE_I()         do { } while (0)

#endif /* HOST_UNIT_TEST */

/* 常用寄存器位宏定义 */
#define RCC_IOPENR_GPIOAEN  (1UL << 0U)
#define RCC_IOPENR_GPIOBEN  (1UL << 1U)
#define RCC_APBENR1_I2C1EN  (1UL << 21U)
#define RCC_APBENR1_PWREN   (1UL << 28U)
#define RCC_APBENR2_TIM14EN (1UL << 15U)
#define RCC_APBENR2_ADCEN   (1UL << 20U)

/* STM32G030 IRQn 编号 */
#define EXTI0_1_IRQn        (5U)
#define EXTI4_15_IRQn       (7U)
#define TIM14_IRQn          (19U)

#ifdef __cplusplus
}
#endif

#endif /* __STM32G030XX_MINIMAL_H__ */
