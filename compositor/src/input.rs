use std::cell::RefCell;

use smithay::{
    backend::input::{
        AbsolutePositionEvent, Axis, AxisSource, ButtonState, Event, InputBackend, InputEvent,
        KeyState, KeyboardKeyEvent, PointerAxisEvent, PointerButtonEvent,
    },
    input::{
        keyboard::{FilterResult, Keysym, ModifiersState, keysyms as xkb},
        pointer::{AxisFrame, ButtonEvent, MotionEvent},
    },
    reexports::wayland_server::protocol::wl_surface::WlSurface,
    utils::SERIAL_COUNTER,
};

use crate::state::{WORKSPACES, ZdeState};

enum Action {
    None,
    Exec(String),
    Close,
    Workspace(usize),
    Quit,
    ToggleLayout,
    CycleKeyboard,
    ToggleLauncher,
    Palette,
    Clipboard,
    Screenshot,
    Lock,
    Ai,
    VolumeUp,
    VolumeDown,
    Mute,
}

fn shortcut(modifiers: ModifiersState, keysym: Keysym, layout_switch: &str) -> Action {
    // Screenshot: the Print key alone (without Logo), or Mod+Shift+S.
    if keysym == Keysym::Print
        || (modifiers.logo && modifiers.shift && keysym == Keysym::S)
    {
        return Action::Screenshot;
    }

    // XF86 media keys work without Logo and are forwarded to the shell via IPC.
    if keysym == Keysym::XF86_AudioRaiseVolume {
        return Action::VolumeUp;
    }
    if keysym == Keysym::XF86_AudioLowerVolume {
        return Action::VolumeDown;
    }
    if keysym == Keysym::XF86_AudioMute {
        return Action::Mute;
    }

    // Input-layout switch combos (Settings > Keyboard, Mouse & Input). These
    // fire without the Logo key; Super+Space takes precedence over the
    // window-layout toggle when it is the configured switch.
    let is_shift = keysym.raw() == xkb::KEY_Shift_L || keysym.raw() == xkb::KEY_Shift_R;
    let is_caps = keysym.raw() == xkb::KEY_Caps_Lock;
    if layout_switch == "alt_shift" && modifiers.alt && is_shift {
        return Action::CycleKeyboard;
    }
    if layout_switch == "ctrl_shift" && modifiers.ctrl && modifiers.shift && is_shift {
        return Action::CycleKeyboard;
    }
    if layout_switch == "capslock" && is_caps {
        return Action::CycleKeyboard;
    }
    if layout_switch == "super_space" && modifiers.logo && keysym == Keysym::space {
        return Action::CycleKeyboard;
    }

    // The remaining shortcuts require the Logo key (Super/Windows).
    if !modifiers.logo {
        return Action::None;
    }

    // Mod+Shift+Esc: end the session (handled in the loop via loop_signal).
    if modifiers.shift && keysym == Keysym::Escape {
        return Action::Quit;
    }
    if keysym == Keysym::Return {
        let program = std::env::var("ZDE_TERMINAL").unwrap_or_else(|_| "foot".into());
        return Action::Exec(program);
    }
    // Accept both q and Q to avoid CapsLock state differences.
    if keysym == Keysym::q || keysym == Keysym::Q {
        return Action::Close;
    }
    if (xkb::KEY_1..=xkb::KEY_9).contains(&keysym.raw()) {
        let index = (keysym.raw() - xkb::KEY_1) as usize;
        if index < WORKSPACES {
            return Action::Workspace(index);
        }
    }
    if keysym == Keysym::space {
        return Action::ToggleLayout;
    }
    if keysym == Keysym::l {
        return Action::Lock;
    }
    // Mod+K: Mira Command Palette.
    if keysym == Keysym::k || keysym == Keysym::K {
        return Action::Palette;
    }
    // Mod+V: clipboard history manager.
    if keysym == Keysym::v || keysym == Keysym::V {
        return Action::Clipboard;
    }
    // Mod+A (or a with CapsLock): Mira AI assistant.
    if keysym == Keysym::a || keysym == Keysym::A {
        return Action::Ai;
    }
    // Without Shift the lowercase d is produced; we also accept D with Shift/CapsLock.
    if keysym == Keysym::d || keysym == Keysym::D {
        return Action::ToggleLauncher;
    }
    Action::None
}

