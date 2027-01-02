//! Layout engine: five window strategies with fullscreen support.
//!
//! Modes: Master-Stack, Floating (macOS style), Columns (Niri style),
//! Grid (bspwm style) and Monocle. Every function here operates only on
//! in-memory structures; there is no I/O and no background work, in line
//! with the "zero freeze" goal. They are called only on a real change
//! (window map, removal, workspace/mode switch, fullscreen), not in a
//! continuous render loop.

use std::collections::HashMap;

use smithay::{
    desktop::{Space, Window},
    output::Output,
    reexports::wayland_protocols::xdg::shell::server::xdg_toplevel,
    utils::{Logical, Rectangle, Size},
};

use crate::state::{LayoutMode, PANEL_HEIGHT, WINDOW_MARGIN};

/// Gap between windows (logical pixels).
pub const WINDOW_GAP: i32 = 6;

/// Usable area after reserving the bar zone and margins.
///
/// `panel_top` flips the reserved bar band between the bottom (floating
/// dock, default) and the top (macOS/GNOME-style bar).
pub fn workspace_usable_area(
    space: &Space<Window>,
    output: &Output,
    panel_top: bool,
) -> Rectangle<i32, Logical> {
    let geo = space
        .output_geometry(output)
        .unwrap_or_else(|| Rectangle::from_size((1280, 800).into()));

    // Reserve a bar + gap band on whichever edge the shell bar lives on.
    let top_reserve = if panel_top { PANEL_HEIGHT + 10 } else { 0 };
    let bottom_reserve = if panel_top { 0 } else { PANEL_HEIGHT + 10 };
    let x = geo.loc.x + WINDOW_MARGIN;
    let y = geo.loc.y + WINDOW_MARGIN + top_reserve;
    let w = (geo.size.w - 2 * WINDOW_MARGIN).max(160);
    let h = (geo.size.h - WINDOW_MARGIN - top_reserve - bottom_reserve).max(120);

    Rectangle::new((x, y).into(), (w, h).into())
}

