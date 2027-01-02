use std::{
    collections::HashMap,
    ffi::OsString,
    io::{self, Write},
    os::unix::net::UnixStream,
    sync::{Arc, atomic::{AtomicBool, Ordering}},
    time::Instant,
};

use serde_json::{Value, json};
use smithay::{
    desktop::{PopupManager, Space, Window, WindowSurfaceType, layer_map_for_output},
    input::{Seat, SeatState},
    reexports::{
        calloop::{
            EventLoop, Interest, LoopSignal, Mode, PostAction, channel, generic::Generic,
        },
        wayland_protocols::xdg::shell::server::xdg_toplevel,
        wayland_server::{
            Display, DisplayHandle,
            backend::{ClientData, ClientId, DisconnectReason},
            protocol::wl_surface::WlSurface,
        },
    },
    utils::{Logical, Point, Rectangle},
    wayland::{
        compositor::{CompositorClientState, CompositorState, with_states},
        output::OutputManagerState,
        selection::data_device::DataDeviceState,
        shell::{
            wlr_layer::{Layer, WlrLayerShellState},
            xdg::{XdgShellState, XdgToplevelSurfaceData},
        },
        shm::ShmState,
        socket::ListeningSocketSource,
    },
};

use crate::ipc::{KIND_EVENT, frame};
use crate::layout::apply_layout;

pub const WORKSPACES: usize = 5;
/// Height of the reserved bar area (a floating capsule with margins) — matches PANEL_HEIGHT in panel.py.
pub const PANEL_HEIGHT: i32 = 46;
pub const WINDOW_MARGIN: i32 = 16;

/// Window layout mode: five real strategies, switchable at runtime.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LayoutMode {
    /// One large master window on the left, the rest stacked on the right.
    MasterStack,
    /// Free-floating macOS-style windows (move/resize without constraints).
    Floating,
    /// Niri-style columns: windows side by side, scrolled horizontally.
    Columns,
    /// Bspwm-style equal grid split of the whole area.
    Grid,
    /// Every window fills the screen; switch between them quickly.
    Monocle,
}

impl LayoutMode {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::MasterStack => "master_stack",
            Self::Floating => "floating",
            Self::Columns => "columns",
            Self::Grid => "grid",
            Self::Monocle => "monocle",
        }
    }

    /// Parse a mode name coming from IPC; unknown names fall back to
    /// MasterStack. "tiling" is accepted as a legacy alias.
    pub fn from_name(name: &str) -> Self {
        match name {
            "floating" => Self::Floating,
            "columns" => Self::Columns,
            "grid" => Self::Grid,
            "monocle" => Self::Monocle,
            "master_stack" | "master-stack" | "tiling" | "master" => Self::MasterStack,
            _ => Self::MasterStack,
        }
    }

    /// Cycle to the next mode (Mod+Space).
    pub fn next(self) -> Self {
        match self {
            Self::MasterStack => Self::Floating,
            Self::Floating => Self::Columns,
            Self::Columns => Self::Grid,
            Self::Grid => Self::Monocle,
            Self::Monocle => Self::MasterStack,
        }
    }

    pub fn toggle(self) -> Self {
        self.next()
    }
}

pub struct ZdeState {
    pub start_time: Instant,
    pub socket_name: OsString,
    pub display_handle: DisplayHandle,
    pub space: Space<Window>,
    pub loop_signal: LoopSignal,
    pub popups: PopupManager,

    // Smithay protocol states
    pub compositor_state: CompositorState,
    pub xdg_shell_state: XdgShellState,
    pub layer_shell_state: WlrLayerShellState,
    pub shm_state: ShmState,
    /// Creates the xdg-output global; retained for the lifetime of the Compositor
    #[allow(dead_code)]
    pub output_manager_state: OutputManagerState,
    pub seat_state: SeatState<ZdeState>,
    pub data_device_state: DataDeviceState,
    pub seat: Seat<Self>,

