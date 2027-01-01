use std::{
    cell::RefCell,
    rc::Rc,
    sync::atomic::Ordering,
    time::Duration,
};

use smithay::{
    backend::{
        renderer::{
            damage::OutputDamageTracker,
            element::surface::WaylandSurfaceRenderElement,
            gles::{GlesRenderer, GlesTexture},
        },
        winit::{self, WinitEvent, WinitGraphicsBackend},
    },
    desktop::{Space, Window, layer_map_for_output, space::render_output},
    output::{Mode, Output, PhysicalProperties, Subpixel},
    reexports::{
        calloop::{EventLoop, channel},
        winit::{dpi::LogicalSize, window::WindowAttributes},
    },
    utils::{Rectangle, Transform},
};

use crate::state::ZdeState;

pub fn init_winit(
    event_loop: &mut EventLoop<ZdeState>,
    state: &mut ZdeState,
) -> Result<(), Box<dyn std::error::Error>> {
    let (backend, winit_source) = winit::init_from_attributes::<GlesRenderer>(
        WindowAttributes::default()
            .with_inner_size(LogicalSize::new(1280.0, 800.0))
            .with_title("zde — nested compositor"),
    )?;
    let backend = Rc::new(RefCell::new(backend));

    // Redraw-request channel: no continuous render loop while idle
    let (tx, rx) = channel::channel::<()>();
    state.redraw_tx = Some(tx);
    let backend_for_channel = Rc::clone(&backend);
    event_loop
        .handle()
        .insert_source(rx, move |event, _, state| {
            if let channel::Event::Msg(()) = event {
                state.redraw_pending.store(false, Ordering::Release);
                backend_for_channel.borrow().window().request_redraw();
            }
        })
        .map_err(|e| format!("failed to insert redraw channel: {e}"))?;

    // Idle-check timer every 5 seconds: blank the screen, then suspend according to the power policy.
    use smithay::reexports::calloop::timer::{TimeoutAction, Timer};
    event_loop
        .handle()
        .insert_source(Timer::from_duration(Duration::from_secs(5)), |_, _, state| {
            let (blank_changed, suspend) = state.check_idle();
            if suspend {
                state.spawn_client("systemctl suspend");
            }
            if blank_changed {
                state.request_redraw();
            }
            TimeoutAction::ToDuration(Duration::from_secs(5))
        })
        .map_err(|e| format!("failed to insert idle timer: {e}"))?;

    let mode = Mode {
        size: backend.borrow().window_size(),
        refresh: 60_000,
    };
    let output = Output::new(
        "winit".to_string(),
        PhysicalProperties {
            size: (0, 0).into(),
            subpixel: Subpixel::Unknown,
            make: "zde".into(),
            model: "Nested".into(),
        },
    );
    let _global = output.create_global::<ZdeState>(&state.display_handle);
    output.change_current_state(Some(mode), Some(Transform::Flipped180), None, Some((0, 0).into()));
    output.set_preferred(mode);
    state.space.map_output(&output, (0, 0));

    let mut damage_tracker = OutputDamageTracker::from_output(&output);

    event_loop
        .handle()
        .insert_source(winit_source, move |event, _, state| match event {
            WinitEvent::Resized { size, .. } => {
                output.change_current_state(
                    Some(Mode { size, refresh: 60_000 }),
                    None,
                    None,
                    None,
                );
                layer_map_for_output(&output).arrange();
                state.request_redraw();
            }
            WinitEvent::Input(event) => state.process_input_event(event),
            WinitEvent::Redraw => {
                let size = backend.borrow().window_size();
                let damage = Rectangle::from_size(size);

                // 1) Draw the scene (windows + layer-shell surfaces such as the bar), then present it.
                {
                    let mut b = backend.borrow_mut();
                    let (renderer, mut framebuffer) = b.bind().unwrap();
                    // Under the idle policy: a full black frame with no scene (GPU saving).
                    let blank = state.screen_blank;
                    let layer_elements = if blank {
                        Vec::new()
                    } else {
                        collect_layer_elements(&output, renderer)
                    };
                    let spaces: Vec<&Space<Window>> =
                        if blank { Vec::new() } else { vec![&state.space] };
                    let clear: [f32; 4] = if blank {
                        [0.0, 0.0, 0.0, 1.0]
                    } else {
                        [0.07, 0.08, 0.10, 1.0]
                    };
                    // GlesRenderer: EGL/GLES3 — does not require Vulkan (Haswell / HD 4600)
                    render_output::<_, WaylandSurfaceRenderElement<GlesRenderer>, _, _>(
                        &output,
                        renderer,
                        &mut framebuffer,
                        1.0,
                        0,
                        spaces,
                        &layer_elements,
                        &mut damage_tracker,
                        clear,
                    )
                    .unwrap();
                }
                backend.borrow_mut().submit(Some(&[damage])).unwrap();

                // 2) Frame callbacks, state cleanup, and pumping Wayland clients.
                state.space.elements().for_each(|window| {
                    window.send_frame(
                        &output,
                        state.start_time.elapsed(),
                        Some(Duration::ZERO),
                        |_, _| Some(output.clone()),
                    );
                });
                for layer in layer_map_for_output(&output).layers() {
                    layer.send_frame(
                        &output,
                        state.start_time.elapsed(),
                        Some(Duration::ZERO),
                        |_, _| Some(output.clone()),
                    );
                }
                state.space.refresh();
                state.popups.cleanup();
                let _ = state.display_handle.flush_clients();

                // 3) Screenshot after presentation, in a separate bind cycle so the
                //    offscreen render pass does not corrupt the window surface before swap.
                if state.screenshot_pending {
                    state.screenshot_pending = false;
                    match capture_screenshot(
                        &backend,
                        &output,
                        &state.space,
                        size.w,
                        size.h,
                    ) {
                        Ok(path) => {
                            tracing::info!(path = ?path, "screenshot saved");
                            state.broadcast(serde_json::json!({
                                "event": "screenshot",
                                "path": path.to_string_lossy(),
                            }));
                        }
                        Err(err) => tracing::warn!(error = %err, "screenshot failed"),
                    }
                }

                // Note: no request_redraw() here → idle = 0% GPU
            }
            WinitEvent::CloseRequested => state.loop_signal.stop(),
            _ => (),
        })?;

    state.request_redraw();
    Ok(())
}

