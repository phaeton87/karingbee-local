# Установка karingbee-local

Пошаговая инструкция: от пустого сервера до лотка, который работает без облака
вендора. Проверено на Ubuntu 26.04 (сервер) + Keenetic (роутер) + KaringBee C10
(прошивка `main_v1.1.0.x`) + lotok 2.0.14 в Docker.

## 0. Что нужно и какие адреса использованы

* Linux-сервер с root, systemd, `python3` ≥ 3.10, `iptables`, `openssl`.
* Роутер с iptables (проверено: Keenetic + Entware; подойдёт любой Linux-роутер,
  где можно добавить DNAT-правило).
* Лоток KaringBee C10 в той же локальной сети.
* Необязательно: `lotok` 2.0.14 в Docker — веб-интерфейс и Android-приложение.

Дальше в примерах используются такие адреса — подставьте свои:

| Роль | Адрес | Где задаётся |
|---|---|---|
| сервер | `192.168.1.10` | `server_ip` в `config.json` |
| лоток | `192.168.1.100` | `device_ip` в `config.json`, `watch.sh` |
| роутер (DNS) | `192.168.1.1` | `router_ip` в `config.json` |
| контейнер lotok | `172.25.0.2` | `lotok_container_ip` в `config.json` |

`device_ip` лотка закрепите за ним (статический DHCP-резерв): от этого адреса
зависят правила DNAT/REDIRECT и он не должен меняться.

## 1. Файлы

```bash
git clone https://github.com/phaet87/karingbee-local.git /opt/lotok-local
cd /opt/lotok-local
cp config.example.json config.json
chmod 600 config.json
```

Путь `/opt/lotok-local` использован в systemd-юните и в примерах ниже. Если
кладёте в другое место — поправьте пути в `scripts/lotok-local.service` и
`scripts/redirect.sh`.

## 2. config.json

`config.json` — ваши данные, он не коммитится (`.gitignore`).

| Поле | Что это | Где взять |
|---|---|---|
| `server_ip` | LAN-адрес сервера: на него `local.py` биндит DNS и отвечает им на запросы `apis-*.airrobo-home.com` | ваш адрес |
| `router_ip` | DNS-сервер LAN, куда пересылать остальные DNS-запросы | обычно IP роутера |
| `device_ip` | IP лотка — источник, которому разрешён `:443 → :8443` | DHCP / админка роутера |
| `lotok_container_ip` | IP контейнера lotok в docker-сети (или пусто, если lotok нет) | `docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' lotok` |
| `serial` | серийный номер лотка | приложение вендора, этикетка, или `/data/lotok.db` → таблица `devices` |
| `user_uid` | uid вашего аккаунта в IM вендора (число) | `from_uid` у сообщений lotok в `monitor.log`; поле `userId` в ответе `queryMemberList` |
| `device_uid` | uid лотка в IM (число) | `to_uid` сообщений lotok, или `data.uid` из ответа `im/login` |
| `cats` | массив котов: `catInfoId`, `nickname`, `weight`, `baseWeight`, `isSure`, `userId` | ответ `/catbox-server/app/cat/info`; в lotok — таблица `pets` |
| `wifi_name` | просто поле `wifiName` в `box/config` | любое значение |
| `gmt_timezone`, `timezone_offset_seconds` | часовой пояс в `box/config` | `GMT+03:00` / `10800` |
| `state_path`, `log_path`, `cert_path`, `key_path` | пути к данным и TLS | оставьте `/opt/lotok-local/...` |
| `box` | счётчик контейнера: `boxUseTimes` (стартовое значение, переживает переход с облака), `boxFullMax` (по умолчанию 50), `boxFullAlert` (по умолчанию 25) | стартовое значение — то, что показывал lotok до перехода; дальше `local.py` считает входы в уборку/разравнивание и хранит счётчик в `state.json` |
| `dns_port`, `mqtt_port`, `rest_port` | порты (необязательно) | по умолчанию 53 / 21000 / 8443 |

Если lotok уже работал с облаком, значения удобно взять из его базы:

```bash
docker exec lotok python3 - <<'EOF'
import sqlite3
c = sqlite3.connect('/data/lotok.db')
print('devices:', c.execute('select serial, name from devices').fetchall())
print('pets:', c.execute('select cat_info_id, name, weight_kg from pets').fetchall())
EOF
```

`baseWeight` — обычный вес кота из `cat/info`; по нему `local.py` и выбирает
кота (ближайший к измеренному `field 8`). Поле 6 (`catInfoId`) в наблюдениях
не всегда согласовывалось с ручными назначениями, поэтому на него не
полагаемся; при похожем весе возможна ошибка — исправить её можно вручную
в lotok. В `cats` важны как минимум `catInfoId`, `nickname`, `baseWeight`.

