# Протокол KaringBee C10 / UBPet

Что известно о протоколе лотка KaringBee C10 (UBPet, `apis-ru.airrobo-home.com`,
прошивка `main_v1.1.0.x`, приложение `CatLitterBoxOverseasEu/2.1.12`).
Всё снято на своём устройстве: пассивным tcpdump на роутере и подменой
облака на самоподписанном TLS-сервере. Неизвестные поля помечены «неизвестно».

## 1. Общая картина

* У лотка **нет входящих портов**: полный скан 1–65535 пуст. Он только клиент.
* После загрузки он делает DNS-запрос `A apis-ru.airrobo-home.com`, затем
  открывает **одно постоянное TCP-соединение на :21000** (MQTT поверх TLS,
  SNI `apis-ru.airrobo-home.com`) и REST-запросы на `:443`.
* В установившемся режиме только MQTT: PINGREQ/PINGRESP каждые ~30 с и
  сообщения состояния/веса. REST в это время не используется (никаких
  «загрузок визитов» нет — визиты приходят по MQTT).
* Сертификат: `*.airrobo-home.com` (DigiCert/GeoTrust). Лоток (mbedTLS)
  **не проверяет цепочку** — принимает наш самоподписанный сертификат.
* MQTT-брокер вендора **маршрутизирует по IM-конверту** (`to_uid`), а не по
  MQTT-топику. Поэтому локальный брокер просто раздаёт PUBLISH всем остальным
  подписчикам (лоток ↔ lotok).

## 2. REST при загрузке

Порядок запросов устройства (наблюдён после перезагрузки):

| # | Метод и путь | Назначение / заметки |
|---|---|---|
| 1 | `GET /v1/client-auth-service/api/timestamp` | серверное время: `{"timestamp": 1790000000}` |
| 2 | `GET /user-service-rest/v2/robot-login` | встречается не на каждой загрузке (видели при проксировании реального облака) |
| 3 | `GET /user-service-rest/v2/robot/common/queryMemberList?serialNumber=<serial>` | `[{userId, isAdmin:1, ...}]` — владелец |
| 4 | `POST /v1/ubtechinc-im-manager/im/login` c телом `{"loginType":"IM","type":1}` | выдаёт MQTT-доступы и uid лотка |
| 5 | `GET /catbox-server/app/cat/info?serialNumber=<serial>&userId=<uid>` | список котов |
| 6 | `GET /catbox-server/app/notify/config?serialNumber=<serial>` | настройки уведомлений |
| 7 | `GET /catbox-server/app/box/config?serialNumber=<serial>&userId=<uid>` | конфиг лотка, Wi-Fi, часовой пояс, auto-clean |

### 2.1. `im/login` — главный ответ

`POST /v1/ubtechinc-im-manager/im/login`, тело `{"loginType":"IM","type":1}`
(`type:1` — устройство, `type:2` — клиент/приложение, `type:2` видит lotok):

```json
{
  "code": 0, "msg": "success", "currentTimes": 1790000000000,
  "data": {
    "uid": "<device_uid>",
    "mqttUserName": "...", "mqttPassword": "...",
    "subTopic": "im/msg/receive/<32 hex>",
    "pubTopic": "im/msg/send/<32 hex>",
    "clientId": "im@<32 hex>",
    "refreshToken": "<32 hex>",
    "url": "ssl://apis-eu.airrobo-home.com:21000",
    "zgoAppId": "...", "zgoAppSign": "..."
  }
}
```

* Креды генерируются заново на каждую загрузку; вендор их не хранит.
* `uid` лотка отличается от `uid` аккаунта (`user_uid`): например `100002` и
  `100001` соответственно.
* `url` в реальном ответе указывал на `apis-eu...` — поэтому в DNS надо
  подменять **оба** имени (`apis-ru` и `apis-eu`).

### 2.2. Прочие ответы

* `cat/info` → `{"code":0,"success":true,"data":[{catInfoId, userId, nickname, weight, baseWeight, isSure}, ...]}`.
  `weight` и `baseWeight` в кг (в нашем случае 4.1 и 4.3).
