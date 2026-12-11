# Firmware — NUCLEO-G491RE röle + buzzer denetleyicisi

STM32CubeMX 6.18 ile üretilmiş, Keil MDK-ARM (ARM Compiler 6.24) ile derlenen HAL projesi.
Uygulama kodunun tamamı `kapi_kontrol/Core/Src/main.c` dosyasındaki `USER CODE` bloklarındadır;
CubeMX ile proje yeniden üretilse bile korunur.

## CubeMX yapılandırması (`kapi_kontrol/kapi_kontrol.ioc`)

| Pin | Etiket | Ayar | Görev |
|---|---|---|---|
| PA2 / PA3 | VCP_TX / VCP_RX | LPUART1, 115200 8N1, NVIC kesmesi açık | ST-LINK sanal COM portu (`/dev/ttyACM0`) |
| PA8 (Arduino D7) | RELAY | GPIO çıkış, push-pull, başlangıç seviyesi HIGH | LOW-tetikli röle modülü IN (`RELAY_ACTIVE_HIGH 0`) |
| PB10 (Arduino D6) | BUZZER | TIM2_CH3, PWM Generation CH3 (PSC 169 → 1 MHz sayaç) | Pasif (varsayılan) veya aktif buzzer |
| PA5 | LD2 | GPIO çıkış | Durum LED'i |
| PC13 | B1 | GPIO giriş, pull-down (basınca HIGH) | İçeriden çıkış butonu |
| PA13 / PA14 | — | Serial Wire | Hata ayıklama / programlama |

Saat: HSI 16 MHz → PLL → 170 MHz. NUCLEO-G4 kartlarında ST-LINK sanal COM portu **USART2'ye değil LPUART1'e** bağlıdır.

## Çalışma mantığı

* **Alım:** LPUART1 kesmesiyle bayt bayt alınır (`HAL_UART_Receive_IT`), `\n` gelince satır ana döngüye teslim edilir.
  Taşma/gürültü hatasında `HAL_UART_ErrorCallback` alımı yeniden başlatır.
* **Ana döngü** (bloklamaz): komutu işler, süresi dolan röleyi bırakır (`HAL_GetTick`), butonu 30 ms
  yazılımsal debounce ile okur, LED'i günceller.
* **Röle:** `OPEN <ms>` ile çeker; açıkken yeni `OPEN` gelirse süre uzar. Süre 100–30000 ms arasına sınırlanır.
* **LED (LD2):** ret uyarısı (3 hızlı yanıp sönme) > kapı açık (sürekli) > kalp atışı (2 sn'de bir 60 ms).
* **Buzzer:** sesler `{Hz, ms}` dizileridir (Hz = 0 sus) ve ana döngüde bloklamadan çalınır; `CCR3 = 0` sessizliktir.
  * `BUZZER_ACTIVE 0` (varsayılan, pasif buzzer): kendi başına ses çıkarmaz, kare dalga ister. TIM2 1 MHz sayar; her
    nota için `ARR = 1 000 000 / Hz − 1`, `CCR3 = (ARR + 1) / 2` (%50 doluluk) yazılır. Kapı açılınca Do-Mi-Sol-Do
    (yükselen), `DENY`'de alçalan üç ton, açılışta kısa çift bip.
  * `BUZZER_ACTIVE 1` (aktif buzzer): kendi osilatörü var, frekans seçilemez. PWM1 modunda `CCR3 = 0xFFFFFFFF > ARR`
    yazılınca çıkış sürekli HIGH kalır. Sesler ritimle ayrılır: kapı açılınca "bi-biiip", `DENY`'de LED ile eş zamanlı
    3 × 100 ms, açılışta 40 ms.
  * Çıkış iki modda da TIM2_CH3'tür; buzzer tipini değiştirmek için CubeMX'e dokunmak gerekmez.
    `#define BUZZER_ENABLE 0` ile tamamen susturulur.

Protokol tablosu ana [README](../README.md#seri-protokol)'dedir.

## Derleme ve yükleme

**Keil uVision (GUI):** `kapi_kontrol/MDK-ARM/kapi_kontrol.uvprojx` → **F7** derle → **F8** yükle (ST-LINK).

**Komut satırından (Wine altındaki Keil ile):**

```bash
cd firmware/kapi_kontrol/MDK-ARM
UV4="$HOME/.wine/drive_c/users/$USER/AppData/Local/Keil_v5/UV4/UV4.exe"
WINEDEBUG=-all wine "$UV4" -b kapi_kontrol.uvprojx -j0 -o build.log && cat build.log   # derle
WINEDEBUG=-all wine "$UV4" -f kapi_kontrol.uvprojx -j0 -o flash.log && cat flash.log   # karta yükle
```

**Keil olmadan, hazır hex ile:**

```bash
st-flash --reset --format ihex write firmware/kapi_kontrol.hex
```

(STM32CubeProgrammer ile de `kapi_kontrol.hex` yüklenebilir.)

## Projeyi CubeMX ile yeniden üretmek

`.ioc` dosyasını CubeMX'te açıp **GENERATE CODE** deyin ya da komut satırından:

```bash
printf 'config load %s\nproject generate\nexit\n' "$PWD/kapi_kontrol/kapi_kontrol.ioc" > /tmp/gen.txt
stm32cubemx -q /tmp/gen.txt
```

CubeMX'in ürettiği Keil projesi varsayılan olarak ARM Compiler 5'i seçer; kurulumda yalnızca ARM Compiler 6 varsa
Keil'de *Options for Target → Target → ARM Compiler: V6* seçin (bu depodaki proje zaten V6.24'e ayarlıdır).

## Test

Kart takılıyken (web uygulaması portu kullanmıyorken — `docker compose stop app`):

```bash
python scripts/seri_test.py PING OPEN 2000 STATUS --listen 10
```

Beklenen çıktı:

```
Bağlandı: /dev/ttyACM0 @ 115200
  → PING         ← PONG KAPI-G491RE v1.1
  ⚡ OLAY  ← EVT DOOR OPEN
  → OPEN 2000    ← OK OPEN 2000
  → STATUS       ← STATUS DOOR=1 REMAIN=1998 UPTIME=42
  ⚡ OLAY  ← EVT DOOR CLOSED
  ⚡ OLAY  ← EVT BUTTON          (mavi butona basıldığında)
```
