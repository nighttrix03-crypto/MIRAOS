use smithay::{
    backend::renderer::utils::on_commit_buffer_handler,
    desktop::{
        LayerSurface as DesktopLayerSurface, PopupKind, PopupManager, Space, Window,
        WindowSurfaceType, find_popup_root_surface, get_popup_toplevel_coords, layer_map_for_output,
    },
    input::{Seat, SeatHandler, SeatState},
    output::Output,
    reexports::wayland_server::{
        Client, Resource,
        protocol::{wl_buffer, wl_output, wl_seat, wl_surface::WlSurface},
    },
    utils::{Rectangle, Serial, SERIAL_COUNTER},
    wayland::{
        buffer::BufferHandler,
        compositor::{
            CompositorClientState, CompositorHandler, CompositorState, get_parent,
            is_sync_subsurface, with_states,
        },
        output::OutputHandler,
        selection::{
            SelectionHandler,
            data_device::{
                ClientDndGrabHandler, DataDeviceHandler, DataDeviceState, ServerDndGrabHandler,
                set_data_device_focus,
            },
        },
        shell::{
            wlr_layer::{
                Layer, LayerSurface as WlrLayerSurface, LayerSurfaceData, WlrLayerShellHandler,
                WlrLayerShellState,
            },
            xdg::{
                PopupSurface, PositionerState, ToplevelSurface, XdgShellHandler, XdgShellState,
                XdgToplevelSurfaceData,
            },
        },
        shm::{ShmHandler, ShmState},
    },
};

use crate::state::{ClientState, PANEL_HEIGHT, ZdeState, toplevel_info};

impl CompositorHandler for ZdeState {
    fn compositor_state(&mut self) -> &mut CompositorState {
        &mut self.compositor_state
    }

    fn client_compositor_state<'a>(&self, client: &'a Client) -> &'a CompositorClientState {
        &client.get_data::<ClientState>().unwrap().compositor_state
    }

    fn commit(&mut self, surface: &WlSurface) {
        on_commit_buffer_handler::<Self>(surface);
        // Any commit requests exactly one redraw (no continuous loop)
        self.request_redraw();

        if !is_sync_subsurface(surface) {
            let mut root = surface.clone();
            while let Some(parent) = get_parent(&root) {
                root = parent;
            }
            if let Some(window) = self
                .space
                .elements()
                .find(|w| w.toplevel().is_some_and(|t| t.wl_surface() == &root))
            {
                window.on_commit();
            }
        }

        handle_xdg_commit(&mut self.popups, &self.space, surface);
        handle_layer_commit(&self.space, surface);
    }
}

fn handle_xdg_commit(popups: &mut PopupManager, space: &Space<Window>, surface: &WlSurface) {
    if let Some(window) = space
        .elements()
        .find(|w| w.toplevel().is_some_and(|t| t.wl_surface() == surface))
        .cloned()
    {
        let initial_configure_sent = with_states(surface, |states| {
            states
                .data_map
                .get::<XdgToplevelSurfaceData>()
                .unwrap()
                .lock()
                .unwrap()
                .initial_configure_sent
        });
        if !initial_configure_sent {
            window.toplevel().unwrap().send_configure();
        }
    }

    popups.commit(surface);
    if let Some(PopupKind::Xdg(xdg)) = popups.find_popup(surface)
        && !xdg.is_initial_configure_sent()
    {
        let _ = xdg.send_configure();
    }
}

fn handle_layer_commit(space: &Space<Window>, surface: &WlSurface) {
    let Some(output) = space.outputs().find(|o| {
        layer_map_for_output(o)
            .layer_for_surface(surface, WindowSurfaceType::TOPLEVEL)
            .is_some()
    }) else {
        return;
    };
    let initial_configure_sent = with_states(surface, |states| {
        states
            .data_map
            .get::<LayerSurfaceData>()
            .map(|data| data.lock().unwrap().initial_configure_sent)
            .unwrap_or(true)
    });
    let mut map = layer_map_for_output(output);
    map.arrange();
    if !initial_configure_sent {
        if let Some(layer) = map.layer_for_surface(surface, WindowSurfaceType::TOPLEVEL) {
            layer.layer_surface().send_configure();
        }
    }
}