`zgo_app_id` / `zgo_app_sign` — необязательные константы из ответа `im/login`
вендорского приложения. Если не заданы, `local.py` вернёт пустые строки;
проверено, что лоток и lotok этого не замечают. В примере их нет.

## 3. Сертификаты

```bash
cd /opt/lotok-local
./tools/gen-certs.sh 192.168.1.10
# -> ca.pem, ca.key, cert.pem, key.pem
```

Скрипт создаёт локальный CA (`ca.pem`) и серверный сертификат
(`cert.pem`, `key.pem`) с SAN на `apis-ru.airrobo-home.com`,
`apis-eu.airrobo-home.com` и IP сервера. Храните `key.pem` и `ca.key` в тайне,
`chmod 600`.

* Лоток (mbedTLS) **не проверяет** сертификат сервера — самоподписанный принимает.
  Для него достаточно `cert.pem`/`key.pem`.
* `lotok` (Python urllib) проверяет, поэтому ему устанавливаем `ca.pem`:
  монтируем в контейнер и задаём `SSL_CERT_FILE` (шаг 6).

Можно сгенерировать и своим openssl — тогда проследите, чтобы SAN совпадал,
а `ca.pem` был корнем для `cert.pem`.

## 4. systemd и серверные правила

```bash
chmod +x /opt/lotok-local/scripts/redirect.sh
cp /opt/lotok-local/scripts/lotok-local.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now lotok-local
systemctl status lotok-local
tail -n 20 /opt/lotok-local/monitor.log
```

`scripts/redirect.sh` читает `config.json` и добавляет два правила NAT на самом сервере
(до nginx, порт 443 занят им):

```
PREROUTING -s <device_ip>        -p tcp --dport 443 -j REDIRECT --to-ports 8443
PREROUTING -s <lotok_container_ip> -p tcp --dport 443 -j REDIRECT --to-ports 8443
```

Они идемпотентны: если правило уже есть, повторно не добавляется.
Юнит вызывает `redirect.sh` в `ExecStartPre` при каждом старте/рестарте.
Если пересоздали Docker-сеть и IP контейнера изменился — поправьте
`lotok_container_ip` в `config.json` и `systemctl restart lotok-local`.

Проверить, что слушает:

```bash
ss -lntp | grep -E ':(53|21000|8443) '
iptables -t nat -L PREROUTING -n -v | grep -E '8443|443'
```

## 5. Роутер: подмена DNS для лотка

Нужно, чтобы DNS-ответ для `apis-ru.airrobo-home.com` и
`apis-eu.airrobo-home.com` указывал на сервер. Мы делаем это DNAT-ом: лоток
по-прежнему спрашивает роутер (`192.168.1.1:53`), а роутер переадресует эти
пакеты в `local.py` на сервере.

Keenetic + Entware:

1. Скопируйте `router/watch.sh` в `/opt/watch.sh` и отредактируйте в нём
   `DEVICE_IP` и `SERVER_IP` (можно задавать переменными окружения).
2. Скопируйте `router/S56lotok-watch` в `/opt/etc/init.d/S56lotok-watch`.
3. Запустите: `/opt/etc/init.d/S56lotok-watch start`.

`watch.sh` каждые 10 секунд проверяет правила для UDP и TCP :53 и добавляет
их заново, если NDMS их сбросил (Keenetic это любит). Проверка:

```bash
iptables -t nat -L PREROUTING -n -v | grep 192.168.1.100
```

Alternative: те же две записи можно оформить как статические DNS-записи на
роутере (если он умеет задавать свои ответы для доменов) или DNS-сервером
вроде dnsmasq. Важно, чтобы оба имени вендора отвечали адресом сервера.

## 6. lotok в Docker

В `/opt/lotok/docker-compose.yml` сервису `lotok` добавьте:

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

* `extra_hosts` перекрывает DNS внутри контейнера: обе вендорские клички
  ведут на сервер.
* `ca.pem` — корневой сертификат для проверки TLS; `SSL_CERT_FILE` на него
  указывает. **Не кладите монтируемый файл в `/tmp`** — это tmpfs, после
  перезагрузки docker не сможет смонтировать путь. Только постоянный путь
  (у нас `/opt/lotok-local/ca.pem`).
* `LOTOK_REST_REFRESH_SECONDS` — как часто lotok опрашивает записи. В настройке
  было 90 с; мы поставили 15 с, чтобы визит появлялся почти сразу.

Затем:

```bash
cd /opt/lotok
docker compose up -d --force-recreate lotok
docker logs --tail 50 lotok
```

В логах должно появиться `cloud connection restored` и успешный backfill истории.
Проверьте, что в контейнере виден наш CA:

