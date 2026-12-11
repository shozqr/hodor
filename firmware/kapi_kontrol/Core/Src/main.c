/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file    main.c
  * @brief   Hodor - NUCLEO-G491RE röle denetleyicisi
  *
  * Bilgisayardaki Python (FastAPI) uygulaması yüz + el hareketi doğrulamasını
  * yapar ve ST-LINK sanal COM portu (LPUART1, PA2/PA3, 115200 8N1) üzerinden
  * bu karta satır tabanlı ASCII komutlar gönderir.
  *
  * Bağlantılar:
  *   PA8  (Arduino D7) -> Röle modülü IN   (kapı kilidi / elektrikli kilit)
  *   PA5  (LD2)        -> Durum LED'i (kapı açıkken yanar, DENY'de hızlı yanıp söner)
  *   PC13 (B1, mavi)   -> İçeriden çıkış butonu (kapıyı açar, PC'ye EVT BUTTON yollar)
  *
  * Protokol (her satır '\n' ile biter, büyük/küçük harf duyarsız):
  *   PC -> MCU                 MCU -> PC
  *   PING                      PONG KAPI-G491RE v1.0
  *   OPEN [ms]                 OK OPEN <ms>       (röle <ms> boyunca çeker)
  *   CLOSE                     OK CLOSE
  *   DENY                      OK DENY            (LED 3 kez hızlı yanıp söner, uyarı sesi)
  *   BEEP [Hz] [ms]            OK BEEP <Hz> <ms>  (buzzer testi; varsayılan 2000 Hz 200 ms)
  *   STATUS                    STATUS DOOR=<0|1> REMAIN=<ms> UPTIME=<s>
  *   (bilinmeyen)              ERR UNKNOWN <komut>
  *   Kendiliğinden gönderilen olaylar:
  *     EVT BOOT v1.1 | EVT BUTTON | EVT DOOR OPEN | EVT DOOR CLOSED
  *   Buzzer PB10 (D6, TIM2_CH3). BUZZER_ACTIVE 0 (pasif buzzer, varsayılan): PWM ile nota;
  *   kapı açılınca yükselen Do-Mi-Sol-Do, DENY'de alçalan üç ton, açılışta çift bip.
  *   BUZZER_ACTIVE 1 (aktif buzzer): pin sabit HIGH ile öter; kapı açılınca "bi-biiip",
  *   DENY'de LED ile eş zamanlı 3 kısa bip, açılışta kısa bip.
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */
typedef struct { uint16_t hz; uint16_t ms; } note_t;   /* hz = 0: sus */
/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */
#define FW_VERSION          "1.1"
/* Kullanılan röle modülü LOW ile tetikleniyor (IN = LOW → röle çeker, yeşil LED yanar).
 * HIGH-tetikli modülde 1 yapın ve .ioc'ta PA8 başlangıç seviyesini (PinState) RESET'e çekin. */
#define RELAY_ACTIVE_HIGH   0
#define OPEN_MS_DEFAULT     3000U   /* Buton / parametresiz OPEN için açık kalma süresi */
#define OPEN_MS_MIN         100U
#define OPEN_MS_MAX         30000U
#define BUTTON_DEBOUNCE_MS  30U
#define RX_LINE_MAX         64U
#define HEARTBEAT_PERIOD_MS 2000U   /* Kapı kapalıyken LD2 kısa yanıp söner: "çalışıyorum" */
#define HEARTBEAT_ON_MS     60U
#define DENY_BLINK_MS       100U
/* Buzzer: BUZZER_ENABLE 0 yapılırsa hiç ses çıkmaz (komutlar yine OK döner).
 * BUZZER_ACTIVE 1: aktif buzzer (içinde osilatör var, 3V3 verince tek tonda öter; frekans seçilemez).
 * BUZZER_ACTIVE 0: pasif buzzer (kare dalga ister; PWM frekansı notayı belirler). */
#define BUZZER_ENABLE       1
#define BUZZER_ACTIVE       0   /* slot makinesi projesindeki 2 bacaklı pasif buzzer */
#define BUZZER_TICK_HZ      1000000UL  /* TIM2 sayaç saati: 170 MHz / (169 + 1) */
#define BEEP_HZ_MIN         50U
#define BEEP_HZ_MAX         10000U
#define BEEP_MS_MAX         5000U
/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */
#define ARRAY_LEN(a)  ((uint8_t)(sizeof(a) / sizeof((a)[0])))
/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/
UART_HandleTypeDef hlpuart1;

TIM_HandleTypeDef htim2;

/* USER CODE BEGIN PV */
/* --- UART alım (kesme) --- */
static uint8_t           rx_byte;                 /* HAL'in tek baytlık alım tamponu   */
static char              rx_buf[RX_LINE_MAX];     /* ISR'nin doldurduğu satır tamponu  */
static volatile uint8_t  rx_len;
static char              cmd_line[RX_LINE_MAX];   /* Ana döngüye teslim edilen satır  */
static volatile uint8_t  cmd_ready;

/* --- Kapı / röle durumu --- */
static uint8_t  door_is_open;
static uint32_t door_close_at;

/* --- Buton (yazılımsal debounce) --- */
static uint8_t  btn_stable;
static uint8_t  btn_last_raw;
static uint32_t btn_changed_at;

/* --- LED --- */
static uint8_t  deny_blinks_left;   /* Kalan LED geçiş sayısı (3 yanıp sönme = 6 geçiş) */
static uint32_t deny_next_toggle;
static uint8_t  deny_led_state;

/* --- Buzzer melodileri (Hz, ms); hz = 0 sus --- */
#if BUZZER_ACTIVE
/* Aktif buzzer'da ton seçilemez (hz != 0 yalnızca "öt" demek); sesler ritimle ayırt edilir. */
static const note_t MEL_OPEN[] = { {1, 80}, {0, 60}, {1, 250} };                         /* bi-biiip     */
static const note_t MEL_DENY[] = { {1, 100}, {0, 100}, {1, 100}, {0, 100}, {1, 100} };   /* 3 kısa (LED ile aynı anda) */
static const note_t MEL_BOOT[] = { {1, 40} };                                           /* kısa bip     */
#else
static const note_t MEL_OPEN[] = { {1047, 90}, {1319, 90}, {1568, 90}, {2093, 220} };  /* Do-Mi-Sol-Do ↑ */
static const note_t MEL_DENY[] = { {988, 120}, {0, 40}, {659, 120}, {0, 40}, {330, 400} }; /* ↓ uyarı */
static const note_t MEL_BOOT[] = { {2093, 60}, {0, 50}, {2637, 80} };
#endif
static note_t        beep_note;           /* BEEP komutunun tek notası */
static const note_t *mel;                 /* Çalan melodi (NULL: sessiz) */
static uint8_t       mel_len, mel_idx;
static uint32_t      mel_next;            /* Sonraki notaya geçiş zamanı */
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
static void MX_GPIO_Init(void);
static void MX_LPUART1_UART_Init(void);
static void MX_TIM2_Init(void);
/* USER CODE BEGIN PFP */
static void uart_send(const char *fmt, ...);
static void relay_write(uint8_t on);
static void door_open_for(uint32_t ms);
static void door_close(void);
static void process_command(char *line);
static void button_poll(uint32_t now);
static void led_update(uint32_t now);
static void buzzer_tone(uint32_t hz);
static void melody_play(const note_t *notes, uint8_t len);
static void melody_update(uint32_t now);
/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */
/* Biçimlendirilmiş satırı "\r\n" ile birlikte gönderir (bloklayan, kısa). */
static void uart_send(const char *fmt, ...)
{
  char buf[96];
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf, sizeof(buf) - 2U, fmt, ap);
  va_end(ap);
  if (n < 0) return;
  if (n > (int)sizeof(buf) - 3) n = (int)sizeof(buf) - 3;
  buf[n++] = '\r';
  buf[n++] = '\n';
  HAL_UART_Transmit(&hlpuart1, (uint8_t *)buf, (uint16_t)n, 50U);
}

