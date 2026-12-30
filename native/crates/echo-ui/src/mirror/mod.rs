mod input;
use gpui::{
    App, Bounds, Context, FocusHandle, ImageSource, KeyDownEvent, KeyUpEvent, Keystroke,
    MouseButton, MouseDownEvent, MouseMoveEvent, MouseUpEvent, ObjectFit, Pixels, Point,
    RenderImage, ScrollDelta, ScrollEvent, Subscription, Window, WindowBounds, WindowOptions, div,
    img, prelude::*, px, rgb, size,
};
use input::*;
use openh264::{decoder::Decoder, formats::YUVSource};
use std::{
    io::{self, Read, Write},
    sync::Arc,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[link(name = "libyuv.so.0", kind = "dylib", modifiers = "+verbatim")]
unsafe extern "C" {
    fn I420ToARGB(
        y: *const u8,
        sy: i32,
        u: *const u8,
        su: i32,
        v: *const u8,
        sv: i32,
        dst: *mut u8,
        stride: i32,
        width: i32,
        height: i32,
    ) -> i32;
}

fn to_bgra(frame: &openh264::decoder::DecodedYUV<'_>) -> io::Result<Vec<u8>> {
    let (w, h) = frame.dimensions();
    let (sy, su, sv) = frame.strides();
    if !(1..=4096).contains(&w)
        || !(1..=4096).contains(&h)
        || sy < w
        || su < w.div_ceil(2)
        || sv < w.div_ceil(2)
        || frame.y().len() / sy < h
        || frame.u().len() / su < h.div_ceil(2)
        || frame.v().len() / sv < h.div_ceil(2)
        || sy.max(su).max(sv) > i32::MAX as usize
    {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut pixels = vec![0; w * h * 4];
    // The checked I420 planes live for this call. libyuv's ARGB byte order is GPUI's BGRA.
    let result = unsafe {
        I420ToARGB(
            frame.y().as_ptr(),
            sy as i32,
            frame.u().as_ptr(),
            su as i32,
            frame.v().as_ptr(),
            sv as i32,
            pixels.as_mut_ptr(),
            (4 * w) as i32,
            w as i32,
            h as i32,
        )
    };
    if result != 0 {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(pixels)
}

struct Picture {
    image: Arc<RenderImage>,
    size: (u32, u32),
    control: bool,
}

fn decode(
    mut source: impl Read,
    tx: async_channel::Sender<Picture>,
    mut request_idr: impl FnMut() -> io::Result<()>,
) -> io::Result<()> {
    let mut recovering = false;
    let mut decoder = Decoder::new().map_err(io::Error::other)?;
    let mut bytes = Vec::new();
    loop {
        let mut header = [0; 4];
        source.read_exact(&mut header)?;
        let header = u32::from_be_bytes(header);
        let len = (header & 0x7fff_ffff) as usize;
        if !(1..=8 * 1024 * 1024).contains(&len) {
            return Err(io::ErrorKind::InvalidData.into());
        }
        bytes.resize(len, 0);
        source.read_exact(&mut bytes)?;
        if recovering
            && !openh264::nal_units(&bytes).any(|nal| nal.get(3).is_some_and(|b| b & 31 == 5))
        {
            continue;
        }
        let frame = match decoder.decode(&bytes) {
            Ok(Some(frame)) => frame,
            Ok(None) => continue,
            Err(_) => {
                recovering = true;
                request_idr()?;
                continue;
            }
        };
        recovering = false;
        let (w, h) = frame.dimensions();
        let bgra = to_bgra(&frame)?;
        let size = (w as u32, h as u32);
        let buffer = image::RgbaImage::from_raw(size.0, size.1, bgra).unwrap();
        let image = Arc::new(RenderImage::new([image::Frame::new(buffer)]));
        if tx
            .force_send(Picture {
                image,
                size,
                control: header >> 31 != 0,
            })
            .is_err()
        {
            return Ok(());
        }
    }
}

#[test]
#[ignore = "manual 720p portrait throughput measurement"]
fn mirror_throughput() {
    use openh264::{encoder::Encoder, formats::YUVBuffer};
    let mut encoder = Encoder::new().unwrap();
    let mut stream = Vec::new();
    for i in 0..90 {
        let mut yuv = vec![128; 720 * 1568 * 3 / 2];
        for row in yuv[..720 * 1568].chunks_mut(720).skip(i * 14).take(200) {
            row.fill(210);
        }
        let bytes = encoder
            .encode(&YUVBuffer::from_vec(yuv, 720, 1568))
            .unwrap()
            .to_vec();
        assert!(!bytes.is_empty());
        stream.extend((bytes.len() as u32).to_be_bytes());
        stream.extend(bytes);
    }
    let (tx, rx) = async_channel::bounded(1);
    let start = Instant::now();
    let end = decode(stream.as_slice(), tx, || panic!("decode error")).unwrap_err();
    let elapsed = start.elapsed().as_secs_f64();
    assert_eq!(end.kind(), io::ErrorKind::UnexpectedEof);
    assert_eq!(rx.try_recv().unwrap().size, (720, 1568));
    eprintln!(
        "720 × 1568: {:.2} ms/frame, {:.1} fps",
        elapsed * 1000. / 90.,
        90. / elapsed
    );
}

#[test]
fn decodes_framed_h264_and_preserves_control_flag() {
    use openh264::{encoder::Encoder, formats::YUVBuffer};
    let mut encoder = Encoder::new().unwrap();
    let area = 96 * 160;
    let mut red = vec![82; area * 3 / 2];
    red[area..area + area / 4].fill(90);
    red[area + area / 4..].fill(240);
    let pixels = YUVBuffer::from_vec(red, 96, 160);
    let mut stream = Vec::new();
    for _ in 0..3 {
        let bytes = encoder.encode(&pixels).unwrap().to_vec();
        stream.extend((0x8000_0000 | bytes.len() as u32).to_be_bytes());
        stream.extend(bytes);
    }
    let (tx, rx) = async_channel::bounded(1);
    assert_eq!(
        decode(stream.as_slice(), tx, || panic!("unexpected decoder error"))
            .unwrap_err()
            .kind(),
        io::ErrorKind::UnexpectedEof
    );
    let picture = rx.try_recv().unwrap();
    assert_eq!(picture.size, (96, 160));
    assert!(picture.control);
    let pixels = picture.image.as_bytes(0).unwrap();
    assert!(
        pixels
            .as_chunks::<4>()
            .0
            .iter()
            .all(|&[b, g, r, a]| b < 12 && g < 12 && r > 240 && a == 255)
    );
}

fn emit(frame: InputFrame) {
    let millis = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64;
    let wire = frame.timestamped(millis);
    let bytes = wire.as_ref();
    let mut out = io::stdout().lock();
    if out
        .write_all(&[bytes.len() as u8])
        .and_then(|_| out.write_all(bytes))
        .and_then(|_| out.flush())
        .is_err()
    {
        std::process::exit(0);
    }
}

struct Mirror {
    frame: Picture,
    focus: FocusHandle,
    keyboard: KeyboardState,
    pressed: Option<(i32, i32)>,
    last_motion: Option<Instant>,
    _activation: Subscription,
}

impl Mirror {
    fn point(&self, pos: Point<Pixels>, window: &Window) -> (i32, i32) {
        let s = window.viewport_size();
        to_phone(
            (pos.x.into(), pos.y.into()),
            (s.width.into(), s.height.into()),
            0.,
            NAV_BAR_HEIGHT,
            self.frame.size,
        )
    }
    fn pointer(&mut self, action: u8, at: (i32, i32)) {
        if !self.frame.control {
            return;
        }
        if action == ACTION_UP && self.pressed.is_none() {
            return;
        }
        // Keep high-rate mouse motion from queuing ahead of keys and releases.
        if matches!(action, ACTION_MOVE | ACTION_HOVER_MOVE) {
            let min_interval = Duration::from_millis(if action == ACTION_MOVE { 8 } else { 32 });
            if self.last_motion.is_some_and(|t| t.elapsed() < min_interval) {
                return;
            }
            self.last_motion = Some(Instant::now());
        } else {
            self.last_motion = None;
        }
        self.pressed = matches!(action, ACTION_DOWN | ACTION_MOVE).then_some(at);
        emit(touch(
            action,
            at.0,
            at.1,
            self.frame.size.0,
            self.frame.size.1,
        ));
    }
    fn release(&mut self) {
        if let Some(at) = self.pressed {
            self.pointer(ACTION_UP, at);
        }
        self.keyboard.release(emit);
    }
    fn key(&mut self, stroke: &Keystroke, down: bool) {
        if !self.frame.control || stroke.modifiers.platform {
            return;
        }
        let m = stroke.modifiers;
        self.keyboard.key_changed(
            android_keycode(&stroke.key),
            meta_state(m.shift, m.control, m.alt),
            down,
            emit,
        );
    }
    fn nav(&self, code: u8) {
        if self.frame.control {
            for down in [true, false] {
                emit(key(code.into(), 0, down));
            }
        }
    }
    fn up(&mut self, e: &MouseUpEvent, w: &mut Window, _: &mut Context<Self>) {
        self.pointer(ACTION_UP, self.point(e.position, w));
    }
}

impl Drop for Mirror {
    fn drop(&mut self) {
        self.release();
    }
}

impl Render for Mirror {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let s = window.viewport_size();
        let (x, y, scale) = picture_rect(
            (s.width.into(), s.height.into()),
            0.,
            NAV_BAR_HEIGHT,
            self.frame.size,
        );
        let (width, height) = self.frame.size;
        let screen = div()
            .absolute()
            .left(px(x))
            .top(px(y))
            .w(px(width as f32 * scale))
            .h(px(height as f32 * scale))
            .child(
                img(ImageSource::Render(self.frame.image.clone()))
                    .size_full()
                    .object_fit(ObjectFit::Fill),
            )
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|v, e: &MouseDownEvent, w, cx| {
                    w.focus(&v.focus, cx);
                    v.pointer(ACTION_DOWN, v.point(e.position, w));
                }),
            )
            .on_mouse_down(
                MouseButton::Right,
                cx.listener(|v, _, _, _| v.nav(KEYCODE_BACK)),
            )
            .on_mouse_up(MouseButton::Left, cx.listener(Self::up))
            .on_mouse_up_out(MouseButton::Left, cx.listener(Self::up))
            .on_mouse_move(cx.listener(|v, e: &MouseMoveEvent, w, _| {
                let action = match (v.pressed, e.pressed_button) {
                    (Some(_), Some(MouseButton::Left)) => ACTION_MOVE,
                    (Some(_), _) => ACTION_UP,
                    _ => ACTION_HOVER_MOVE,
                };
                v.pointer(action, v.point(e.position, w));
            }))
            .on_scroll(cx.listener(|v, e: &ScrollEvent, w, _| {
                let dy = match e.delta {
                    ScrollDelta::Lines(l) => l.y,
                    ScrollDelta::Pixels(p) => f32::from(p.y) / 40.,
                };
                if v.frame.control && dy != 0. {
                    let (x, y) = v.point(e.position, w);
                    emit(scroll(
                        0,
                        dy.signum() as i32,
                        x,
                        y,
                        v.frame.size.0,
                        v.frame.size.1,
                    ));
                }
            }));
        let mut bar = div()
            .absolute()
            .bottom_0()
            .w_full()
            .h(px(NAV_BAR_HEIGHT))
            .flex()
            .items_center()
            .justify_around()
            .bg(rgb(0x191c23))
            .text_color(rgb(0xf1f3fc))
            .text_sm();
        if self.frame.control {
            for (name, code) in [
                ("Retour", KEYCODE_BACK),
                ("Accueil", KEYCODE_HOME),
                ("Récentes", KEYCODE_APP_SWITCH),
            ] {
                bar = bar.child(
                    div()
                        .id(name)
                        .cursor_pointer()
                        .rounded_md()
                        .px_3()
                        .py_2()
                        .hover(|s| s.bg(rgb(0x373d4d)))
                        .child(name)
                        .on_click(cx.listener(move |v, _, w, cx| {
                            w.focus(&v.focus, cx);
                            v.nav(code);
                        })),
                );
            }
        } else {
            bar = bar.child("En attente du contrôle…");
        }
        div()
            .relative()
            .size_full()
            .bg(rgb(0x080a0e))
            .track_focus(&self.focus)
            .on_modifiers_changed(cx.listener(|v, e: &gpui::ModifiersChangedEvent, _, _| {
                let m = e.modifiers;
                if v.frame.control {
                    v.keyboard
                        .modifiers_changed(meta_state(m.shift, m.control, m.alt), emit);
                }
            }))
            .on_key_down(cx.listener(|v, e: &KeyDownEvent, _, _| v.key(&e.keystroke, true)))
            .on_key_up(cx.listener(|v, e: &KeyUpEvent, _, _| v.key(&e.keystroke, false)))
            .child(screen)
            .child(bar)
    }
}

