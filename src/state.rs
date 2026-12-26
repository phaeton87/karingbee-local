//! Retain opaque keys and existing records, including fields not used by this gateway.
//! Mutations are serialized inside Gateway. Persist the complete transition before
//! making it visible. Never silently replace an unreadable database with an empty one.
use crate::wire::Report;
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Write},
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
};

pub struct Store {
    path: PathBuf,
    pub data: Value,
    existed: bool,
}
fn read(path: &Path) -> Result<Value> {
    let v: Value = serde_json::from_slice(&fs::read(path)?)?;
    ensure!(v["records"].is_array(), "state records missing");
    for key in ["device_creds", "lotok_creds", "box", "_kb_visit"] {
        ensure!(
            v[key].is_object() || v[key].is_null(),
            "invalid state field {key}"
        );
    }
    if !v["_kb_visit"].is_null() {
        let visit = &v["_kb_visit"];
        ensure!(
            visit["cid"].is_string()
                && visit["started"].as_i64().is_some()
                && visit["weight"].as_f64().is_some()
                && visit["event"].as_i64().is_some(),
            "invalid pending visit"
        );
    }
    Ok(v)
}
impl Store {
    pub fn open(path: PathBuf) -> Result<Self> {
        let existed = path.try_exists()?;
        let data = if existed {
            read(&path)?
        } else {
            // A dangling symlink is not a new empty data store.
            ensure!(
                matches!(fs::symlink_metadata(&path),Err(e) if e.kind()==io::ErrorKind::NotFound),
                "unavailable state file"
            );
            json!({"records":[],"device_creds":null,"lotok_creds":null})
        };
        Ok(Self {
            path,
            data,
            existed,
        })
    }
    pub fn reload(&mut self) -> Result<()> {
        if self.existed || self.path.try_exists()? {
            self.data = read(&self.path)?;
            self.existed = true;
        }
        Ok(())
    }
    pub fn change(&mut self, f: impl FnOnce(&mut Value) -> Result<()>) -> Result<()> {
        self.reload()?;
        let mut next = self.data.clone();
        f(&mut next)?;
        let target = if self.existed {
            self.path.canonicalize()?
        } else {
            self.path.clone()
        };
        let parent = target
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        let tmp = parent.join(format!(
            ".kb-state-{}-{}.tmp",
            std::process::id(),
            crate::random_id(12)?
        ));
        let mut out = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp)?;
        let persist = (|| -> Result<()> {
            let bytes = serde_json::to_vec(&next)?;
            out.write_all(&bytes)?;
            out.sync_all()?;
            fs::rename(&tmp, &target)?;
            Ok(())
        })();
        if let Err(e) = persist {
            let _ = fs::remove_file(tmp);
            return Err(e);
        }
        self.data = next;
        self.existed = true;
        File::open(parent)?.sync_all()?;
        Ok(())
    }
    pub fn box_state(&mut self, cfg: &Value) -> Result<&Value> {
        if self.data["box"].is_null() {
            self.change(|data| {
                seed_box(data, cfg);
                Ok(())
            })?;
        }
        Ok(&self.data["box"])
    }
    pub fn reset_box(&mut self, cfg: &Value, now: i64) -> Result<()> {
        self.change(|data| {
            seed_box(data, cfg);
            data["box"]["boxUseTimes"] = json!(0);
            data["box"]["boxUseTimesResetTime"] = json!(now);
            Ok(())
        })
    }
    pub fn observe(&mut self, cfg: &Value, r: &Report, now: i64) -> Result<Option<&'static str>> {
        let s = &r.summary;
        match s["risp_cmd"].as_u64() {
            Some(1021 | 1024) if s["risp_attr"] != 1 => {
                let Some(mode) = s["w_mode"].as_u64() else {
                    return Ok(None);
                };
                if self.data["_kb_mode"] == mode {
                    return Ok(None);
                }
                let increment = matches!(mode, 2 | 3);
                self.change(|data| {
                    if increment && data["_kb_mode"] != mode {
                        seed_box(data, cfg);
                        let uses = integer(&data["box"]["boxUseTimes"], 0);
                        data["box"]["boxUseTimes"] =
                            json!(uses.checked_add(1).context("counter overflow")?);
                    }
                    data["_kb_mode"] = json!(mode);
                    Ok(())
                })?;
                Ok(increment.then_some("BOX counter incremented"))
            }
            Some(1025) => {
                let Some(cid) = s["cid"].as_str().filter(|v| !v.is_empty()) else {
                    return Ok(None);
                };
                let pending = &self.data["_kb_visit"];
                let opened = !pending.is_null();
                let weight = r.weight.filter(|v| *v > 0.0);
                if weight.is_none() && !opened {
                    return Ok(None);
                }
                if weight.is_some() && pending["cid"] == cid {
                    return Ok(None);
                }
                let event = cid
                    .split_once('+')
                    .map(|(t, _)| t)
                    .unwrap_or(cid)
                    .parse::<i64>()
                    .ok()
                    .filter(|t| *t > 0);
                // A retransmission of a completed visit must not close a newer one.
                if weight.is_some() {
                    if let Some(t) = event {
                        if pending["event"]
                            .as_i64()
                            .is_some_and(|earlier| t <= earlier)
                            || self.data["records"].as_array().unwrap().iter().any(|r| {
                                r["eventTime"] == t
                                    && (r["serialNumber"].is_null()
                                        || r["serialNumber"] == cfg["serial"])
                            })
                        {
                            return Ok(None);
                        }
                    } else if cid.contains('+') {
                        return Ok(None);
                    }
                } else if let (Some(end), Some(start)) = (event, pending["event"].as_i64())
                    && end < start
                {
                    return Ok(None);
                }
                self.change(|data| {
                    finish_visit(data, cfg, now)?;
                    if let Some(w) = weight {
                        data["_kb_visit"] = json!({
                            "cid": cid, "event": event.unwrap_or(now), "started": now,
                            "cat": choose_cat(cfg,w), "weight": format!("{w:.2}").parse::<f64>()?
                        });
                    }
                    Ok(())
                })?;
                Ok(Some(if opened {
                    "VISIT recorded"
                } else {
                    "VISIT opened"
                }))
            }
            _ => Ok(None),
        }
    }
}