static void relay_write(uint8_t on)
{
#if RELAY_ACTIVE_HIGH
  HAL_GPIO_WritePin(RELAY_GPIO_Port, RELAY_Pin, on ? GPIO_PIN_SET : GPIO_PIN_RESET);
#else
  HAL_GPIO_WritePin(RELAY_GPIO_Port, RELAY_Pin, on ? GPIO_PIN_RESET : GPIO_PIN_SET);
#endif
}

static void door_open_for(uint32_t ms)
{
  if (ms < OPEN_MS_MIN) ms = OPEN_MS_MIN;
  if (ms > OPEN_MS_MAX) ms = OPEN_MS_MAX;
  relay_write(1);
  door_close_at = HAL_GetTick() + ms;   /* Açıkken yeni OPEN gelirse süre uzar */
  if (!door_is_open)
  {
    door_is_open = 1;
    uart_send("EVT DOOR OPEN");
    melody_play(MEL_OPEN, ARRAY_LEN(MEL_OPEN));
  }
}

static void door_close(void)
{
  relay_write(0);
  if (door_is_open)
  {
    door_is_open = 0;
    uart_send("EVT DOOR CLOSED");
  }
}

/* Ana döngüde çağrılır; ISR içinde değil. */
static void process_command(char *line)
{
  /* Büyük harfe çevir, baştaki boşlukları atla */
  for (char *p = line; *p; ++p) *p = (char)toupper((unsigned char)*p);
  while (*line == ' ') ++line;

  char *arg = strchr(line, ' ');
  if (arg) { *arg++ = '\0'; while (*arg == ' ') ++arg; }

  if (strcmp(line, "PING") == 0)
  {
    uart_send("PONG KAPI-G491RE v" FW_VERSION);
  }
  else if (strcmp(line, "OPEN") == 0)
  {
    uint32_t ms = (arg && *arg) ? (uint32_t)strtoul(arg, NULL, 10) : OPEN_MS_DEFAULT;
    if (ms < OPEN_MS_MIN) ms = OPEN_MS_MIN;
    if (ms > OPEN_MS_MAX) ms = OPEN_MS_MAX;
    uart_send("OK OPEN %lu", (unsigned long)ms);
    door_open_for(ms);
  }
  else if (strcmp(line, "CLOSE") == 0)
  {
    uart_send("OK CLOSE");
    door_close();
  }
  else if (strcmp(line, "DENY") == 0)
  {
    uart_send("OK DENY");
    deny_blinks_left = 6U;
    deny_next_toggle = HAL_GetTick();
    deny_led_state = 0U;
    melody_play(MEL_DENY, ARRAY_LEN(MEL_DENY));
  }
  else if (strcmp(line, "BEEP") == 0)
  {
    char *rest = arg;
    uint32_t hz = 2000U, ms = 200U;
    if (rest && *rest) hz = (uint32_t)strtoul(rest, &rest, 10);
    if (rest && *rest) ms = (uint32_t)strtoul(rest, NULL, 10);
    if (hz < BEEP_HZ_MIN) hz = BEEP_HZ_MIN;
    if (hz > BEEP_HZ_MAX) hz = BEEP_HZ_MAX;
    if (ms < 10U) ms = 10U;
    if (ms > BEEP_MS_MAX) ms = BEEP_MS_MAX;
    uart_send("OK BEEP %lu %lu", (unsigned long)hz, (unsigned long)ms);
    beep_note.hz = (uint16_t)hz;
    beep_note.ms = (uint16_t)ms;
    melody_play(&beep_note, 1U);
  }
  else if (strcmp(line, "STATUS") == 0)
  {
    uint32_t now = HAL_GetTick();
    uint32_t remain = door_is_open ? (door_close_at - now) : 0U;
    uart_send("STATUS DOOR=%u REMAIN=%lu UPTIME=%lu",
              (unsigned)door_is_open, (unsigned long)remain, (unsigned long)(now / 1000U));
  }
  else if (*line)
  {
    uart_send("ERR UNKNOWN %s", line);
  }
}

