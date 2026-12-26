//! Bounded protobuf and RISP readers. Unknown, well-formed fields are skipped.
//! Relaying a PUBLISH never depends on the telemetry decoder.
use anyhow::{Result, anyhow, bail, ensure};
use serde_json::{Value, json};

#[derive(Clone, Copy)]
enum Field<'a> {
    Var(u64),
    Bytes(&'a [u8]),
    Fixed32(u32),
    Fixed64,
}
struct Fields<'a>(Vec<(u64, Field<'a>)>);
fn take<'a>(data: &mut &'a [u8], n: usize) -> Result<&'a [u8]> {
    let (part, rest) = data
        .split_at_checked(n)
        .ok_or_else(|| anyhow!("truncated field"))?;
    *data = rest;
    Ok(part)
}
fn varint(data: &mut &[u8]) -> Result<u64> {
    let mut n = 0;
    for shift in (0..64).step_by(7) {
        let b = take(data, 1)?[0];
        ensure!(shift < 63 || b <= 1, "invalid varint");
        n |= u64::from(b & 127) << shift;
        if b < 128 {
            return Ok(n);
        }
    }
    bail!("invalid varint")
}
impl<'a> Fields<'a> {
    fn parse(mut data: &'a [u8]) -> Result<Self> {
        let mut fields = Vec::new();
        while !data.is_empty() {
            ensure!(fields.len() < 4096, "too many fields");
            let key = varint(&mut data)?;
            ensure!(key >> 3 != 0, "invalid field");
            let field = match key & 7 {
                0 => Field::Var(varint(&mut data)?),
                1 => {
                    take(&mut data, 8)?;
                    Field::Fixed64
                }
                2 => {
                    let len = varint(&mut data)?.try_into()?;
                    Field::Bytes(take(&mut data, len)?)
                }
                5 => Field::Fixed32(u32::from_le_bytes(take(&mut data, 4)?.try_into()?)),
                _ => bail!("unknown wire type"),
            };
            fields.push((key >> 3, field));
        }
        Ok(Self(fields))
    }
    fn bytes(&self, key: u64) -> Option<&'a [u8]> {
        self.0.iter().find_map(|&(k, v)| match v {
            Field::Bytes(b) if k == key => Some(b),
            _ => None,
        })
    }
    fn nested(&self, key: u64) -> Result<Self> {
        Self::parse(self.bytes(key).unwrap_or_default())
    }
    fn int(&self, key: u64) -> Option<u64> {
        self.0.iter().find_map(|&(k, v)| match v {
            Field::Var(n) if k == key => Some(n),
            _ => None,
        })
    }
    fn text(&self, key: u64) -> Option<String> {
        self.bytes(key)
            .map(|b| String::from_utf8_lossy(b).into_owned())
    }
}

pub struct Report {
    pub summary: Value,
    pub weight: Option<f64>,
}

impl Report {
    pub fn parse(payload: &[u8]) -> Result<Self> {
        let im = Fields::parse(payload)?;
        let mut out = Self {
            summary: json!({
                "cid":im.text(1),"gid":im.text(2),"created_at_ms":im.int(3),
                "from_uid":im.text(4),"to_uid":im.text(5),
                "message_type":im.int(6),"protocol_version":im.text(8)
            }),
            weight: None,
        };
        if im.bytes(7).is_none() {
            return Ok(out);
        }
        let content = im.nested(7)?;
        out.summary["content_type"] = json!(content.text(1));
        if content.bytes(2).is_none() {
            return Ok(out);
        }
        let any = content.nested(2)?;
        out.summary["type_url"] = json!(any.text(1));
        if out.summary["type_url"] != "type.googleapis.com/google.protobuf.BytesValue" {
            return Ok(out);
        }
        let wrapped = any.nested(2)?;
        if wrapped.bytes(1).is_none() {
            return Ok(out);
        }
        let command = wrapped.nested(1)?;
        out.summary["command_protype"] = json!(command.int(1));
        if let Some(frame) = command.bytes(2) {
            out.frame(frame)?;
        }
        Ok(out)
    }

    fn frame(&mut self, mut data: &[u8]) -> Result<()> {
        let prefix = take(&mut data, 2)?;
        ensure!(prefix[0] == 0xdb, "invalid frame marker");
        let header = Fields::parse(take(&mut data, prefix[1] as usize)?)?;
        take(&mut data, 1)?; // The reference reader treats the vendor checksum as opaque.
        let body = take(&mut data, header.int(4).unwrap_or(0).try_into()?)?;
        let command = header.int(2);
        let s = &mut self.summary;
        s["risp_cmd"] = json!(command);
        s["risp_seq"] = json!(header.int(7));
        s["risp_attr"] = json!(header.int(5));
        s["risp_data_len"] = json!(body.len());
        s["risp_body_hex"] = json!(body.iter().map(|x| format!("{x:02x}")).collect::<String>());
        match command {
            Some(1019) => {
                let fields = Fields::parse(body)?;
                s["op_mode"] = json!(fields.int(1));
                s["op_state"] = json!(fields.int(2));
            }
            Some(1021 | 1024) => {
                let fields = Fields::parse(body)?;
                let names = [
                    "w_mode",
                    "w_state",
                    "w_cause",
                    "toilet_state",
                    "foreign_state",
                    "weigh_state",
                    "lid_state",
                    "motor_state",
                    "key_state",
                    "object_state",
                    "camera_state",
                    "image_ctrl_state",
                    "pic_ctrl_state",
                    "update_state",
                    "hall_state",
                    "infrared_state",
                    "box_state",
                    "timestamp",
                    "weigh_sensor",
                    "led_state",
                ];
                for (key, v) in fields.0 {
                    if let (Some(name), Field::Var(n)) = (names.get((key - 1) as usize), v) {
                        s[*name] = json!(n);
                    }
                }
                let modes = [
                    ("idle", "IDLE"),
                    ("reset", "RESETTING"),
                    ("clean", "CLEANING"),
                    ("smooth", "SMOOTHING"),
                    ("clear", "REPLACING"),
                    ("rakeup", "RAKING_UP"),
                ];
                let states = [
                    ("idle", "PENDING"),
                    ("running", "RUNNING"),
                    ("block", "BLOCKED"),
                    ("paused", "PAUSED"),
                ];
                for (key, labels) in [("w_mode", &modes[..]), ("w_state", &states[..])] {
                    let val = s[key].as_u64().unwrap_or_default();
                    s[key] = json!(val);
                    let pair = labels.get(val as usize);
                    s[format!("{key}_name")] = json!(
                        pair.map(|p| p.0.to_string())
                            .unwrap_or_else(|| format!("unknown_{val}"))
                    );
                    s[format!("{key}_app_name")] = json!(
                        pair.map(|p| p.1.to_string())
                            .unwrap_or_else(|| format!("UNKNOWN_{val}"))
                    );
                }
            }
            Some(1025) => {
                for (k, f) in Fields::parse(body)?.0 {
                    if k == 8 {
                        let Field::Fixed32(bits) = f else {
                            bail!("invalid weight encoding")
                        };
                        let w = f32::from_bits(bits);
                        ensure!(w.is_finite() && w >= 0.0, "invalid weight");
                        self.weight = Some(w.into());
                    }
                }
            }
            _ => {}
        }
        Ok(())
    }
}
