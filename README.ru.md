<p align="center"><img src="docs/media/hero.png" alt="UB3BIJ RT-950 Pro Emulator" width="100%"></p>

<h1 align="center">UB3BIJ · Эмулятор RT-950 Pro</h1>

<p align="center">
<b>Настоящие прошивки Radtel RT-950 Pro — на компьютере, без рации.</b><br>
Экран, кнопки, сигналы «в эфире», звук на вход, запись того, что рация передаёт.<br>
<i>Ничего не надо прошивать, в эфир ничего не уходит.</i>
</p>

<p align="center"><a href="https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/releases/latest/download/rt950-emulator-windows.zip"><b>⬇ Скачать для Windows</b></a> (устанавливать ничего не нужно: распаковать и запустить <code>start.bat</code>)<br>
<a href="docs/ru/00-bystryj-start.md"><b>Как запустить за пять минут</b></a></p>

<p align="center"><a href="https://ub3bij.ru/rt950/"><b>🌐 Страница проекта: ub3bij.ru/rt950</b></a></p>

<p align="center">💋 Новое: <a href="https://github.com/ARKIVE-SU/ub3bij-rt950-firmware/blob/main/README.ru.md"><b>UB3BIJ, моя розовая прошивка для этой рации</b></a>. Киньте её <code>.ffw</code> на эмулятор или <a href="https://ub3bij.ru/firmware/ru/">понажимайте в браузере</a></p>

<p align="center"><a href="README.md">English</a> · <a href="docs/ru/00-bystryj-start.md">Быстрый старт</a> · <a href="docs/user-guide.md">Руководство (EN)</a> · <a href="docs/hardware-map.html">Карта железа</a> · <a href="docs/for-agents.md">Для ИИ-агентов (EN)</a> · <a href="docs/ru/05-zhurnal.md">Журнал работ</a></p>

---

> [!WARNING]
> **Проект в разработке.** Эмулятор молодой (первая публикация — декабрь 2026) и развивается открыто.
> Он уже запускает восемь разных прошивок и расшифровывает настоящие записи FT8 из эфира, но многие узлы рации
> смоделированы ровно настолько, насколько это нужно прошивкам. Готовые части выкладываются сюда по мере
> готовности.

## Что это