/* B1 (PC13) Nucleo-G4'te basılınca HIGH olur. 30 ms debounce, basma kenarında tetikler. */
static void button_poll(uint32_t now)
{
  uint8_t raw = (HAL_GPIO_ReadPin(B1_GPIO_Port, B1_Pin) == GPIO_PIN_SET) ? 1U : 0U;
  if (raw != btn_last_raw)
  {
    btn_last_raw = raw;
    btn_changed_at = now;
  }
  else if (raw != btn_stable && (now - btn_changed_at) >= BUTTON_DEBOUNCE_MS)
  {
    btn_stable = raw;
    if (btn_stable)
    {
      uart_send("EVT BUTTON");
      door_open_for(OPEN_MS_DEFAULT);
    }
  }
}

/* LED önceliği: DENY yanıp sönmesi > kapı açık (sürekli yanar) > kalp atışı */
static void led_update(uint32_t now)
{
  GPIO_PinState s;
  if (deny_blinks_left)
  {
    if ((int32_t)(now - deny_next_toggle) >= 0)
    {
      deny_led_state ^= 1U;
      deny_blinks_left--;
      deny_next_toggle = now + DENY_BLINK_MS;
    }
    s = deny_led_state ? GPIO_PIN_SET : GPIO_PIN_RESET;
  }
  else if (door_is_open)
  {
    s = GPIO_PIN_SET;
  }
  else
  {
    s = ((now % HEARTBEAT_PERIOD_MS) < HEARTBEAT_ON_MS) ? GPIO_PIN_SET : GPIO_PIN_RESET;
  }
  HAL_GPIO_WritePin(LD2_GPIO_Port, LD2_Pin, s);
}

