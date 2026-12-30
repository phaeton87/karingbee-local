# Установка karingbee-local

Пошаговая инструкция: от пустого сервера до лотка, который работает без облака
вендора. Проверено на Ubuntu 26.04 (сервер) + Keenetic (роутер) + KaringBee C10
(прошивка `main_v1.1.0.x`) + lotok 2.0.14 в Docker.

## 0. Что нужно и какие адреса использованы

* Linux, systemd, `iptables`, OpenSSL 3 и Python 3 для подготовительного скрипта.
  Для отдельной сборки нужны Cargo, Rust 1.93, pkg-config и заголовки OpenSSL.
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

Соберите и проверьте релиз по [README](../README.md). Установите исполняемый
файл `karingbee-local` в каталог службы. Рядом должны находиться `scripts/redirect.sh`
и файлы конфигурации. Только для новой установки подготовьте `config.json`
по образцу `config.example.json`. Для обновления сохраняйте старые пути,
состояние, ключи и сертификаты. Нужен доступ к файлам только у службы.
Штатный путь установки — `/opt/lotok-local`.

## 2. config.json

`config.json` — ваши данные, он не коммитится (`.gitignore`).

| Поле | Что это | Где взять |
|---|---|---|
| `server_ip` | LAN-адрес сервера: на нём шлюз слушает DNS и отвечает им на запросы `apis-*.airrobo-home.com` | ваш адрес |
| `router_ip` | DNS-сервер LAN, куда пересылать остальные DNS-запросы | обычно IP роутера |
| `device_ip` | IP лотка — источник, которому разрешён `:443 → :8443` | DHCP / админка роутера |
| `lotok_container_ip` | IP контейнера lotok в docker-сети (или пусто, если lotok нет) | `docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' lotok` |
| `serial` | серийный номер лотка | приложение вендора, этикетка, или `/data/lotok.db` → таблица `devices` |
| `user_uid`, `device_uid` | идентификаторы пользователя и устройства | существующий локальный конфиг |
| `bind_ip` | адрес HTTPS и MQTT, необязательный | по умолчанию все локальные IPv4-интерфейсы |
| `cats` | массив котов: `catInfoId`, `nickname`, `weight`, `baseWeight`, `isSure`, `userId` | ответ `/catbox-server/app/cat/info`; в lotok — таблица `pets` |
| `wifi_name` | просто поле `wifiName` в `box/config` | любое значение |
| `gmt_timezone`, `timezone_offset_seconds` | часовой пояс в `box/config` | `GMT+03:00` / `10800` |
| `state_path`, `log_path`, `cert_path`, `key_path` | пути к данным и TLS | оставьте `/opt/lotok-local/...` |
| `box` | счётчик контейнера: `boxUseTimes` (стартовое значение, переживает переход с облака), `boxFullMax` (по умолчанию 50), `boxFullAlert` (по умолчанию 25) | стартовое значение — то, что показывал lotok до перехода; дальше шлюз считает входы в уборку/разравнивание и хранит счётчик в `state.json` |
| `dns_port`, `mqtt_port`, `rest_port` | порты (необязательно) | по умолчанию 53 / 21000 / 8443 |

`baseWeight` — обычный вес кота из `cat/info`; по нему шлюз и выбирает
кота (ближайший к измеренному `field 8`). Поле 6 (`catInfoId`) в наблюдениях
не всегда согласовывалось с ручными назначениями, поэтому на него не
полагаемся; при похожем весе возможна ошибка — исправить её можно вручную
в lotok. В `cats` важны как минимум `catInfoId`, `nickname`, `baseWeight`.

`zgo_app_id` / `zgo_app_sign` — необязательные константы из ответа `im/login`
вендорского приложения. Если не заданы, шлюз вернёт пустые строки;
проверено, что лоток и lotok этого не замечают. В примере их нет.

## 3. Сертификаты для новой установки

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
* `lotok` проверяет, поэтому ему устанавливаем `ca.pem`:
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
пакеты в шлюз на сервере.

Keenetic + Entware:

