mod backend;
mod handlers;
mod input;
mod ipc;
mod layout;
mod screenshot;
mod state;

use std::path::PathBuf;

use smithay::reexports::{calloop::EventLoop, wayland_server::Display};
use tracing_subscriber::EnvFilter;
use state::ZdeState;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let filter = EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| EnvFilter::new("warn,zde_compositor=info"));
    tracing_subscriber::fmt().with_env_filter(filter).init();

    let wayland_name = std::env::var("ZDE_WAYLAND_NAME").unwrap_or_else(|_| "zde-wayland-0".into());
    let ipc_path = std::env::var_os("ZDE_IPC_SOCKET")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let runtime = std::env::var_os("XDG_RUNTIME_DIR")
                .map(PathBuf::from)
                .unwrap_or_else(|| std::env::temp_dir());
            runtime.join("zde").join("ipc.sock")
        });

    let mut event_loop: EventLoop<ZdeState> = EventLoop::try_new()?;
    let display: Display<ZdeState> = Display::new()?;
    let mut state = ZdeState::new(&mut event_loop, display, &wayland_name);

    ipc::init_ipc(&mut event_loop, &ipc_path)?;
    backend::init_winit(&mut event_loop, &mut state)?;

    tracing::info!(
        wayland = %state.socket_name.to_string_lossy(),
        ipc = %ipc_path.display(),
        "zde compositor ready"
    );

    event_loop.run(None, &mut state, |_| {})?;
    let _ = std::fs::remove_file(&ipc_path);
    Ok(())
}