**Radtel RT-950 Pro** — портативная рация на процессоре **Artery AT32F403A** (Cortex-M4F, 1 МБ flash, до 224 КБ
ОЗУ) с двумя радиочипами **Beken BK4829**, приёмником **Skyworks SI4732**, цветным экраном **ST7789V** и SPI-памятью
**W25Q128**. Для неё пишут прошивки: заводская Radtel, Ferrite, Hiram / RAD950, PocketFox (FT8), BARA,
[CEC Dock](https://github.com/phdlee/RT950-AppStore) со своим магазином приложений, nicFW / nicAI950, RadMod и другие.

Этот проект — **эмулятор всей рации** на платформе [Renode](https://renode.io). Он берёт **тот же файл, который вы
бы прошили** в рацию (`.btf` / `.ffw`), и запускает его на виртуальной RT-950 Pro: процессор выполняет настоящие
команды прошивки, а каждый чип, с которым она общается, — это модель, которая отвечает так же, как железо.

## Кому это нужно

| Кто вы | Что даёт эмулятор |
|---|---|
| **Автор прошивки** | Запуск своей сборки без прошивки рации. Найти, почему прошивка падает при старте, пройти её отладчиком GDB, найти код, который рисует пиксель, проверить изменение интерфейса на всех версиях одной командой. Проверять логику передачи, **не выходя в эфир**. |
| **ИИ-агент**, который пишет прошивку (или тот, кто им управляет) | Замкнутый цикл без железа: собрал → запустил → прочитал экран (PNG), журнал UART, звук передачи (WAV) → исправил. **MCP-сервер** (`emu/mcp_server.py`) даёт агенту живой эмулятор как набор инструментов: запуск, кнопки, PTT, сигналы в эфире, экран картинкой. Честно о возможностях и границах — в [For AI agents](docs/for-agents.md). |
| **Тестировщик, CI** | `emu/regress.py` прогоняет все прошивки по сценарию и сравнивает экраны попиксельно. |
| **Исследователь** | Журнал каждого обращения к периферии, каждой команды SPI-flash, каждой записи в регистры BK4829. |
| **Радиолюбитель** | Посмотреть меню прошивки до того, как шить; [снять копию своей рации по Bluetooth](docs/user-guide.md#your-own-radios-data-without-a-cable) (заводская прошивка, только чтение), поправить каналы таблицей или CSV из CHIRP и увидеть результат в эмуляторе; показать прошивку на большом экране; понять, как рация устроена внутри. |

Рацию эмулятор **не заменяет**: радиочипы — поведенческие модели (уровень сигнала и шумодав есть, демодуляции нет),
и время внутри идёт не такт в такт.

## Что работает

| Прошивка | Что умеет в эмуляторе |
|---|---|
| **Hiram** (RAD950-Mode, сборка с передачей) | Мастер настройки → главный экран с тремя VFO; кнопки и боковые клавиши; **S-метр растёт**, когда в «эфир» поставлен сигнал; **передача по PTT** (регион US), звук передачи записывается; меню; писк кнопок в WAV. |
| **PocketFox 0.9.5** (FT8) | Работает на 240 МГц с 224 КБ ОЗУ; **расшифровывает настоящие записи FT8** (4 станции из 5 в тестовом файле ft8_lib, пропускает только сигнал −16 дБ); время ставится через его консоль. Пишет «no SSB patch» (патч SI4732 не эмулируется). |
| **Ferrite 0.9.14, 0.9.17, 0.9.18** | Проходит самопроверку процессора, flash, BK4829, SI4732; мастер настройки, меню, справка по кнопкам; **передача по PTT** на 145,500, если в памяти есть калибровка (0.9.17, 0.9.18). |
| **RAD950** | Мастер настройки. |
| **nicAI950** | Главный экран, батарея 7,59 В. |
| **BARA 2.0.0, 2.3.2** | Главный экран с каналами, S-метр, меню, диапазоны, Scope. С версии 2.2 прошивка состоит из двух файлов, `.btf` и `.ext.bin`: эмулятору нужны оба. Для FT8 и SSB нужна заплатка SSB из BARA App, раздавать её мы не можем. |
| **Заводская V0.27, V0.29** | Главный экран и меню, кнопки работают. Фирменные шрифты лежат в SPI-памяти рации (публичного дампа нет), но `tools/make_stock_fonts.py` теперь рисует все **7 подменных таблиц** (крупные/мелкие цифры, обычные и для выбранной полосы, + 3 ASCII-шрифта меню) — частоты и меню полностью читаемы без дампа. |
| **RadMod V1.0 Alpha2** | Как заводская. |
| **CEC Dock** beta 0.5 (прошивка 1.9) | Оформление, меню со значками, настройки и **магазин приложений**: стартовая страница ставит приложения, оформления и клавиатуры из каталога автора, и они работают: 112 из 113 приложений декабрьского каталога запущены и отвечают на кнопки (игры с 3D идут со скоростью 0,6–1 от настоящей). CEC Digital **расшифровывает FT8** из WAV. |
| **PocketFox 1.0.0-rc1, Ferrite XL, BARA для BT-9000, Monkey Talkie JL1, Dipole, rt950-community** | Самые новые выпуски на 25 декабря 2026: включаются, рисуют экран и проходят проверку перед прошивкой. Дальше не проверяли. |

## Быстрый старт

**Windows, одним щелчком:** скачайте `rt950-emulator-windows.zip` со страницы [Releases](https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/releases/latest),
распакуйте и запустите `start.bat`. Python и Renode внутри, устанавливать ничего не нужно. В браузере откроется
стартовая страница: нажмите «Прошивки нет, показать пример» или перетащите туда файл `.btf` / `.ffw`. Чужих прошивок в архиве нет,
только наш маленький пример.
Ссылка «Каналы рации таблицей» на этой странице снимает копию рации по Bluetooth, правит каналы и показывает их в
эмуляторе. В рацию она ничего не пишет. Кнопка «проверить» рядом с прошивкой ищет в ней проблемы до того, как её шить.
Ссылка «Приложения для CEC Dock» открывает магазин приложений. Рация в эмуляторе помнит настройки, кнопка «сброс» их забывает.
Что-то не так? Кнопка «Сообщить о проблеме» в окне рации собирает архив для
[письма нам](https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/issues): ваши слова, экран, последние кнопки и журнал, без личных файлов.

**Из исходников:**

```bash
# Единая точка входа (все команды: python rt950.py --help)
python rt950.py setup --install
python rt950.py check firmware.btf --ptt --html r.html
python rt950.py webui work/hiram-tx/mcu.bin --fast
python rt950.py inspect firmware.btf

# Или напрямую через скрипты:
pip install pillow numpy scipy
python tools/fwunpack.py hiram-tx.ffw                    # -> work/hiram-tx/mcu.bin, spi.img
python emu/run.py work/hiram-tx/mcu.bin --seconds 6 --then "1|shot"
python emu/webui.py work/hiram-tx/mcu.bin                # и открыть http://127.0.0.1:8950
```

Renode 1.17.1 (портативная сборка) — в `tools-bin/renode_1.17.1-portable/`, либо путь в переменной `RENODE`.
Подробно: [быстрый старт по-русски](docs/ru/00-bystryj-start.md), [из исходников (EN)](docs/getting-started.md).

## Ограничения (честно)

- Скорость: на компьютере 2012 года (AMD FX-8350) десять проверенных прошивок идут от 1,0 (BARA) до 8 раз быстрее реального
  времени на главном экране (веб-панель держит 100%) и в 1,3–3,3 раза быстрее, когда кнопки нажимают без остановки.
  Эмулятор запускается около 7 с, первые секунды включения идут со скоростью 0,9–4,8 от настоящей.
- Радиочасть — поведенческая модель: уровень сигнала, шумодав, признак передачи. Демодуляции нет, звук приёма
  подаётся из WAV.
- Не потактовая точность: задержки-ожидания нарочно заканчиваются быстрее.
- **Нет** USB, выполнения SSB-патча SI4732 (загрузка эмулируется), зарядки.
- **Новое (декабрь 2026):** исправлены `AfterFall`-тайминг чтения BK4829 и хранение `CTC1`/`CTC2`, добавлены CDCSS/DCS (Golay 23,12), VOX (`MicLevel`), DTMF и FSK RX/TX FIFO (`SendDtmf`/`SendFsk`/`FskTxHex`), генератор **APRS 1200 бод AFSK WAV** (`tools/aprsgen.py`), KISS TNC / AX.25 клиент `tools/kiss_probe.py`, живой синтезатор тонов `adc1 Tone`/`Tone2`, датчик гарнитуры и аудиотракт `board Accessory`/`AudioRoute`, генератор и анализатор аудио **tonegen.py / wavinfo.py** (Goertzel, DTMF), лаунчеры `start-webui.bat` / `start-webui.sh`, убраны предупреждения `At32GpioPort` по входным пинам, добавлены GPS NMEA-0183 (`USART3`, `PA8`), Bluetooth (`USART1`, `PB9`), TCP-мосты `--uart4-port` / `--bt-port` + `tools/cps_probe.py` (чтение, `--dump`, `--write-file`; живой CPS-обмен со стоковой V0.27 проверен), **две рации в одном виртуальном эфире** (`emu/link_radios.py` — параллельный lockstep, `--fast`, `--uart-a`/`--uart-b`, `--assert-link`, `--json`, несущая, CTCSS, уровень RX дБм, WAV), **звук из эфира** (`bk0 SignalAudio` → автоподача WAV в `adc1` при открытии шумодава), **SI4732 RDS** (`0A`/`2A`) и виртуальные станции с поиском (`si Station`), прогон JSON-сценариев `emu/scenario.py` (включая шаги `ft8_stream`, `aprs_stream`, `spi_dump`, визуальную проверку `assert_screen_matches` и сквозной тест декодирования FT8 `tests/scenarios/pocketfox_ft8_decode.json`), профилировщик `run.py --profile`, smoke-тест `tools/check_smoke.py` и шаблон CI `tools/ci_check.yml`, быстрый путь LCD для Hiram/RAD950, профиль флеша `--flash zbit4m` (4 МБ, JEDEC `5E 40 16`), настраиваемый `si PartNumber`, телеметрия питания `board Power`, двуязычный Web UI **RU/EN** (`--host`, светодиоды TX/RX и подсветка `BL%`/`KEYBL%`, живой аудиоплеер `/audio-out`, энкодер `PB4`/`PB5`, живая консоль `UART4`, кнопки **Скачать PNG / Скачать SPI** (`/lcd.png?download=1`, `/spi-dump`, телеметрия `SPI`), DCS/DTMF/RDS/VOX, CTCSS, GPS, питание), упаковщик `tools/fwpack.py`, анализатор безопасности `tools/hw_lint.py` (включая проверку `HardFault`/`CFSR`/`HFSR` через `tools/crash_report.py`, `--ptt`, `--boot` через реальный загрузчик, `--elf` и `--screenshot`), анализатор падений `tools/crash_report.py` (разбор регистров SCB, раскрутка стека исключения, символизация через `arm-none-eabi-addr2line`), **предполётная проверка прошивок** `tools/preflight.py` (`start-preflight.bat` / `start-preflight.sh` — drag-and-drop `.btf`/`.ffw`/`.bin`, `--boot`, вердикт PASS/WARN/FAIL, автономный HTML-отчёт RU/EN со скриншотом экрана), `tools/setup_renode.py` (установка Renode 1.17.1 одной командой), `tools/ci_firmware_template.yml` и [docs/ci-for-firmware-authors.md](docs/ci-for-firmware-authors.md) (готовый CI-шаблон для авторов прошивок), `tools/caltrace.py` (дифференциальная трассировка калибровки SPI → регистры BK4829 с опциональной трассировкой диапазонов чтения `spi2.spiFlash TraceReads`), `tools/spi_inspect.py` (карта занятых секторов, аннотации, hexdump и diff образов SPI-флеша; в паре с `spi2.spiFlash Dump` и шагом `spi_dump`), `tools/trace_diff.py` (экспорт и сравнение трасс BK4829 «железо ↔ эмулятор»), `tools/screen_diff.py` (попиксельный diff скриншотов LCD, bbox, подсказка `lcd WatchRect`, 3-панельный PNG `Before | Diff | After`; автоподключение в `emu/regress.py`), `tools/make_demo_gif.py` (сборка GIF-демо из скриншотов LCD, пример: [stock-fonts-demo.gif](docs/media/stock-fonts-demo.gif)), единый CLI-лаунчер `rt950.py` (`webui`/`check`/`inspect`/`spi`/`diff`/`smoke`/`regress`/`bundle`), стартовый шаблон прошивки на C `examples/hello-rt950/` (0BSD, без SDK: LCD, интерактивная консоль `UART4` `help`/`id`/`vbat`/`rx`/`tx`/`rssi`, ID и RSSI/SQ `BK4829`, живой `ADC1` VBAT, PTT → `BK4829` TX + 1750 Гц; `preflight.py --ptt` → `0 FAIL, 0 WARN`), интерактивная карта железа `docs/hardware-map.html` (EN/RU, CC0), виртуальный динамик в Web UI (Web Audio: тоны `BK4829` `TONE1`/`TONE2` и шумодав по `PE1`), оценка мощности PA (`TxPower`/`RadioPower`), динамическая просадка/разряд батареи (`adc1 BatteryAuto`, `BatterySagMv`, `BatteryDrainMvPerSec`), опциональное отключение питания при сбросе `PA11` (`board PowerEnforce`, `PowerSwitch`), `Dockerfile`, сборщик бандла `tools/make_bundle.py` (`--sha256`), аудит чистоты `tools/audit_clean.py` и MCP-инструменты `knob` / `gps_fix` / `power_status` / `power_enforce` / `power_switch` / `battery_dynamic` / `tx_power` / `speaker_state` / `si_audio_status` / `bk_interference` / `spi_dump` / `spi_trace_reads` / `bt_status` / `bt_inject` / `signal_audio` / `rds_set` / `send_dtmf` / `send_fsk` / `fsk_tx_read`, избирательность `BK4829` (`REG_43` 12.5/25 кГц), эффект захвата `Interference`, `REG_6F` AF, а также `SI4732` `AudioStatus` (громкость/mute, SSB BFO/полоса) и `StationAudio`.
- Прошивок в раздаче нет — используйте свои файлы, под их собственными лицензиями.

## Лицензия

Всё, что написано для проекта, — под лицензией **[0BSD](LICENSE)** (код) и **[CC0](LICENSES/CC0-1.0.txt)**
(документы и картинки проекта): можно всё, даже без указания автора. Исключения отмечены в самих файлах:
`emu/ft8gen.py` (MIT, порт ft8_lib), `ref/at32f403a.svd` (Artery, через крейт at32f4xx-pac, MIT/Apache).
Снимки экранов показывают чужие прошивки — их содержимое принадлежит авторам прошивок.

<p align="center"><sub>Сделано на станции UB3BIJ, KO85, Москва · <a href="https://ub3bij.ru">ub3bij.ru</a> · 73 & 88</sub></p>