impl ZdeState {
    pub fn process_input_event<I: InputBackend>(&mut self, event: InputEvent<I>) {
        // Any input counts as activity; wake the screen if blanked and reset the idle timer.
        if self.note_activity() {
            self.request_redraw();
        }
        match event {
            InputEvent::Keyboard { event, .. } => {
                let serial = SERIAL_COUNTER.next_serial();
                let time = event.time() as u32;
                let action = RefCell::new(Action::None);
                // Snapshot the switch config so the keyboard callback does
                // not need to borrow self (it is passed as the data pointer).
                let layout_switch = self.layout_switch.clone();

                self.seat.get_keyboard().unwrap().input::<(), _>(
                    self,
                    event.key_code(),
                    event.state(),
                    serial,
                    time,
                    |_, modifiers, handle| {
                        if event.state() == KeyState::Pressed {
                            let found =
                                shortcut(*modifiers, handle.modified_sym(),
                                         layout_switch.as_str());
                            if !matches!(found, Action::None) {
                                *action.borrow_mut() = found;
                                // Smithay 0.7: Intercept carries a value of type T = ()
                                return FilterResult::Intercept(());
                            }
                        }
                        FilterResult::Forward
                    },
                );

                match action.into_inner() {
                    Action::Exec(program) => {
                        self.spawn_client(&program);
                    }
                    Action::Lock => self.spawn_lock(),
                    Action::Ai => self.spawn_ai(),
                    Action::Close => self.handle_command(&serde_json::json!({"cmd": "close"})),
                    Action::Workspace(index) => self.set_workspace(index),
                    Action::Quit => self.loop_signal.stop(),
                    Action::ToggleLayout => self.handle_command(&serde_json::json!({"cmd": "toggle_layout"})),
                    Action::CycleKeyboard => self.handle_command(&serde_json::json!({"cmd": "cycle_keyboard_layout"})),
                    Action::ToggleLauncher => self.handle_command(&serde_json::json!({"cmd": "toggle_launcher"})),
                    Action::Palette => self.broadcast(serde_json::json!({"event": "palette"})),
                    Action::Clipboard => self.broadcast(serde_json::json!({"event": "clipboard"})),
                    Action::Screenshot => self.handle_command(&serde_json::json!({"cmd": "screenshot"})),
                    // Media keys: the compositor emits the event and the shell runs wpctl (the audio source lives in Python).
                    Action::VolumeUp => self.broadcast(serde_json::json!({"event": "media", "action": "volume_up"})),
                    Action::VolumeDown => self.broadcast(serde_json::json!({"event": "media", "action": "volume_down"})),
                    Action::Mute => self.broadcast(serde_json::json!({"event": "media", "action": "mute"})),
                    Action::None => {}
                }
            }
            InputEvent::PointerMotionAbsolute { event, .. } => {
                let Some(output) = self.space.outputs().next().cloned() else {
                    return;
                };
                let Some(output_geo) = self.space.output_geometry(&output) else {
                    return;
                };
                let pos = event.position_transformed(output_geo.size) + output_geo.loc.to_f64();
                let serial = SERIAL_COUNTER.next_serial();
                let pointer = self.seat.get_pointer().unwrap();
                let under = self.surface_under(pos);
                pointer.motion(
                    self,
                    under,
                    &MotionEvent {
                        location: pos,
                        serial,
                        time: event.time() as u32,
                    },
                );
                pointer.frame(self);
            }
            InputEvent::PointerButton { event, .. } => {
                let pointer = self.seat.get_pointer().unwrap();
                let keyboard = self.seat.get_keyboard().unwrap();
                let serial = SERIAL_COUNTER.next_serial();
                let button = event.button_code();
                let button_state = event.state();

                if ButtonState::Pressed == button_state && !pointer.is_grabbed() {
                    if let Some((window, _loc)) = self
                        .space
                        .element_under(pointer.current_location())
                        .map(|(w, l)| (w.clone(), l))
                    {
                        self.focus_window(&window);
                    } else if let Some((surface, _)) =
                        self.surface_under(pointer.current_location())
                    {
                        // A layer-shell surface (such as the Start menu) can take keyboard focus.
                        keyboard.set_focus(self, Some(surface), serial);
                    } else {
                        for w in self.workspace_windows[self.active_workspace].iter() {
                            w.set_activated(false);
                            if let Some(t) = w.toplevel() {
                                t.send_pending_configure();
                            }
                        }
                        keyboard.set_focus(self, Option::<WlSurface>::None, serial);
                        self.emit_focus();
                    }
                }

                pointer.button(
                    self,
                    &ButtonEvent {
                        button,
                        state: button_state,
                        serial,
                        time: event.time() as u32,
                    },
                );
                pointer.frame(self);
            }
            InputEvent::PointerAxis { event, .. } => {
                let source = event.source();
                let horizontal_amount = event
                    .amount(Axis::Horizontal)
                    .unwrap_or_else(|| event.amount_v120(Axis::Horizontal).unwrap_or(0.0) * 15.0 / 120.);
                let vertical_amount = event
                    .amount(Axis::Vertical)
                    .unwrap_or_else(|| event.amount_v120(Axis::Vertical).unwrap_or(0.0) * 15.0 / 120.);
                let horizontal_amount_discrete = event.amount_v120(Axis::Horizontal);
                let vertical_amount_discrete = event.amount_v120(Axis::Vertical);

                let mut frame = AxisFrame::new(event.time() as u32).source(source);
                if horizontal_amount != 0.0 {
                    frame = frame.value(Axis::Horizontal, horizontal_amount);
                    if let Some(discrete) = horizontal_amount_discrete {
                        frame = frame.v120(Axis::Horizontal, discrete as i32);
                    }
                }
                if vertical_amount != 0.0 {
                    frame = frame.value(Axis::Vertical, vertical_amount);
                    if let Some(discrete) = vertical_amount_discrete {
                        frame = frame.v120(Axis::Vertical, discrete as i32);
                    }
                }
                if source == AxisSource::Finger {
                    if event.amount(Axis::Horizontal) == Some(0.0) {
                        frame = frame.stop(Axis::Horizontal);
                    }
                    if event.amount(Axis::Vertical) == Some(0.0) {
                        frame = frame.stop(Axis::Vertical);
                    }
                }
                let pointer = self.seat.get_pointer().unwrap();
                pointer.axis(self, frame);
                pointer.frame(self);
            }
            _ => {}
        }
    }
}