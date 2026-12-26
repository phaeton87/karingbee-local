//! MQTT 3.1.1 relay for the two existing IM peers.
//! Subscriptions identify the *recipient's* topic. Do not echo to the sender.
use crate::{Gateway, now_ms, wire::Report};
use anyhow::{Context, Result, ensure};
use std::{
    collections::{HashMap, HashSet},
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    sync::mpsc,
    time::timeout,
};

const MAX_PAYLOAD: usize = 8 * 1024 * 1024;
type Outbox = mpsc::Sender<Vec<u8>>;
#[derive(Default)]
pub struct Broker(Mutex<HashMap<u64, (HashSet<String>, Outbox)>>);
struct Subscription<'a> {
    broker: &'a Broker,
    session: u64,
}
impl Drop for Subscription<'_> {
    fn drop(&mut self) {
        self.broker.0.lock().unwrap().remove(&self.session);
    }
}
impl Broker {
    fn subscribe(&self, id: u64, topic: String, out: &Outbox) {
        self.0
            .lock()
            .unwrap()
            .entry(id)
            .or_insert_with(|| (HashSet::new(), out.clone()))
            .0
            .insert(topic);
    }
    fn channels(&self, src: u64) -> Vec<(String, Outbox)> {
        let mut peers = Vec::new();
        for (id, (topics, sender)) in self.0.lock().unwrap().iter() {
            if *id != src {
                for topic in topics {
                    peers.push((topic.clone(), sender.clone()));
                }
            }
        }
        peers
    }
}

fn publication(topic: &str, payload: &[u8]) -> Result<Vec<u8>> {
    let len: u16 = topic.len().try_into()?;
    let mut n = usize::from(len) + 2 + payload.len();
    let mut out = Vec::with_capacity(5 + n);
    out.push(0x30);
    loop {
        let byte = (n & 127) as u8;
        n >>= 7;
        out.push(if n > 0 { byte | 128 } else { byte });
        if n == 0 {
            break;
        }
    }
    out.extend(len.to_be_bytes());
    out.extend_from_slice(topic.as_bytes());
    out.extend_from_slice(payload);
    Ok(out)
}

async fn packet<S: AsyncRead + Unpin>(stream: &mut S) -> Result<(u8, Vec<u8>)> {
    let first = stream.read_u8().await?;
    let mut n = 0;
    for shift in [0, 7, 14, 21] {
        let byte = stream.read_u8().await?;
        n |= usize::from(byte & 127) << shift;
        ensure!(n <= MAX_PAYLOAD, "packet exceeds size limit");
        if byte < 128 {
            let mut data = vec![0; n];
            stream.read_exact(&mut data).await?;
            return Ok((first, data));
        }
    }
    anyhow::bail!("invalid packet length")
}
fn take<'a>(data: &mut &'a [u8], n: usize) -> Result<&'a [u8]> {
    let (v, rest) = data.split_at_checked(n).context("truncated packet")?;
    *data = rest;
    Ok(v)
}
fn topic(data: &mut &[u8]) -> Result<String> {
    let size = u16::from_be_bytes(take(data, 2)?.try_into()?);
    Ok(std::str::from_utf8(take(data, size as usize)?)?.to_string())
}
async fn receive<S: AsyncRead + Unpin>(
    mut input: S,
    app: &Gateway,
    id: u64,
    out: &Outbox,
) -> Result<()> {
    let _subscription = Subscription {
        broker: &app.broker,
        session: id,
    };
    loop {
        let (hdr, body) = packet(&mut input).await?;
        let mut data = &body[..];
        match hdr >> 4 {
            1 => {
                app.log("MQTT CONNECT");
                out.send(vec![0x20, 2, 0, 0]).await?;
            }
            3 => {
                let _ = topic(&mut data)?;
                let qos = (hdr >> 1) & 3;
                ensure!(qos < 3, "invalid qos");
                let pid = if qos > 0 {
                    Some(take(&mut data, 2)?)
                } else {
                    None
                };
                if let Ok(r) = Report::parse(data) {
                    if let Some(cmd) = r.summary["risp_cmd"].as_u64() {
                        app.log(&format!("MQTT PUBLISH risp_cmd={cmd}"));
                    }
                    let result = app.store.lock().unwrap().observe(&app.cfg, &r, now_ms());
                    match result {
                        Ok(Some(msg)) => app.log(msg),
                        Ok(None) => {}
                        Err(_) => {
                            app.log("MQTT state error");
                            anyhow::bail!("cannot save report")
                        }
                    }
                }
                for (target, dest) in app.broker.channels(id) {
                    let msg = publication(&target, data)?;
                    if !matches!(
                        timeout(Duration::from_secs(3), dest.send(msg)).await,
                        Ok(Ok(()))
                    ) {
                        app.log("MQTT subscriber unavailable");
                    }
                }
                if let Some([hi, lo]) = pid.filter(|_| qos == 1) {
                    out.send(vec![0x40, 2, *hi, *lo]).await?;
                }
            }
            8 => {
                let pid = take(&mut data, 2)?;
                let name = topic(&mut data)?;
                app.broker.subscribe(id, name, out);
                app.log("MQTT SUBSCRIBE");
                out.send(vec![0x90, 3, pid[0], pid[1], 1]).await?;
            }
            12 => out.send(vec![0xd0, 0]).await?,
            14 => {
                out.send(vec![0xe0, 0]).await?;
                return Ok(());
            }
            _ => {}
        }
    }
}

pub async fn serve<S: AsyncRead + AsyncWrite + Unpin>(
    io: S,
    app: Arc<Gateway>,
    id: u64,
) -> Result<()> {
    let (input, mut output) = tokio::io::split(io);
    let (out, mut rx) = mpsc::channel::<Vec<u8>>(16);
    // Never cancel a partially read PUBLISH when the other peer sends a message.
    let reader = async {
        let result = receive(input, &app, id, &out).await;
        drop(out);
        result
    };
    let writer = async {
        while let Some(bytes) = rx.recv().await {
            timeout(Duration::from_secs(10), output.write_all(&bytes)).await??;
        }
        Ok::<_, anyhow::Error>(())
    };
    tokio::try_join!(reader, writer)?;
    Ok(())
}