/* hz = 0: sessiz (çıkış LOW).
 * Aktif buzzer: çıkış sabit HIGH (PWM1 modunda CCR > ARR iken çıkış hiç düşmez).
 * Pasif buzzer: hz frekansında %50 doluluklu kare dalga. */
static void buzzer_tone(uint32_t hz)
{
#if BUZZER_ACTIVE
  __HAL_TIM_SET_COMPARE(&htim2, TIM_CHANNEL_3, hz ? 0xFFFFFFFFU : 0U);
  htim2.Instance->EGR = TIM_EGR_UG;   /* Hemen geçerli olsun */
  return;
#endif
  if (hz == 0U)
  {
    __HAL_TIM_SET_COMPARE(&htim2, TIM_CHANNEL_3, 0U);
    return;
  }
  uint32_t arr = BUZZER_TICK_HZ / hz - 1U;
  __HAL_TIM_SET_AUTORELOAD(&htim2, arr);
  __HAL_TIM_SET_COMPARE(&htim2, TIM_CHANNEL_3, (arr + 1U) / 2U);
  htim2.Instance->EGR = TIM_EGR_UG;   /* Yeni periyot hemen geçerli olsun */
}

/* Melodiyi başlatır; çalan varsa keser. Notalar ana döngüde (bloklamadan) ilerler. */
static void melody_play(const note_t *notes, uint8_t len)
{
#if BUZZER_ENABLE
  mel = notes;
  mel_len = len;
  mel_idx = 0U;
  buzzer_tone(notes[0].hz);
  mel_next = HAL_GetTick() + notes[0].ms;
#else
  (void)notes;
  (void)len;
#endif
}

static void melody_update(uint32_t now)
{
  if (mel == NULL || (int32_t)(now - mel_next) < 0) return;
  if (++mel_idx >= mel_len)
  {
    mel = NULL;
    buzzer_tone(0U);
    return;
  }
  buzzer_tone(mel[mel_idx].hz);
  mel_next = now + mel[mel_idx].ms;
}
/* USER CODE END 0 */

/**
  * @brief  The application entry point.
  * @retval int
  */
int main(void)
{

  /* USER CODE BEGIN 1 */

  /* USER CODE END 1 */

  /* MCU Configuration--------------------------------------------------------*/

  /* Reset of all peripherals, Initializes the Flash interface and the Systick. */
  HAL_Init();

  /* USER CODE BEGIN Init */

  /* USER CODE END Init */

  /* Configure the system clock */
  SystemClock_Config();

  /* USER CODE BEGIN SysInit */

  /* USER CODE END SysInit */

  /* Initialize all configured peripherals */
  MX_GPIO_Init();
  MX_LPUART1_UART_Init();
  MX_TIM2_Init();
  /* USER CODE BEGIN 2 */
  relay_write(0);                                   /* Röle güvenli konumda başlasın */
  btn_last_raw = btn_stable = (HAL_GPIO_ReadPin(B1_GPIO_Port, B1_Pin) == GPIO_PIN_SET) ? 1U : 0U;
  HAL_UART_Receive_IT(&hlpuart1, &rx_byte, 1);      /* Kesme ile bayt bayt alım */
  HAL_TIM_PWM_Start(&htim2, TIM_CHANNEL_3);         /* Buzzer PWM (CCR=0 iken sessiz) */
  uart_send("EVT BOOT v" FW_VERSION);
  melody_play(MEL_BOOT, ARRAY_LEN(MEL_BOOT));
  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  while (1)
  {
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
    uint32_t now = HAL_GetTick();

    if (cmd_ready)
    {
      process_command(cmd_line);
      cmd_ready = 0;
    }

    if (door_is_open && (int32_t)(now - door_close_at) >= 0)
    {
      door_close();
    }

    button_poll(now);
    led_update(now);
    melody_update(now);
  }
  /* USER CODE END 3 */
}

/**
  * @brief System Clock Configuration
  * @retval None
  */