    // State authority
    pub active_workspace: usize,
    pub workspace_windows: [Vec<Window>; WORKSPACES],
    /// Non-blocking sockets for connected clients; all managed on the single event-loop thread.
    pub ipc_clients: Vec<UnixStream>,
    /// Coalesced redraw request (at most one message in the queue) → idle with no render loops
    pub redraw_tx: Option<channel::Sender<()>>,
    pub redraw_pending: Arc<AtomicBool>,
    pub layout_mode: LayoutMode,
    /// Ratio of the master area in the Master-Stack layout.
    pub split_ratio: f32,
    /// Gap between windows (logical pixels), adjustable from the Settings app.
    pub gap: i32,
    /// True when the shell bar sits at the top (macOS/GNOME style); the
    /// window area then reserves the top instead of the bottom.
    pub panel_top: bool,
    /// Configured XKB input layouts (Settings > Keyboard, Mouse & Input).
    /// The active one is `xkb_layouts[xkb_index]`; the input-switch
    /// shortcut cycles through the list at runtime.
    pub xkb_layouts: Vec<String>,
    /// Index of the active layout inside `xkb_layouts`.
    pub xkb_index: usize,
    /// Input-layout switch shortcut: "none", "alt_shift", "super_space",
    /// "capslock" or "ctrl_shift".
    pub layout_switch: String,
    /// Stable numeric ID for each window (for the taskbar over IPC).
    pub window_seq: u64,
    pub window_ids: HashMap<Window, u64>,
    /// Floating-mode window positions, stored by window identity.
    pub floating_geos: HashMap<Window, Rectangle<i32, Logical>>,
    /// Fullscreen window for each workspace (if any).
    pub workspace_fullscreen: [Option<Window>; WORKSPACES],
    /// Pending screenshot flag; the render path captures it after the next frame.
    pub screenshot_pending: bool,
    /// Idle power policy (in seconds; 0 = disabled).
    pub idle_blank_secs: u32,
    pub idle_suspend_secs: u32,
    /// Last user activity (keyboard/mouse); updated from input events.
    pub last_activity: Instant,
    /// Screen is blanked (idle policy); the render path draws a black frame.
    pub screen_blank: bool,
    /// Prevents repeated systemctl suspend sends until new activity.
    pub suspend_fired: bool,
}

impl ZdeState {
    pub fn new(
        event_loop: &mut EventLoop<Self>,
        display: Display<Self>,
        wayland_name: &str,
    ) -> Self {
        let start_time = Instant::now();
        let dh = display.handle();

        let compositor_state = CompositorState::new::<Self>(&dh);
        let xdg_shell_state = XdgShellState::new::<Self>(&dh);
        let layer_shell_state = WlrLayerShellState::new::<Self>(&dh);
        let shm_state = ShmState::new::<Self>(&dh, vec![]);
        let output_manager_state = OutputManagerState::new_with_xdg_output::<Self>(&dh);
        let data_device_state = DataDeviceState::new::<Self>(&dh);
        let popups = PopupManager::default();

        let mut seat_state = SeatState::new();
        let mut seat: Seat<Self> = seat_state.new_wl_seat(&dh, "zde");
        seat.add_keyboard(Default::default(), 200, 25)
            .expect("failed to add keyboard");
        seat.add_pointer();

        let socket_name = Self::init_wayland_listener(display, event_loop, wayland_name);
        let loop_signal = event_loop.get_signal();

        Self {
            start_time,
            socket_name,
            display_handle: dh,
            space: Space::default(),
            loop_signal,
            popups,
            compositor_state,
            xdg_shell_state,
            layer_shell_state,
            shm_state,
            output_manager_state,
            seat_state,
            data_device_state,
            seat,
            active_workspace: 0,
            workspace_windows: std::array::from_fn(|_| Vec::new()),
            ipc_clients: Vec::new(),
            redraw_tx: None,
            redraw_pending: Arc::new(AtomicBool::new(false)),
            layout_mode: LayoutMode::MasterStack,
            split_ratio: 0.55,
            gap: crate::layout::WINDOW_GAP,
            panel_top: false,
            xkb_layouts: vec!["us".to_string()],
            xkb_index: 0,
            layout_switch: "none".to_string(),
            window_seq: 1,
            window_ids: HashMap::new(),
            floating_geos: HashMap::new(),
            workspace_fullscreen: std::array::from_fn(|_| None),
            screenshot_pending: false,
            idle_blank_secs: 300,
            idle_suspend_secs: 900,
            last_activity: start_time,
            screen_blank: false,
            suspend_fired: false,
        }
    }

    /// Record user activity; returns true if the screen state changed (a redraw is needed).
    pub fn note_activity(&mut self) -> bool {
        let was_blank = self.screen_blank;
        self.last_activity = Instant::now();
        self.suspend_fired = false;
        self.screen_blank = false;
        was_blank
    }