* `notify/config` → массив `{notifyConfigId, type, openSwitch, timeHour, timeMinute, period}`.
* `box/config` → `{configId, serialNumber, wifiName, gmtTimeZone, offsetSeconds,
  sensorSwitch, lazyTime, ...}` (все поля см. в `local.py`; лотку они нужны
  в основном чтобы пройти загрузку).
* `robot-login` → `{"token": ..., "expireAt": ..., "refreshToken": ..., "user": {"userId": ...}}`.

### 2.3. Что дергает lotok (приложение / веб)

`/user-service-rest/v2/user/login` (PUT), `/user-service-rest/v2/robot/common/device/list`,
`/v1/ubtechinc-im-manager/im/friends`, `/v1/ubtechinc-im-manager/im/online/device/?sn=...`,
`/catbox-server/web/cat/info`, `/catbox-server/box/config/allConfig`,
`/catbox-server/box/config/box-use-times/`, `/catbox-server/app/deodorant-block/status`.

Записи:

```
POST /catbox-server/web/box/record/new
{"eventTime":"0","serialNumber":"<serial>","size":30,"messageType":0}
```

`messageType: 0` — записи посещений (`data.records`), `messageType: 1` — служебные
события устройства (у нас пусто). Запись посещения:

```json
{"eventTime": 1790000000000, "catInfoId": 1001, "weight": 4.1,
 "costTime": 144, "eventType": 3, "serialNumber": "..."}
```

`eventType = 3` — распознанный кот, `21` — неопознанный. **lotok показывает в
ленте только `eventType` 3 и 21** (`VISIT_EVENT_TYPES = {3, 21}`) — если
поставить 0, запись в БД есть, а в UI её нет.

#### Счётчик контейнера

```
GET /catbox-server/box/config/box-use-times/?serialNumber=<serial>
{"code": 0, "data": {"boxUseTimes": 50, "boxUseTimesResetTime": <ms>,
                     "boxFullMax": 50, "boxFullAlert": 25, "percentage": 100}}
PUT /catbox-server/box/config/box-use-times/reset   {"boxUseTimes": 0, "serialNumber": "..."}
```

В вендорском облаке счётчик ведёт сервер; в локальной версии он хранится в
`state.json` (`box`) и растёт на **входе** в режим уборки (`w_mode 2`) или
разравнивания (`w_mode 3`), виденном в отчётах `1021`/`1024`. Начальное
значение задаётся секцией `box` в `config.json` (например, 50 — значение,
пережившее переход с облака). `percentage = boxUseTimes * 100 / boxFullMax`.
Если отвечать пустым `{}`, lotok получает `uses = null` и плитку контейнера
не показывает.

## 3. MQTT транспорт

* `CONNECT`: `clientId = im@<id>`, `username = mqttUserName`, `password = mqttPassword`.
* После CONNECT лоток `SUBSCRIBE im/msg/receive/<id>`, `PUBLISH im/msg/send/<id>`
  (у lotok свои id из своего `im/login`).
* Лоток также публикует логи: `im/log/opration_main_v1.1.0.4/<serial>` с
  payload версии (`v1.1.0.4`) и `im/log/core_bin_*` (дампы). Их можно игнорировать.
* QoS 0. PINGREQ/PINGRESP каждые ~30 с. Брокер должен отвечать
  CONNACK (0x20 0x02 0x00 0x00), SUBACK (0x90 0x03 <pid> 0x01), PINGRESP (0xD0 0x00).
* Всё, что дальше, — один и тот же protobuf-конверт IM, верхний уровень:

| поле | тип | значение |
|---|---|---|
| 1 | string | `cid` — id сообщения; у `1025` это `<ms>+<суффикс>` — время входа кота |
| 2 | string | `gid` |
| 3 | varint | `created_at_ms` |
| 4 | string | `from_uid` (лоток `100002` → lotok `100001`, и наоборот) |
| 5 | string | `to_uid` |
| 6 | varint | `message_type` (не всегда) |
| 7 | bytes | `message_content` |
| 8 | string | `protocol_version` — `1.0.1` |