impl BufferHandler for ZdeState {
    fn buffer_destroyed(&mut self, _buffer: &wl_buffer::WlBuffer) {}
}

impl ShmHandler for ZdeState {
    fn shm_state(&self) -> &ShmState {
        &self.shm_state
    }
}

impl XdgShellHandler for ZdeState {
    fn xdg_shell_state(&mut self) -> &mut XdgShellState {
        &mut self.xdg_shell_state
    }

    fn new_toplevel(&mut self, surface: ToplevelSurface) {
        let is_fallback_panel = toplevel_info(surface.wl_surface())
            .and_then(|(title, _)| title)
            .as_deref()
            == Some("zde-panel");

        let output_geo = self
            .space
            .outputs()
            .next()
            .and_then(|o| self.space.output_geometry(o))
            .unwrap_or_else(|| Rectangle::from_size((1280, 800).into()));

        surface.with_pending_state(|state| {
            state.bounds = Some(if is_fallback_panel {
                (output_geo.size.w, PANEL_HEIGHT).into()
            } else {
                (1000, 700).into()
            });
        });

        let window = Window::new_wayland_window(surface);
        if is_fallback_panel {
            // Standalone fallback path when gtk4-layer-shell is unavailable.
            // It stays outside workspace_windows so window layout never affects it.
            self.space.map_element(window, output_geo.loc, false);
        } else {
            self.space
                .map_element(window.clone(), self.window_origin(), true);
            self.workspace_windows[self.active_workspace].push(window.clone());
            self.register_window(&window);
            self.focus_window(&window);
            // Apply the layout (tiling/floating) to the new window immediately.
            self.relayout_active();
        }
        self.request_redraw();
    }

    fn new_popup(&mut self, surface: PopupSurface, _positioner: PositionerState) {
        self.unconstrain_popup(&surface);
        let _ = self.popups.track_popup(PopupKind::Xdg(surface));
        self.request_redraw();
    }

    fn reposition_request(
        &mut self,
        surface: PopupSurface,
        positioner: PositionerState,
        token: u32,
    ) {
        surface.with_pending_state(|state| {
            state.geometry = positioner.get_geometry();
            state.positioner = positioner;
        });
        self.unconstrain_popup(&surface);
        surface.send_repositioned(token);
        self.request_redraw();
    }

    fn grab(&mut self, _surface: PopupSurface, _seat: wl_seat::WlSeat, _serial: Serial) {}

    fn toplevel_destroyed(&mut self, surface: ToplevelSurface) {
        // Remove the window from space and workspace_windows so no dead copy remains
        // that could be treated as the active window or enter layout calculations.
        let target = self.find_window_for_surface(surface.wl_surface());
        if let Some(window) = target {
            self.remove_window(&window);
        }
    }

    fn fullscreen_request(
        &mut self,
        surface: ToplevelSurface,
        _output: Option<wl_output::WlOutput>,
    ) {
        let target = self.find_window_for_surface(surface.wl_surface());
        if let Some(window) = target {
            self.set_fullscreen(&window, true);
        }
    }

    fn unfullscreen_request(&mut self, surface: ToplevelSurface) {
        let target = self.find_window_for_surface(surface.wl_surface());
        if let Some(window) = target {
            self.set_fullscreen(&window, false);
        }
    }

    fn title_changed(&mut self, surface: ToplevelSurface) {
        // Update the bar title only if this window is the currently active one.
        let active = self.active_window();
        let is_active = active
            .as_ref()
            .and_then(|w| w.toplevel())
            .is_some_and(|t| t.wl_surface() == surface.wl_surface());
        if is_active {
            self.emit_focus();
        }
        self.broadcast_windows();
    }

    fn app_id_changed(&mut self, surface: ToplevelSurface) {
        let active = self.active_window();
        let is_active = active
            .as_ref()
            .and_then(|w| w.toplevel())
            .is_some_and(|t| t.wl_surface() == surface.wl_surface());
        if is_active {
            self.emit_focus();
        }
        self.broadcast_windows();
    }
}