    /// Periodic idle check: returns (blank state changed, should suspend).
    pub fn check_idle(&mut self) -> (bool, bool) {
        let idle = self.last_activity.elapsed().as_secs();
        let mut blank_changed = false;
        if self.idle_blank_secs > 0
            && !self.screen_blank
            && idle >= u64::from(self.idle_blank_secs)
        {
            self.screen_blank = true;
            blank_changed = true;
        }
        let mut suspend = false;
        if self.idle_suspend_secs > 0
            && !self.suspend_fired
            && idle >= u64::from(self.idle_suspend_secs)
        {
            self.suspend_fired = true;
            suspend = true;
        }
        (blank_changed, suspend)
    }

    /// Called on any commit or state change; never blocks and never accumulates in the queue.
    pub fn request_redraw(&self) {
        if let Some(tx) = &self.redraw_tx
            && !self.redraw_pending.swap(true, Ordering::AcqRel)
        {
            let _ = tx.send(());
        }
    }

    fn init_wayland_listener(
        display: Display<Self>,
        event_loop: &mut EventLoop<Self>,
        name: &str,
    ) -> OsString {
        let listening_socket = match ListeningSocketSource::with_name(name) {
            Ok(source) => source,
            Err(err) => {
                tracing::warn!(?err, "fixed wayland name unavailable, falling back to auto");
                ListeningSocketSource::new_auto().expect("failed to create wayland listener")
            }
        };
        let socket_name = listening_socket.socket_name().to_os_string();

        event_loop
            .handle()
            .insert_source(listening_socket, move |client_stream, _, state| {
                if let Err(err) = state
                    .display_handle
                    .insert_client(client_stream, Arc::new(ClientState::default()))
                {
                    tracing::warn!(?err, "failed to insert wayland client");
                }
            })
            .expect("failed to insert wayland listener");

        event_loop
            .handle()
            .insert_source(
                Generic::new(display, Interest::READ, Mode::Level),
                |_, display, state| {
                    // display is never dropped during the lifetime of the loop
                    unsafe {
                        if let Err(err) = display.get_mut().dispatch_clients(state) {
                            tracing::warn!(?err, "wayland dispatch error");
                        }
                    }
                    Ok(PostAction::Continue)
                },
            )
            .expect("failed to insert wayland display source");

        socket_name
    }

    /// Send an event to every client without blocking: on EAGAIN the event is dropped
    /// (all our events are coalescible and re-sent on the next change).
    pub fn broadcast(&mut self, value: Value) {
        let bytes = frame(KIND_EVENT, &value);
        let mut alive = Vec::with_capacity(self.ipc_clients.len());
        for mut stream in self.ipc_clients.drain(..) {
            match stream.write(&bytes) {
                Ok(_) => alive.push(stream),
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => alive.push(stream),
                Err(_) => { /* Closed client: removed */ }
            }
        }
        self.ipc_clients = alive;
    }

    pub fn send_ready(&self, stream: &mut UnixStream) {
        let value = json!({
            "event": "ready",
            "wayland_socket": self.socket_name.to_string_lossy(),
            "workspaces": WORKSPACES,
            "active": self.active_workspace,
        });
        let _ = stream.write(&frame(KIND_EVENT, &value));
    }

