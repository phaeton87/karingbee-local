//! Device boot, app, and web API compatibility.
use crate::{
    Gateway, VENDOR_HOSTS, now_ms, random_id,
    state::{box_payload, integer},
};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};

fn creds(app: &Gateway, device: bool) -> Result<Value> {
    let key = if device {
        "device_creds"
    } else {
        "lotok_creds"
    };
    let mut state = app.store.lock().unwrap();
    if state.data[key].as_object().is_none_or(|m| m.is_empty()) {
        let cfg = &app.cfg;
        let tid = if device {
            random_id(32)?.to_ascii_lowercase()
        } else {
            format!("lotok{}", random_id(16)?)
        };
        let uid = if device {
            &cfg["device_uid"]
        } else {
            &cfg["user_uid"]
        };
        let name = if device {
            format!("{}1221", random_id(10)?)
        } else {
            "lotokuser".into()
        };
        let value = json!({"uid":uid,"mqttUserName":name,"mqttPassword":random_id(if device{8}else{20})?,
            "subTopic":format!("im/msg/receive/{tid}"),"pubTopic":format!("im/msg/send/{tid}"),
            "clientId":format!("im@{tid}"),"refreshToken":tid,
            "url":format!("ssl://{}:{}",VENDOR_HOSTS[0],app.mqtt_port),
            "zgoAppId":cfg.get("zgo_app_id").cloned().unwrap_or(json!("")),
            "zgoAppSign":cfg.get("zgo_app_sign").cloned().unwrap_or(json!(""))});
        state.change(|data| {
            data[key] = value;
            Ok(())
        })?;
    }
    Ok(state.data[key].clone())
}

fn success(data: Value) -> Value {
    json!({"code":0,"data":data})
}
fn message(data: Value) -> Value {
    json!({"code":0,"message":"success","data":data,"success":true})
}
fn dispatch(app: &Gateway, method: &str, path: &str, input: Value) -> Result<Value> {
    let cfg = &app.cfg;
    let uid = &cfg["user_uid"];
    let device = &cfg["device_uid"];
    let serial = &cfg["serial"];
    let now = now_ms();
    Ok(match path {
        "/v1/client-auth-service/api/timestamp" => json!({"timestamp":now/1000}),
        "/user-service-rest/v2/robot-login" => json!({
            "token":random_id(32)?,"expireAt":now+86_400_000,"refreshToken":random_id(32)?,
            "user":{"userId":device,"userName":null,"userEmail":null,"userPhone":null,
                "userGender":null,"userImage":null,"countryCode":null,"nickName":null,
                "userBirthday":null,"countryName":null,"emailVerify":null,
                "pwdCreateType":null,"userExtraPhone":null,"userExtraEmail":null,
                "roleId":null,"roleName":null,"accountType":null,"isOversea":null,
                "schoolAccountSource":null,"guestIdentifier":null,
                "schoolAccountUserInfo":null,"attentionWxFlag":null}
        }),
        "/user-service-rest/v2/robot/common/queryMemberList" => json!([{"userId":uid,
            "iconPath":null,"nickname":null,"roleType":null,"isAdmin":1,"userName":null,
            "relationDate":null}]),
        "/v1/ubtechinc-im-manager/im/login" => json!({"code":0,"msg":"success","currentTimes":now,
            "data":creds(app,input["type"]==1)?}),
        "/user-service-rest/v2/user/login" => success(json!({
            "token":{"token":random_id(32)?,"refreshToken":random_id(32)?,"expireAt":now+3_600_000},
            "user":{"userId":uid}})),
        "/user-service-rest/v2/robot/common/device/list" => success(json!([{
            "serialNumber":serial,"deviceName":"KaringBee C10","online":true}])),
        "/v1/ubtechinc-im-manager/im/friends" => {
            success(json!([{"userName":serial,"userId":device}]))
        }
        "/v1/ubtechinc-im-manager/im/online/device/" => success(json!({"online":true})),
        "/catbox-server/web/cat/info" | "/catbox-server/app/cat/info" => {
            message(cfg["cats"].as_array().cloned().unwrap_or_default().into())
        }
        "/catbox-server/app/notify/config" => message(json!([
            {"notifyConfigId":null,"type":4,"openSwitch":0,"timeHour":19,"timeMinute":0,"period":null},
            {"notifyConfigId":null,"type":1,"openSwitch":0,"timeHour":null,"timeMinute":null,"period":null},
            {"notifyConfigId":null,"type":3,"openSwitch":1,"timeHour":null,"timeMinute":null,"period":null}
        ])),
        "/catbox-server/app/box/config" | "/catbox-server/box/config/allConfig" => {
            let mut state = app.store.lock().unwrap();
            let b = state.box_state(cfg)?;
            message(json!({
                "configId":43065,"serialNumber":serial,"name":"","wifiName":cfg["wifi_name"].as_str().unwrap_or(""),
                "gmtTimeZone":cfg["gmt_timezone"].as_str().unwrap_or("GMT+03:00"),
                "offsetSeconds":integer(&cfg["timezone_offset_seconds"],10800),"dst":0,
                "sensorSwitch":1,"cameraSwitch":1,"lightSwitch":null,"lazyTime":60,
                "controlBoardSwitch":0,"uplogSwitch":0,"uplogLevel":1,"videoPushFlag":1,
                "forcedUpgradeSwitch":0,"weighUnit":0,"litterType":0,"boxUseTimes":b["boxUseTimes"],
                "boxFullAlertSwitch":0,"taskConfigList":[],"disturbTimeConfigList":[],
                "lightTimeConfigList":[],"boxFunctionVOList":[],"notifyConfigList":null,
                "boxColor":null,"silenceUpgradeSwitch":1}))
        }
        "/catbox-server/box/config/box-use-times/" => {
            success(box_payload(app.store.lock().unwrap().box_state(cfg)?))
        }
        "/catbox-server/box/config/box-use-times/reset" if method == "PUT" => {
            app.store.lock().unwrap().reset_box(cfg, now)?;
            app.log("BOX counter reset");
            success(json!({}))
        }
        "/catbox-server/app/deodorant-block/status" => success(json!({})),
        "/catbox-server/web/box/record/new" => {
            let mut state = app.store.lock().unwrap();
            state.reload()?;
            let mut records: Vec<_> = state.data["records"].as_array().unwrap().iter().collect();
            if integer(&input["messageType"], 0) == 1 {
                records.clear()
            }
            let before = integer(&input["eventTime"], 0);
            if before > 0 {
                records.retain(|r| integer(&r["eventTime"], 0) < before);
            }
            records.sort_by_key(|r| std::cmp::Reverse(integer(&r["eventTime"], 0)));
            let size = integer(&input["size"], 30);
            let mut limit = match size {
                0 => 30,
                ..0 => records.len().saturating_sub(size.unsigned_abs() as usize),
                _ => size as usize,
            };
            // The only cursor the caller can send is a timestamp. Keep ties on
            // the same page, or the strict next-page filter loses their tail.
            if input.get("eventTime").is_some() && limit > 0 {
                while limit < records.len()
                    && integer(&records[limit - 1]["eventTime"], 0)
                        == integer(&records[limit]["eventTime"], 0)
                {
                    limit += 1;
                }
            }
            records.truncate(limit);
            success(json!({"records":records}))
        }
        _ => {
            app.log("REST unknown");
            success(json!({}))
        }
    })
}