pub fn run() {
    let (tx, rx) = async_channel::bounded(1);
    std::thread::spawn(move || {
        let _ = decode(io::stdin().lock(), tx, || {
            let mut out = io::stdout().lock();
            out.write_all(&[0])?;
            out.flush()
        });
    });
    let Ok(frame) = rx.recv_blocking() else {
        std::process::exit(1)
    };
    gpui_platform::application().run(move |cx: &mut App| {
        let (w, h) = frame.size;
        let k = (800. / h as f32).min(1000. / w as f32);
        let bounds = Bounds::centered(
            None,
            size(px(w as f32 * k), px(h as f32 * k + NAV_BAR_HEIGHT)),
            cx,
        );
        let opening = cx.open_window(
            WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                window_min_size: Some(size(px(285.), px(220.))),
                ..Default::default()
            },
            move |window, cx| {
                window.set_window_title("Écho · Écran miroir");
                cx.new(|cx: &mut Context<Mirror>| {
                    let focus = cx.focus_handle();
                    window.focus(&focus, cx);
                    let activation = cx.observe_window_activation(window, |v, w, _| {
                        if !w.is_window_active() {
                            v.release();
                        }
                    });
                    Mirror {
                        frame,
                        focus,
                        keyboard: KeyboardState::default(),
                        pressed: None,
                        last_motion: None,
                        _activation: activation,
                    }
                })
            },
        );
        cx.on_window_closed(|cx, _| cx.quit()).detach();
        cx.spawn(async move |cx| {
            let Ok(handle) = opening.await else {
                std::process::exit(1)
            };
            while let Ok(frame) = rx.recv().await {
                if handle
                    .update(cx, |v, w, cx| {
                        if v.frame.size != frame.size || v.frame.control != frame.control {
                            v.release();
                        }
                        let old = std::mem::replace(&mut v.frame, frame);
                        let _ = w.drop_image(old.image);
                        cx.notify();
                    })
                    .is_err()
                {
                    break;
                }
            }
            cx.update(|cx| cx.quit());
        })
        .detach();
        cx.activate(true);
    });
}