    pub fn handle_command(&mut self, cmd: &Value) {
        let Some(name) = cmd.get("cmd").and_then(Value::as_str) else {
            return;
        };
        match name {
            "exec" => {
                // We pass the whole line to a shell wrapper because .desktop commands contain
                // arguments and field codes (%u and others after sanitization), as do interactive
                // install commands such as: foot -e bash -lc 'dnf install -y vlc'.
                if let Some(command_line) = cmd.get("arg").and_then(Value::as_str) {
                    if !command_line.trim().is_empty() {
                        self.spawn_client(command_line);
                    }
                }
            }
            "close" => {
                if let Some(window) = self.active_window() {
                    if let Some(toplevel) = window.toplevel() {
                        toplevel.send_close();
                    }
                }
            }
            "list_windows" => self.broadcast_windows(),
            "focus_window" => {
                if let Some(id) = cmd.get("arg").and_then(Value::as_u64) {
                    if let Some((ws, window)) = self.window_by_id(id) {
                        if ws != self.active_workspace {
                            self.set_workspace(ws);
                        }
                        self.focus_window(&window);
                    }
                }
            }
            "close_window" => {
                if let Some(id) = cmd.get("arg").and_then(Value::as_u64) {
                    if let Some((_ws, window)) = self.window_by_id(id) {
                        if let Some(toplevel) = window.toplevel() {
                            toplevel.send_close();
                        }
                    }
                }
            }
            "workspace" => {
                if let Some(index) = cmd.get("arg").and_then(Value::as_u64) {
                    self.set_workspace(index as usize);
                }
            }
            "layout" => {
                if let Some(mode) = cmd.get("arg").and_then(Value::as_str) {
                    self.set_layout_mode(LayoutMode::from_name(mode));
                }
            }
            "toggle_layout" => self.toggle_layout(),
            "set_gap" => {
                if let Some(gap) = cmd.get("arg").and_then(Value::as_i64) {
                    // Safe range preventing negative values or gaps that swallow the screen.
                    self.gap = (gap as i32).clamp(0, 64);
                    self.relayout_active();
                    self.broadcast(json!({"event": "gap", "value": self.gap}));
                }
            }
            "set_split_ratio" => {
                // Master-area share (0.25..0.75) for the Master-Stack layout.
                if let Some(ratio) = cmd.get("arg").and_then(Value::as_f64) {
                    self.split_ratio = (ratio as f32).clamp(0.25, 0.75);
                    self.relayout_active();
                }
            }
            "set_panel_position" => {
                // arg = "top" | "bottom": move the reserved bar zone.
                if let Some(arg) = cmd.get("arg").and_then(Value::as_str) {
                    let top = arg == "top";
                    if self.panel_top != top {
                        self.panel_top = top;
                        self.relayout_active();
                        self.broadcast(json!({
                            "event": "panel_position",
                            "value": if top { "top" } else { "bottom" }
                        }));
                    }
                }
            }
            "set_idle_policy" => {
                // arg = {"blank": seconds, "suspend": seconds}; zero = disabled.
                if let Some(arg) = cmd.get("arg").and_then(Value::as_object) {
                    self.idle_blank_secs = arg
                        .get("blank")
                        .and_then(Value::as_u64)
                        .unwrap_or(0)
                        .try_into()
                        .unwrap_or(0);
                    self.idle_suspend_secs = arg
                        .get("suspend")
                        .and_then(Value::as_u64)
                        .unwrap_or(0)
                        .try_into()
                        .unwrap_or(0);
                    self.note_activity();
                    self.request_redraw();
                }
            }
            "set_keyboard_layout" => {
                // Single-layout form (legacy): replace the list with one entry.
                if let Some(layout) = cmd.get("arg").and_then(Value::as_str) {
                    self.xkb_layouts = vec![layout.to_string()];
                    self.xkb_index = 0;
                    self.apply_xkb_layout();
                }
            }
            "set_keyboard_layouts" => {
                // Input-source list from Settings; apply the first entry live.
                if let Some(Value::Array(items)) = cmd.get("arg") {
                    let mut list: Vec<String> = Vec::new();
                    for item in items {
                        if let Some(s) = item.as_str() {
                            let s = s.trim().to_string();
                            if !s.is_empty() && !list.contains(&s) {
                                list.push(s);
                            }
                            if list.len() >= 5 {
                                break;
                            }
                        }
                    }
                    if list.is_empty() {
                        list.push("us".to_string());
                    }
                    self.xkb_layouts = list;
                    self.xkb_index = 0;
                    self.apply_xkb_layout();
                }
            }
            "set_layout_switch" => {
                // Which key combo cycles the input layouts.
                if let Some(mode) = cmd.get("arg").and_then(Value::as_str) {
                    if matches!(mode, "none" | "alt_shift" | "super_space"
                                    | "capslock" | "ctrl_shift") {
                        self.layout_switch = mode.to_string();
                        self.broadcast(json!({
                            "event": "layout_switch", "value": mode
                        }));
                    }
                }
            }
            "set_key_repeat" => {
                // arg = {"rate": repeats_per_sec, "delay": ms_before_repeat}.
                if let Some(arg) = cmd.get("arg").and_then(Value::as_object) {
                    let rate = arg.get("rate").and_then(Value::as_i64)
                        .unwrap_or(25).clamp(5, 100) as i32;
                    let delay = arg.get("delay").and_then(Value::as_i64)
                        .unwrap_or(200).clamp(50, 2000) as i32;
                    if let Some(keyboard) = self.seat.get_keyboard() {
                        keyboard.change_repeat_info(rate, delay);
                    }
                    self.broadcast(json!({
                        "event": "key_repeat", "rate": rate, "delay": delay
                    }));
                }
            }
            "cycle_keyboard_layout" => self.cycle_keyboard_layout(),
            "fullscreen" => {
                if let Some(window) = self.active_window() {
                    self.set_fullscreen(&window, true);
                }
            }
            "unfullscreen" => {
                if let Some(window) = self.active_window() {
                    self.set_fullscreen(&window, false);
                }
            }
            "screenshot" => {
                // Captured from the next frame in the render path (where the renderer is available).
                // request_redraw guarantees a frame even if the screen is idle.
                self.screenshot_pending = true;
                self.request_redraw();
            }
            "toggle_launcher" => {
                // The Mod+D shortcut reaches the compositor; it emits the event to the shell to toggle the launcher window.
                self.broadcast(json!({"event": "toggle_launcher"}));
            }
            "refocus" => {
                // A layer such as the Start menu closes and focus returns to the active window.
                if let Some(window) = self.active_window() {
                    self.focus_window(&window);
                } else if let Some(keyboard) = self.seat.get_keyboard() {
                    keyboard.set_focus(
                        self,
                        Option::<WlSurface>::None,
                        smithay::utils::SERIAL_COUNTER.next_serial(),
                    );
                }
            }
            "quit" => self.loop_signal.stop(),
            "ping" => self.broadcast(json!({"event": "pong"})),
            "dock_panel" => { /* Handled in new_toplevel via the zde-panel title */ }
            _ => tracing::warn!(name, "unknown IPC command"),
        }
    }