async fn request<S: AsyncRead + Unpin>(io: &mut S) -> Result<(String, String, Value)> {
    let mut raw = Vec::with_capacity(4096);
    let mut block = [0; 4096];
    let (method, path, head_len, body_len) = loop {
        ensure!(raw.len() < 65536, "header too long");
        let n = io.read(&mut block).await?;
        ensure!(n > 0, "request truncated");
        raw.extend(&block[..n]);
        if !raw.windows(4).any(|w| w == b"\r\n\r\n") {
            continue;
        }
        let mut headers = [httparse::EMPTY_HEADER; 96];
        let mut req = httparse::Request::new(&mut headers);
        let httparse::Status::Complete(head) = req.parse(&raw)? else {
            continue;
        };
        let mut length = None;
        for h in req.headers.iter() {
            if h.name.eq_ignore_ascii_case("content-length") {
                ensure!(length.is_none(), "duplicate length");
                length = Some(std::str::from_utf8(h.value)?.trim().parse::<usize>()?);
            }
            ensure!(
                !h.name.eq_ignore_ascii_case("transfer-encoding"),
                "unsupported body framing"
            );
        }
        break (
            req.method.context("missing method")?.to_owned(),
            req.path
                .context("missing path")?
                .split('?')
                .next()
                .unwrap_or("")
                .to_owned(),
            head,
            length.unwrap_or(0),
        );
    };
    ensure!(body_len <= 4 * 1024 * 1024, "body too long");
    let offset = raw.len();
    if offset < head_len + body_len {
        raw.resize(head_len + body_len, 0);
        io.read_exact(&mut raw[offset..]).await?;
    }
    let body = serde_json::from_slice(&raw[head_len..head_len + body_len]).unwrap_or(json!({}));
    Ok((method, path, body))
}

pub async fn serve<S: AsyncRead + AsyncWrite + Unpin>(mut io: S, app: &Gateway) -> Result<()> {
    let (method, path, input) = request(&mut io).await?;
    let (status, value) = match dispatch(app, &method, &path, input) {
        Ok(v) => ("200 OK", v),
        Err(_) => {
            app.log("REST state error");
            ("500 Internal Server Error", json!({"code":500}))
        }
    };
    let body = serde_json::to_vec(&value)?;
    let head = format!(
        "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    io.write_all(head.as_bytes()).await?;
    io.write_all(&body).await?;
    io.flush().await?;
    app.log(&format!("REST {status}"));
    let _ = io.shutdown().await;
    Ok(())
}