void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};

  /** Configure the main internal regulator output voltage
  */
  HAL_PWREx_ControlVoltageScaling(PWR_REGULATOR_VOLTAGE_SCALE1_BOOST);

  /** Initializes the RCC Oscillators according to the specified parameters
  * in the RCC_OscInitTypeDef structure.
  */
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSI;
  RCC_OscInitStruct.HSIState = RCC_HSI_ON;
  RCC_OscInitStruct.HSICalibrationValue = RCC_HSICALIBRATION_DEFAULT;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSI;
  RCC_OscInitStruct.PLL.PLLM = RCC_PLLM_DIV4;
  RCC_OscInitStruct.PLL.PLLN = 85;
  RCC_OscInitStruct.PLL.PLLP = RCC_PLLP_DIV2;
  RCC_OscInitStruct.PLL.PLLQ = RCC_PLLQ_DIV2;
  RCC_OscInitStruct.PLL.PLLR = RCC_PLLR_DIV2;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK)
  {
    Error_Handler();
  }

  /** Initializes the CPU, AHB and APB buses clocks
  */
  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK
                              |RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV1;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV1;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_4) != HAL_OK)
  {
    Error_Handler();
  }
}

/**
  * @brief LPUART1 Initialization Function
  * @param None
  * @retval None
  */
static void MX_LPUART1_UART_Init(void)
{

  /* USER CODE BEGIN LPUART1_Init 0 */

  /* USER CODE END LPUART1_Init 0 */

  /* USER CODE BEGIN LPUART1_Init 1 */

  /* USER CODE END LPUART1_Init 1 */
  hlpuart1.Instance = LPUART1;
  hlpuart1.Init.BaudRate = 115200;
  hlpuart1.Init.WordLength = UART_WORDLENGTH_8B;
  hlpuart1.Init.StopBits = UART_STOPBITS_1;
  hlpuart1.Init.Parity = UART_PARITY_NONE;
  hlpuart1.Init.Mode = UART_MODE_TX_RX;
  hlpuart1.Init.HwFlowCtl = UART_HWCONTROL_NONE;
  hlpuart1.Init.OneBitSampling = UART_ONE_BIT_SAMPLE_DISABLE;
  hlpuart1.Init.ClockPrescaler = UART_PRESCALER_DIV1;
  hlpuart1.AdvancedInit.AdvFeatureInit = UART_ADVFEATURE_NO_INIT;
  if (HAL_UART_Init(&hlpuart1) != HAL_OK)
  {
    Error_Handler();
  }
  if (HAL_UARTEx_SetTxFifoThreshold(&hlpuart1, UART_TXFIFO_THRESHOLD_1_8) != HAL_OK)
  {
    Error_Handler();
  }
  if (HAL_UARTEx_SetRxFifoThreshold(&hlpuart1, UART_RXFIFO_THRESHOLD_1_8) != HAL_OK)
  {
    Error_Handler();
  }
  if (HAL_UARTEx_DisableFifoMode(&hlpuart1) != HAL_OK)
  {
    Error_Handler();
  }
  /* USER CODE BEGIN LPUART1_Init 2 */

  /* USER CODE END LPUART1_Init 2 */

}

/**
  * @brief TIM2 Initialization Function
  * @param None
  * @retval None
  */
static void MX_TIM2_Init(void)
{

  /* USER CODE BEGIN TIM2_Init 0 */

  /* USER CODE END TIM2_Init 0 */

  TIM_ClockConfigTypeDef sClockSourceConfig = {0};
  TIM_MasterConfigTypeDef sMasterConfig = {0};
  TIM_OC_InitTypeDef sConfigOC = {0};

  /* USER CODE BEGIN TIM2_Init 1 */

  /* USER CODE END TIM2_Init 1 */
  htim2.Instance = TIM2;
  htim2.Init.Prescaler = 169;
  htim2.Init.CounterMode = TIM_COUNTERMODE_UP;
  htim2.Init.Period = 499;
  htim2.Init.ClockDivision = TIM_CLOCKDIVISION_DIV1;
  htim2.Init.AutoReloadPreload = TIM_AUTORELOAD_PRELOAD_ENABLE;
  if (HAL_TIM_Base_Init(&htim2) != HAL_OK)
  {
    Error_Handler();
  }
  sClockSourceConfig.ClockSource = TIM_CLOCKSOURCE_INTERNAL;
  if (HAL_TIM_ConfigClockSource(&htim2, &sClockSourceConfig) != HAL_OK)
  {
    Error_Handler();
  }
  if (HAL_TIM_PWM_Init(&htim2) != HAL_OK)
  {
    Error_Handler();
  }
  sMasterConfig.MasterOutputTrigger = TIM_TRGO_RESET;
  sMasterConfig.MasterSlaveMode = TIM_MASTERSLAVEMODE_DISABLE;
  if (HAL_TIMEx_MasterConfigSynchronization(&htim2, &sMasterConfig) != HAL_OK)
  {
    Error_Handler();
  }
  sConfigOC.OCMode = TIM_OCMODE_PWM1;
  sConfigOC.Pulse = 0;
  sConfigOC.OCPolarity = TIM_OCPOLARITY_HIGH;
  sConfigOC.OCFastMode = TIM_OCFAST_DISABLE;
  if (HAL_TIM_PWM_ConfigChannel(&htim2, &sConfigOC, TIM_CHANNEL_3) != HAL_OK)
  {
    Error_Handler();
  }
  /* USER CODE BEGIN TIM2_Init 2 */

  /* USER CODE END TIM2_Init 2 */
  HAL_TIM_MspPostInit(&htim2);

}