    /// Spawn a client (terminal/lock/app) inside the ZDE session.
    ///
    /// Necessary because the compositor's own environment carries the host surface's
    /// WAYLAND_DISPLAY (used by winit for rendering), so we redirect the child to the ZDE socket.
    pub fn spawn_client(&self, command_line: &str) {
        let mut cmd = std::process::Command::new("/bin/sh");
        cmd.arg("-c").arg(command_line);
        cmd.env("WAYLAND_DISPLAY", self.socket_name.as_os_str());
        if let Ok(runtime) = std::env::var("XDG_RUNTIME_DIR") {
            cmd.env("XDG_RUNTIME_DIR", runtime);
        }
        cmd.env("XDG_CURRENT_DESKTOP", "ZDE");
        cmd.stdin(std::process::Stdio::null());
        cmd.stdout(std::process::Stdio::null());
        cmd.stderr(std::process::Stdio::null());
        if let Err(err) = cmd.spawn() {
            tracing::warn!(?err, command_line, "client spawn failed");
        }
    }

    /// Launch the standalone lock screen.
    pub fn spawn_lock(&self) {
        let home = std::env::var("HOME").unwrap_or_else(|_| "/tmp".into());
        let lock = format!("{home}/.local/bin/zde-lock");
        self.spawn_client(&lock);
    }

    /// Launch the Mira AI assistant (Mod+A or the bar button).
    pub fn spawn_ai(&self) {
        let home = std::env::var("HOME").unwrap_or_else(|_| "/tmp".into());
        let ai = format!("{home}/.local/bin/mira-ai");
        self.spawn_client(&ai);
    }

    pub fn active_window(&self) -> Option<Window> {
        self.workspace_windows[self.active_workspace].last().cloned()
    }

    /// Assign a window a stable numeric ID for the lifetime of the session.
    pub fn register_window(&mut self, window: &Window) -> u64 {
        if let Some(id) = self.window_ids.get(window) {
            return *id;
        }
        let id = self.window_seq;
        self.window_seq = self.window_seq.saturating_add(1);
        self.window_ids.insert(window.clone(), id);
        id
    }

    fn window_id(&self, window: &Window) -> u64 {
        self.window_ids.get(window).copied().unwrap_or(0)
    }

    /// Find a window by its numeric ID across all workspaces.
    pub fn window_by_id(&self, id: u64) -> Option<(usize, Window)> {
        for (ws, list) in self.workspace_windows.iter().enumerate() {
            for window in list {
                if self.window_ids.get(window).copied() == Some(id) {
                    return Some((ws, window.clone()));
                }
            }
        }
        None
    }