impl ZdeState {
    fn unconstrain_popup(&self, popup: &PopupSurface) {
        let Ok(root) = find_popup_root_surface(&PopupKind::Xdg(popup.clone())) else {
            return;
        };
        let Some(window) = self
            .space
            .elements()
            .find(|w| w.toplevel().is_some_and(|t| t.wl_surface() == &root))
        else {
            return;
        };
        let Some(output) = self.space.outputs().next() else {
            return;
        };
        let (Some(output_geo), Some(window_geo)) = (
            self.space.output_geometry(output),
            self.space.element_geometry(window),
        ) else {
            return;
        };
        let mut target = output_geo;
        target.loc -= get_popup_toplevel_coords(&PopupKind::Xdg(popup.clone()));
        target.loc -= window_geo.loc;
        popup.with_pending_state(|state| {
            state.geometry = state.positioner.get_unconstrained_geometry(target);
        });
    }
}

impl WlrLayerShellHandler for ZdeState {
    fn shell_state(&mut self) -> &mut WlrLayerShellState {
        &mut self.layer_shell_state
    }

    fn new_layer_surface(
        &mut self,
        surface: WlrLayerSurface,
        wl_output: Option<wl_output::WlOutput>,
        layer: Layer,
        namespace: String,
    ) {
        let output = wl_output
            .as_ref()
            .and_then(Output::from_resource)
            .or_else(|| self.space.outputs().next().cloned())
            .expect("no output for layer surface");
        // Save the Wayland surface before moving ownership of the surface into the layer map.
        let layer_wl_surface = surface.wl_surface().clone();
        let _ = layer_map_for_output(&output).map_layer(&DesktopLayerSurface::new(surface, namespace));

        // The Start menu (OVERLAY) must receive keyboard input as soon as it opens.
        if layer == Layer::Overlay {
            if let Some(keyboard) = self.seat.get_keyboard() {
                keyboard.set_focus(
                    self,
                    Some(layer_wl_surface),
                    SERIAL_COUNTER.next_serial(),
                );
            }
        }
        self.request_redraw();
    }

    fn layer_destroyed(&mut self, surface: WlrLayerSurface) {
        for output in self.space.outputs().cloned() {
            let mut map = layer_map_for_output(&output);
            let layer = map
                .layers()
                .find(|l| l.layer_surface() == &surface)
                .cloned();
            if let Some(layer) = layer {
                map.unmap_layer(&layer);
                break;
            }
        }
        self.request_redraw();
    }
}

impl SeatHandler for ZdeState {
    type KeyboardFocus = WlSurface;
    type PointerFocus = WlSurface;
    type TouchFocus = WlSurface;

    fn seat_state(&mut self) -> &mut SeatState<ZdeState> {
        &mut self.seat_state
    }

    fn cursor_image(&mut self, _seat: &Seat<Self>, _image: smithay::input::pointer::CursorImageStatus) {}

    fn focus_changed(&mut self, seat: &Seat<Self>, focused: Option<&WlSurface>) {
        let client = focused.and_then(|s| self.display_handle.get_client(s.id()).ok());
        set_data_device_focus(&self.display_handle, seat, client);
        // We do not emit focus here to avoid duplicate sends; focus_window emits when needed
    }
}

impl SelectionHandler for ZdeState {
    type SelectionUserData = ();
}

impl DataDeviceHandler for ZdeState {
    fn data_device_state(&self) -> &DataDeviceState {
        &self.data_device_state
    }
}

impl ClientDndGrabHandler for ZdeState {}
impl ServerDndGrabHandler for ZdeState {}

impl OutputHandler for ZdeState {}

// Smithay 0.7.1 uses individual delegation macros for each protocol
smithay::delegate_compositor!(ZdeState);
smithay::delegate_shm!(ZdeState);
smithay::delegate_xdg_shell!(ZdeState);
smithay::delegate_layer_shell!(ZdeState);
smithay::delegate_seat!(ZdeState);
smithay::delegate_data_device!(ZdeState);
smithay::delegate_output!(ZdeState);
