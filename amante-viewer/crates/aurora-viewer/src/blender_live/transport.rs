use super::*;
use std::{
    io::{self, Write},
    net::{Ipv4Addr, TcpListener, TcpStream},
    thread::JoinHandle,
    time::{Duration, Instant},
};

/// The add-on's connections in this run, every LiveMesh server included
/// (`Shared::session`).
static CONNECTIONS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
pub(super) fn start(
    port: u16,
    pairing_code: String,
    supported: HashSet<String>,
    rest_axes: std::collections::HashMap<String, [f32; 16]>,
    ctx: egui::Context,
    pool: Option<Arc<aurora_render::StagingPool>>,
) -> io::Result<(Arc<Shared>, JoinHandle<()>)> {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port))?;
    start_listener(listener, pairing_code, supported, rest_axes, ctx, pool)
}

/// The thread returned shares `pool`, and through it the GPU device: the
/// viewer waits for it at exit ([`Live::close_for_exit`]).
pub(super) fn start_listener(
    listener: TcpListener,
    pairing_code: String,
    supported: HashSet<String>,
    rest_axes: std::collections::HashMap<String, [f32; 16]>,
    ctx: egui::Context,
    pool: Option<Arc<aurora_render::StagingPool>>,
) -> io::Result<(Arc<Shared>, JoinHandle<()>)> {
    let mut listener = amante_local_ipc::pairing::Listener::new(listener, pairing_code)?;
    let shared = Arc::new(Shared {
        staging: Mutex::new(staging::Staging::new(pool)),
        ..Default::default()
    });
    let worker = shared.clone();
    let thread = std::thread::Builder::new().name("blender-live".into()).spawn(move || {
        while !worker.stop.load(Ordering::Acquire) {
            match listener.poll() {
                Ok(Some(mut stream)) => {
                    if let Err(error) = serve(&mut stream, &worker, &supported, &rest_axes, &ctx)
                        && !worker.stop.load(Ordering::Acquire)
                        && !matches!(
                            error.kind(),
                            io::ErrorKind::UnexpectedEof | io::ErrorKind::ConnectionReset | io::ErrorKind::ConnectionAborted
                        )
                    {
                        worker.status.lock().error = Some(error.to_string());
                    }
                    worker.staging.lock().clear_images();
                    worker.status.lock().connected = false;
                    worker.status.lock().shape_capable = false;
                    worker.status.lock().shape_apply_capable = false;
                    worker.status.lock().import_capable = false;
                    worker.import_request.lock().take();
                    worker.import_expected.lock().take();
                    worker.shape.lock().take();
                    worker.shape_ack.lock().take();
                    worker.shape_cancel.lock().take();
                    ctx.request_repaint();
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(10)),
                Err(e) => {
                    worker.status.lock().error = Some(e.to_string());
                    ctx.request_repaint();
                    break;
                }
            }
        }
    })?;
    Ok((shared, thread))
}

fn read(stream: &mut TcpStream, target: &mut [u8], shared: &Shared, timeout: Duration) -> io::Result<()> {
    amante_local_ipc::pairing::read_deadline(stream, target, &shared.stop, Instant::now() + timeout)
}

