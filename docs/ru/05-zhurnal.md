# 5. Журнал работ

## 15.12.2026 (вечер) — публикация и MCP-сервер

- **Выпуск в открытый доступ**: https://github.com/ARKIVE-SU/ub3bij-rt950-emulator (код 0BSD, документация CC0),
  раздел на сайте https://ub3bij.ru/rt950/.
- **MCP-сервер `emu/mcp_server.py`**: живой эмулятор как инструменты для ИИ-агентов. Проверено: Hiram — мастер
  настройки кнопкой OK, несущая −73 дБм даёт S9, PTT → `TX 146520000` (с калибровкой; без неё прошивка сама
  пишет «Can't transmit: calibration is blank»), обратно на приём; PocketFox — консоль UART4 отвечает на `help`.
- Исправлено: монитор Renode после запуска присылал лишнее приглашение, и все ответы шли «со сдвигом на одну
  команду» (касалось и веб-панели).
- Исправлено после переписывания моделей: модель кнопок не подавала уровни (Hiram и PocketFox гасили экран,
  «видя» выключатель питания выключенным); проверка 7 прошивок снова совпадает до пикселя.

## 15.12.2026 (день) — FT8 расшифровывается, своя модель тактирования

- **PocketFox в эмуляторе расшифровывает настоящий эфир FT8.** Запись 20 м из набора ft8_lib (191111_110130):
  принято 4 станции из 5 (CQ R7IW LN35, CQ DX R6WA LN32, CQ TA6CQ KN70, TK4LS YC1MRF 73); пропущена только
  самая слабая (−16 дБ). Свой сигнал «CQ SQ5FOX KO02» из `emu/ft8gen.py` принят с первого раза.
  ![PocketFox FT8](../screenshots/pocketfox-ft8-decode.png)
- **Своя модель тактирования `At32Crm.cs`** вместо GPL-файла `crm.py`. Она считает частоту ядра по регистрам
  (как библиотека Artery) и раздаёт её SysTick, таймерам, АЦП, ЦАП и скорости процессора. PocketFox работает на
  240 МГц, остальные прошивки — на 120. Раньше у PocketFox часы шли вдвое медленнее, а звук оцифровывался неверно.
  Сток и Hiram: экраны совпадают с версией до изменения пиксель в пиксель.
- **Время в PocketFox** ставится через его служебную консоль (UART4, команда `time <unix ms>`):
  `sysbus.usart4 WriteChar ...`. Первый слот после включения PocketFox размечает ещё по старому времени,
  поэтому запись надо подавать со второго слота.
- **АЦП**: запись любой частоты; при понижении частоты — фильтр от наложения (раньше брался ближайший отсчёт).
- **`emu/ft8gen.py`**: сообщение FT8 → WAV (порт ft8_lib, MIT).
- Убраны GPL-файлы `crm.py`, `ppm2png.py` (подготовка к публичному выпуску под свободной лицензией).

## 15.12.2026 (ночь) — часы, батарея, веб-панель

- **Найдена и исправлена причина перезагрузок Ferrite/Hiram** («FAULT ... pc 0x08024B76»): встроенный таймер Renode
  терял значение счётчика, записанное при остановленном таймере, и ставил флаг переполнения там, где прошивка просила
  не ставить (бит OVFS). При смене частоты процессора часы прошивки уходили назад, и проверка `Instant::elapsed`
  останавливала рацию. Своя модель `emu/models/At32Timer.cs` для TMR3.
- **Батарея**: модель АЦП отдаёт по каналам: канал 1 (PA1) = 7,8 В, датчик температуры, опорное напряжение.
  Команда монитора `adc1 BatteryMv 7200`.
- **Hiram: мастер настройки → главный экран с тремя VFO, кнопка ▲ меняет частоту** (146.520 → 146.5325).
  ![Hiram](../screenshots/hiram-main-3vfo-up.png)
- Веб-панель: в простое эмуляция идёт быстрее реального времени (до 3×).
- **Ускорение экрана**: функции `data`/`repeat` шины ЖК у прошивок семейства Ferrite (Ferrite, Hiram, RAD950)
  находятся по образцу кода и заменяются перехватом; экран совпадает с точным режимом до пикселя.
- **Подсветка экрана (TMR8, ШИМ 31,7 кГц) отнимала треть времени**: таймер «тикал» 31 687 раз в секунду.
  Теперь `At32Timer` без включённых прерываний считает значение счётчика из виртуального времени только при чтении.
  Hiram, 12 виртуальных секунд: 2:28 → 1:51.
- **RAD950 загружается** до мастера настройки, кнопки работают. ![RAD950](../screenshots/rad950-setup.png)
- **nicAI950 v0.02 (nicsure)** загружается до главного экрана (3 VFO, напряжение батареи 7.59 V).
  ![nicAI950](../screenshots/nicai950-main.png)
- **PocketFox 0.9.5 (FT8)** работает. Ему нужна SRAM 224 КБ: при первом старте он сам переписывает байт EOPB0
  (0x1FFFF810) и перезапускается. Для этого: своя модель контроллера флеш-памяти `At32Flash.cs` (ключи, стирание
  сектора/банка/байтов настройки, регистр USD), байты настройки как на настоящей рации (FAP FF/FF, остальные FF/00),
  макрос `reset` (программный сброс начинает с таблицы векторов, память сохраняется).
  ![PocketFox](../screenshots/pocketfox-splash.png)
- **RadMod R5 V1.0Alpha2** (основан на стоке) работает как сток; с нашими временными цифрами показывает частоты.
- **Эфир**: в модели BK4829 появился список несущих (частота, уровень). Прошивка читает уровень (REG_67), шум (REG_65),
  помехи (REG_63) и открытие шумоподавителя (REG_0C). Команда `bk0 Signal 146520000 -70`; в веб-панели поле и кнопка.
  Hiram с несущей −70 дБм на 146.520: метка RX и S9. ![RX](../screenshots/hiram-rx-s9.png)
- **Звук передачи / писк**: своя модель ЦАП `At32Dac.cs`. На RT-950 DAC1 (PA4) идёт на микрофонный вход BK4829
  (звук приёма идёт из BK4829 на динамик мимо процессора). Каждое включение ЦАП записывается в `emu/out/<имя>/play_<n>.wav`
  (48 кГц, 16 бит). Писк Ferrite/Hiram — встроенный генератор треугольника по TMR6, тоже моделируется.
  Пример: `docs/audio/hiram-start-and-key-beeps.wav` — мелодия включения 1,2 с и три писка на нажатия (#, OK, ▲).
- **Передача**: Hiram с регионом United States по PTT (PE3 низкий) переходит в TRANSMIT (таймер, TOT 2:00,
  «Battery under load 7.8 V»), после отпускания — обратно на приём. ![TX](../screenshots/hiram-transmit.png)
- Шрифты стока — не задача эмулятора: сток хранит их в заводской SPI-памяти рации, эмулятор лишь изображает
  микросхему. Остальные прошивки носят шрифты с собой. Копия памяти подставляется файлом, если появится.
- **Звук в прошивку (приём)**: `adc1 Stream @file.wav` — отсчёты WAV идут в АЦП1 (каналы 2/3, звуковой выход BK4829),
  с темпом таймера TMR4, через DMA1 канал 1, как в рации. Для этого своя модель DMA `At32Dma.cs`: встроенная
  STM32G0DMA принимала запросы, но не пересылала данные. PocketFox (FT8) видит тон 1500 Гц на водопаде.
  ![PocketFox](../screenshots/pocketfox-ft8-tone1500.png)
- У каждого запуска Renode свой `renode.config` и история команд (`history-path`): параллельные прогоны и веб-панель
  падали, деля файл %APPDATA%/renode/history.
- **Ответ Matt Murphy (NQ6N, RAD950/Hiram)**: дамп стока не даст (правило clean-room); советует для своей
  копии рации кнопку «read-only flash backup» на hiramfirmware.org/install после покупки кабеля.

## 15.12.2026 (вечер) — кнопки и цифры

**Кнопки работают.** Нажатие EXIT возвращает сток на главный экран (каналы A/B/C), MENU открывает меню.

![EXIT и MENU](../screenshots/stock-v027-keys-exit-menu.png)

- `emu/models/Rt950Keypad.cs`: матрица 4×4 + «земляной» ряд (PC0–PC3 × PD7–PD4), коды как в Ferrite.
  Команда монитора: `keypad Press "MENU" 200`.
- `run.py --then "СЕКУНДЫ|КОМАНДА"`: сценарии нажатий, `shot` = скриншот.
- Временные цифры частоты (`tools/make_stock_fonts.py`) — найдено место шрифта в SPI 0x1CCF00.
- **Ferrite показывает свой экран загрузки** и проходит проверки «MCU» и «SPI flash». Следующая проверка «BK4829 VHF»
  падает: модели радиочипа ещё нет.
  ![Ferrite](../screenshots/ferrite-boot-bk4829-check.png)
- Своя модель флеш-памяти `W25qFlash.cs` вместо GenericSpiFlash (та путала команду 0x35).
- «Паспорт» процессора (IDCODE 0x70050344, UID, объём флеша) в `run.py`.
- `tools/make_calibration.py`: подставная калибровка (сектор 0xF000) по формату из тестов Ferrite.
- **Оба радиочипа BK4829 найдены Ferrite'ом** (модель `Bk4829.cs`). Чтобы второй чип заработал, понадобилась своя
  модель портов `At32GpioPort.cs`: встроенная в Renode теряла уровень, заданный до включения ножки на выход.
  Следующая проверка — приёмник SI4732. ![Ferrite](../screenshots/ferrite-boot-si4732.png)
- **Ferrite проходит всю проверку железа** (MCU, flash, 2× BK4829, SI4732, калибровка) и открывает мастер первой
  настройки. Модель приёмника `Si4732.cs` (программный I²C, команды по AN332).
  ![Ferrite setup](../screenshots/ferrite-setup-wizard.png)
- **Hiram загружается до главного экрана** (VFO 146.520, FM). ![Hiram](../screenshots/hiram-main.png)
- Ускорение: перехват чтения SPI-памяти у прошивок семейства Ferrite (Ferrite, Hiram, RAD950), экран тот же до пикселя.
- **Веб-панель** `emu/webui.py`: экран и кнопки в браузере, http://127.0.0.1:8950.
- Иконки и мелкие шрифты меню пока пустые (белые прямоугольники): нужен дамп SPI или подбор остальных таблиц.

## 15.12.2026 — первый запуск

**Итог дня: заводская прошивка V0.27 загружается в эмуляторе до главного экрана.**

![stock V0.27](../screenshots/stock-v027-first-boot.png)

Что сделано:
- `tools/fwunpack.py`: распаковка `.btf`/`.ffw`. Проверено на стоке V0.27, Ferrite 0.9.14, Hiram 0.9.8,
  RAD950, RadMod, PocketFox, nicAI950: у всех правильные векторы и метка `RT-950`.
- Переход с QEMU на Renode 1.17.1 (портативная сборка для Windows), за основу взят D168UV-EMU.
- `emu/rt950.repl`: процессор AT32F403A (из D168UV-EMU) и плата RT-950:
  - экран ST7789V: PD8–PD15 данные, PD0 WR, PD1 CS, PD3 D/C (модель LcdKeypad.cs);
  - SPI-flash W25Q128 на SPI2, CS PB12 (встроенная в Renode GenericSpiFlash);
  - ADC1/2/3 (своя модель `adc.py`): сток висел на калибровке ADC2;
  - счётчик тактов DWT: Ferrite ждёт по нему задержки;
  - таймеры 120 МГц: на 10 МГц из D168 у Ferrite «стояло» время;
  - сторож WDT.
- `emu/run.py`: запуск без окна, скриншот экрана, вывод UART в файлы.

Что выяснилось:
- **Шрифты стока лежат во внешней SPI-flash**, поэтому цифры показаны прямоугольниками. Публичного дампа
  нет. Снять его можно с настоящей рации (nicsure Dump950), когда будет кабель.
- **Ferrite** стартует, настраивает экран и заливает его фоном, но интерфейс не рисует. Разбираемся
  через сборку с отладочными символами.
- Скорость: 3 виртуальные секунды стока считаются около 2 минут реального времени. Оптимизация позже:
  пропуск холостых циклов, как у D168UV-EMU.

Дальше:
1. Ferrite до интерфейса (ELF с символами → понять, чего он ждёт).
2. Клавиатура: матрица PC0–PC3 × PD4–PD7, энкодер PB4/PB5.
3. BK4829 ×2 по официальной таблице регистров (база — RfTransceiver.cs).
4. Веб-панель (webui.py из D168UV-EMU).

## 15.12.2026 (ночь) — CEC Dock beta 0.6.0

Вышел релиз phdlee/RT950-AppStore v_beta0.2 (CEC Dock 1.7 + Basic Skin 1.28 + CEC Radio 1.6). Скачан целиком в архив
локальный архив (все 7 SHA-256 совпали с релизом), исходники
обновлены (`sources\phdlee__RT950-AppStore`, коммит 944dc75).
В эмуляторе: `CECRT950ProBase.BTF` распаковывается (ключ не нулевой, 425 984 байта), загружается, пишет в UART4
`DIAG boot 1 reset=POWER … build Dec 15 2026 22:09:56`, рисует строку состояния и окно меню. Текст — сплошными
плашками: шрифты и скин живут во внешней SPI-флешке (Basic Skin ставит Manager отдельно, формат .cpk пока не разобран).
Следующий шаг: понять, куда Manager пишет basicskin.cpk в SPI, и класть его в spi.img.

## 19.12.2026 — большой рывок: BK4829, GPS, BT, CPS, эфир на две рации, RDS, звук из эфира, загрузчик

За день выполнены пять этапов развития эмулятора (весь код собственный, 0BSD, проверки 8/8 попиксельно):

- **BK4829 (`Bk4829.cs`):** исправлен 1-битный сдвиг чтения (`AfterFall`-тайминг по реальному железу и даташиту BK4819,
  спасибо Jason Martin / `jaymart1983`), сброс кадра по фронту `CS#`, отдельное хранение `CTC1` (чтобы запись `CTC2`
  `0x21CD` не затирала основной тон) и проверка `REG_51<12>`.
- **Профиль SPI-флеша `zbit4m` (`--flash zbit4m`):** поддержка ревизии 4 МБ (JEDEC `5E 40 16`) наряду с `W25Q128`.
- **Телеметрия питания (`board Power`):** чтение уровней `PWR_HOLD (PA11)`, `BT_PWR (PB9)`, `GPS_PWR_N (PA8)`, `SW (PE0)`.
- **GPS NMEA-0183 (`Rt950Gps.cs`):** `USART3` (`PB10/PB11`, 9600), питание `PA8`, предложения `$GPGGA`, `$GPVTG`, `$GPZDA`.
- **Bluetooth (`Rt950Bt.cs`):** `USART1` (`PA9/PA10`), питание `PB9`, плюс TCP-мосты `--uart4-port` и `--bt-port`.
- **Живой протокол CPS (`tools/cps_probe.py`):** проверен вживую против стоковой V0.27 (`PROGRAMBT9000U` → `ACK`,
  `F` → 16 B, `M` → `'RT-950      '`, `S` ключ 0 → `ACK`, `R 0xF200 0x80` → 128 B, `E` → `ACK`).
- **Две рации в одном виртуальном эфире (`emu/link_radios.py`):** два независимых процесса Renode в lockstep —
  перенос несущей, уровня, субтона CTCSS и завершённых WAV-записей DAC при передаче.
- **Звук из эфира (`bk0 SignalAudio`):** несущая с WAV автоматически запускает поток `adc1` при открытии шумодава
  (и совпадении CTCSS) и останавливает при закрытии.
- **SI4732:** настраиваемый `PartNumber` (`32` / `0x3F`) и генератор RDS групп `0A`/`2A` (`si Rds`, `si RdsText`).
- **Скорость и удобство:** быстрый путь LCD для Hiram/RAD950 (`DataPixels16`), встроенный профилировщик `--profile`,
  двуязычный Web UI **RU / EN**, лаунчер `start-webui.bat`. (Проверили встроенный `compiler-cache-enabled` в Renode 1.17.1 на Windows — падает при повторной загрузке временной DLL, поэтому оставлен выключенным.)
- **Инструменты и проверки:** `tools/check_smoke.py` (self-test без Renode и прошивок), шаблон CI `tools/ci_check.yml`,
  `tools/flash_btf.py` (протокол обновления `.btf` через заводской 12 КБ загрузчик — проверен вживую со стиранием
  сектора и сбросом), расширение MCP-сервера (`gps_fix`, `power_status`, `bt_status`, `bt_inject`, `signal_audio`, `rds_set`).

### Этап 6 — DTMF/FSK FIFO, генератор APRS, тишина GPIO, CPS dump/write, Linux-лаунчер

- **`Bk4829.cs`:** добавлены очереди DTMF (`SendDtmf`, `DtmfClear` → `REG_0B<11:8>`, `REG_02<11>`) и FSK RX/TX FIFO
  (`SendFsk`, `FskTxHex`, `FskClear` → `REG_5F`, сбросы в `REG_59<15:14>`, флаги sync/CRC в `REG_0B<6,4>`, прерывания
  `REG_02<1,12..15>`). Проверено вживую на стоковой V0.27.
- **`At32GpioPort.cs`:** маскирование входных пинов перед передачей записи `ODR`/`BSRR`/`BRR` в базовый порт Renode —
  число предупреждений `Trying to set the state of the input pin` снизилось до **0**.
- **`tools/aprsgen.py`:** собственный (0BSD, stdlib Python) генератор пакетов APRS 1200 бод Bell 202 AFSK AX.25 в WAV,
  с проверкой CRC-16/X.25 и HDLC bit-stuffing/unstuffing в `tools/check_smoke.py`.
- **`tools/cps_probe.py`:** добавлены режимы `--dump OUT.bin --count N` и `--write-file IN.bin` с обратной проверкой первого блока.
- **`emu/mcp_server.py`:** добавлены инструменты `send_dtmf`, `send_fsk`, `fsk_tx_read`.
- **`start-webui.sh`:** POSIX-лаунчер для Linux/macOS (пара к `start-webui.bat`).
- Все 15 Python-файлов прошли `check_smoke.py`, регрессия **8/8** попиксельно совпала.

### Этап 7 — энкодер EC11, живая консоль UART4 и DTMF/RDS в Web UI, `audit_clean.py`

- **`Rt950Board.cs`:** добавлен полуцикловый квадратурный энкодер EC11 (`board Knob steps`, `board KnobClear`, пины `PB4`/`PB5`,
  2 перехода на щелчок). Проверено вживую на главном экране Hiram: `Knob 1` → `146.520` → `146.525 МГц`,
  `Knob -1` → обратно `146.520 МГц` (экран совпал попиксельно).
- **`emu/webui.py`:** кнопки энкодера (`↺ -1` / `↻ +1`, клавиши `[`/`]`), живая консоль `UART4` (автоподключение
  к `sysbus.usart4`, отправка и очистка, проверена вживую на PocketFox `help`), сворачиваемая панель **DTMF / RDS**,
  полные переводы RU/EN.
- **`emu/mcp_server.py`:** добавлен инструмент `knob(steps)`.
- **`tools/audit_clean.py`:** проверка SPDX-заголовков и строгий режим `--strict` (запрещённые бинарники и приватные пути/строки),
  встроена в `tools/check_smoke.py` и `tools/ci_check.yml`.
- Все 16 Python-файлов прошли `check_smoke.py`, регрессия **8/8** попиксельно совпала.

### Этап 8 — CDCSS (DCS), VOX, `tonegen.py` и `wavinfo.py`

- **`Bk4829.cs`:** добавлено кодирование/детекция **CDCSS (DCS)** Golay(23,12) (`bk0 SignalDcs hz dbm "023N"/"023I"`,
  `REG_08`, скан `REG_69`/`REG_6A`, биты `REG_0C<15:14>`, прерывания `REG_02<9:8>`) и **VOX** (`bk0 MicLevel amp`,
  `REG_64`, пороги `REG_46`/`REG_79`, `REG_0C<2>`, `REG_02<5:4>`). Проверено вживую на V0.27 (`D023N` = `0x763813`).
- **`tools/tonegen.py` и `tools/wavinfo.py`:** чистые (0BSD, stdlib Python) генератор тонов/субтонов/DTMF и анализатор
  записанных WAV (пик/RMS дБ, доминирующая частота по Goertzel с окном Ханна, фрагменты, декодер DTMF).
- **`emu/mcp_server.py`:** добавлены `signal_dcs`, `mic_level`, `analyze_audio`.
- Все 18 Python-файлов прошли `check_smoke.py`, регрессия **8/8** попиксельно совпала.

### Этап 9 — живой звук в браузере, автозакрытие DAC, Docker и сборщик бандла

- **`At32Dac.cs`:** исправлена проблема с незакрывающимися WAV в треугольном режиме (Hiram держал `DAC1` включённым,
  и `play_1.wav` рос до 12 МБ с нулевым заголовком). Теперь файл открывается при реальном запуске `TMR6` и
  автоматически закрывается после 200 мс простоя (`play_1.wav` мелодии старта Hiram закрылся на **162 188 байтах**).
- **`emu/webui.py`:** добавлены `--host` (для Docker/LAN), живой аудиоплеер (`/audio-out`, `/audio-out/play_<n>.wav`
  с защитой от path traversal, автовоспроизведение), поля **DCS** и **VOX Mic**, полные переводы **RU/EN**.
- **`Dockerfile` и `.dockerignore`:** готовый образ `python:3.11-slim` + Renode 1.17.1.
- **`tools/make_bundle.py`:** чистый сборщик переносимого ZIP-архива со строгой проверкой `audit_clean.py --strict`
  и опциональным `--renode-dir`.
- Все 19 Python-файлов прошли `check_smoke.py`, регрессия **8/8** попиксельно совпала.

### Этап 10 — станции/поиск SI4732 и декларативный прогон сценариев (`scenario.py`)

- **`Si4732.cs`:** добавлены виртуальные вещательные станции (`si Station freq rssi snr "PS" "RT"`, `si Stations`,
  `si StationsClear`), реальный поиск FM/AM (`0x21`/`0x41` с границами диапазонов и `wrap`/`BLTF`), зависимые от
  частоты `RSSI`/`SNR`/valid и автообновление RDS при настройке на станцию. При пустом списке поведение прежнее.
- **`emu/scenario.py` + `tests/scenarios/*.json`:** декларативный прогон сценариев с проверками радио, частоты,
  регистров, питания, живого UART и WAV-записей. Проверено вживую на PocketFox (`pocketfox_console.json`, **3/3**)
  и Hiram (`hiram_knob_and_audio.json`, **4/4**, включая `play_1.wav` 1.689 с / 1610 Гц и энкодер).
- **`emu/mcp_server.py`:** добавлены `si_station` и `si_stations_clear`.
- **`tools/make_bundle.py`:** включает `tests/scenarios/*.json` (80 чистых файлов).
- Все 20 Python-файлов прошли `check_smoke.py`, регрессия **8/8** попиксельно совпала.

### Этап 11 — живой генератор тонов в АЦП, гарнитура/аудиотракт и `kiss_probe.py`

- **`At32Adc.cs`:** добавлен непрерывный одно-/двухтоновый синтезатор (`adc1 Tone hz [amp]`, `adc1 Tone2 hz1 hz2 [amp]`,
  `adc1 ToneStop`) для подачи тонов/DTMF в приёмник без WAV-файлов.
- **`Rt950Board.cs`:** добавлены `board Accessory true/false` (датчик гарнитуры `PC15`, active-low) и телеметрия
  маршрутизации звука `board AudioRoute` (`ACC_DET(PC15)`, `PE1`, `PB8`, `PC12`).
- **`tools/kiss_probe.py`:** чистый (0BSD, stdlib Python) инструмент KISS TNC и AX.25 UI APRS для `--uart4-port` / `--bt-port`.
- **`emu/mcp_server.py`:** добавлены `adc_tone`, `adc_tone_stop`, `accessory`, `audio_route`.
- Все 21 Python-файл прошёл `check_smoke.py` (`make_bundle.py`: 81 чистый файл), живой тест `stage11-live` пройден,
  регрессия **8/8** попиксельно совпала.

### Этап 12 — упаковщик `.btf`, детектор «железных граблей» и LED/подсветка в Web UI

- **`tools/fwpack.py`:** чистый (0BSD, stdlib Python) упаковщик сырых `.bin` (`0x08003000`) обратно в `.btf`
  (пара к `fwunpack.py`, с `--stamp-tag`, `--key` и проверкой round-trip).
- **`tools/hw_lint.py`:** статический + живой анализатор безопасности перед прошивкой реальной рации (заголовок,
  `SP`/reset, удержание питания `PA11`, вывод на экран, регистры PA/LDO/XTAL `BK4829`, необработанные адреса).
  Проверен на Hiram: **`0 FAIL, 1 WARN`**.
- **`Rt950Board.cs` + `emu/webui.py` + `emu/mcp_server.py`:** `board Indicators` (`RED`, `GREEN`, ШИМ подсветки
  `BL%`/`KEYBL%`), светодиоды TX/RX и индикатор яркости в браузере (Hiram: `BL=35% / KEYBL=36%`, PocketFox: `GREEN=1 BL=100%`).
- Все 23 Python-файла прошли `check_smoke.py` (`make_bundle.py`: 83 чистых файла), регрессия **8/8** попиксельно совпала.

### Этап 13 — стартовая прошивка «Hello RT-950 Pro» (`examples/hello-rt950/`)

- Создан минимальный чистый (0BSD, без внешних SDK) шаблон bare-metal прошивки на C (`rt950.ld`, `main.c`,
  `build.py`, `README.md`): удерживает `PA11`, включает подсветку `PC6` и LED `PC14`, выводит в `UART4`,
  читает `BK4829 #0 REG_00` (`AfterFall` → `0x4829`), рисует цветной экран `ST7789V` и реагирует на `PTT` (`PE3`).
- Сборка `arm-none-eabi-gcc` (`-Wall -Wextra -Werror`) прошла с первой попытки: **`mcu.bin` 2 984 Б**, `hello.btf` **4 096 Б**.
- `hw_lint.py` показал **`0 FAIL, 0 WARN`** (0 необработанных обращений к периферии, `113 232` записей пикселей).
- Новый сценарий `tests/scenarios/hello_starter.json` пройден (**5/5** проверок: `PA11=1`, `Hello RT-950 Pro`, `0x4829`, `PTT DOWN`, `PTT UP`).
- Все 24 Python-файла прошли `check_smoke.py` (`make_bundle.py`: 88 чистых файлов), регрессия **8/8** попиксельно совпала.

### Этап 14 — виртуальный динамик, тоны/PA `BK4829`, динамическая АКБ, `PA11` PowerEnforce, `hw_lint --ptt` и фикс тега `0x7E0`

- **`At32Adc.cs`:** опциональная динамическая модель аккумулятора (`adc1 BatteryAuto`, `BatteryBaseMv`, `BatterySagMv`,
  `BatteryDrainMvPerSec`, `BatteryStatus`) с просадкой напряжения при передаче (`BK4829 REG_36`). Проверено вживую:
  `7800 → 7700 мВ` за 1.0 с (разряд 100 мВ/с), просадка **480 мВ** при `bias=170` и возврат к `0 мВ` в RX.
- **`Rt950Board.cs`:** опциональное отключение питания (`board PowerEnforce`, `board PowerSwitch`): при `PE0=1` и
  `PA11=0` дольше 20 мс CPU останавливается с флагом `POWER_OFF`. Проверено вживую на `hello-rt950`.
- **`Bk4829.cs`:** декодер внутренних тонов `TONE1`/`TONE2` (`REG_70..72`, проверен `1750.0 Гц`), оценка ступени
  мощности PA (`TxPower`/`RadioPower`, `WARN_BIAS0`) и read-only телеметрия виртуального динамика `SpeakerState`
  (`PE1`, `PC15`, `SQ`, `RSSI`, `T1/T2`, `AF`, `VOL`, `TX`).
- **`emu/webui.py` и `emu/mcp_server.py`:** виртуальный динамик на Web Audio API (тоны `BK4829` + шум шумодава при
  `PE1=1`), бейдж мощности PA, панель **Battery & Power** (`/battery`), RU/EN переводы; MCP-инструменты
  `battery_dynamic`, `tx_power`, `speaker_state`, `power_enforce`, `power_switch`.
- **`tools/hw_lint.py`:** добавлен флаг `--ptt` (проверка регистров PA/LDO `BK4829` при удержании PTT и чистого
  возврата в RX). Проверено на Ferrite и `hello-rt950` (`0 FAIL`).
- **Найдена и исправлена критическая ловушка реального загрузчика (`0x7E0`):** живой прогон `hello.btf` через
  настоящий 12 КБ стоковый загрузчик показал, что загрузчик проверяет сигнатуру `"RT-950      "` по адресу
  **`0x080037E0` (смещение `0x7E0`)**, а не только `0x3E0`. Все 10 проверенных прошивок ставят тег по **обоим**
  смещениям. Исправлены `examples/hello-rt950/rt950.ld`, `main.c`, `tools/fwpack.py`, `tools/fwunpack.py`
  (теперь `hw_lint.py` ловит отсутствие `0x7E0` как `FAIL`) и `tools/check_smoke.py`.
- **Сквозное доказательство прошивки через загрузчик:** `blank_app` → `--boot` + `UART4` → запись `hello.btf`
  (5 блоков, 5 120 Б, `flashCtrl Erases=0x2`) → **автоматический переход** загрузчика на `0x08003808`, `PA11=1`,
  `208 432` записей пикселей, вывод в `UART4`: `Hello RT-950 Pro! (0BSD starter)` и `BK4829 VHF ID: 0x4829`.
- **`docs/hardware-map.html`:** чистая (CC0) интерактивная EN/RU карта железа с точной пометкой о зарядном USB-C.
- Проверки: `check_smoke.py` (`make_bundle.py`: **89 чистых файлов, 0 бинарников**), `hello_starter.json` (**5/5**),
  `hw_lint.py --ptt` (`0 FAIL`), регрессия **8/8** попиксельно совпала.

### Этап 15 — избирательность `BK4829`, эффект захвата, аудио/SSB `SI4732` и расширенный `scenario.py`

- **`Bk4829.cs`:** добавлены фильтр полосы `REG_43` (`RxBandwidth`: узкая 12.5 кГц / широкая 25 кГц), опциональный
  эффект захвата и помеха от второй несущей (`bk0 Interference true` → рост `REG_65` noise и `REG_63` glitch при
  малом разносе уровней) и индикатор уровня AF `REG_6F` (`0x0050` при активных тонах `TONE1`/`TONE2`).
- **`Si4732.cs`:** добавлены `Volume` (`0x4000`), `Muted` (`0x4001`), `SsbBfoHz` (`0x0102`), полоса SSB (`0x0101`),
  телеметрия `si AudioStatus` и `si StationAudio` (стриминг WAV станции в `adc1` с автостопом при mute/power-down/reset).
  Проверено вживую: FM `vol=63 mute=0` → `mute=1` (стоп `adc1`) → `vol=30 mute=0` → `POWER_DOWN` (стоп `adc1`),
  а также `mode=SSB freq=7100 valid=1 rssi=25 snr=10 bfo=-500 bw=2.2kHz`.
- **`emu/scenario.py` и `emu/mcp_server.py`:** добавлены действия/проверки `battery_dynamic`, `power_enforce`,
  `power_switch`, `si_station`, `assert_tx_power`, `assert_battery`, `assert_speaker`, `assert_halted`, плюс
  MCP-инструменты `si_audio_status` и `bk_interference`.
- **Новый сценарий `tests/scenarios/stage15_rf_and_power.json`:** проверен на `hello-rt950` — **16/16 проверок PASS**
  (просадка/разряд АКБ, `TX HIGH`, `WARN_BIAS0`, узкая/широкая избирательность `0x0040`/`0x0078`, помеха `REG_63=0x0020`,
  `REG_6F=0x0050`, `T1=1750.0`, `PA11 PowerEnforce` → `POWER_OFF`).
- Проверки: `check_smoke.py` (**90 чистых файлов, 4 сценария**), регрессия **8/8** попиксельно совпала.

### Этап 16 — дифференциальная трассировка калибровки SPI → `BK4829` (`tools/caltrace.py`)

- **`tools/caltrace.py`:** чистый (0BSD, stdlib + `emu/run.py`) инструмент для дифференциальной проверки, какие
  смещения области калибровки SPI-flash (по умолчанию `0x00F000..0x00F2FF`) влияют на записи в целевые регистры
  `BK4829` (`0x49`, `0x4A`, `0x7E`, `0x44`, `0x45`, `0x48`, `0x36`, `0x37`) отдельно в фазах RX и TX (`--ptt`).
  Работает в два прохода: грубый (блоки по 16 байт, `XOR 0x01`) и точный (побайтовый по изменившимся блокам),
  выгружает отчёт в Markdown и JSON.
- Прогон на стоковой `V0.27` с синтетическим сектором `make_calibration.sector()` выполнен успешно: собрана
  полная трасса записей RX/TX (630 записей `BK4829`), проверены все 48 блоков калибровки (`0/48` изменили целевые
  регистры на канале по умолчанию при `XOR 0x01`), зафиксированы значения `REG_37` в RX и перед TX.
- Проверки: `check_smoke.py` (25 Python-файлов, **91 чистый файл**), регрессия **8/8** попиксельно совпала.

### Этап 17 — предполётная проверка прошивок (`tools/preflight.py`, drag-and-drop Web UI и лаунчеры)

- **`tools/hw_lint.py`:** добавлен флаг `--screenshot` (сохраняет PNG экрана после загрузки).
- **`tools/preflight.py`:** чистая (0BSD, stdlib) предполётная проверка `.btf`, `.ffw` и `.bin` для радиолюбителей:
  CLI-режим (`--html`, `--json`, `--ptt`, `--static-only`) и drag-and-drop веб-интерфейс (`--serve`, порт `8951`,
  `GET /`, `GET /health`, `POST /api/check`), который выдаёт вердикт **PASS / WARN / FAIL**, таблицу проверок,
  SHA-256 и встроенный скриншот LCD в автономном RU/EN HTML-отчёте.
- **Лаунчеры `start-preflight.bat` и `start-preflight.sh`:** запуск в один клик (добавлены в `tools/make_bundle.py`).
- **Проверки:** `hello.btf` CLI (`PREFLIGHT WARN: 0 FAIL, 1 WARN`), сломанный `.btf` без тега `0x7E0`
  (`PREFLIGHT FAIL`, код возврата `1`), живой HTTP API (`POST /api/check`), `check_smoke.py` (26 Python-файлов,
  **94 чистых файла**), регрессия **8/8** попиксельно совпала.

### Этап 18 — готовый CI-комплект для авторов прошивок и автоустановка Renode

- **`tools/setup_renode.py`:** чистый (0BSD, stdlib) установщик и поисковик портативной сборки **Renode 1.17.1**
  для Windows и Linux (`--check`, `--install`, `--platform`, `--url-only`, `--force`).
- **`tools/ci_firmware_template.yml` и `docs/ci-for-firmware-authors.md`:** готовый шаблон GitHub Actions для
  внешних репозиториев прошивок (сборка → установка/кэш Renode → `preflight.py --ptt` → опциональный
  `scenario.py` → загрузка `preflight-report.html`/`.json` артефактами).
- Обновлён `docs/getting-started.md` (установка Renode одной командой).
- **Проверки:** `setup_renode.py --check` (`OK`), локальный сухой прогон CI на `hello-rt950` (сборка → `preflight.py`
  → `hello_starter.json`), `check_smoke.py` (27 Python-файлов, **97 чистых файлов**), регрессия **8/8** попиксельно совпала.

### Этап 19 — сравнение трасс `BK4829` «железо ↔ эмулятор» (`tools/trace_diff.py`)

- **`tools/trace_diff.py`:** чистый (0BSD, stdlib) инструмент экспорта в CSV и сравнения трасс `BK4829` между
  логами `renode.log` и захватами с логического анализатора (CSV/JSON), с фильтрами `--chip`, `--writes-only`,
  `--ignore-regs`, отчётами Markdown/JSON и `--fail-on-diff`.
- **Проверки:** живой round-trip на трассе стоковой V0.27 (630 записей `BK4829`, `identical=True`, `rc=0`) и
  обнаружение подменённого `REG_37` (`0x9D1F` → `0x9F1F`, `rc=1`, точный hunk), `check_smoke.py` (28 Python-файлов,
  **98 чистых файлов**), регрессия **8/8** попиксельно совпала.

### Этап 20 — все 7 подменных шрифтов для стоковой V0.27 (`tools/make_stock_fonts.py`)

- **`tools/make_stock_fonts.py`:** расширен с одной таблицы цифр до всех **7 таблиц шрифтов** стоковой `V0.27` /
  `RadMod`: большие белые и янтарные RGB565 LE цифры/символы (`0x1CCF00`, `0x1D0264`: `0–9`, `C`, `H`, `-`, `.`),
  мелкие белые и янтарные цифры VFO (`0x1D35C8`, `0x1D4090`: `0–9`, `-`, `V`, `F`, `O`) и три 1-bpp ASCII-шрифта
  (`0x15C000` `13×24`, `0x1986C0` `8×16` с пре-сдвигом на −1 px, `0x1C3C40` `6×12`). Добавлен автопоиск системного TTF
  для Windows и Linux.
- Обновлена карта `docs/ru/06-stock-spi-map.md`.
- **Проверки:** визуально проверены главный экран (`A 025.100`, янтарный `B 026.100`, `C 027.125`, `VFO Mode`, `RSSI`)
  и меню (`VOX`, `Zone`, `VFO & CH`, `CTCSS DCS`, `Radio Set`, `APRS Set`) стоковой V0.27 без дампа,
  `check_smoke.py` (все 7 таблиц проверены), регрессия **8/8** попиксельно совпала.

### Этап 21 — профилирование скорости и генератор демо-GIF (`tools/make_demo_gif.py`)

- **Профилирование (`run.py --profile 40`):** сняты профили `Stock V0.27` (37.0 с на 3.0 с эмуляции, 308 205 px) и
  `nicAI950` (30.5 с на 5.0 с, 92.5% времени — цикл ожидания `0x80084D8`). Экспериментальный hook для циклов
  заливки/блита LCD в стоке дал несовпадение пикселей (`408 797` vs `308 205`) при минимальном потенциале
  выигрыша (~2.5% CPU по профилю) и был откачен чисто.
- **`tools/make_demo_gif.py`:** чистый (0BSD, Pillow) сборщик анимированных GIF-презентаций из скриншотов LCD
  с подписями и масштабированием nearest-neighbor.
- Собран `docs/media/stock-fonts-demo.gif` (главный экран и меню стоковой V0.27 со всеми 7 подменными шрифтами).
- **Проверки:** `check_smoke.py` (29 Python-файлов, **100 чистых файлов**), регрессия **8/8** попиксельно совпала.

### Этап 22 — трассировка чтений `W25qFlash.TraceReads` и проверка загрузчика `--boot` в `hw_lint`/`preflight`

- **`emu/models/W25qFlash.cs`:** добавлена опциональная (выключена по умолчанию) трассировка диапазонов чтения
  `0x03`/`0x0B` (`TraceReads`, `TraceMin`, `TraceMax`): одна строка `W25Q: read 0x... +len` на транзакцию CS,
  автоматически охватывает и побайтовое, и `BulkRead`-чтение. На стоковой `V0.27` из 768 байт окна
  `0x00F000..0x00F2FF` за 3.0 с загрузки прочитано всего **40 байт** в 4 диапазонах (`0x00F0E0 +1`, `0x00F200 +7`,
  `0x00F230 +16`, `0x00F240 +16`).
- **`tools/caltrace.py`:** переведён на `TraceReads`, добавлены поле `read_ranges` в отчётах и флаг `--all-blocks`.
  Теперь грубый проход автоматически пропускает непрочитанные 16-байтные блоки (4 блока вместо 48 на стоковой `V0.27`).
- **`tools/hw_lint.py` и `tools/preflight.py`:** добавлен флаг `--boot` (и `boot=1` / `has_bootloader` в Web API
  `/api/check` и `/health`): загружает прошивку через реальный стоковый загрузчик и проверяет `PC >= 0x08003000`.
- **Проверки:** `preflight.py hello.btf --boot --ptt` (`OK bootloader_handoff`, `PC=0x8003808`, `0 FAIL`),
  битый образ без тега `0x7E0` (`FAIL static_header`, `FAIL bootloader_handoff`, `PC=0x80022d2`, `rc=1`),
  `check_smoke.py` (**ALL SMOKE CHECKS PASSED**, 29 Python-файлов), регрессия **8/8** попиксельно совпала.

### Этап 23 — `hello-rt950` v2 (живой `ADC1` VBAT + `BK4829` TX / 1750 Гц), `make_bundle.py --sha256` и smoke-тесты этапа 22

- **`examples/hello-rt950/main.c` v2:** добавлены чтение напряжения батареи `ADC1` ch1 (`PA1` → `VBAT: 7808 mV`
  в `UART4` и на LCD) и 3-проводная запись в `BK4829 #0` при удержании PTT (146.520 МГц, `REG_36=0xAA3F`,
  `REG_37=0x9F1F`, `TONE1=1750 Гц`, `REG_30=0xBFF3`) с чистым возвратом в RX при отпускании. Сборка под
  `-Wall -Wextra -Werror`: `mcu.bin` **4 620 Б**, `hello.btf` **6 144 Б**.
- **`tests/scenarios/hello_starter.json` и `examples/hello-rt950/README.md`:** расширены проверками `VBAT:`,
  `TX HIGH bias=170`, `T1=1750.0` и возврата в `RX`.
- **`tools/make_bundle.py`:** добавлен флаг `--sha256` (создаёт файл контрольной суммы `<out>.sha256`).
- **`tools/check_smoke.py`:** добавлены проверки парсера `caltrace.py` для `W25Q: read` и защиты `hw_lint.py`
  при отсутствии `bootloader.bin`.
- **Проверки:** `preflight.py hello.btf --ptt` (**`PREFLIGHT PASS: 0 FAIL, 0 WARN`**), `preflight.py hello.btf --boot --ptt`
  (`OK bootloader_handoff`, `OK ptt_tx`, `OK ptt_release`, `0 FAIL`), `hello_starter.json` (**9/9 PASS**),
  `stage15_rf_and_power.json` (**16/16 PASS**), `make_bundle.py --sha256` (OK), `check_smoke.py`
  (**ALL SMOKE CHECKS PASSED**), регрессия **8/8** попиксельно совпала.

### Этап 24 — сквозной FT8-сценарий `ft8_stream`, чекбокс `--boot` в Web UI `preflight.py` и обновление roadmap

- **`emu/scenario.py` + `tests/scenarios/pocketfox_ft8_decode.json`:** добавлен шаг `ft8_stream` (на лету
  синтезирует FT8 WAV через `emu/ft8gen.py` и подаёт в `adc1`, без бинарных WAV в git). Сценарий
  `pocketfox_ft8_decode.json` прошёл на PocketFox 0.9.5 (**`SCENARIO PASS`**): на `UART4` и на экране
  получен чистый декод **`D 12:00:30  11 +0.1 1000 CQ UB3BIJ KO85`**.
- **`tools/preflight.py`:** в drag-and-drop Web UI добавлен двуязычный (RU/EN) чекбокс `--boot`, который
  автоматически показывается, если `GET /health` возвращает `has_bootloader: true`, и передаёт `&boot=0|1`
  в `POST /api/check`.
- **`docs/roadmap.md`, `README.md`, `README.ru.md`:** синхронизированы возможности этапов 22–24.
- **Проверки:** Web UI `/health` + `bootWrap` (OK), `check_smoke.py` (**101 чистый файл, 5 сценариев**),
  регрессия **8/8** попиксельно совпала.

### Этап 25 — инспектор/diff SPI-флеша (`tools/spi_inspect.py`) и шаг `aprs_stream` в `scenario.py`

- **`tools/spi_inspect.py`:** чистый (0BSD, stdlib) инструмент анализа и сравнения образов SPI-флеша:
  карта занятых (не-`0xFF`) диапазонов с аннотацией известных зон калибровки и 7 таблиц шрифтов,
  `--hexdump` и `--diff before.img after.img` (по секторам 4 КБ и байтовым ханкам, `--fail-on-diff`, `--json`).
  Проверен вживую на `spi-fonts.img` (13/4096 занятых секторов, все 7 таблиц шрифтов размечены).
- **`emu/scenario.py`:** добавлен декларативный шаг `aprs_stream` (на лету синтезирует 1200-бод AFSK AX.25
  UI APRS WAV через `tools/aprsgen.py` и подаёт в `adc1 Stream` или по эфиру в `bk0 SignalAudio` при указании `mhz`).
- **`tools/check_smoke.py`:** добавлен тест #17 для `spi_inspect.py` и валидации схемы `aprs_stream`.
- **Проверки:** живой прогон `aprs_stream` (`scen_aprs.wav`, 23 284 Б, 55 байт AX.25, `SCENARIO PASS`),
  `check_smoke.py` (**30 Python-файлов, 102 чистых файла**), регрессия **8/8** попиксельно совпала.

### Этап 26 — `W25qFlash.Dump` / счётчики записи, шаг `spi_dump` и MCP-инструменты SPI

- **`emu/models/W25qFlash.cs`:** добавлены счётчики `ProgramBytes` и `EraseOps`, метод `Summary()` и
  поблочная выгрузка живого SPI-флеша `Dump(path)` (чанки по 64 КБ). Поведение по умолчанию не изменилось.
- **`emu/scenario.py`:** добавлен шаг `spi_dump` (`{"op": "spi_dump", "out": "after.img"}`) для снимков
  SPI-флеша в любой момент сценария.
- **`emu/mcp_server.py`:** добавлены инструменты `spi_dump` и `spi_trace_reads` для ИИ-агентов.
- **Проверки:** сквозной живой тест `spi_dump` → `WriteDoubleWord 0x7000F200 0x11223344` → `spi_dump` →
  `spi_inspect.py --diff` (ровно **4 байта** в секторе `0x00F000`, смещение `0x00F200`, `Calibration / battery gauge`),
  `check_smoke.py` (**ALL SMOKE CHECKS PASSED**), регрессия **8/8** попиксельно совпала.

### Этап 27 — скачивание PNG и живого SPI-флеша из Web UI (`/spi-dump`) и обновление `docs/for-agents.md`

- **`emu/webui.py`:** добавлены потокобезопасный эндпоинт `GET /spi-dump` (`spi2.spiFlash Dump` через очередь
  монитора), скачивание экрана `GET /lcd.png?download=1`, телеметрия `SPI` (`spi2.spiFlash Summary` в `/state`
  и интерфейсе) и двуязычные кнопки **Save PNG / Save SPI** (**Скачать PNG / Скачать SPI**).
- **`docs/for-agents.md`:** актуализированы ограничения (опциональная просадка/разряд АКБ и 7 подменных шрифтов)
  и таблица MCP-инструментов этапами 14–26 (`battery_dynamic`, `tx_power`, `speaker_state`, `power_enforce`,
  `power_switch`, `si_audio_status`, `bk_interference`, `spi_dump`, `spi_trace_reads`).
- **Проверки:** живой HTTP-тест `webui.py` (`STATE SPI: size=16777216`, `/lcd.png?download=1` → 14 710 Б,
  `/spi-dump` → 16 777 216 Б), `check_smoke.py` (**ALL SMOKE CHECKS PASSED**), регрессия **8/8** попиксельно совпала.

### Этап 28 — визуальный diff скриншотов LCD (`tools/screen_diff.py`) и автоподключение к `regress.py`

- **`tools/screen_diff.py`:** чистый (0BSD, Pillow) инструмент сравнения двух скриншотов LCD: число и доля
  изменившихся пикселей, bounding box, готовая команда `lcd WatchRect ... @who.txt` и 3-панельный PNG
  **`Before | Diff | After`** с подсветкой различий и жёлтой рамкой bbox (`--out`, `--json`, `--fail-on-diff`).
- **`emu/regress.py`:** при расхождении эталона автоматически сохраняет `emu/out/regress-<case>/diff.png` и
  выводит число изменившихся пикселей.
- **`tools/check_smoke.py`:** добавлен тест #18 (точное число пикселей, bbox, `WatchRect` и размер 3-панельного PNG).
- **Проверки:** живой CLI-тест на `stock.png`/`hiram.png` (`IDENTICAL rc=0`, `307200/409600 px rc=1`),
  `check_smoke.py` (**31 Python-файл, 103 чистых файла**), регрессия **8/8** попиксельно совпала.

### Этап 29 — визуальный assert (`assert_screen_matches`) в `scenario.py` и `fwunpack.py --inspect`

- **`emu/scenario.py`:** добавлена проверка `assert_screen_matches` (`ref`, `max_diff_pct`, `diff_out`):
  снимает экран LCD, сравнивает с эталоном через `tools/screen_diff.py` и при расхождении автоматически
  сохраняет 3-панельный `Before | Diff | After` PNG.
- **`tools/fwunpack.py`:** добавлен режим только для чтения `--inspect` (`--json`) для `.ffw`, `.btf` и
  сырых `.bin` (размер, ключ, SP, reset, теги `0x3E0`/`0x7E0`, SHA-256, SPI-файлы, проблемы без записи на диск).
- **`tools/check_smoke.py`:** добавлен тест #19 (`fwunpack.py --inspect --json` на валидном `.btf` и битом `.bin`
  без `0x7E0`, плюс валидация схемы `assert_screen_matches`).
- **Проверки:** живой тест `assert_screen_matches` (идентичный экран `PASS 0.0000%`, после PTT `FAIL 13.9427%`,
  `42 832 px`, создан `ptt_mismatch.png`), `fwunpack.py --inspect` (OK), `check_smoke.py`
  (**ALL SMOKE CHECKS PASSED**), регрессия **8/8** попиксельно совпала.