/**
  * @brief GPIO Initialization Function
  * @param None
  * @retval None
  */
static void MX_GPIO_Init(void)
{
  GPIO_InitTypeDef GPIO_InitStruct = {0};
  /* USER CODE BEGIN MX_GPIO_Init_1 */

  /* USER CODE END MX_GPIO_Init_1 */

  /* GPIO Ports Clock Enable */
  __HAL_RCC_GPIOC_CLK_ENABLE();
  __HAL_RCC_GPIOA_CLK_ENABLE();
  __HAL_RCC_GPIOB_CLK_ENABLE();

  /*Configure GPIO pin Output Level */
  HAL_GPIO_WritePin(LD2_GPIO_Port, LD2_Pin, GPIO_PIN_RESET);

  /*Configure GPIO pin Output Level */
  HAL_GPIO_WritePin(RELAY_GPIO_Port, RELAY_Pin, GPIO_PIN_SET);

  /*Configure GPIO pin : B1_Pin */
  GPIO_InitStruct.Pin = B1_Pin;
  GPIO_InitStruct.Mode = GPIO_MODE_INPUT;
  GPIO_InitStruct.Pull = GPIO_PULLDOWN;
  HAL_GPIO_Init(B1_GPIO_Port, &GPIO_InitStruct);

  /*Configure GPIO pins : LD2_Pin RELAY_Pin */
  GPIO_InitStruct.Pin = LD2_Pin|RELAY_Pin;
  GPIO_InitStruct.Mode = GPIO_MODE_OUTPUT_PP;
  GPIO_InitStruct.Pull = GPIO_NOPULL;
  GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /* USER CODE BEGIN MX_GPIO_Init_2 */

  /* USER CODE END MX_GPIO_Init_2 */
}

/* USER CODE BEGIN 4 */
/* LPUART1 bayt alındı kesmesi: satır sonu gelene kadar biriktir. */
void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
  if (huart->Instance == LPUART1)
  {
    char c = (char)rx_byte;
    if (c == '\n' || c == '\r')
    {
      if (rx_len > 0U && !cmd_ready)
      {
        memcpy(cmd_line, rx_buf, rx_len);
        cmd_line[rx_len] = '\0';
        cmd_ready = 1;
      }
      rx_len = 0;
    }
    else if (rx_len < RX_LINE_MAX - 1U)
    {
      rx_buf[rx_len++] = c;
    }
    else
    {
      rx_len = 0;   /* Taşma: satırı at */
    }
    HAL_UART_Receive_IT(&hlpuart1, &rx_byte, 1);
  }
}

/* Taşma (ORE) vb. hatalarda alımı yeniden başlat. */
void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart)
{
  if (huart->Instance == LPUART1)
  {
    rx_len = 0;
    HAL_UART_Receive_IT(&hlpuart1, &rx_byte, 1);
  }
}
/* USER CODE END 4 */

/**
  * @brief  This function is executed in case of error occurrence.
  * @retval None
  */
void Error_Handler(void)
{
  /* USER CODE BEGIN Error_Handler_Debug */
  /* User can add his own implementation to report the HAL error return state */
  __disable_irq();
  while (1)
  {
  }
  /* USER CODE END Error_Handler_Debug */
}
#ifdef USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* USER CODE BEGIN 6 */
  /* User can add his own implementation to report the file name and line number,
     ex: printf("Wrong parameters value: file %s on line %d\r\n", file, line) */
  /* USER CODE END 6 */
}
#endif /* USE_FULL_ASSERT */
