//! Existing gateway names only. Forward all other questions to the LAN resolver.
use crate::{Gateway, VENDOR_HOSTS};
use anyhow::{Context, Result, ensure};
use std::{net::Ipv4Addr, sync::Arc, time::Duration};
use tokio::{net::UdpSocket, time::timeout};

pub fn answer(query: &[u8], ip: Ipv4Addr) -> Result<Option<Vec<u8>>> {
    ensure!(
        query.len() >= 12 && query[2] & 0x80 == 0 && query[4..6] == [0, 1],
        "not a single question"
    );
    let mut at = 12;
    let mut labels = Vec::new();
    loop {
        let len = *query.get(at).context("missing name")? as usize;
        at += 1;
        if len == 0 {
            break;
        }
        ensure!(len <= 63 && at + len <= 267, "invalid DNS label");
        labels.push(std::str::from_utf8(
            query.get(at..at + len).context("incomplete name")?,
        )?);
        at += len;
    }
    let typ = query.get(at..at + 4).context("missing query type")?;
    let name = labels.join(".");
    if typ != [0, 1, 0, 1] || !VENDOR_HOSTS.iter().any(|h| h.eq_ignore_ascii_case(&name)) {
        return Ok(None);
    }
    let mut out = query[..2].to_vec();
    out.extend([0x81, 0x80, 0, 1, 0, 1, 0, 0, 0, 0]);
    out.extend_from_slice(&query[12..at + 4]);
    out.extend([0xc0, 12, 0, 1, 0, 1]);
    out.extend(300u32.to_be_bytes());
    out.extend([0, 4]);
    out.extend(ip.octets());
    Ok(Some(out))
}

async fn forward(data: &[u8], ip: Ipv4Addr) -> Result<Vec<u8>> {
    let upstream = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, 0)).await?;
    upstream.connect((ip, 53)).await?;
    upstream.send(data).await?;
    let mut buf = [0; 4096];
    let n = timeout(Duration::from_secs(3), upstream.recv(&mut buf)).await??;
    ensure!(
        n >= 12 && data[..2] == buf[..2],
        "unexpected resolver reply"
    );
    Ok(buf[..n].to_owned())
}

pub async fn serve(
    socket: UdpSocket,
    app: Arc<Gateway>,
    ip: Ipv4Addr,
    router: Option<Ipv4Addr>,
) -> Result<()> {
    let mut buf = [0; 4096];
    loop {
        let (n, src) = socket.recv_from(&mut buf).await?;
        let packet = &buf[..n];
        let response = match answer(packet, ip) {
            Ok(Some(r)) => {
                app.log("DNS A");
                r
            }
            Ok(None) if router.is_some() => match forward(packet, router.unwrap()).await {
                Ok(r) => r,
                Err(_) => {
                    app.log("DNS forward fail");
                    continue;
                }
            },
            _ => continue,
        };
        if socket.send_to(&response, src).await.is_err() {
            app.log("DNS send failed")
        }
    }
}
