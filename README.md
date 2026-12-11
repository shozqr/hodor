# 🔐 Hodor — Yüz + El Hareketi ile Kapı Kontrolü

**Hodor**, yüz ve el hareketiyle açılan bir kapı projesidir.

Dizüstü bilgisayarın kamerası kişiyi **yüzünden tanır**, ardından o kişiye özel **el hareketini (gesture)**
bekler. Hareket 7 hazır hareketten listeden seçilir (✌️ ✊ 🖐️ ☝️ 👍 👎 🤟) ya da kameradan kaydedilir. İkisi de doğruysa Python uygulaması **STM32 NUCLEO-G491RE** kartına seri porttan `OPEN` komutu
gönderir; kart **PA8** (D7) pinini LOW'a çekerek LOW-tetikli röleyi çeker, pasif buzzer'dan melodi çalar ve kapı açılır. Tüm kişiler, hareketler ve giriş
kayıtları **MongoDB**'de saklanır; kişi/hareket tanımlama ve ayarlar web arayüzünden yapılır.

```mermaid
flowchart LR
    CAM["📷 USB / dizüstü kamera"] -->|V4L2| APP
    subgraph DOCKER["Docker Compose"]
        APP["FastAPI uygulaması<br/>OpenCV YuNet + SFace (yüz)<br/>MediaPipe GestureRecognizer (el)<br/>karar durum makinesi"]
        DB[("MongoDB<br/>users · gestures<br/>access_logs · settings")]
        APP <--> DB
    end
    WEB["🖥 Web arayüzü<br/>localhost:8000"] <-->|REST + MJPEG| APP
    APP <-->|"USB seri (ST-LINK VCP)<br/>115200 8N1 · ASCII satırlar"| MCU["STM32 NUCLEO-G491RE<br/>LPUART1"]
    MCU -->|"PA8 = LOW (röle çek)"| RELAY["Röle modülü → kilit"]
    MCU -->|"PB10 = PWM (TIM2)"| BUZ["🔔 Pasif buzzer"]
    BTN["B1 mavi buton<br/>(içeriden çıkış)"] --> MCU
```

## Ödev gereksinimleri

| Bileşen | Bu projede |
|---|---|
| **Kamera** | Kameradan canlı görüntü alma (`app/camera.py`), yüz tespiti/tanıma ve el hareketi tanıma (`app/vision/`) |
| **STM32** | NUCLEO-G491RE firmware'i (`firmware/`, Keil + CubeMX). Python ↔ MCU çift yönlü veri alışverişi: PC komut yollar (`OPEN`, `DENY`, `STATUS`…), kart olay yollar (`EVT BUTTON`, `EVT DOOR CLOSED`…). Röle, LED ve PWM ile buzzer kontrolü |
| **NoSQL** | MongoDB: kişiler + yüz vektörleri, hareket örnekleri, erişim kayıtları (fotoğraflı), ayarlar. Aggregation ile istatistik (`app/routers/logs.py`) |
| **Venv** | Docker imajı içinde `/opt/venv`, yerelde `.venv` sanal ortamı |
| **requirements.txt** | Tüm kütüphaneler sürümleriyle sabitlenmiş: [`requirements.txt`](requirements.txt) |

## Donanım ve bağlantı

| Malzeme | Not |
|---|---|
| NUCLEO-G491RE | ST-LINK USB kablosu hem besleme hem seri port (`/dev/ttyACM0`) |
| 1 kanallı 5 V röle modülü | Kullanılan modül LOW-tetikli (kırmızı LED güç, yeşil LED röle çekili) |
| 2 bacaklı pasif buzzer | Frekansa göre farklı nota çalar. Aktif buzzer da olur: `BUZZER_ACTIVE 1` (tek ton) |
| Elektrikli kilit / kapı otomatiği | Rölenin COM–NO kontakları üzerinden, kendi beslemesiyle |
| USB kamera veya dizüstü kamera | 640×480 yeterli |