    /// Emit the list of open windows (for the interactive taskbar).
    pub fn broadcast_windows(&mut self) {
        let active = self.active_workspace;
        let active_id = self
            .workspace_windows[active]
            .last()
            .map(|w| self.window_id(w));
        let mut items = Vec::new();
        for (ws, list) in self.workspace_windows.iter().enumerate() {
            for window in list {
                let (title, app_id) = window
                    .toplevel()
                    .and_then(|t| toplevel_info(t.wl_surface()))
                    .unwrap_or((None, None));
                let id = self.window_id(window);
                items.push(json!({
                    "id": id,
                    "title": title,
                    "app_id": app_id,
                    "workspace": ws,
                    "active": active_id == Some(id),
                }));
            }
        }
        self.broadcast(json!({"event": "windows", "items": items}));
    }

    pub fn set_workspace(&mut self, index: usize) {
        if index >= WORKSPACES || index == self.active_workspace {
            return;
        }
        // Hide the current workspace's windows (they stay in workspace_windows).
        for window in self.workspace_windows[self.active_workspace].iter() {
            self.space.unmap_elem(window);
        }

        self.active_workspace = index;

        // relayout_active re-runs map_element for every window of the new workspace and sets their sizes.
        self.relayout_active();

        if let Some(window) = self.active_window() {
            self.focus_window(&window);
        } else if let Some(keyboard) = self.seat.get_keyboard() {
            keyboard.set_focus(
                self,
                Option::<WlSurface>::None,
                smithay::utils::SERIAL_COUNTER.next_serial(),
            );
            self.emit_focus();
        }

        self.broadcast(json!({"event": "workspace", "active": index}));
        self.broadcast_windows();
    }

    pub fn set_layout_mode(&mut self, mode: LayoutMode) {
        self.layout_mode = mode;
        self.relayout_active();
        self.broadcast(json!({"event": "layout", "mode": mode.as_str()}));
    }

    /// Cycle the layout mode through the five strategies (Mod+Space).
    pub fn toggle_layout(&mut self) {
        let next = self.layout_mode.toggle();
        self.set_layout_mode(next);
    }

    /// Apply the currently selected XKB input layout live (no restart).
    pub fn apply_xkb_layout(&mut self) {
        let layout = self
            .xkb_layouts
            .get(self.xkb_index)
            .cloned()
            .unwrap_or_else(|| "us".to_string());
        if let Some(keyboard) = self.seat.get_keyboard() {
            let config = smithay::input::keyboard::XkbConfig {
                layout: layout.as_str().into(),
                ..Default::default()
            };
            if keyboard.set_xkb_config(self, config).is_ok() {
                self.broadcast(json!({
                    "event": "keyboard_layout", "layout": layout
                }));
            }
        }
    }

    /// Advance to the next configured input layout (input-switch shortcut).
    pub fn cycle_keyboard_layout(&mut self) {
        if self.xkb_layouts.len() > 1 {
            self.xkb_index = (self.xkb_index + 1) % self.xkb_layouts.len();
            self.apply_xkb_layout();
        }
    }

    /// Recompute and apply the geometry of the active workspace's windows.
    ///
    /// Called only on a real change to the window set or display mode, not in the
    /// render loop, so we do not send repeated configures or block the thread.
    pub fn relayout_active(&mut self) {
        let Some(output) = self.space.outputs().next().cloned() else {
            return;
        };
        // Clone the needed values before the multiple mutable borrows of self.
        let windows = self.workspace_windows[self.active_workspace].clone();
        let fullscreen = self.workspace_fullscreen[self.active_workspace].clone();
        let mode = self.layout_mode;
        let ratio = self.split_ratio;

        apply_layout(
            &mut self.space,
            &output,
            &windows,
            fullscreen.as_ref(),
            mode,
            ratio,
            self.gap,
            self.panel_top,
            &mut self.floating_geos,
        );
        self.request_redraw();
    }

    /// Toggle fullscreen for a window, tracking state per workspace and relayouting.
    pub fn set_fullscreen(&mut self, window: &Window, fullscreen: bool) {
        if let Some(toplevel) = window.toplevel() {
            toplevel.with_pending_state(|state| {
                if fullscreen {
                    state.states.set(xdg_toplevel::State::Fullscreen);
                } else {
                    state.states.unset(xdg_toplevel::State::Fullscreen);
                }
            });
            let _ = toplevel.send_pending_configure();
        }

        // Determine the workspace the window belongs to (or the active one by default).
        let workspace = self
            .workspace_windows
            .iter()
            .position(|list| list.iter().any(|w| w == window))
            .unwrap_or(self.active_workspace);

        if fullscreen {
            self.workspace_fullscreen[workspace] = Some(window.clone());
        } else if self.workspace_fullscreen[workspace].as_ref() == Some(window) {
            self.workspace_fullscreen[workspace] = None;
        }

        if workspace == self.active_workspace {
            self.relayout_active();
        }
        self.request_redraw();
    }