fn serve(
    stream: &mut TcpStream,
    shared: &Shared,
    supported: &HashSet<String>,
    rest_axes: &std::collections::HashMap<String, [f32; 16]>,
    ctx: &egui::Context,
) -> io::Result<()> {
    stream.set_read_timeout(Some(Duration::from_millis(150)))?;
    stream.set_write_timeout(Some(Duration::from_secs(2)))?;
    stream.set_nodelay(true)?;
    // Amante's paired handshake is completed by the listener before any
    // viewer information is sent. The legacy magic/token handshake is not
    // accepted.
    let mut joints: Vec<_> = supported.iter().collect();
    joints.sort();
    let hello = serde_json::json!({ "protocol": protocol::VERSION, "joints": joints, "rest_axes": rest_axes, "max_bytes": protocol::MAX_BYTES, "max_decoded_bytes": protocol::MAX_DECODED_BYTES, "features": ["pbr-materials", "source-ids", "shape-transfer", "shape-apply", "import-lods", "static-meshes", "object-links", "compressed-snapshots", "packed-geometry", "object-warnings", "compressed-lods", "lod-inputs", "import-revision"] });
    writeln!(stream, "{hello}")?;
    {
        let mut status = shared.status.lock();
        // counted for the whole run, not per server: a server started again
        // must not name a connection the last one already named
        shared
            .session
            .store(CONNECTIONS.fetch_add(1, Ordering::AcqRel) + 1, Ordering::Release);
        status.connected = true;
        status.import_revision = false;
        status.program = None;
        status.shape_capable = false;
        status.shape_apply_capable = false;
        status.import_capable = false;
        status.error = None;
    }
    ctx.request_repaint();
    let mut previous = None;
    while !shared.stop.load(Ordering::Acquire) {
        let mut len = [0; 4];
        // A zero-length heartbeat lets a quiet Blender retain the connection.
        read(stream, &mut len, shared, Duration::from_secs(10))?;
        let len = u32::from_le_bytes(len) as usize;
        if len == 0 {
            reply(stream, shared, serde_json::json!({"ok": true}))?;
            continue;
        }
        if len > protocol::MAX_BYTES {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut bytes = vec![0; len];
        read(stream, &mut bytes, shared, Duration::from_secs(5))?;
        if bytes.starts_with(b"LODS") {
            let expected = *shared.import_expected.lock();
            // The import that waits gets its result, unless another took
            // its place meanwhile.
            let finish = |expected: super::import::Request, result: Result<super::import::Bundle, String>| {
                let mut pending = shared.import_expected.lock();
                if *pending == Some(expected) {
                    pending.take();
                    let session = shared.session.load(Ordering::Acquire);
                    let result = result.map(|bundle| super::import::Bundle { session, ..bundle });
                    *shared.import_result.lock() = Some((expected.id, result));
                }
            };
            // "compressed-lods": the prepared LODs may come deflated, as
            // snapshots do; four LOD levels of JSON outgrow MAX_BYTES first.
            // Inflated only while an import waits: with none pending, a
            // frame is dropped without spending up to MAX_DECODED_BYTES on
            // it. One for an abandoned request that comes while another
            // import waits is inflated, then dropped on its id.
            let mut answer = serde_json::json!({"ok": true});
            if let Some(expected) = expected {
                match protocol::lods_body(&bytes[4..]) {
                    // (truncated, or over MAX_DECODED_BYTES once inflated):
                    // the import fails with the cause instead of waiting out
                    // its time, and the plug-in is told, as for a snapshot
                    Err(error) => {
                        answer = serde_json::json!({"ok": false, "error": error});
                        finish(expected, Err(error));
                    }
                    Ok(body) if serde_json::from_slice::<super::import::Request>(&body).is_ok_and(|request| request == expected) => {
                        finish(expected, super::import::decode(&body, expected, supported));
                    }
                    Ok(_) => {}
                }
            }
            reply(stream, shared, answer)?;
            ctx.request_repaint();
            continue;
        }
        if len <= 4096 && control(&bytes, shared) {
            reply(stream, shared, serde_json::json!({"ok": true}))?;
            ctx.request_repaint();
            continue;
        }
        let result = receive(&bytes, shared, supported, previous);
        let reply = match result {
            Ok(revision) => {
                previous = Some(revision);
                let mut status = shared.status.lock();
                status.received += 1;
                status.error = None;
                serde_json::json!({ "ok": true, "revision": revision })
            }
            Err(error) => {
                let retry = error == protocol::STAGING_BUSY;
                let error = if retry {
                    aurora_i18n::tr!("blender-live-material-busy").to_owned()
                } else {
                    error
                };
                shared.status.lock().error = Some(error.clone());
                serde_json::json!({ "ok": false, "error": error, "retry": retry })
            }
        };
        self::reply(stream, shared, reply)?;
        ctx.request_repaint();
    }
    Ok(())
}

/// Prepares a snapshot, its images staged on the GPU, and leaves it to the
/// main thread: its revision. The sender is asked to send it again while the
/// GPU device is being replaced, or when it was lost during the preparation
/// (the images would belong to a pool nothing copies from any more).
fn receive(bytes: &[u8], shared: &Shared, supported: &HashSet<String>, previous: Option<u64>) -> Result<u64, String> {
    let busy = || protocol::STAGING_BUSY.to_owned();
    let turn = shared.staging.lock().begin().ok_or_else(busy)?;
    let mut prepared = protocol::prepare_staged(bytes, supported, turn.pool.as_deref(), &turn.images)?;
    prepared.session = shared.session.load(Ordering::Acquire);
    let revision = prepared.revision;
    if previous.is_some_and(|old| revision <= old) {
        return Err(aurora_i18n::tr!("blender-live-invalid-revision").into());
    }
    let mut staging = shared.staging.lock();
    if !staging.finish(&turn, &prepared) {
        return Err(busy());
    }
    *shared.latest.lock() = Some(prepared);
    Ok(revision)
}

fn control(bytes: &[u8], shared: &Shared) -> bool {
    #[derive(serde::Deserialize)]
    struct Control {
        #[serde(rename = "type")]
        kind: String,
        #[serde(default)]
        features: Vec<String>,
        // read apart, so a value we cannot use never drops the features
        // (one that is not JSON at all, or nested past serde_json's limit,
        // fails the whole control, as any malformed control does)
        #[serde(default)]
        client: serde_json::Value,
        id: Option<uuid::Uuid>,
        error: Option<String>,
    }
    let Ok(control) = serde_json::from_slice::<Control>(bytes) else {
        return false;
    };
    match control.kind.as_str() {
        "features" => {
            let mut status = shared.status.lock();
            status.shape_capable = control.features.iter().any(|f| f == "shape-transfer");
            status.shape_apply_capable = status.shape_capable && control.features.iter().any(|f| f == "shape-apply");
            status.import_capable = control.features.iter().any(|f| f == "import-lods");
            status.import_revision = control.features.iter().any(|f| f == "import-revision");
            status.program = super::Program::parse(&control.client);
        }
        "shape-result" => {
            if let Some(id) = control.id {
                *shared.shape_ack.lock() = Some((id, control.error.map(|message| message.chars().take(512).collect())));
            }
        }
        _ => return false,
    }
    true
}

fn reply(stream: &mut TcpStream, shared: &Shared, mut reply: serde_json::Value) -> io::Result<()> {
    let status = shared.status.lock();
    let capable = status.shape_capable;
    let apply_capable = status.shape_apply_capable;
    let import_capable = status.import_capable;
    drop(status);
    if import_capable && let Some(request) = shared.import_request.lock().take() {
        reply["prepare_import"] = serde_json::json!(request);
    }
    let shape = if capable {
        let mut queued = shared.shape.lock();
        if queued.as_ref().is_some_and(|shape| shape.data["action"] == "apply") && !apply_capable {
            None
        } else {
            queued.take()
        }
    } else {
        None
    };
    if let Some(shape) = shape {
        reply["shape"] = (*shape.data).clone();
        reply["shape"]["id"] = serde_json::json!(shape.id);
    }
    if capable && let Some(id) = shared.shape_cancel.lock().take() {
        reply["shape_cancel"] = serde_json::json!(id);
    }
    writeln!(stream, "{reply}")
}
// Viewer-specific session and program parsing are exercised by their focused tests.