`message_content`: поле 1 = `"custom"`, поле 2 = Any
(`1 type_url = type.googleapis.com/google.protobuf.BytesValue`,
`2 value = BytesValue`, в нём `1 command_proto`).

`command_proto`: поле 1 = `command_protype` = 2 (RISP), поле 2 = `risp_frame`.

## 4. RISP кадр

```
0xDB | header_len | header (protobuf) | crc8(header) | body[dataLen] | crc8(body)
```

Заголовок — protobuf, varint-поля:

| поле | имя | смысл |
|---|---|---|
| 1 | `dev` | 0x02 — AIRPET (лоток) |
| 2 | `cmd` | 0x3FB (1019) операция; 0x3FD (1021) all-state; 0x400 (1024) state report; 0x401 (1025) вес |
| 4 | `dataLen` | длина body |
| 5 | `attr` | 1 запрос, 2 ответ, 6 отчёт/нотификация |
| 7 | `seq` | номер запроса/ответа |

CRC8: полином `0x07`, init `0`, xorout `0x55` (CRC-8/APP). Считается отдельно
от header и от body. Проверять CRC можно, но наш `local.py` не проверяет —
это только для отладки.

### 4.1. Состояние: `1021` и `1024`

`1021` (0x3FD) — запрос all-state: пустое тело, `attr=1`. Ответ: `attr=2`,
тело — varint-поля `ALL_STATE`:

| поле | имя | значения |
|---|---|---|
| 1 | `w_mode` | 0 idle, 1 reset, 2 clean, 3 smooth, 4 clear, 5 rakeup |
| 2 | `w_state` | 0 idle(PENDING), 1 running, 2 block, 3 paused |
| 3 | `w_cause` | код причины |
| 4..17 | toilet/foreign/weigh/lid/motor/key/object/camera/... state | |
| 18 | `timestamp` | unix, секунды |
| 19 | `weigh_sensor` | |
| 20 | `led_state` | |

Пример тела ответа: `1001185a9001bff6a3d906` → `w_state=1, w_cause=90,
timestamp=<время>`. (Отсутствующее поле 1 = 0 = idle.)

`1024` (0x400) — периодический/событийный отчёт состояния, `attr=6`, тело того же
вида: `w_mode`, `w_state`, `w_cause`, `timestamp`. Приходит каждые ~5 с (в том
числе без кота), а также при сменах режима (уборка, разравнивание).

Особенность прошивки: после включения/обрыва связи она присылает
`w_state=1 (running)` при `w_mode=0 (idle)` — это не работа; lotok это учитывает.

### 4.2. Команда: `1019` (0x3FB)

`attr=1`, тело: `field1=op_mode`, `field2=op_state`.
Значения: `op_mode`: 1 = clean, 3 = smooth; `op_state`: 1 = start, 2 = pause, 3 = resume.

| Команда lotok | op_mode | op_state | тело |
|---|---|---|---|
| `start_clean_up` | 1 | 1 | `08 01 10 01` |
| `pause_clean_up` | 1 | 2 | `08 01 10 02` |
| `resume_clean_up` | 1 | 3 | `08 01 10 03` |
| `start_flatten` | 3 | 1 | `08 03 10 01` |
| `pause_flatten` | 3 | 2 | |
| `resume_flatten` | 3 | 3 | |

Ответ устройства на `1019` — `attr=2`, пустое тело. Дальше идут `1024`-отчёты
со сменой `w_mode`/`w_state`.

## 5. `1025` — вес и посещения (главное)

`1025` = 0x401, `attr=6`, приходит ~каждые 10 с. **Тело — protobuf, но не RISP-заголовок.**

Пример (кот внутри, 42 байта; serial заменён на выдуманный `AA000000000000000`):

```
0a 11 <17 байт serial>        field 1  string   serialNumber (AA000000000000000)
10 80 d8 c1 a2 8c 34         field 2  varint   timestamp, мс (1790000000000)
20 1f                        field 4  varint   31 (неизвестно, константа)
28 a1 8d 06                  field 5  varint   100001 — userId
30 e9 07                     field 6  varint   1001 — catInfoId (для выбора кота не используем)
38 3d                        field 7  varint   61 (неизвестно; только при коте)
45 66 66 86 40               field 8  fixed32  float32 = 4.2 кг — ВЕС КОТА
```