    /// Remove a destroyed window from all structures, then relayout and notify the shell.
    pub fn remove_window(&mut self, window: &Window) {
        for list in self.workspace_windows.iter_mut() {
            if let Some(pos) = list.iter().position(|w| w == window) {
                list.remove(pos);
            }
        }
        for fs in self.workspace_fullscreen.iter_mut() {
            if fs.as_ref() == Some(window) {
                *fs = None;
            }
        }
        self.floating_geos.remove(window);
        self.window_ids.remove(window);
        self.space.unmap_elem(window);
        self.relayout_active();
        self.emit_focus();
        self.broadcast_windows();
    }

    /// Match an xdg_toplevel surface to the window stored in the workspaces.
    pub fn find_window_for_surface(&self, surface: &WlSurface) -> Option<Window> {
        self.workspace_windows
            .iter()
            .flatten()
            .find(|w| {
                w.toplevel()
                    .is_some_and(|t| t.wl_surface() == surface)
            })
            .cloned()
    }

    pub fn window_origin(&self) -> Point<i32, Logical> {
        (WINDOW_MARGIN, PANEL_HEIGHT + WINDOW_MARGIN).into()
    }

    pub fn focus_window(&mut self, window: &Window) {
        self.space.raise_element(window, true);
        for wl in &mut self.workspace_windows {
            if let Some(pos) = wl.iter().position(|w| w == window) {
                let w = wl.remove(pos);
                wl.push(w);
            }
        }
        if let Some(toplevel) = window.toplevel() {
            let serial = smithay::utils::SERIAL_COUNTER.next_serial();
            self.seat
                .get_keyboard()
                .unwrap()
                .set_focus(self, Some(toplevel.wl_surface().clone()), serial);
        }
        self.emit_focus();
        self.broadcast_windows();
    }

    /// Hit-test taking layer surfaces (the bar) above regular windows into account
    pub fn surface_under(&self, pos: Point<f64, Logical>) -> Option<(WlSurface, Point<f64, Logical>)> {
        if let Some(output) = self.space.outputs().next() {
            let map = layer_map_for_output(output);
            for layer in [Layer::Overlay, Layer::Top, Layer::Bottom, Layer::Background] {
                if let Some(surface) = map.layer_under(layer, pos) {
                    let geo = map.layer_geometry(surface)?;
                    return surface
                        .surface_under(pos - geo.loc.to_f64(), WindowSurfaceType::ALL)
                        .map(|(s, p)| (s, (p + geo.loc).to_f64()));
                }
            }
        }
        self.space.element_under(pos).and_then(|(window, location)| {
            window
                .surface_under(pos - location.to_f64(), WindowSurfaceType::ALL)
                .map(|(s, p)| (s, (p + location).to_f64()))
        })
    }

    pub fn emit_focus(&mut self) {
        let info = self.active_window().and_then(|window| {
            let surface = window.toplevel()?.wl_surface();
            toplevel_info(surface)
        });
        let (title, app_id) = match info {
            Some((title, app_id)) => (Value::from(title), Value::from(app_id)),
            None => (Value::Null, Value::Null),
        };
        self.broadcast(json!({"event": "focus", "title": title, "app_id": app_id}));
    }
}

/// (title, app_id) from the installed xdg_toplevel state
pub fn toplevel_info(surface: &WlSurface) -> Option<(Option<String>, Option<String>)> {
    with_states(surface, |states| {
        let data = states.data_map.get::<XdgToplevelSurfaceData>()?.lock().ok()?;
        Some((data.title.clone(), data.app_id.clone()))
    })
}

#[derive(Default)]
pub struct ClientState {
    pub compositor_state: CompositorClientState,
}

impl ClientData for ClientState {
    fn initialized(&self, _client_id: ClientId) {}
    fn disconnected(&self, _client_id: ClientId, _reason: DisconnectReason) {}
}
