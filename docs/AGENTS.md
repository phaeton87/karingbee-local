# Шпаргалка для агента (и для человека, который повторяет)

Коротко: что проверять руками, а не додумывать, и на чём мы уже обожглись.

## Что где

| Что | Где |
|---|---|
| рабочий сервис | `/opt/lotok-local/local.py` (+ `ubpet_wire.py`, `config.json`) |
| лог всего трафика | `/opt/lotok-local/monitor.log` |
| записи посещений | `/opt/lotok-local/state.json` → `records` |
| systemd | `lotok-local.service`, `systemctl status/restart lotok-local` |
| правила `:443 → :8443` | `/opt/lotok-local/scripts/redirect.sh`, `iptables -t nat -L PREROUTING -n -v` |
| DNAT DNS на роутере | `/opt/watch.sh`, `router/S56lotok-watch`, `iptables -t nat -L PREROUTING -n -v` |
| «как вендор видит протокол» | этот репозиторий, `docs/PROTOCOL.md`; в lotok — `server/app/ubpet/{im,risp,mqtt_wire}.py` |
| БД lotok | контейнер `lotok`, файл `/data/lotok.db`: `events`, `pets`, `devices` |

## Обязательные проверки после изменений

```bash
systemctl is-active lotok-local
tail -n 20 /opt/lotok-local/monitor.log            # DNS/REST/MQTT идут?
grep -a "1024" /opt/lotok-local/monitor.log | tail -1   # лоток жив
grep -a "VISIT recorded" /opt/lotok-local/monitor.log | tail -3
iptables -t nat -L PREROUTING -n -v | grep -E '443|8443'
```

На роутере:

```bash
ps | grep watch.sh
iptables -t nat -L PREROUTING -n -v | grep <device_ip>
```

Полный тест: перезагрузить сервер → сервис `active`; перезагрузить роутер →
`watch.sh` поднялся, DNAT есть; перезагрузить лоток → прошёл boot по REST
(`timestamp → queryMemberList → im/login → cat/info → notify/config → box/config`)
→ `MQTT PUBLISH ... 1024`; покормить кота → `VISIT recorded` → в lotok
появилась запись в ленте.

## Грабли, на которые мы уже наступали

* **`eventType` в записи должен быть 3** (или 21). С 0 lotok показывает
  только уборки: он фильтрует `VISIT_EVENT_TYPES = {3, 21}`.
* **Вес — field 8, `fixed32` float (wire type 5), не field 7 и не double.**
  Пустое тело `1025` = 32 байта, без field 6/7/8. Поле 6 (catInfoId) —
  всегда одно и то же число (catInfoId первого кота), коту не соответствует; выбирать кота по
  ближайшему `baseWeight` из `cat/info`.
* **`cid`** в IM-конверте — время входа: `eventTime = int(cid.split('+')[0])`.
* **`OPEN_VISIT` в памяти**: рестарт `local.py` посреди визита — визит
  потерян. Не перезапускать сервис, пока кот в лотке.
* **`/tmp` — tmpfs.** После ребута всё, что там лежало, исчезает. Держать
  только в `/opt/lotok-local` (так было: `docker compose up` упал, потому что
  volume `ca.pem` указывал в `/tmp/monitor`; или отвалившийся `lotok` → 502
  на логине).
* **Keenetic NDMS сбрасывает iptables.** Поэтому `watch.sh` раз в 10 с
  проверяет и добавляет DNAT заново. Запуск — из `/opt/etc/init.d/S56lotok-watch`
  (папка `ndm-custom.d` у нас не сработала).
* **`ExecStartPre` в systemd — не shell.** `... || ...` даёт
  `Bad argument '||'`. Логика добавления правил вынесена в `redirect.sh`.
* **Лоток кэширует IP из DNS.** После смены DNS-ответа недостаточно
  перезапустить `local.py`: нужна перезагрузка лотка или сброс сессии
  (`conntrack -D -s <device_ip>` — но и тогда он может подключаться к кэшу
  без DNS).
* **Порт 443 на сервере занят nginx** → local.py слушает 8443, а `:443`
  заворачивается через `iptables -t nat ... REDIRECT` для двух источников:
  лотка и контейнера lotok. Правила надо добавлять в `PREROUTING`, а не в
  `FORWARD` (`FORWARD`-правила давали 0 счётчиков — трафик шёл через bridge
  мимо них).
* **lotok проверяет TLS, лоток — нет.** Для lotok нужен `SSL_CERT_FILE` +
  volume с `ca.pem`; для лотка достаточно `cert.pem`/`key.pem`.
* **Правки `.env`/`docker-compose.yml`** применяются только после
  `docker compose up -d --force-recreate lotok` (перезапуск может не перечитать).
* **`LOTOK_REST_REFRESH_SECONDS`** (по умолчанию 90 с) — интервал опроса
  записей; мы поставили 15 с. После рестарта проверьте `docker exec lotok env`.
* **`state.json` перечитывается** в `/catbox-server/web/box/record/new` —
  не держите записи только в памяти: пишем в файл при каждом `VISIT recorded`.
* **Не придумывать данные.** Вес 5.1 в ранней проверке был фейком — сверяйте
  с сырым hex: `struct.unpack('<f', bytes.fromhex('66668640'))[0] == 4.2`.
* **`cat/info` кличку** нужно брать из конфига: если в `cats` осталась старая
  опечатка в `nickname` — lotok покажет её в UI.
* **DNS DNAT** делается для UDP и TCP :53. Проверять оба.
* После импорта/обновления lotok может перезаписать записи — проверять
  `SELECT kind, ts FROM events ORDER BY ts DESC LIMIT 5` в `/data/lotok.db`.

## Быстрый тест декодера

```bash
python3 -m unittest discover -s tests -v
python3 ubpet_wire.py <hex-строка>   # расшифровать MQTT payload
```

Ожидаемый `1025` с котом: `risp_cmd: 1025`, `risp_body_hex` → field 8 →
`struct.unpack('<f', …)` ≈ 4.1…4.3.
