# karingbee-local

> Агентам: [проверка данных и правила сопровождения](docs/AGENTS.md). Полная перезагрузка сервера и роутера запрещена.

Локальная замена облака UBPet для умного кошачьего лотка **KaringBee C10**
(он же Airrobo / UBTech, `apis-ru.airrobo-home.com`).

Один Python-процесс изображает облако вендора: принимает DNS-запросы, REST и
MQTT/IM, расшифровывает отчёты лотка о посещениях, считает вес и длительность
визита, пишет записи в `state.json` и отдаёт их в `lotok`
(отдельный веб-интерфейс + Android + FastAPI, версия 2.0.14).

Лоток после этого не обращается в интернет: все его запросы к
`apis-ru.airrobo-home.com` / `apis-eu.airrobo-home.com` обслуживает ваш сервер.

> English version: [README.en.md](README.en.md)

## Что работает

| Что | Как |
|---|---|
| Загрузка лотка без облака | boot-запросы REST (`timestamp`, `robot-login`, `queryMemberList`, `im/login`, `cat/info`, `notify/config`, `box/config`) отвечает `local.py` |
| Постоянная связь | MQTT/TLS :21000 — локальный брокер, пересылает сообщения между лотком и `lotok` |
| Состояние, режим, команды | MQTT `1021` (состояние), `1019` (уборка/разравнивание), `1024` (отчёты состояния) |
| Посещения | MQTT `1025`: вес кота (field 8, `float32`), длительность, время входа; запись в `state.json` |
| Лента lotok | `lotok` опрашивает локальный `POST /catbox-server/web/box/record/new` и показывает «Посещение туалета · 4,10 кг · 2 мин 24 с» |
| Автозапуск | systemd-юнит `lotok-local.service` + watchdog DNAT на роутере |

## Чего нет

* Камеры, видео, облачных «отчётов здоровья» — вендор просто не отдаёт это по
  тем же каналам, что мы воспроизводим.
* Надёжного определения кота по морде/метке нет: `local.py` выбирает
  ближайший `baseWeight` из `cat/info` по измеренному весу. При похожем весе
  он может ошибиться — тогда кота назначают вручную в lotok. Поле 6
  (`catInfoId`) для выбора не используем: в наблюдениях оно не всегда
  согласовывалось с ручными назначениями.
* Если перезапустить `local.py` посреди визита, незакрытый визит теряется
  (`OPEN_VISIT` в памяти).
* Прошивка лотка не обновляется: он больше не видит апдейт-сервер вендора.

## Архитектура

```
KaringBee C10 (192.168.1.100)
  ├─ DNS  :53       ── router DNAT ─────▶ 192.168.1.10:53     local.py DNS
  ├─ HTTPS :443     ── server REDIRECT ──▶ 192.168.1.10:8443   local.py REST
  └─ MQTT/TLS :21000 ────────────────────▶ 192.168.1.10:21000  local.py MQTT

lotok (Docker, 172.25.0.2)
  └─ extra_hosts apis-ru/apis-eu → 192.168.1.10
     + SSL_CERT_FILE=.../local-ca.crt        ──▶ то же самое (REST 8443, MQTT 21000)
```

* **DNS.** `local.py` отвечает `server_ip` на A-запросы `apis-ru.airrobo-home.com`
  и `apis-eu.airrobo-home.com`, остальные DNS-запросы пересылает роутеру.
  Лоток не проверяет TLS-сертификат (самоподписанный принимает), `lotok`
  проверяет — ему ставим локальный CA через `SSL_CERT_FILE`.
* **MQTT.** Настоящее облако маршрутизирует сообщения по IM-конверту (`to_uid`),
  а не по имени топика. Локальный брокер просто отдаёт каждый PUBLISH всем
  остальным подписчикам.