/// Render the scene into an offscreen texture and read it back to a PNG file.
///
/// Called after the window swap, so switching the EGL context to surfaceless mode
/// (which happens inside `create_buffer`) does not affect an already presented frame.
fn capture_screenshot(
    backend: &Rc<RefCell<WinitGraphicsBackend<GlesRenderer>>>,
    output: &Output,
    space: &Space<Window>,
    width: i32,
    height: i32,
) -> Result<std::path::PathBuf, String> {
    use smithay::backend::renderer::{Bind, ExportMem, Offscreen};
    use smithay::utils::Buffer as BufferCoord;

    let mut b = backend.borrow_mut();
    let (renderer, _surface_fb) = b.bind().map_err(|e| format!("bind: {e:?}"))?;

    let fourcc = smithay::backend::allocator::Fourcc::Argb8888;
    let layer_elements = collect_layer_elements(output, renderer);

    // Explicit typing disambiguates applying Offscreen to more than one target (Texture/Renderbuffer).
    let mut texture: GlesTexture = renderer
        .create_buffer(fourcc, (width, height).into())
        .map_err(|e| format!("create_buffer: {e:?}"))?;
    let mut offscreen = renderer
        .bind(&mut texture)
        .map_err(|e| format!("bind offscreen: {e:?}"))?;

    // A fresh damage tracker with age 0 => full render for the screenshot.
    let mut shot_damage = OutputDamageTracker::from_output(output);
    render_output::<_, WaylandSurfaceRenderElement<GlesRenderer>, _, _>(
        output,
        renderer,
        &mut offscreen,
        1.0,
        0,
        [space],
        &layer_elements,
        &mut shot_damage,
        [0.07, 0.08, 0.10, 1.0],
    )
    .map_err(|e| format!("render offscreen: {e:?}"))?;

    let region = Rectangle::<i32, BufferCoord>::from_size((width, height).into());
    let mapping = renderer
        .copy_framebuffer(&offscreen, region, fourcc)
        .map_err(|e| format!("copy_framebuffer: {e:?}"))?;
    let pixels = renderer
        .map_texture(&mapping)
        .map_err(|e| format!("map_texture: {e:?}"))?;

    let rgba =
        crate::screenshot::bgra_bottom_up_to_rgba_top_down(pixels, width as u32, height as u32);
    let png = crate::screenshot::encode_rgba_png(width as u32, height as u32, &rgba);
    crate::screenshot::save_png(&png).map_err(|e| format!("save: {e}"))
}

/// Collect the draw elements of layer-shell surfaces (the bar and its popovers)
/// at their physical positions on the output.
///
/// Note: the output scale in nested mode is 1; when multi-scale DRM is added,
/// the real output scale is passed here.
fn collect_layer_elements(
    output: &Output,
    renderer: &mut GlesRenderer,
) -> Vec<WaylandSurfaceRenderElement<GlesRenderer>> {
    use smithay::backend::renderer::element::AsRenderElements;
    use smithay::utils::Scale;

    let map = layer_map_for_output(output);
    let mut elements = Vec::new();
    for layer in map.layers() {
        let Some(geometry) = map.layer_geometry(layer) else {
            continue;
        };
        let location = geometry
            .loc
            .to_f64()
            .to_physical(1.0)
            .to_i32_round::<i32>();
        let rendered = layer.render_elements::<WaylandSurfaceRenderElement<GlesRenderer>>(
            renderer,
            location,
            Scale::from(1.0_f64),
            1.0,
        );
        elements.extend(rendered);
    }
    elements
}