fn finish_visit(data: &mut Value, cfg: &Value, now: i64) -> Result<()> {
    let Some(prev) = data
        .as_object_mut()
        .unwrap()
        .remove("_kb_visit")
        .filter(Value::is_object)
    else {
        return Ok(());
    };
    let elapsed = now.saturating_sub(prev["started"].as_i64().context("missing start")?);
    let records = data["records"].as_array_mut().unwrap();
    if !records.iter().any(|v| {
        v["eventTime"] == prev["event"]
            && (v["serialNumber"].is_null() || v["serialNumber"] == cfg["serial"])
    }) {
        records.push(json!({
            "eventTime": prev["event"], "catInfoId": prev["cat"],
            "weight": prev["weight"], "costTime": (elapsed/1000).max(1),
            "eventType": 3, "serialNumber": cfg["serial"]
        }));
    }
    Ok(())
}

pub fn integer(x: &Value, default: i64) -> i64 {
    x.as_i64()
        .or_else(|| x.as_str()?.parse().ok())
        .unwrap_or(default)
}
fn seed_box(data: &mut Value, cfg: &Value) {
    if data["box"].is_object() {
        return;
    }
    let b = &cfg["box"];
    data["box"] = json!({"boxUseTimes":integer(&b["boxUseTimes"],0),
        "boxUseTimesResetTime":b["boxUseTimesResetTime"],"boxFullMax":integer(&b["boxFullMax"],50),
        "boxFullAlert":integer(&b["boxFullAlert"],25)});
}
pub fn box_payload(b: &Value) -> Value {
    let uses = integer(&b["boxUseTimes"], 0);
    let max = integer(&b["boxFullMax"], 0);
    let percentage =
        (max != 0).then(|| (uses as f64 * 100.0 / max as f64).round_ties_even() as i64);
    json!({"boxUseTimes":uses,"boxUseTimesResetTime":b["boxUseTimesResetTime"],
        "boxFullMax":(max!=0).then_some(max),"boxFullAlert":b["boxFullAlert"],"percentage":percentage})
}
fn choose_cat(cfg: &Value, w: f64) -> Value {
    let mut best = f64::INFINITY;
    let mut id = json!(0);
    for cat in cfg["cats"].as_array().into_iter().flatten() {
        let Some(base) = ["baseWeight", "weight"].iter().find_map(|k| {
            let n = &cat[*k];
            n.as_f64()
                .or_else(|| n.as_str()?.parse().ok())
                .filter(|x| *x > 0.)
        }) else {
            continue;
        };
        let delta = (base - w).abs();
        if delta < best && !cat["catInfoId"].is_null() {
            best = delta;
            id = cat["catInfoId"].clone();
        }
    }
    id
}