* **Посещения.** Лоток шлёт `1025` раз в ~10 с. Пока кот внутри, в теле есть
  поле 8 (`fixed32`, float) — вес кота в кг. Когда кот вышел, поле 8
  пропадает; по этому моменту закрывается запись. `cid` из IM-конверта —
  время входа (мс). Запись: `eventTime = cid`, `weight = field8`,
  `costTime = длительность`, `eventType = 3` (иначе `lotok` её не показывает —
  `VISIT_EVENT_TYPES = {3, 21}`).
  Если при открытом визите пришёл `1025` с другим `cid` и весом, начинается
  новый визит: предыдущий закрывается и записывается, а не перезаписывается
  (пустого отчёта между визитами может не быть).

## Быстрый старт

```bash
git clone https://github.com/phaeton87/karingbee-local.git /opt/lotok-local
cd /opt/lotok-local
cp config.example.json config.json     # заполнить: адреса, serial, uid, коты
$EDITOR config.json
./tools/gen-certs.sh 192.168.1.10      # или свои cert.pem/key.pem/ca.pem

chmod +x scripts/redirect.sh
cp scripts/lotok-local.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now lotok-local
tail -f /opt/lotok-local/monitor.log
```

Роутер (Keenetic + Entware): положить `router/watch.sh` в `/opt/watch.sh`
(поправить два IP внутри), `router/S56lotok-watch` в `/opt/etc/init.d/`,
запустить `/opt/etc/init.d/S56lotok-watch start`.

`lotok` — добавить в его `docker-compose.yml`:

```yaml
    extra_hosts:
      - "apis-ru.airrobo-home.com:192.168.1.10"
      - "apis-eu.airrobo-home.com:192.168.1.10"
    volumes:
      - /opt/lotok-local/ca.pem:/usr/local/share/ca-certificates/local-ca.crt:ro
    environment:
      - SSL_CERT_FILE=/usr/local/share/ca-certificates/local-ca.crt
      - LOTOK_REST_REFRESH_SECONDS=15
```

и пересоздать контейнер: `docker compose up -d --force-recreate lotok`.

Потом перезагрузить лоток. В `monitor.log` пойдут `DNS ...`, `REST ...`,
`MQTT PUBLISH ... risp_cmd': 1024`; после визита — `VISIT recorded`.
Подробно: [docs/SETUP.md](docs/SETUP.md).

## Файлы

| Файл | Назначение |
|---|---|
| `local.py` | DNS :53, MQTT/TLS :21000, HTTPS :8443, разбор `1025`, `state.json` |
| `ubpet_wire.py` | самодостаточный декодер protobuf IM/RISP (без зависимостей) |
| `config.example.json` | шаблон конфига (все поля с пояснениями в доке) |
| `tools/gen-certs.sh` | генерирует `ca.pem`, `cert.pem`, `key.pem` с SAN на хосты вендора |
| `scripts/lotok-local.service` | systemd-юнит сервера |
| `scripts/redirect.sh` | iptables REDIRECT `:443 → :8443` для лотка и контейнера lotok |
| `router/watch.sh` | Keenetic-совместимый watchdog DNAT `:53 → server:53` |
| `router/S56lotok-watch` | init-скрипт Entware для `watch.sh` |
| `docs/SETUP.md` | пошаговая установка, значения конфига, проверка, откат |
| `docs/PROTOCOL.md` | разобранный протокол: REST, MQTT/IM/RISP, `1025`, команды |
| `docs/AGENTS.md` | краткая шпаргалка для агентов, что проверять и где ошибиться |
| `tests/` | юнит-тесты декодера (`python3 -m unittest`) |

## Данные, которые остаются вашими

`config.json` (серийный номер, uid, клички и вес котов), `state.json`,
`monitor.log`, сертификаты и ключи — не в репозитории: они в `.gitignore`.
В репозитории — только код и документация, без серийных номеров и адресов.

## Лицензия

MIT, см. `LICENSE`. Проект не аффилирован с UBTech / Airrobo / KaringBee.
Используйте на своём устройстве и на свой страх и риск: лоток остаётся без
облачных обновлений и официальной поддержки вендора.