Полностью (пример): `0a1141413030303030303030303030303030301080d8c1a28c34201f28a18d0630e907383d4566668640`.

* **field 8 (`wire type 5`, little-endian float32) — вес кота в кг.**
  Это не сумма «лоток + кот»: пустой лоток field 8 не присылает вообще
  (тело 32 байта, только поля 1,2,4,5), а с котом приходит 4.15 / 4.3 кг,
  что совпадает с `baseWeight` из `cat/info`.
  Пустое тело: `0a1141413030303030303030303030303030301080d8c1a28c34201f28a18d06` (32 байта).
* field 6 — `catInfoId` из `cat/info`. В разных сериях наблюдений он вёл
  себя по-разному: иногда оставался id первого кота, иногда менялся вместе
  с весом, но не всегда совпадал с ручными назначениями. Поэтому как
  достоверный идентификатор он не используется: `local.py` выбирает
  ближайший `baseWeight` (при похожем весе может ошибиться — исправляют
  вручную в lotok).
* `field 7` появляется только с котом; смысл не выясняли (в расчётах не используем).
* `cid` из IM-конверта (например `1790000000000+123456`) — время входа кота:
  `eventTime = int(cid.split('+')[0])`.
* Пока кот внутри, лоток шлёт `1025` с полями 6–8 и одним и тем же `cid`.
  Когда кот вышел — приходит `1025` без поля 8 (и с новым `cid`) — это сигнал
  закрыть визит: `costTime = now - время_первого_1025_с_этим_cid`.
* `1025` с полем 8 и новым `cid`, пришедший при открытом визите, тоже значит
  смену кота: предыдущий визит надо закрыть и записать, а не перезаписать.
  Пустого отчёта между двумя визитами может не быть.

Запись, которую из этого делает `local.py` (идёт в lotok через REST):

```json
{"eventTime": 1790000000000, "catInfoId": 1001, "weight": 4.1,
 "costTime": 144, "eventType": 3, "serialNumber": "..."}
```

`to_uid` у `1025` в захвате — `110103` (не uid пользователя; не знаем, что это за
адрес — наш брокер и так рассылает всем подписчикам).

## 6. Как это снималось

1. На роутере пассивный `tcpdump -i br0 -w dump.pcap host <device_ip>`:
   видно DNS-запрос `apis-ru.airrobo-home.com` → один IP:21000 и т.д.
2. DNS отдавался свой: подменили A-ответ на адрес сервера (на роутере DNAT :53
   на наш DNS-сервер). Слушали TLS-сертификатом для `*.airrobo-home.com`
   (самоподписанный) на :443/:21000 — трафик удалось расшифровать.
3. REST-запросы логгировали и отвечали заглушками, пока устройство не пошло
   по всей цепочке загрузки; непонятные пути возвращали `{"code":0,"data":{}}`.
4. MQTT читали байты и декодировали protobuf вручную (см. `ubpet_wire.py`).
5. Сверяли `1025` при пустом лотке и при коте: лишние поля 6/7/8 = кот.
6. Проверяли команды `1019` из lotok и наблюдали `1024`/`1021`-ответы.
7. Для веса: поймали `1025` при коте (4.15 / 4.3), сверили с `cat/info`.

Полезно: SNI в ClientHello приходит как `apis-ru.airrobo-home.com`; `im/login`
из настоящего облака отдавал `url = ssl://apis-eu...` — подменять нужно оба
домена. `conntrack -D` убивает текущую сессию и устройство переподключается
(может без нового DNS — кэшированный IP).

## 7. Открытые вопросы

* Смысл field 4 и field 7 в `1025`, `w_cause` коды.
* Зачем `1025` адресуется на `to_uid 110103`.
* Кто и когда шлёт `1021` кроме lotok (у нас — только lotok).
* `robot-login`: не вызывается на каждой загрузке (видели один раз).
* Обновления прошивки и камера — не исследованы.
