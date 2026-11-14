/**
 * @file    bsp_hal.h
 * @brief   基于 bsp_pinout.h (SSOT) 的 STM32G030F6P6 寄存器级硬件抽象层接口
 * @project Smart-Env-Alarm-01
 */
#ifndef __BSP_HAL_H__
#define __BSP_HAL_H__

#include <stdint.h>
#include <stdbool.h>
#include "bsp_pinout.h"

#ifdef __cplusplus
extern "C" {
#endif

/* 系统时钟与节拍管理 */
void     BSP_System_Init(void);
uint32_t BSP_GetTickMs(void);
void     BSP_DelayMs(uint32_t delay_ms);
uint8_t  BSP_AuditPinoutTable(void);

/* GPIO 原子读写控制 (基于 SSOT pin_index) */
void     BSP_GPIO_WritePin(uint8_t pin_idx, bool level);
bool     BSP_GPIO_ReadPin(uint8_t pin_idx);
void     BSP_GPIO_TogglePin(uint8_t pin_idx);

/* 外部中断唤醒与锁存事件查询 (PA1 MQ2_DO, PA5 KEY1, PA6 KEY2) */
bool     BSP_EXTI_ConsumeMq2Trigger(void);
bool     BSP_EXTI_ConsumeKeyWakeup(void);

/* 12-bit 硬件 ADC1 采样接口 (PA0 MQ2_AO, 含 2/3 分压还原) */
uint16_t BSP_ADC_ReadPinMillivolts(uint8_t pin_idx);
uint16_t BSP_ADC_ReadMillivolts(uint8_t pin_idx);

/* 2.7kHz 蜂鸣器硬件定时器 (TIM14) PWM 驱动接口 (PA2 BUZZER_PWM) */
void     BSP_PWM_SetDutyPermille(uint8_t pin_idx, uint16_t duty_0_to_1000);
uint16_t BSP_PWM_GetDutyPermille(void);

/* 硬件 I2C1 主机通信接口 (PB8 SCL, PB9 SDA @ 100kHz + 总线死锁自恢复) */
bool     BSP_I2C_WriteBytes(uint8_t dev_addr7, const uint8_t *tx_buf, uint16_t len);
bool     BSP_I2C_ReadBytes(uint8_t dev_addr7, uint8_t *rx_buf, uint16_t len);
bool     BSP_I2C_ReadReg(uint8_t dev_addr7, uint8_t reg_addr, uint8_t *buf, uint16_t len);
void     BSP_I2C_BusRecover(void);

/* 低功耗睡眠与待机管理 (<10uA 核心待机唤醒支持) */
void     BSP_EnterLowPowerSleep(void);
void     BSP_EnterLowPowerStop(void);

#ifdef __cplusplus
}
#endif

#endif /* __BSP_HAL_H__ */
