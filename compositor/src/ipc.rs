use std::{
    fs, io::{self, Read},
    os::{fd::{AsFd, BorrowedFd}, unix::{fs::PermissionsExt, net::{UnixListener, UnixStream}}},
    path::Path,
};

use serde_json::Value;
use smithay::reexports::calloop::{EventLoop, Interest, Mode, PostAction, generic::Generic};

use crate::state::ZdeState;

pub const IPC_VERSION: u8 = 1;
pub const KIND_COMMAND: u8 = 1;
pub const KIND_EVENT: u8 = 2;
pub const MAX_PAYLOAD: usize = 65536;
const HEADER_LEN: usize = 8;

/// [u32 LE len][u8 version][u8 kind][u16 reserved][JSON...]
pub fn frame(kind: u8, value: &Value) -> Vec<u8> {
    let body = value.to_string().into_bytes();
    let mut out = Vec::with_capacity(HEADER_LEN + body.len());
    out.extend_from_slice(&(body.len() as u32).to_le_bytes());
    out.push(IPC_VERSION);
    out.push(kind);
    out.extend_from_slice(&0u16.to_le_bytes());
    out.extend_from_slice(&body);
    out
}

struct Listener {
    sock: UnixListener,
}

impl AsFd for Listener {
    fn as_fd(&self) -> BorrowedFd<'_> {
        self.sock.as_fd()
    }
}

struct Client {
    sock: UnixStream,
    buf: Vec<u8>,
}

impl AsFd for Client {
    fn as_fd(&self) -> BorrowedFd<'_> {
        self.sock.as_fd()
    }
}

pub fn init_ipc(
    event_loop: &mut EventLoop<ZdeState>,
    socket_path: &Path,
) -> Result<(), Box<dyn std::error::Error>> {
    if let Some(parent) = socket_path.parent() {
        fs::create_dir_all(parent)?;
        fs::set_permissions(parent, fs::Permissions::from_mode(0o700))?;
    }
    if socket_path.exists() {
        fs::remove_file(socket_path)?;
    }

    let listener = UnixListener::bind(socket_path)?;
    listener.set_nonblocking(true)?;
    fs::set_permissions(socket_path, fs::Permissions::from_mode(0o600))?;

    let outer_handle = event_loop.handle();
    let inner_handle = event_loop.handle();
    outer_handle.insert_source(
        Generic::new(Listener { sock: listener }, Interest::READ, Mode::Level),
        move |_, listener, state| {
            loop {
                match listener.sock.accept() {
                    Ok((stream, _)) => {
                        stream.set_nonblocking(true)?;
                        let mut peer = stream.try_clone()?;
                        let client = Client {
                            sock: stream,
                            buf: Vec::with_capacity(1024),
                        };

                        inner_handle
                            .insert_source(
                                Generic::new(client, Interest::READ, Mode::Level),
                                |_, client, state| {
                                    // SAFETY: the UnixStream (the open file) is never dropped;
                                    // we only read and mutate the buffer, so the calloop handle stays valid.
                                    let client = unsafe { client.get_mut() };
                                    let mut tmp = [0u8; 4096];
                                    loop {
                                        match client.sock.read(&mut tmp) {
                                            Ok(0) => return Ok(PostAction::Remove),
                                            Ok(n) => client.buf.extend_from_slice(&tmp[..n]),
                                            Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                                            Err(_) => return Ok(PostAction::Remove),
                                        }
                                    }

                                    while client.buf.len() >= HEADER_LEN {
                                        let len = u32::from_le_bytes([
                                            client.buf[0], client.buf[1], client.buf[2], client.buf[3],
                                        ]) as usize;
                                        let version = client.buf[4];
                                        let kind = client.buf[5];

                                        if version != IPC_VERSION || len > MAX_PAYLOAD {
                                            client.buf.clear();
                                            return Ok(PostAction::Remove);
                                        }
                                        if client.buf.len() < HEADER_LEN + len {
                                            break;
                                        }
                                        let payload = client.buf[HEADER_LEN..HEADER_LEN + len].to_vec();
                                        client.buf.drain(..HEADER_LEN + len);

                                        if kind == KIND_COMMAND {
                                            if let Ok(cmd) = serde_json::from_slice::<Value>(&payload) {
                                                state.handle_command(&cmd);
                                            }
                                        }
                                    }
                                    if client.buf.len() > HEADER_LEN + MAX_PAYLOAD {
                                        client.buf.clear();
                                    }
                                    Ok(PostAction::Continue)
                                },
                            )
                            .map_err(|e| io::Error::other(e.to_string()))?;

                        state.send_ready(&mut peer);
                        state.ipc_clients.push(peer);
                    }
                    Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                    Err(e) => return Err(e),
                }
            }
            Ok(PostAction::Continue)
        },
    )?;

    Ok(())
}