```bash
docker exec lotok env | grep SSL_CERT_FILE
```

Если lotok запущен не в Docker — просто добавьте оба имени в `/etc/hosts` и
экспортируйте `SSL_CERT_FILE=/opt/lotok-local/ca.pem` для его процесса.

## 7. Перезагрузка лотка и проверка

Лоток держит старую DNS-привязку, пока жива его TCP-сессия. Проще всего —
перезагрузить лоток. (Опытный путь: сбросить conntrack/сессию на роутере.)

После включения лотка:

```bash
tail -f /opt/lotok-local/monitor.log
```

Должно идти по цепочке:

1. `DNS apis-ru.airrobo-home.com 1`
2. `REST ... GET /v1/client-auth-service/api/timestamp`
3. `REST ... /user-service-rest/v2/robot-login`, `queryMemberList`
4. `REST ... POST /v1/ubtechinc-im-manager/im/login`
5. `MQTT CONNECT`, `MQTT SUBSCRIBE ...`
6. `REST ... /catbox-server/app/cat/info`, `notify/config`, `box/config`
7. каждые ~5 с `MQTT PUBLISH ... 'risp_cmd': 1024`
8. когда кот зайдёт и выйдет — `VISIT recorded {...}` и запись появится в lotok.

Если нужно проверить, что лоток больше не ходит в облако, на роутере:

```bash
tcpdump -i br0 -n host 192.168.1.100
```

Он должен видеть только трафик к `192.168.1.10` (и обычные служебные бродкасты).

## 8. Откат

```bash
systemctl disable --now lotok-local                       # остановить сервер и снять REDIRECT
/opt/etc/init.d/S56lotok-watch stop                       # остановить watchdog DNAT
rm /opt/etc/init.d/S56lotok-watch /opt/watch.sh
iptables -t nat -D PREROUTING -s 192.168.1.100 -p udp --dport 53 -j DNAT --to-destination 192.168.1.10:53
iptables -t nat -D PREROUTING -s 192.168.1.100 -p tcp --dport 53 -j DNAT --to-destination 192.168.1.10:53
cd /opt/lotok && cp docker-compose.yml.bak docker-compose.yml && docker compose up -d --force-recreate lotok
```

И перезагрузить лоток, чтобы он снова получил DNS облака (либо сбросить его
сессию через conntrack).

## 9. Частые проблемы

| Симптом | Причина | Что делать |
|---|---|---|
| `lotok` не стартует после ребута: `error mounting ... not a directory` / `No such file` | в volume путь из `/tmp`, а `/tmp` — tmpfs и пропал | перенести `ca.pem` в `/opt/lotok-local` и поправить `docker-compose.yml` |
| 502 на странице входа | контейнер `lotok` не запущен | `docker compose up -d`, `docker logs lotok` |
| Лоток после включения ничего не шлёт | нет DNS-подмены/TCP-сессии | проверить `iptables -t nat -L PREROUTING -n -v` на роутере; перезагрузить лоток |
| В логе `REST unknown ...` | не хватает stub-ответа в `local.py` | добавить путь в `handle_rest`; форма ответа видна по вендорскому приложению |
| В ленте только уборки, нет посещений | `eventType` не 3 (или 21) | `local.py`: `eventType: 3`; проверить запись в `state.json` |
| Визит записан не тому коту | сработал выбор по `baseWeight` (похожий вес или устаревший вес в `cat/info`) | поправить `baseWeight` котов в `config.json` и назначить кота вручную в lotok; `weight` в записи — измеренный вес |
| После рестарта сервера визит не записался | `OPEN_VISIT` в памяти, рестарт посреди визита | не рестартовать во время визита; в будущем — персист |
| Правила DNAT исчезают | NDMS сбрасывает свои таблицы | `watch.sh` должен работать (init.d), перезапустить |
| `ExecStartPre` падает с `Bad argument '||'` | в unit нельзя shell-операторы | `redirect.sh` — отдельный скрипт (уже так) |
| Ошибка TLS у lotok | CA не установлен / `SSL_CERT_FILE` не задан | проверить volume + env, пересоздать контейнер |
| `python3: can't open file '/opt/lotok-local/local.py'` | файлы в другом месте | поправить пути в юните |

## 10. Безопасность

* Держите порты 53/21000/8443 и сертификаты только в LAN; не пробрасывайте
  их наружу. Это MITM-сервер для вашего собственного лотка.
* `config.json`, `state.json`, `monitor.log`, `*.pem`, `*.key` — приватные,
  они в `.gitignore`. Не публикуйте их.
* Проект не аффилирован с UBTech/Airrobo/KaringBee. Лоток перестаёт получать
  официальные обновления прошивки.
