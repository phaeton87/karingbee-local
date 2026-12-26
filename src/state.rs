//! Retain opaque keys and existing records, including fields not used by this gateway.
//! Mutations are serialized inside Gateway. Persist the complete transition before
//! making it visible. Never silently replace an unreadable database with an empty one.
use crate::wire::Report;
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize, Serializer};
use serde_json::{
    Value, json,
    value::{RawValue, to_raw_value},
};
use std::{
    cmp::Reverse,
    fs::{self, File, OpenOptions},
    io::{self, BufReader, BufWriter, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
};

/// Preserve the original order on disk. Only the index is sorted; ties keep
/// their original position even for externally added or out-of-order visits.
#[derive(Default)]
struct History {
    rows: Vec<Box<RawValue>>,
    newest: Vec<(Reverse<i64>, usize)>,
}

impl History {
    fn load(rows: Vec<Box<RawValue>>) -> Result<Self> {
        let mut newest = Vec::with_capacity(rows.len());
        for (i, raw) in rows.iter().enumerate() {
            // Decode and validate one record at a time, including opaque fields.
            let r: Value = serde_json::from_str(raw.get())?;
            newest.push((Reverse(integer(&r["eventTime"], 0)), i));
        }
        newest.sort_unstable();
        Ok(Self { rows, newest })
    }

    fn contains(&self, event: &Value, serial: &Value) -> Result<bool> {
        let time = integer(event, 0);
        let first = self.newest.partition_point(|(Reverse(t), _)| *t > time);
        for &(Reverse(t), i) in &self.newest[first..] {
            if t != time {
                break;
            }
            let r: Value = serde_json::from_str(self.rows[i].get())?;
            if r["eventTime"] == *event
                && (r["serialNumber"].is_null() || r["serialNumber"] == *serial)
            {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn push(&mut self, time: i64, raw: Box<RawValue>) {
        let at = self.newest.partition_point(|(Reverse(t), _)| *t >= time);
        self.newest.insert(at, (Reverse(time), self.rows.len()));
        self.rows.push(raw)
    }
}

/// Feed the old rows plus the single staged append directly to the writer.
/// No deep copy, no second JSON document, no mutation if the save fails.
struct Rows<'a>(&'a [Box<RawValue>], Option<&'a RawValue>);
impl Serialize for Rows<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.collect_seq(self.0.iter().map(AsRef::as_ref).chain(self.1))
    }
}

#[derive(Serialize, Deserialize)]
struct Snapshot<F, R> {
    records: R,
    #[serde(flatten)]
    fields: F,
}

#[derive(Debug, PartialEq, Eq)]
struct Stamp {
    dev: u64,
    ino: u64,
    len: u64,
    modified: (i64, i64),
    changed: (i64, i64),
}
impl From<fs::Metadata> for Stamp {
    fn from(m: fs::Metadata) -> Self {
        Self {
            dev: m.dev(),
            ino: m.ino(),
            len: m.len(),
            modified: (m.mtime(), m.mtime_nsec()),
            changed: (m.ctime(), m.ctime_nsec()),
        }
    }
}

pub struct Store {
    path: PathBuf,
    pub data: Value,
    history: History,
    stamp: Option<Stamp>,
}
fn read(file: &File) -> Result<(Value, History)> {
    let Snapshot { records, fields: v }: Snapshot<Value, Vec<Box<RawValue>>> =
        serde_json::from_reader(BufReader::new(file))?;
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
    Ok((v, History::load(records)?))
}
impl Store {
    pub fn open(path: PathBuf) -> Result<Self> {
        let mut store = Self {
            path,
            data: json!({"device_creds":null,"lotok_creds":null}),
            history: History::default(),
            stamp: None,
        };
        store.reload()?;
        Ok(store)
    }
    fn reload(&mut self) -> Result<()> {
        let file = match File::open(&self.path) {
            Ok(f) => f,
            Err(e) if self.stamp.is_none() && e.kind() == io::ErrorKind::NotFound => {
                ensure!(
                    matches!(fs::symlink_metadata(&self.path),Err(e) if e.kind()==io::ErrorKind::NotFound),
                    "unavailable state file"
                );
                return Ok(());
            }
            Err(e) => return Err(e.into()),
        };
        let stamp = Stamp::from(file.metadata()?);
        if self.stamp.as_ref() == Some(&stamp) {
            return Ok(());
        }
        let (data, history) = read(&file)?;
        ensure!(
            stamp == Stamp::from(file.metadata()?),
            "state changed during read"
        );
        self.data = data;
        self.history = history;
        self.stamp = Some(stamp);
        Ok(())
    }
    pub fn record_count(&self) -> usize {
        self.history.rows.len()
    }
    pub fn page(&mut self, input: &Value) -> Result<Vec<&RawValue>> {
        self.reload()?;
        if integer(&input["messageType"], 0) == 1 {
            return Ok(vec![]);
        }
        let before = integer(&input["eventTime"], 0);
        let rows = &self.history.newest;
        let first = if before > 0 {
            rows.partition_point(|(Reverse(t), _)| *t >= before)
        } else {
            0
        };
        let available = &rows[first..];
        let mut limit = match integer(&input["size"], 30) {
            0 => 30,
            n if n < 0 => available.len().saturating_sub(n.unsigned_abs() as usize),
            n => n as usize,
        }
        .min(available.len());
        // The only cursor is a timestamp. Keep ties on one page.
        if input.get("eventTime").is_some() && limit > 0 {
            while limit < available.len() && available[limit - 1].0 == available[limit].0 {
                limit += 1;
            }
        }
        Ok(available[..limit]
            .iter()
            .map(|&(_, i)| self.history.rows[i].as_ref())
            .collect())
    }

    pub fn change(&mut self, f: impl FnOnce(&mut Value) -> Result<()>) -> Result<()> {
        self.transition(|fields, _| {
            f(fields)?;
            Ok(None)
        })
    }
    fn transition(
        &mut self,
        f: impl FnOnce(&mut Value, &History) -> Result<Option<Value>>,
    ) -> Result<()> {
        self.reload()?;
        let mut next = self.data.clone();
        let record = f(&mut next, &self.history)?;
        let raw = record.as_ref().map(to_raw_value).transpose()?;
        let target = if self.stamp.is_some() {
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
        let out = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp)?;
        let persist = (|| -> Result<()> {
            let mut writer = BufWriter::new(&out);
            serde_json::to_writer(
                &mut writer,
                &Snapshot {
                    fields: &next,
                    records: Rows(&self.history.rows, raw.as_deref()),
                },
            )?;
            writer.flush()?;
            out.sync_all()?;
            if let Some(stamp) = &self.stamp {
                ensure!(
                    *stamp == Stamp::from(fs::metadata(&self.path)?),
                    "state changed before commit"
                );
            } else {
                ensure!(
                    matches!(fs::symlink_metadata(&self.path),Err(e) if e.kind()==io::ErrorKind::NotFound),
                    "state appeared before commit"
                );
            }
            fs::rename(&tmp, &target)?;
            Ok(())
        })();
        if let Err(e) = persist {
            let _ = fs::remove_file(tmp);
            return Err(e);
        }
        self.data = next;
        if let (Some(v), Some(raw)) = (record, raw) {
            self.history.push(integer(&v["eventTime"], 0), raw);
        }
        self.stamp = Some(Stamp::from(out.metadata()?));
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
                            || self.history.contains(&json!(t), &cfg["serial"])?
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
                self.transition(|data, history| {
                    let finished = finish_visit(data, history, cfg, now)?;
                    if let Some(w) = weight {
                        data["_kb_visit"] = json!({
                            "cid": cid, "event": event.unwrap_or(now), "started": now,
                            "cat": choose_cat(cfg,w), "weight": format!("{w:.2}").parse::<f64>()?
                        });
                    }
                    Ok(finished)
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

fn finish_visit(
    data: &mut Value,
    history: &History,
    cfg: &Value,
    now: i64,
) -> Result<Option<Value>> {
    let Some(prev) = data
        .as_object_mut()
        .unwrap()
        .remove("_kb_visit")
        .filter(Value::is_object)
    else {
        return Ok(None);
    };
    let elapsed = now.saturating_sub(prev["started"].as_i64().context("missing start")?);
    if history.contains(&prev["event"], &cfg["serial"])? {
        return Ok(None);
    }
    Ok(Some(json!({
        "eventTime": prev["event"], "catInfoId": prev["cat"],
        "weight": prev["weight"], "costTime": (elapsed/1000).max(1),
        "eventType": 3, "serialNumber": cfg["serial"]
    })))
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
