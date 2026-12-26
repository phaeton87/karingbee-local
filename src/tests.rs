use crate::{
    dns,
    state::{Store, box_payload},
    wire::Report,
};
use serde_json::{Value, json};
use std::{fs, net::Ipv4Addr};
use tempfile::tempdir;
fn cfg() -> Value {
    json!({"serial":"fixture","cats":[{"catInfoId":11,"weight":4.21},{"catInfoId":22,"baseWeight":"5.2"}],
        "box":{"boxUseTimes":50,"boxFullAlert":25,"boxFullMax":50}})
}
fn weigh(cid: &str, weight: Option<f64>) -> Report {
    Report {
        summary: json!({"risp_cmd":1025,"cid":cid}),
        weight,
    }
}
fn state(mode: u32, cmd: u32, attr: u32) -> Report {
    Report {
        summary: json!({"risp_cmd":cmd,"risp_attr":attr,"w_mode":mode}),
        weight: None,
    }
}

#[test]
fn new_visit_closes_previous_in_one_transition_even_across_restart() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("state.json");
    let mut store = Store::open(path.clone()).unwrap();
    let a = weigh("1700000000000+1", Some(4.212));
    let b = weigh("1700000030000+2", Some(5.203));
    let end = weigh("1700000150000+3", None);
    store.observe(&cfg(), &a, 8000).unwrap();
    store.observe(&cfg(), &a, 18000).unwrap();
    assert_eq!(store.data["records"], json!([]));
    let mut rebooted = Store::open(path.clone()).unwrap();
    rebooted.observe(&cfg(), &b, 38000).unwrap();
    rebooted.observe(&cfg(), &a, 39000).unwrap();
    rebooted
        .observe(&cfg(), &weigh("1700000010000+4", None), 40000)
        .unwrap();
    rebooted.observe(&cfg(), &end, 158000).unwrap();
    rebooted.observe(&cfg(), &end, 159000).unwrap();
    rebooted.observe(&cfg(), &a, 160000).unwrap();
    rebooted.observe(&cfg(), &end, 161000).unwrap();
    let final_state = Store::open(path).unwrap();
    assert!(final_state.data["_kb_visit"].is_null());
    assert_eq!(
        final_state.data["records"],
        json!([
            {"serialNumber":"fixture","catInfoId":11,"eventTime":1700000000000i64,"weight":4.21,"costTime":30,"eventType":3},
            {"serialNumber":"fixture","catInfoId":22,"eventTime":1700000030000i64,"weight":5.2,"costTime":120,"eventType":3}
        ])
    );
}
#[test]
fn transition_counter_uses_reports_and_survives_restart_and_reset() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("state.json");
    let mut store = Store::open(path.clone()).unwrap();
    assert_eq!(
        box_payload(store.box_state(&cfg()).unwrap())["percentage"],
        100
    );
    store.observe(&cfg(), &state(2, 1021, 1), 1).unwrap();
    assert_eq!(store.data["box"]["boxUseTimes"], 50);
    for mode in [0, 2, 2, 2, 0, 2, 0, 3, 3] {
        store.observe(&cfg(), &state(mode, 1024, 6), 2).unwrap();
    }
    let mut reload = Store::open(path).unwrap();
    reload.observe(&cfg(), &state(3, 1021, 2), 3).unwrap();
    assert_eq!(box_payload(&reload.data["box"])["percentage"], 106);
    reload.reset_box(&cfg(), 4).unwrap();
    reload.observe(&cfg(), &state(3, 1024, 6), 5).unwrap();
    assert_eq!(reload.data["box"]["boxUseTimes"], 0);
    assert_eq!(reload.data["box"]["boxUseTimesResetTime"], 4);
    assert_eq!(
        box_payload(&json!({"boxUseTimes":1,"boxFullMax":8}))["percentage"],
        12
    );
    assert_eq!(
        box_payload(&json!({"boxUseTimes":1,"boxFullMax":0}))["percentage"],
        Value::Null
    );
}
#[test]
fn state_retains_foreign_fields_and_existing_opaque_values() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("state.json");
    let custom:Value=serde_json::from_str(r#"{"records":[{"eventTime":41,"note":"Пример","v":0.12345678901234567890123}],"device_creds":{"private":true},"box":{"boxUseTimes":12,"extra":true},"unknown":{"future":"yes"}}"#).unwrap();
    fs::write(&path, custom.to_string()).unwrap();
    let mut store = Store::open(path.clone()).unwrap();
    store.observe(&cfg(), &state(2, 1024, 6), 2).unwrap();
    let reread = Store::open(path).unwrap();
    for key in ["records", "device_creds", "unknown"] {
        assert_eq!(reread.data[key], custom[key])
    }
    assert_eq!(reread.data["box"]["extra"], true);
    assert_eq!(reread.data["box"]["boxUseTimes"], 13);
}
#[test]
fn no_database_replacement_after_failed_read_or_update() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("state.json");
    fs::write(&path, "{\"records\":[]}").unwrap();
    let mut store = Store::open(path.clone()).unwrap();
    assert!(
        store
            .change(|data| {
                data["bad"] = json!(1);
                anyhow::bail!("cancelled")
            })
            .is_err()
    );
    assert!(store.data.get("bad").is_none());
    for invalid in [
        "",
        "{",
        "{}",
        "{\"records\":null}",
        "{\"records\":[],\"_kb_visit\":{}}",
    ] {
        fs::write(&path, invalid).unwrap();
        assert!(Store::open(path.clone()).is_err());
        assert!(store.reset_box(&cfg(), 1).is_err());
        assert_eq!(fs::read_to_string(&path).unwrap(), invalid);
    }
    fs::remove_file(&path).unwrap();
    assert!(store.reset_box(&cfg(), 2).is_err());
    assert!(!path.exists());
}
#[test]
fn dns_only_responds_to_configured_ipv4_names() {
    let ip = Ipv4Addr::LOCALHOST;
    let mut query = vec![0xa1, 0x12, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0];
    query.extend(b"\x07apis-RU\x0cairrobo-home\x03com\0\0\x01\0\x01");
    let result = dns::answer(&query, ip).unwrap().unwrap();
    assert_eq!(result[..2], query[..2]);
    assert!(result.ends_with(&ip.octets()));
    for i in 0..query.len() {
        assert!(dns::answer(&query[..i], ip).is_err())
    }
    query[13] = b'z';
    assert_eq!(dns::answer(&query, ip).unwrap(), None);
    query[13] = b'a';
    let pos = query.len() - 3;
    query[pos] = 28;
    assert_eq!(dns::answer(&query, ip).unwrap(), None);
}
#[test]
fn invalid_packets_do_not_turn_into_visits() {
    for data in [
        &[0x80u8; 13][..],
        &[0x0a, 3, 1],
        &[0x0c],
        &[0x10, 0x80],
        &[0x3a, 2, 0x80, 0x80],
    ] {
        assert!(Report::parse(data).is_err());
    }
}
