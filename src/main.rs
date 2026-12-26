#![recursion_limit = "256"]
mod api;
mod dns;
mod mqtt;
mod state;
#[cfg(test)]
mod tests;
mod wire;

use anyhow::{Context, Result, ensure};
use chrono::{Local, Utc};
use openssl::ssl::{Ssl, SslAcceptor, SslFiletype, SslMethod, SslVersion};
use serde_json::Value;
use std::{
    env,
    fs::{File, OpenOptions},
    io::Write,
    net::Ipv4Addr,
    os::unix::fs::OpenOptionsExt,
    path::PathBuf,
    pin::Pin,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{
    net::{TcpListener, TcpStream, UdpSocket},
    time::timeout,
};
use tokio_openssl::SslStream;

const VENDOR_HOSTS: [&str; 2] = ["apis-ru.airrobo-home.com", "apis-eu.airrobo-home.com"];

struct Gateway {
    cfg: Value,
    mqtt_port: u16,
    store: Mutex<state::Store>,
    broker: mqtt::Broker,
    log: Mutex<File>,
}
impl Gateway {
    fn log(&self, msg: &str) {
        let stamp = Local::now().format("%Y-%m-%dT%H:%M:%S%.6f").to_string();
        if writeln!(self.log.lock().unwrap(), "{stamp} {msg}").is_err() {
            eprintln!("monitor log unavailable");
        }
    }
}
fn now_ms() -> i64 {
    Utc::now().timestamp_millis()
}
fn random_id(len: usize) -> Result<String> {
    const CHARS: &[u8] = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
    let mut token = String::with_capacity(len);
    let mut buf = [0; 32];
    while token.len() < len {
        openssl::rand::rand_bytes(&mut buf)?;
        for b in buf {
            if b < 248 {
                token.push(CHARS[b as usize % CHARS.len()] as char);
            }
            if token.len() == len {
                break;
            }
        }
    }
    Ok(token)
}
async fn handle(
    conn: TcpStream,
    tls: Arc<SslAcceptor>,
    app: Arc<Gateway>,
    id: u64,
    broker: bool,
) -> Result<()> {
    conn.set_nodelay(true)?;
    let mut stream = SslStream::new(Ssl::new(tls.context())?, conn)?;
    timeout(Duration::from_secs(10), Pin::new(&mut stream).accept()).await??;
    if broker {
        mqtt::serve(stream, app, id).await
    } else {
        timeout(Duration::from_secs(10), api::serve(stream, &app)).await?
    }
}
async fn accept(
    listener: TcpListener,
    tls: Arc<SslAcceptor>,
    app: Arc<Gateway>,
    broker: bool,
) -> Result<()> {
    let mut id = 0u64;
    loop {
        let (conn, _) = listener.accept().await?;
        id = id.wrapping_add(1);
        let app = app.clone();
        let tls = tls.clone();
        tokio::spawn(async move {
            if handle(conn, tls, app.clone(), id, broker).await.is_err() {
                app.log(if broker {
                    "MQTT connection closed"
                } else {
                    "REST connection closed"
                });
            }
        });
    }
}
#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    match args.as_slice() {
        [flag, hex] if flag == "--decode" => {
            ensure!(hex.is_ascii() && hex.len() % 2 == 0, "expected hex pairs");
            let bytes = (0..hex.len())
                .step_by(2)
                .map(|i| u8::from_str_radix(&hex[i..i + 2], 16))
                .collect::<Result<Vec<_>, _>>()?;
            println!(
                "{}",
                serde_json::to_string_pretty(&wire::Report::parse(&bytes)?.summary)?
            );
            return Ok(());
        }
        [flag] if flag == "--version" => {
            println!("karingbee-local {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        [flag] if flag == "--check" => {}
        [] => {}
        _ => anyhow::bail!("usage: karingbee-local [--check | --version | --decode HEX]"),
    }
    let base = env::current_exe()?
        .parent()
        .context("binary directory")?
        .to_owned();
    let config = env::var_os("KARINGBEE_CONFIG")
        .map(PathBuf::from)
        .unwrap_or_else(|| base.join("config.json"));
    let cfg: Value = serde_json::from_slice(&std::fs::read(config).context("open config")?)?;
    ensure!(
        cfg["serial"].as_str().is_some_and(|s| !s.is_empty()),
        "serial missing"
    );
    let ip: Ipv4Addr = cfg["server_ip"].as_str().context("server_ip")?.parse()?;
    let bind: Ipv4Addr = cfg["bind_ip"]
        .as_str()
        .map(str::parse)
        .transpose()?
        .unwrap_or(Ipv4Addr::UNSPECIFIED);
    let router = cfg["router_ip"]
        .as_str()
        .filter(|s| !s.is_empty())
        .map(str::parse)
        .transpose()?;
    let port = |key: &str, default: i64| -> Result<u16> {
        let value = state::integer(&cfg[key], if cfg.get(key).is_none() { default } else { -1 });
        ensure!((1..=65535).contains(&value), "invalid {key}");
        Ok(value as u16)
    };
    let dns_port = port("dns_port", 53)?;
    let mqtt_port = port("mqtt_port", 21000)?;
    let rest_port = port("rest_port", 8443)?;
    ensure!(mqtt_port != rest_port, "conflicting TLS ports");
    let path = |key: &str, default: &str| {
        cfg[key]
            .as_str()
            .map(PathBuf::from)
            .unwrap_or_else(|| base.join(default))
    };
    let log_path = path("log_path", "monitor.log");
    let state_path = path("state_path", "state.json");
    ensure!(state_path != log_path, "conflicting storage paths");
    let store = state::Store::open(state_path.clone()).context("read state")?;
    let mut tls = SslAcceptor::mozilla_intermediate_v5(SslMethod::tls_server())?;
    tls.set_min_proto_version(Some(SslVersion::TLS1_2))?;
    tls.set_certificate_chain_file(path("cert_path", "cert.pem"))?;
    tls.set_private_key_file(path("key_path", "key.pem"), SslFiletype::PEM)?;
    tls.check_private_key()?;
    let tls = Arc::new(tls.build());
    if !args.is_empty() {
        println!(
            "configuration and TLS OK; state={} records={} pending_visit={} saved_mode={}",
            if state_path.exists() {
                "existing"
            } else {
                "new"
            },
            store.data["records"].as_array().unwrap().len(),
            store.data["_kb_visit"].is_object(),
            store.data["_kb_mode"].is_number()
        );
        return Ok(());
    }
    let dns = UdpSocket::bind((ip, dns_port)).await.context("bind DNS")?;
    let mqtt = TcpListener::bind((bind, mqtt_port))
        .await
        .context("bind MQTT")?;
    let rest = TcpListener::bind((bind, rest_port))
        .await
        .context("bind REST")?;
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .mode(0o600)
        .open(&log_path)?;
    let app = Arc::new(Gateway {
        cfg,
        mqtt_port,
        store: Mutex::new(store),
        broker: mqtt::Broker::default(),
        log: Mutex::new(log),
    });
    app.log("DNS MQTT REST ready");
    tokio::try_join!(
        dns::serve(dns, app.clone(), ip, router),
        accept(mqtt, tls.clone(), app.clone(), true),
        accept(rest, tls, app, false)
    )?;
    Ok(())
}