1. Скопируйте `router/watch.sh` в `/opt/watch.sh` и отредактируйте в нём
   `DEVICE_IP` и `SERVER_IP` (можно задавать переменными окружения).
2. Скопируйте `router/S56lotok-watch` в `/opt/etc/init.d/S56lotok-watch`.
3. Запустите: `/opt/etc/init.d/S56lotok-watch start`.

Каждые 10 секунд `watch.sh` проверяет оба правила и их порядок относительно
раннего выхода XKeen для исключённых клиентов. Для работы только в домашней сети
используйте индивидуальную политику Keenetic «Без доступа в Интернет».
Проверяйте доступность локального сервера именно с этого устройства.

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

## 7. Проверка

До переключения проверьте конфигурацию с `karingbee-local --check`.
Команда не занимает порты и не создаёт файлов. При обновлении она должна
сообщить `state=existing` и ожидаемое число записей. Ключи, состояние и
резервные копии храните вне репозитория.

После переключения сверяйте строки `DNS MQTT REST ready`, `MQTT CONNECT`,
`MQTT SUBSCRIBE` и `MQTT PUBLISH risp_cmd=1024` в `monitor.log`, свежесть
телеметрии, счётчик, историю и настоящее наблюдаемое посещение. Полные
запросы, MQTT-пакеты и идентификаторы не попадают в журнал.

## 8. Откат на Python

Сначала дождитесь завершения визита и цикла. Остановите только экземпляр
шлюза и верните прежний unit. Сохраните актуальные `state.json`, TLS и
конфигурацию. Запускать две версии с одним файлом одновременно нельзя.
После переключения проверьте историю, число использований и свежесть
телеметрии. Резервную копию данных восстанавливайте только при повреждении
файла и после сверки с записями, поступившими после неё.

## 9. Частые проблемы

| Симптом | Причина | Что делать |
|---|---|---|
| `lotok` не стартует после ребута: `error mounting ... not a directory` / `No such file` | в volume путь из `/tmp`, а `/tmp` — tmpfs и пропал | перенести `ca.pem` в `/opt/lotok-local` и поправить `docker-compose.yml` |
| 502 на странице входа | контейнер `lotok` не запущен | `docker compose up -d`, `docker logs lotok` |
| Лоток после включения ничего не шлёт | нет DNS-подмены/TCP-сессии | проверить `iptables -t nat -L PREROUTING -n -v` на роутере; перезагрузить лоток |
| В логе `REST unknown ...` | не хватает stub-ответа в шлюзе | проверить обработчик в `src/api.rs`; форма ответа видна по вендорскому приложению |
| В ленте только уборки, нет посещений | `eventType` не 3 (или 21) | шлюз: `eventType: 3`; проверить запись в `state.json` |
| Визит записан не тому коту | сработал выбор по `baseWeight` (похожий вес или устаревший вес в `cat/info`) | поправить `baseWeight` котов в `config.json` и назначить кота вручную в lotok; `weight` в записи — измеренный вес |
| Открытый визит не виден в истории | отчёт о выходе ещё не поступил | проверить `pending_visit` через `--check` и свежесть телеметрии |
| Правила DNAT исчезают | NDMS сбрасывает свои таблицы | `watch.sh` должен работать (init.d), перезапустить |
| `ExecStartPre` падает с `Bad argument '||'` | в unit нельзя shell-операторы | `redirect.sh` — отдельный скрипт (уже так) |
| Ошибка TLS у lotok | CA не установлен / `SSL_CERT_FILE` не задан | проверить volume + env, пересоздать контейнер |
| systemd `203/EXEC` | файлы в другом месте | поправить пути в юните |

## 10. Безопасность

* Держите порты 53/21000/8443 и сертификаты только в LAN; не пробрасывайте
  их наружу. Это MITM-сервер для вашего собственного лотка.
* `config.json`, `state.json`, `monitor.log`, `*.pem`, `*.key` — приватные,
  они в `.gitignore`. Не публикуйте их.
* Проект не аффилирован с UBTech/Airrobo/KaringBee. Лоток перестаёт получать
  официальные обновления прошивки.
