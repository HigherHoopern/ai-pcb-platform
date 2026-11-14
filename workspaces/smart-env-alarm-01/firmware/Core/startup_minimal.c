/**
 * @file    startup_minimal.c
 * @brief   STM32G030F6P6 (Cortex-M0+) 完整中断向量表与 C 运行时零初始化例程
 * @project Smart-Env-Alarm-01
 */
#include <stdint.h>

extern uint32_t _estack;
extern uint32_t _sidata;
extern uint32_t _sdata;
extern uint32_t _edata;
extern uint32_t _sbss;
extern uint32_t _ebss;

extern int main(void);

void Reset_Handler(void);
void Default_Handler(void);

void NMI_Handler(void)          __attribute__((weak, alias("Default_Handler")));
void HardFault_Handler(void)    __attribute__((weak, alias("Default_Handler")));
void SVC_Handler(void)          __attribute__((weak, alias("Default_Handler")));
void PendSV_Handler(void)       __attribute__((weak, alias("Default_Handler")));
void SysTick_Handler(void)      __attribute__((weak, alias("Default_Handler")));
void EXTI0_1_IRQHandler(void)   __attribute__((weak, alias("Default_Handler")));
void EXTI2_3_IRQHandler(void)   __attribute__((weak, alias("Default_Handler")));
void EXTI4_15_IRQHandler(void)  __attribute__((weak, alias("Default_Handler")));
void ADC1_IRQHandler(void)      __attribute__((weak, alias("Default_Handler")));
void TIM14_IRQHandler(void)     __attribute__((weak, alias("Default_Handler")));
void I2C1_IRQHandler(void)      __attribute__((weak, alias("Default_Handler")));

__attribute__((section(".isr_vector"), used))
void (* const g_pfnVectors[])(void) = {
    (void (*)(void))(&_estack),     /* -16: Initial Stack Pointer */
    Reset_Handler,                  /* -15: Reset Handler */
    NMI_Handler,                    /* -14: NMI Handler */
    HardFault_Handler,              /* -13: Hard Fault Handler */
    0, 0, 0, 0, 0, 0, 0,            /* -12..-6: Reserved */
    SVC_Handler,                    /* -5:  SVCall Handler */
    0, 0,                           /* -4..-3: Reserved */
    PendSV_Handler,                 /* -2:  PendSV Handler */
    SysTick_Handler,                /* -1:  SysTick Handler */
    /* STM32G030 External Interrupts (IRQ 0..29) */
    Default_Handler,                /* 0:  WWDG */
    0,                              /* 1:  Reserved */
    Default_Handler,                /* 2:  RTC_TAMP */
    Default_Handler,                /* 3:  FLASH */
    Default_Handler,                /* 4:  RCC */
    EXTI0_1_IRQHandler,             /* 5:  EXTI Line 0 & 1 (PA1 MQ2_DO) */
    EXTI2_3_IRQHandler,             /* 6:  EXTI Line 2 & 3 */
    EXTI4_15_IRQHandler,            /* 7:  EXTI Line 4..15 (PA5 KEY1, PA6 KEY2) */
    0,                              /* 8:  Reserved */
    Default_Handler,                /* 9:  DMA1_Channel1 */
    Default_Handler,                /* 10: DMA1_Channel2_3 */
    Default_Handler,                /* 11: DMA1_Ch4_5_DMAMUX1_OVR */
    ADC1_IRQHandler,                /* 12: ADC1 */
    Default_Handler,                /* 13: TIM1_BRK_UP_TRG_COM */
    Default_Handler,                /* 14: TIM1_CC */
    0,                              /* 15: Reserved */
    Default_Handler,                /* 16: TIM3 */
    0,                              /* 17: Reserved */
    0,                              /* 18: Reserved */
    TIM14_IRQHandler,               /* 19: TIM14 (2.7kHz Buzzer PWM Carrier) */
    0,                              /* 20: Reserved */
    Default_Handler,                /* 21: TIM16 */
    Default_Handler,                /* 22: TIM17 */
    I2C1_IRQHandler,                /* 23: I2C1 */
    Default_Handler,                /* 24: I2C2 */
    Default_Handler,                /* 25: SPI1 */
    Default_Handler,                /* 26: SPI2 */
    Default_Handler,                /* 27: USART1 */
    Default_Handler                 /* 28: USART2 */
};

void Reset_Handler(void)
{
    uint32_t *src = &_sidata;
    uint32_t *dst = &_sdata;
    while (dst < &_edata) {
        *dst++ = *src++;
    }
    dst = &_sbss;
    while (dst < &_ebss) {
        *dst++ = 0UL;
    }
    (void)main();
    while (1) { }
}

void Default_Handler(void)
{
    while (1) { }
}

/* GCC -ffreestanding -nostdlib 必需的最小内存原语 */
void *memset(void *dst, int c, unsigned int n)
{
    uint8_t *p = (uint8_t *)dst;
    while (n-- > 0U) {
        *p++ = (uint8_t)c;
    }
    return dst;
}

void *memcpy(void *dst, const void *src, unsigned int n)
{
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    while (n-- > 0U) {
        *d++ = *s++;
    }
    return dst;
}