```
NUCLEO-G491RE                      Röle modülü
  CN9 / D7  (PA8)  ─────────────►  IN
  CN6 / 5V         ─────────────►  VCC
  CN6 / GND        ─────────────►  GND
                                   COM ──┐
                                   NO  ──┴── kilit devresi (ayrı besleme)

NUCLEO-G491RE                          Pasif buzzer (2 bacak)
  CN9 / D6  (PB10) ── 100 Ω (isteğe bağlı) ──►  bacak 1 (varsa "+" işaretli olan)
  CN6 / GND        ──────────────────────────►  bacak 2

  PA5 (LD2 yeşil LED) : kapı açıkken yanar, yanlış harekette 3 kez hızlı yanıp söner,
                        boştayken 2 sn'de bir kısa yanıp söner (kart çalışıyor)
  PC13 (B1 mavi buton): içeriden çıkış butonu → kapıyı açar ve PC'ye "EVT BUTTON" yollar
  PB10 (buzzer)       : kapı açılınca yükselen melodi, retde alçalan uyarı sesi, kart açılınca çift bip
```

> **Pasif buzzer** kendi başına ses çıkarmaz; TIM2 ona istenen frekansta %50 doluluklu kare dalga verir (aktif ve
> pasif buzzer'ların ikisi de 2 bacaklı olabilir). Akımı 20 mA'i geçen (manyetik) buzzer'ları NPN transistörle sürün
> (D6 → 1 kΩ → baz, buzzer 5V ile kollektör arasında, emiter GND; buzzer'a ters paralel 1N4148 diyot).
> **Aktif buzzer** (sabit gerilimde kendi öten tip) kullanılacaksa `main.c` içinde `#define BUZZER_ACTIVE 1` yapın:
> pin sabit HIGH ile öter, sesler ritimle ayrılır ("bi-biiip", 3 kısa bip). Uzun bacak (+) D6'ya bağlanır.
> Sesi denemek için Seri Konsol'daki **🔔 BEEP** düğmesi veya `BEEP 1000 500` komutu kullanılabilir.

> **Röle modülü LOW ile tetikleniyor:** IN = LOW → röle çeker ve yeşil LED yanar. Firmware bu yüzden
> `#define RELAY_ACTIVE_HIGH 0` ile derlenir ve PA8 açılışta HIGH başlar (`.ioc`'ta `PinState=GPIO_PIN_SET`), böylece
> kart açılırken röle kendiliğinden çekmez. HIGH-tetikli bir modül kullanılırsa ikisini birlikte değiştirin
> (`RELAY_ACTIVE_HIGH 1`, PinState `GPIO_PIN_RESET`).
> Kart dizüstünün USB'sinden beslendiği için bilgisayar açılıp kapanırken kart da kapanıp açılır; röle bu sırada
> bırakık kalır. Kesin güvenlik için kilit gerçek kurulumda ayrı bir 5 V adaptörle beslenmelidir.

## Kurulum

### A) Docker ile (önerilen)

```bash
git clone https://github.com/shozqr/hodor.git && cd hodor
cp .env.example .env            # kamera / seri port / eşikler burada (arayüzden de değişir)
docker compose up -d --build    # ilk derleme ~5 dk (kütüphaneler + modeller imaja gömülür)
```

Arayüz: **http://localhost:8000** · API belgeleri: http://localhost:8000/docs · MongoDB: `mongodb://localhost:27017`

Konteyner `/dev`'i görür ama yalnızca kamera (`/dev/video*`), ST-LINK (`/dev/ttyACM*`) ve USB-seri (`/dev/ttyUSB*`)
aygıtlarına izinlidir (`device_cgroup_rules`). Bu sayede kart/kamera sonradan takılsa bile arayüzden seçilebilir.

```bash
docker compose logs -f app      # uygulama günlükleri
docker compose down             # durdur (veriler mongo_data biriminde kalır)
```

### B) Yerel çalıştırma (venv)

MediaPipe henüz Python 3.13+ desteklemediği için **Python 3.12** kullanılır.

```bash
python3.12 -m venv .venv                 # ya da: uv venv --python 3.12 .venv
source .venv/bin/activate
pip install -r requirements.txt
python scripts/download_models.py        # ~48 MB model → models/
docker compose up -d mongo               # sadece veritabanı
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Linux'ta kamera ve seri port için kullanıcı `video` ve `uucp` (Arch) / `dialout` (Debian/Ubuntu) gruplarında olmalıdır.

### Firmware (STM32)

Ayrıntılar: [`firmware/README.md`](firmware/README.md). Kısaca: Keil'de `firmware/kapi_kontrol/MDK-ARM/kapi_kontrol.uvprojx`
projesini açıp **F7** (derle) ve **F8** (karta yükle). Hazır derlenmiş dosya: `firmware/kapi_kontrol.hex`.

Kartı web uygulaması olmadan test etmek için:

```bash
python scripts/seri_test.py PING OPEN 2000 STATUS --listen 10   # 10 sn içinde mavi butona basın
```

## Kullanım

1. **Kişiler** sekmesi → ad yazıp kişiyi ekleyin → **📷 Yüz ekle (5)** → kameraya bakın. Farklı açılar için 2–3 kez
   tekrarlayın. (Fotoğraf yükleyerek de yüz eklenebilir.)
2. Kişinin **Hareket** listesinden bir hareket seçin. "Hazır hareketler" grubundakiler kayıt gerektirmez:

   | ✌️ Zafer işareti | ✊ Yumruk | 🖐️ Açık el | ☝️ İşaret parmağı yukarı | 👍 Başparmak yukarı | 👎 Başparmak aşağı | 🤟 Seni seviyorum |
   |---|---|---|---|---|---|---|

   Listede olmayan bir hareket (ör. 🤘, 🤙) için **Hareketler** sekmesinden ad yazıp **Kaydet** → 3 sn geri sayımdan
   sonra elinizi kameraya gösterip sabit tutun (~2 sn, 20 örnek). Kaydedilen hareket de aynı listeye eklenir.
3. Kameraya bakın → "Merhaba …, hareketinizi yapın" yazısı çıkınca atanmış hareketi ~0.7 sn tutun → kapı açılır.
4. **Kayıtlar** sekmesinde her giriş, red ve tanınmayan yüz fotoğrafıyla listelenir; son 7 günün istatistiği görülür.
5. **Ayarlar**'dan kamera, seri port, eşikler ve süreler değiştirilir; **Seri Konsol**'dan karta elle komut gönderilip
   trafik izlenir.

Görüntüdeki durumlar: `Kameraya bakın` → `Tanınıyor` → `Merhaba X, hareketinizi yapın` → (hareket tutulurken ilerleme
çubuğu) → `Hoş geldin X! Kapı açıldı` → bekleme. Kayıtlı ama **başka bir hareket** yapılırsa `Reddedildi`
(karta `DENY` gider, LED yanıp söner, buzzer uyarı sesi çalar). Kapı açıldıktan sonra tekrar açmak için el indirilip hareket yeniden yapılmalıdır.

### Sınıfta gösterim senaryosu

1. `docker compose up -d` → tarayıcıda arayüz; üst çubukta Kamera / STM32 / MongoDB yeşil.
2. Kendini ekle, yüzünü kaydet, listeden ✌️ Zafer işareti'ni ata.
3. ✊ yap → **Reddedildi** (LED 3 kez yanıp söner, alçalan uyarı sesi). ✌️ yap → **röle çeker**, açılış melodisi
   çalar, LD2 yanar, 3 sn sonra kapanır.
4. Başka biri kameraya baksın → **Tanınmayan yüz** kaydı.
5. Karttaki mavi butona bas → kapı açılır, Kayıtlar'a "Çıkış butonu" düşer (MCU → PC yönü).
6. Seri Konsol'da trafiği, NoSQLBooster/Compass ile `hodor` veritabanını göster.

### Canlı görüntüyü VLC / mpv ile izleme

Kamera görüntüsü arayüzdeki çizimlerle (yüz kutuları, el iskeleti, etiketler) birlikte **MJPEG** akışı olarak
yayınlanır. Tarayıcı dışında bir oynatıcıyla da izlenebilir:

| Adres | İçerik |
|---|---|
| `http://localhost:8000/api/stream` | canlı akış (MJPEG) |
| `http://localhost:8000/api/snapshot.jpg` | o anki tek kare |
| `http://<laptop-IP>:8000/api/stream` | aynı ağdaki başka bir cihazdan (IP: `ip -4 addr`) |

```bash
# mpv: her kareyi geldiği anda gösterir, gecikme olmaz (önerilen)
mpv --profile=low-latency --untimed --no-cache http://localhost:8000/api/stream

# VLC: arabelleği küçültür
vlc --network-caching=50 --clock-jitter=0 http://localhost:8000/api/stream
```

Bu ayarlar olmadan oynatıcıdaki görüntü arayüzün gerisinde kalır ve gecikme giderek artar. MJPEG akışında zaman
damgası yoktur. Tarayıcı her kareyi geldiği anda gösterir. Oynatıcılar ise kareleri zamanlamaya göre oynatmak ister:
ffmpeg (mpv bunu kullanır) akışı 25 kare/sn sanar, sunucu ise kamera hızında (~28 kare/sn) gönderir. Her saniye birkaç
kare birikir. VLC ayrıca varsayılan olarak 1 sn arabelleğe alır. `--untimed` zamanlamayı yok sayar ve kareyi hemen
gösterir.

> Uygulamada şifre yoktur ve 8000 portu ağa açıktır: aynı ağdaki herkes görüntüyü izleyebilir ve arayüze girebilir.
> Yalnızca bu bilgisayardan erişilsin isterseniz `docker-compose.yml`'deki port satırını
> `"127.0.0.1:${APP_PORT:-8000}:8000"` yapın.

## Seri protokol

115200 8N1, ASCII, her satır `\n` ile biter (büyük/küçük harf duyarsız).

| PC → STM32 | STM32 → PC | Açıklama |
|---|---|---|
| `PING` | `PONG KAPI-G491RE v1.1` | Bağlantı / sürüm |
| `OPEN <ms>` | `OK OPEN <ms>` + `EVT DOOR OPEN` … `EVT DOOR CLOSED` | Röleyi `<ms>` çek (100–30000) |
| `CLOSE` | `OK CLOSE` | Röleyi hemen bırak |
| `DENY` | `OK DENY` | LED + buzzer ile ret uyarısı |
| `BEEP [Hz] [ms]` | `OK BEEP <Hz> <ms>` | Buzzer testi (varsayılan 2000 Hz, 200 ms; 50–10000 Hz, 10–5000 ms) |
| `STATUS` | `STATUS DOOR=<0/1> REMAIN=<ms> UPTIME=<s>` | Durum sorgusu |
| — | `EVT BOOT v1.1` | Kart açıldı |
| — | `EVT BUTTON` | Mavi butona basıldı (kart kapıyı kendisi açar) |
| bilinmeyen | `ERR UNKNOWN <komut>` | |

## Veritabanı (MongoDB)

Veritabanı: `hodor` · Arayüzden kaydedilen tüm veriler buradadır.

| Koleksiyon | İçerik |
|---|---|
| `users` | `name`, `active`, `gesture_id` → `gestures`, `faces: [{embedding: [128 sayı], image: JPEG, source, created_at}]` |
| `gestures` | Hazır: `type: "builtin"`, `builtin_key: "Victory"`, `emoji` (ilk açılışta eklenir). Kaydedilen: `type: "custom"`, `samples: [[42 sayı] × N]`, `pattern: "01100"`, `hand`, `preview: JPEG` |
| `access_logs` | `ts`, `event` (granted / denied / unknown_face / manual / button / system), `user_name`, `gesture_name`, `face_score`, `gesture_dist`, `mcu`, `message`, `snapshot: JPEG` |
| `settings` | `_id: "runtime"` + arayüzden değiştirilmiş ayarlar |

```bash
docker compose exec mongo mongosh hodor --eval 'db.access_logs.find({}, {snapshot:0}).sort({ts:-1}).limit(5)'
```

İndeksler: kişi ve hareket adları Türkçe, büyük/küçük harf duyarsız benzersiz (`collation: tr, strength 2`);
kayıtlar `ts` ve `event+ts` üzerinde.

## Nasıl çalışıyor?

**Yüz tanıma.** OpenCV'nin [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) modeli
yüzleri ve 5 yüz noktasını bulur; [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface)
hizalanmış yüzden 128 boyutlu bir vektör çıkarır. Vektörler birim uzunluktadır; canlı yüz ile kayıtlı her örnek
arasındaki **kosinüs benzerliği** hesaplanır, kişi başına en yüksek değer alınır. Eşik üstü (varsayılan 0.40) → tanındı.
Aynı kişi art arda 3 karede tanınınca "doğrulandı" sayılır.

**El hareketi.** [MediaPipe GestureRecognizer](https://ai.google.dev/edge/mediapipe/solutions/vision/gesture_recognizer)
iki iş yapar: (1) eğitilmiş sınıflandırıcısıyla 7 hazır hareketi bir güven skoruyla tanır (eşik 0.55);
(2) eldeki 21 eklem noktasını verir. Kaydedilen hareketler için noktalar bileğe göre ötelenip bilek→orta parmak kökü mesafesine bölünür; böylece elin
kameraya uzaklığı ve görüntüdeki yeri önemsizleşir (yön korunur: 👍 ≠ 👎). Kayıtta ~20 örnek vektör saklanır.
Her elin bir **şekli** çıkarılır: `TIMRP/abc/s`. İlk beş hane hangi parmakların açık olduğudur (başparmak, işaret,
orta, yüzük, serçe; açık = 1). Sonraki üç hane yan yana açık parmakların arasının açık olup olmadığıdır (işaret–orta,
orta–yüzük, yüzük–serçe; iki parmağın kök→uç doğrultuları arasındaki açı 18°'den büyükse 1). Son hane elin kameraya
dönük **yüzüdür**: el dik tutulunca başparmak tarafı ekranda sağdaysa `R`, soldaysa `L`, el yandan görünüyorsa `?`.
Aynı el için avuç içi ile el sırtı ters harf verir (aynalı görüntüde sol avuç içi `R`, sol el sırtı `L`). Bunlar
açıya ve yöne dayandığı için elin büyüklüğünden ve eğikliğinden etkilenmez. Hareketin **imzası** kayıt örneklerinden
çıkarılır. İşaret..serçe hanelerinde en sık görülen değer kullanılır. Başparmak, aralar ve yüz ise örneklerin en az
%85'inde aynıysa imzaya girer, değilse `*` (serbest) olur. Kayıt sırasında el döner ya da parmaklar değişirse
arayüz uyarır; böyle bir kayıt gevşek tanımlanır ve benzer başka el şekilleri de o hareket sayılabilir. Örnekler:

| Hareket | İmza | Anlamı |
|---|---|---|
| 🖖 vulkan | `01111/010/R` | başparmak yapışık, dört parmak açık, işaret–orta bitişik, orta–yüzük aralık, yüzük–serçe bitişik, sol avuç içi kameraya |
| 🖕 mega nah | `*0100/***/L` | yalnızca orta parmak açık (başparmak serbest), sol el sırtı kameraya |

Canlı elin şekli imzaya uymuyorsa hareket aday olmaz. Bu yüzden açık avuç (`…/111`), bitişik dört parmak (`…/000`),
başparmağı açık ya da ters yüzü dönük el, mesafe olarak yakın olsa bile vulkan sayılmaz. İmzaya uyan hareketlerin örnekleri arasında
**en yakın komşu** aranır. Eğik tutulan el, karşılaştırmadan önce her örneğin duruşuna en fazla ±40° döndürülerek
hizalanır; daha fazlası 👍 ile 👎 gibi yönü farklı hareketleri karıştırırdı. Nokta başına ortalama mesafe eşikten
(0.32) küçükse hareket tanınmış sayılır.

**Ekrandaki sayılar.** Karışıklık olmasın diye bütün skorlar aynı ölçekte, **benzerlik yüzdesi** olarak gösterilir
(büyük = daha benzer). Yüz: kosinüs benzerliği × 100 (0.83 → %83). Hazır hareket: modelin güveni × 100 (0.58 → %58).
Kaydedilmiş hareket: %100 − nokta başına ortalama sapma (mesafe 0.06 → %94). Veritabanında ham değerler
(`face_score`, `gesture_score`, `gesture_dist`) saklanır. Hareketler sekmesinde her kaydedilmiş hareketin imzası yazılıdır. Bir karede
hem hazır hem kaydedilmiş bir hareket eşleşebilir; kişiye atanmış hareket bunlar arasındaysa sayılır.

**Karar.** Doğrulanmış kişinin atanmış hareketi 700 ms tutulursa erişim verilir: karta `OPEN 3000` gider, kayıt
fotoğrafla MongoDB'ye yazılır, 4 sn bekleme başlar. Kayıtlı başka bir hareket uzun tutulursa ret (`DENY`). Tanınmayan
yüz 2 sn'den uzun görünürse en fazla 30 sn'de bir kaydedilir. Tüm eşik ve süreler arayüzden ayarlanır.

Bilinen sınırlamalar: canlılık (liveness) kontrolü yoktur, yüz bir fotoğrafla kandırılabilir; el hareketi ikinci
etkendir. Web arayüzünde parola yoktur; yalnızca güvenilir yerel ağda çalıştırın.

## Ayarlar (.env)

Değerler `.env`'den okunur; arayüzden kaydedilenler MongoDB'de saklanıp `.env`'yi ezer ("↺ .env varsayılanlarına dön"
ile geri alınır). Tüm anahtarlar açıklamalarıyla [`.env.example`](.env.example) dosyasındadır.

| Anahtar | Varsayılan | Açıklama |
|---|---|---|
| `CAMERA_SOURCE` | `auto` | `auto`, `/dev/video0`, `0`, `http://telefon:8080/video`, `video.mp4` |
| `SERIAL_PORT` | `auto` | `auto` (ST-LINK'i bul), `/dev/ttyACM0`, `sim` (kartsız benzetim), `none` |
| `FACE_THRESHOLD` | `0.40` | Yüz benzerlik eşiği; arayüzde %40 (büyük = seçici) |
| `GESTURE_BUILTIN_SCORE` | `0.55` | Hazır hareket güven eşiği; arayüzde %55 (büyük = seçici) |
| `GESTURE_THRESHOLD` | `0.32` | Kaydedilen hareket mesafe eşiği; arayüzde benzerlik %68 = 1 − mesafe (mesafe küçük = seçici) |
| `GESTURE_HOLD_MS` | `700` | Hareketin tutulma süresi |
| `DOOR_OPEN_MS` | `3000` | Rölenin çekili kalma süresi |

## Proje yapısı

```
├── app/
│   ├── main.py            FastAPI uygulaması, başlatma/kapatma
│   ├── config.py          .env ayarları + arayüzden değişen ayar modeli
│   ├── db.py              MongoDB bağlantısı ve indeksler
│   ├── settings_store.py  .env + MongoDB ayar birleştirme, canlı uygulama
│   ├── camera.py          Kamera okuma iş parçacığı (yeniden bağlanır)
│   ├── devices.py         Kamera (V4L2) ve seri port listeleme
│   ├── serial_link.py     STM32 protokolü, yeniden bağlanma, benzetim
│   ├── engine.py          Tanıma döngüsü + erişim kararı (durum makinesi)
│   ├── vision/            face.py (YuNet+SFace) · gesture.py (MediaPipe) · draw.py
│   ├── routers/           REST API: users · gestures · logs · system
│   └── static/            Web arayüzü (HTML/CSS/JS, dış bağımlılık yok)
├── firmware/
│   ├── kapi_kontrol/      CubeMX (.ioc) + Keil MDK-ARM projesi
│   └── kapi_kontrol.hex   Hazır derlenmiş firmware
├── scripts/
│   ├── download_models.py Yapay zeka modellerini indirir
│   └── seri_test.py       Kartı komut satırından test eder
├── Dockerfile · docker-compose.yml · requirements.txt · .env.example
```

## Sorun giderme

| Belirti | Çözüm |
|---|---|
| "Kamera açılamadı: /dev/video0" | Kamerayı başka bir program (veya yerelde çalışan ikinci kopya) kullanıyor olabilir. Docker ve yerel uygulamayı aynı anda çalıştırmayın. |
| STM32 "ST-LINK seri portu bulunamadı" | Kart takılı mı? `ls /dev/ttyACM*`. Yerelde kullanıcı `uucp`/`dialout` grubunda olmalı. Port elle seçilebilir. |
| Röle ters çalışıyor (boştayken yeşil LED yanık) | Modülün tetik seviyesi firmware'den farklı → `RELAY_ACTIVE_HIGH` ve `.ioc`'taki PA8 PinState'i birlikte değiştirin. Modülde H/L jumper'ı varsa yerini değiştirmeyin. |
| Kapı açılıyor ama röle çekmiyor | Modülün VCC'si 5V'a (CN7-18), GND'si GND'ye bağlı mı? IN kablosu CN10-23'te (D7) mi? |
| Buzzer ses çıkarmıyor / hep aynı ton | Seri Konsol'dan `BEEP 500 500` ve `BEEP 3000 500` deneyin. D6 (PB10) ve GND bağlı mı? İkisi aynı tonda ötüyorsa buzzer aktiftir → `BUZZER_ACTIVE 1`. Sadece tık geliyorsa ve `BUZZER_ACTIVE 1` ise buzzer pasiftir → `0`. Pasif buzzer en yüksek sesi 2–4 kHz civarında verir. |
| Yüz tanınmıyor / yanlış kişi | Farklı açılardan daha fazla yüz örneği ekleyin, ışığı iyileştirin; eşiği Ayarlar'dan düzenleyin. Arayüzdeki "Yüz" satırı canlı benzerlik değerini gösterir. |
| Hazır hareket tanınmıyor | Eli kameraya tam gösterin, avuç/parmaklar net görünsün. "Hareket" satırı canlı sonucu gösterir; gerekirse güven eşiğini düşürün. |
| Kaydedilen hareket karışıyor | Hareketleri daha belirgin seçin, "Örnek ekle" ile örnek sayısını artırın. "Hareket" satırı canlı benzerliği gösterir. |
| Kaydedilen hareket tanınmıyor ("şekil uymuyor") | "Hareket" satırı imzayı ve canlı elin şeklini gösterir (ör. imza `01111/010/R`, el `01111/110/R` → işaret–orta arası açık kalmış; el `…/L` → elin öbür yüzü dönük). Parmakları imzadaki gibi net açıp kapatın, bitişik parmakları birleştirin ya da hareketi yeniden kaydedin. |
| Başka bir el şekli kaydedilmiş hareket sanılıyor | Hareketler sekmesindeki imzada `*` çoksa kayıt gevşektir (ör. kayıtta el döndüyse yüz hanesi `*` olur). Hareketi silip eli sabit tutarak yeniden kaydedin; kayıt sonrası uyarı çıkmamalı. |
| `pip install` mediapipe bulamıyor | Python 3.12 kullanın (3.13/3.14 için wheel yok). |