/// Compute the geometry of every window in the current workspace and apply it (configure + position).
///
/// - `windows`: windows of the active workspace in order (the active window last).
/// - `fullscreen`: the fullscreen window if any; it then takes the entire output alone.
/// - `floating_geos`: positions of floating windows, preserved across relayouts.
#[allow(clippy::too_many_arguments)]
pub fn apply_layout(
    space: &mut Space<Window>,
    output: &Output,
    windows: &[Window],
    fullscreen: Option<&Window>,
    mode: LayoutMode,
    split_ratio: f32,
    gap: i32,
    panel_top: bool,
    floating_geos: &mut HashMap<Window, Rectangle<i32, Logical>>,
) {
    let usable = workspace_usable_area(space, output, panel_top);
    let output_geo = space
        .output_geometry(output)
        .unwrap_or_else(|| Rectangle::from_size(usable.size));

    // Fullscreen has absolute priority.
    if let Some(fs) = fullscreen {
        configure_and_place(space, fs, output_geo, true);
        return;
    }

    if windows.is_empty() {
        return;
    }

    let gap = gap.clamp(0, 64);

    match mode {
        LayoutMode::Floating => {
            for (index, window) in windows.iter().enumerate() {
                let geo = floating_geos
                    .entry(window.clone())
                    .or_insert_with(|| default_floating_geo(usable, index));
                let mut g = *geo;
                // Keep the window inside the usable area after a resize.
                g.size.w = g.size.w.min(usable.size.w).max(200);
                g.size.h = g.size.h.min(usable.size.h).max(140);
                let max_x = (usable.loc.x + usable.size.w - g.size.w).max(usable.loc.x);
                let max_y = (usable.loc.y + usable.size.h - g.size.h).max(usable.loc.y);
                g.loc.x = g.loc.x.clamp(usable.loc.x, max_x);
                g.loc.y = g.loc.y.clamp(usable.loc.y, max_y);
                *geo = g;
                configure_and_place(space, window, g, false);
            }
        }

        // A single window always fills the area in every tiling style.
        LayoutMode::MasterStack | LayoutMode::Columns | LayoutMode::Grid
        | LayoutMode::Monocle if windows.len() == 1 => {
            configure_and_place(space, &windows[0], usable, false);
        }

        // Master-Stack: the first window is the master on the left, the rest
        // are stacked vertically on the right column.
        LayoutMode::MasterStack => {
            let ratio = split_ratio.clamp(0.25, 0.75);
            let master_w = ((usable.size.w as f32 - gap as f32) * ratio).round() as i32;
            let stack_w = usable.size.w - master_w - gap;

            let master = Rectangle::new(usable.loc, (master_w.max(200), usable.size.h).into());
            configure_and_place(space, &windows[0], master, false);

            let stack_count = windows.len() - 1;
            let stack_h = (usable.size.h - gap * (stack_count as i32 - 1)) / stack_count as i32;
            for (i, window) in windows.iter().skip(1).enumerate() {
                let geo = Rectangle::new(
                    (
                        usable.loc.x + master_w + gap,
                        usable.loc.y + i as i32 * (stack_h + gap),
                    )
                        .into(),
                    (stack_w.max(200), stack_h.max(140)).into(),
                );
                configure_and_place(space, window, geo, false);
            }
        }

        // Columns (Niri style): one full-height column per window, side by side.
        LayoutMode::Columns => {
            let n = windows.len() as i32;
            let col_w = (usable.size.w - gap * (n - 1)) / n;
            for (i, window) in windows.iter().enumerate() {
                let geo = Rectangle::new(
                    (usable.loc.x + i as i32 * (col_w + gap), usable.loc.y).into(),
                    (col_w.max(240), usable.size.h).into(),
                );
                configure_and_place(space, window, geo, false);
            }
        }

        // Grid (bspwm style): near-square equal cells filling the area.
        LayoutMode::Grid => {
            let n = windows.len();
            let cols = ((n as f32).sqrt().ceil()) as i32;
            let rows = ((n as f32) / (cols as f32)).ceil() as i32;
            let cell_w = (usable.size.w - gap * (cols - 1)) / cols;
            let cell_h = (usable.size.h - gap * (rows - 1)) / rows;
            for (i, window) in windows.iter().enumerate() {
                let col = (i as i32) % cols;
                let row = (i as i32) / cols;
                let geo = Rectangle::new(
                    (
                        usable.loc.x + col * (cell_w + gap),
                        usable.loc.y + row * (cell_h + gap),
                    )
                        .into(),
                    (cell_w.max(220), cell_h.max(160)).into(),
                );
                configure_and_place(space, window, geo, false);
            }
        }

        // Monocle: every window maximizes to the full usable area; the shell's
        // taskbar provides the quick switcher between them.
        LayoutMode::Monocle => {
            for window in windows.iter() {
                configure_and_place(space, window, usable, false);
            }
        }
    }
}

/// Send a configure with the requested size, then set the window's position in the Space.
///
/// We do not reset the state set so we do not lose the Activated state; we only
/// modify the Fullscreen state.
fn configure_and_place(
    space: &mut Space<Window>,
    window: &Window,
    geo: Rectangle<i32, Logical>,
    fullscreen: bool,
) {
    if let Some(toplevel) = window.toplevel() {
        toplevel.with_pending_state(|state| {
            if fullscreen {
                state.states.set(xdg_toplevel::State::Fullscreen);
            } else {
                state.states.unset(xdg_toplevel::State::Fullscreen);
            }
            state.size = Some(geo.size);
            state.bounds = Some(geo.size);
        });
        // Send only when there is an actual change (or the first configure).
        let _ = toplevel.send_pending_configure();
    }
    // map_element is safe to call repeatedly: it replaces the old entry for the same window.
    space.map_element(window.clone(), geo.loc, false);
}

/// Default geometry for floating windows: 3/5 of the area with a stepped offset by order.
fn default_floating_geo(
    usable: Rectangle<i32, Logical>,
    index: usize,
) -> Rectangle<i32, Logical> {
    let size = Size::<i32, Logical>::from((
        (usable.size.w * 3 / 5).max(360),
        (usable.size.h * 3 / 5).max(260),
    ));
    let offset = (index % 6) as i32 * 28;
    Rectangle::new(
        (
            usable.loc.x + (usable.size.w - size.w) / 2 + offset,
            usable.loc.y + (usable.size.h - size.h) / 2 + offset,
        )
            .into(),
        size,
    )
}
