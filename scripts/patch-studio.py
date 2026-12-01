"""Adapt the pinned application model to a headless API without drawing a frame.

Reuse upstream command/event handlers, recording, maps and caches. Exact anchors
fail on upstream changes instead of silently dropping receiver functionality.
"""
from pathlib import Path
import re
import sys


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise RuntimeError(f"Upstream changed; expected one anchor: {before[:80]}")
    return text.replace(before, after, 1)


def patch_fm_audio(analog, adapter):
    # Sharpen the analog channel edge before decimation and FM detection.
    analog = replace_once(analog, "const CHANNEL_TAPS: usize = 47;", "const CHANNEL_TAPS: usize = 95;")
    analog = replace_once(analog, "const AUDIO_TAPS: usize = 63;", "const AUDIO_TAPS: usize = 191;")
    analog = replace_once(analog, "        assert!((emits - expected).abs() <= 24);", "        let warmup = ((super::CHANNEL_TAPS + super::AUDIO_TAPS * super::CHANNEL_DECIM) as f64\n            * super::DEFAULT_SAMPLE_RATE_HZ as f64 / super::SDR_SAMPLE_RATE_HZ as f64).ceil() as i32;\n        assert!((emits - expected).abs() <= warmup + 2);")
    begin = analog.index("/// Low-level squelch threshold")
    end = analog.index("/// Design a Hamming", begin)
    analog = analog[:begin] + analog[end:]
    analog = replace_once(analog, "    output_resampler: OutputRateResampler,", "    output_resampler: AudioResampler,\n    noise_blend: StereoNoiseBlend,\n    dc_l: AudioDcBlocker,\n    dc_r: AudioDcBlocker,")
    analog = replace_once(analog, "            output_resampler: OutputRateResampler::new(stage2_rate as u32, sample_rate_hz),", "            output_resampler: AudioResampler::new(stage2_rate as f64, sample_rate_hz),\n            noise_blend: StereoNoiseBlend::new(stage1_rate, stage2_rate),\n            dc_l: AudioDcBlocker::new(stage2_rate, 20.0),\n            dc_r: AudioDcBlocker::new(stage2_rate, 20.0),")
    analog = replace_once(analog, "    stereo_enabled: bool,", "    stereo_enabled: bool,\n    audio_enabled: bool,")
    analog = replace_once(analog, "            stereo_enabled: true,", "            stereo_enabled: true,\n            audio_enabled: true,")
    analog = replace_once(analog, "        let sum_out = self.sum_fir.push(mpx, 0.0);", """        if !self.audio_enabled {
            return None;
        }
        self.noise_blend.observe(mpx);
        let sum_out = self.sum_fir.push(mpx, 0.0);""")
    analog = replace_once(analog, "            side_raw * stereo_gain", "            side_raw * self.noise_blend.push(stereo_gain)")
    begin = analog.index("        // The fallback path should stay silent")
    end = analog.index("        // Matrix:", begin)
    analog = analog[:begin] + "        // Preserve quiet program material; instantaneous audio amplitude is not RF quality.\n" + analog[end:]
    analog = replace_once(analog, "        let left = self.deemphasis_l.push((sum + side) * squelch_gain);", "        let left = self.deemphasis_l.push(self.dc_l.push(sum + side));")
    analog = replace_once(analog, "        let right = self.deemphasis_r.push((sum - side) * squelch_gain);", "        let right = self.deemphasis_r.push(self.dc_r.push(sum - side));")
    analog = replace_once(analog, "        if !self.output_resampler.should_emit() {\n            return None;\n        }", "        let [left, right] = self.output_resampler.push([left, right])?;")
    analog = replace_once(analog, "self.output_resampler.push([left, right])?", "self.output_resampler.push(self.noise_blend.tame_fade_hiss([left, right]))?")
    analog = replace_once(analog, "    let x = sample.clamp(-1.0, 1.0);\n    x / (1.0 + x.abs())", "    audio_soft_limit(sample)")
    return analog + "\n" + (adapter / "audio_quality.rs").read_text(encoding="utf-8")


def patch_iq(root, adapter):
    (root / "src/iq_input.rs").write_bytes((adapter / "iq_input.rs").read_bytes())
    path = root / "src/sdr/mod.rs"
    text = path.read_text(encoding="utf-8")
    text = replace_once(text, "pub trait Sdr: Send + Sync {", """pub trait Sdr: Send + Sync {
    fn input_overflows(&self) -> Option<usize> { None }
    fn reported_capture_rate(&self) -> Option<f64> { None }
    fn manual_gain_steps_tenths(&self) -> &[i32] { &[] }

    fn set_hardware_agc(&self, enabled: bool) -> Result<(), SdrError> {
        if enabled {
            return Err(SdrError::SoapyCall {
                func: "set_gain_mode", detail: "Hardware AGC is unavailable for this device".into(),
            });
        }
        Ok(())
    }
""")
    text += "\n" + (adapter / "manual_gain.rs").read_text(encoding="utf-8")
    path.write_text(text, encoding="utf-8")

    path = root / "src/sdr/iq_bus.rs"
    text = path.read_text(encoding="utf-8")
    text = replace_once(text, "use std::sync::{Arc, Mutex};",
                        "use std::sync::{Arc, Mutex};\nuse std::sync::atomic::{AtomicUsize, Ordering};")
    text = replace_once(text, "/// Single-source, fan-out byte bus", """#[derive(Clone, Copy)]
enum Subscriber {
    Observer,
    Hd,
    Analog,
}

/// Single-source, fan-out byte bus""")
    text = replace_once(text, "subs: Mutex<Vec<Sender<Arc<[u8]>>>>,",
                        "subs: Mutex<Vec<(Sender<Arc<[u8]>>, Subscriber)>>,\n    decoder_drops: AtomicUsize,\n    decoder_queue_peak: AtomicUsize,\n    analog_drops: AtomicUsize,")
    text = replace_once(text, "        let (tx, rx) = bounded(capacity);", """        self.subscribe_inner(capacity, Subscriber::Observer)
    }

    pub fn subscribe_decoder(&self, capacity: usize) -> Receiver<Arc<[u8]>> {
        self.subscribe_inner(capacity, Subscriber::Hd)
    }

    pub fn decoder_drops(&self) -> usize {
        self.decoder_drops.load(Ordering::Relaxed)
    }

    pub fn decoder_queue_peak(&self) -> usize {
        self.decoder_queue_peak.load(Ordering::Relaxed)
    }

    pub fn subscribe_analog(&self, capacity: usize) -> Receiver<Arc<[u8]>> {
        self.subscribe_inner(capacity, Subscriber::Analog)
    }

    pub fn analog_drops(&self) -> usize {
        self.analog_drops.load(Ordering::Relaxed)
    }

    fn subscribe_inner(&self, capacity: usize, subscriber: Subscriber) -> Receiver<Arc<[u8]>> {
        let (tx, rx) = bounded(capacity);""")
    text = replace_once(text, ".push(tx);", ".push((tx, subscriber));")
    text = replace_once(text, "subs.retain(|tx| match", "subs.retain(|(tx, subscriber)| match")
    text = replace_once(text, "            Ok(()) => true,", """            Ok(()) => {
                if matches!(subscriber, Subscriber::Hd) {
                    self.decoder_queue_peak.fetch_max(tx.len(), Ordering::Relaxed);
                }
                true
            },""")
    text = replace_once(text, "            Err(TrySendError::Full(_)) => true,", """            Err(TrySendError::Full(_)) => {
                match subscriber {
                    Subscriber::Hd => {
                        self.decoder_queue_peak.fetch_max(tx.capacity().unwrap_or(0), Ordering::Relaxed);
                        self.decoder_drops.fetch_add(1, Ordering::Relaxed);
                    }
                    Subscriber::Analog => { self.analog_drops.fetch_add(1, Ordering::Relaxed); }
                    Subscriber::Observer => {}
                }
                true
            },""")
    text = replace_once(text, "        let slow = bus.subscribe(1); // never drained",
                        """        let slow = bus.subscribe_decoder(1); // never drained
        let _slow_analog = bus.subscribe_analog(2);
        let _unused_observer = bus.subscribe(1);""")
    text = replace_once(text, "        let mut fast_got = 0;",
                        "        assert_eq!(bus.decoder_drops(), 99);\n        assert_eq!(bus.analog_drops(), 98);\n        assert_eq!(bus.decoder_queue_peak(), 1);\n        let mut fast_got = 0;")
    path.write_text(text, encoding="utf-8")


def patch_artwork(app, adapter):
    app = replace_once(app, "    lot_files: HashMap<String, String>,",
                       "    lot_files: HashMap<String, String>,\n    cover_lots: [Option<String>; 8],")
    app = replace_once(app, "            lot_files: HashMap::new(),",
                       "            lot_files: HashMap::new(),\n            cover_lots: Default::default(),")
    clear = "                self.lot_files.clear();"
    if app.count(clear) != 2:
        raise RuntimeError("Upstream LOT reset changed")
    app = app.replace(clear, clear + "\n                self.cover_lots.fill(None);")
    app = replace_once(app, "                let nrsc5 = self.nrsc5.as_mut().unwrap();", """                self.lot_files.clear();
                self.cover_lots.fill(None);
                let nrsc5 = self.nrsc5.as_mut().unwrap();""")

    begin = app.index("                let filename = if name.is_empty()")
    end = app.index("                // Persist the payload", begin)
    app = app[:begin] + '''                let extension = broadcast_image_extension(&data);
                let name = if name.is_empty() && extension.is_some() { "image".into() } else { name };
                let mut filename = if name.is_empty() {
                    String::new()
                } else {
                    format!("{lot}_{}", name.replace(['/', '\\\\', ':'], "_"))
                };
                let image_class = classify_lot_image(&filename, mime, lot_component_mime);
                let is_map = ["_TMT_", "_DWRI_", "_DWRO_"].into_iter().any(|prefix| filename.contains(prefix));
                let cover_candidate = !is_map && extension.is_some()
                    && !matches!(image_class, LotImageClass::StationLogo { definitive: true, .. });
                if let Some(ext) = extension.filter(|_| !is_map) {
                    filename = std::path::Path::new(&filename).with_extension(ext)
                        .to_string_lossy().into_owned();
                }
''' + app[end:]
    app = replace_once(app, "                if !data.is_empty() && !filename.is_empty() {\n                    let path = self.aas_dir.join(&filename);\n                    if let Err(e) = std::fs::write(&path, &data) {", """                let mut written = false;
                if !data.is_empty() && !filename.is_empty() {
                    let path = self.aas_dir.join(&filename);
                    if let Err(e) = std::fs::write(&path, &data) {""")
    app = replace_once(app, "                            path.display(),\n                            e\n                        );\n                    }\n                }\n                // Station-logo LOT path", """                            path.display(),
                            e
                        );
                    } else {
                        written = true;
                    }
                }
                // Station-logo LOT path""")
    app = replace_once(app, "                            let _ = std::fs::remove_file(self.aas_dir.join(&filename));", """                            if !cover_candidate {
                                let _ = std::fs::remove_file(self.aas_dir.join(&filename));
                            }""")
    app = replace_once(app, "                self.lot_files.insert(lot, filename);", """                if written && cover_candidate {
                    self.receive_cover_lot(lot, filename);
                }""")
    begin = app.index("                // The album-art vs. station-logo distinction")
    end = app.index("            NrscEvent::HereImage {", begin)
    app = app[:begin] + '''                use crate::ffi::nrsc5_sys::{NRSC5_MIME_JPEG, NRSC5_MIME_PNG,
                    NRSC5_MIME_PRIMARY_IMAGE, NRSC5_MIME_STATION_LOGO};
                let index = program as usize;
                if index >= self.app_state.programs.len() { return; }
                match mime {
                    NRSC5_MIME_PRIMARY_IMAGE | NRSC5_MIME_JPEG | NRSC5_MIME_PNG => {
                        self.set_cover_lot(index, lot);
                    }
                    NRSC5_MIME_STATION_LOGO => {
                        if let Some(filename) = self.lot_files.get(&lot) {
                            let path = self.aas_dir.join(filename);
                            if let Some(cached) = std::fs::read(path).ok().and_then(|bytes| {
                                self.store_station_logo(program, &logo_ext(filename), &bytes, "XHDR mime")
                            }) {
                                self.app_state.station_logo_paths[index] = Some(cached);
                                self.app_state.station_logo_sources[index] = Some("XHDR mime".to_string());
                                self.app_state.now_playing_image_mode = NowPlayingImageMode::StationLogo;
                                self.app_state.push_payload_log(format!("XHDR station logo HD{} (LOT {lot})", program + 1));
                            }
                        }
                    }
                    _ => {}
                }
            }
''' + app[end:]

    begin = app.index("    /// Also takes ownership of the cover-display lifecycle:")
    end = app.index("        let slot_idx =", begin)
    app = app[:begin] + '''    /// Keep the AAS copy available for later XHDR references on other programs.
    fn record_album_art(&mut self, program: u32, full_path: &std::path::Path, bytes: &[u8]) {
        let path_str = full_path.to_string_lossy();
''' + app[end:]
    begin = app.index("        let Ok(bytes) = std::fs::read(full_path)")
    end = app.index("        let mut hasher", begin)
    app = app[:begin] + app[end:]
    app = replace_once(app, "        // Permanently blocked — discard the AAS dump and bail immediately.\n        if self.art_blocklist.contains(&key) {\n            let _ = std::fs::remove_file(full_path);", "        if self.art_blocklist.contains(&key) {")
    begin = app.index("        // the same in-progress song rather than a new play.")
    end = app.index("        // Copy the image bytes", begin)
    app = app[:begin] + '''        // the same in-progress song rather than a new play.
        if let Some(existing) = self.art_history.get(&key) {
            if existing.plays.back().is_some_and(|last| now.duration_since(*last) < ART_COUNT_COOLDOWN)
                && std::path::Path::new(&existing.path).is_file()
            {
                self.app_state.programs[slot_idx].cover_art_path = Some(existing.path.clone());
                return;
            }
        }

''' + app[end:]
    app = replace_once(app, ".store_image(key, &bytes, full_path)", ".store_image(key, bytes, full_path)")
    app = replace_once(app, "let resolved_path = cached_path.clone().unwrap_or_else", "let resolved_path = cached_path.unwrap_or_else")
    begin = app.index("        // With a durable cache copy in hand")
    end = app.index("        // Grab the song metadata", begin)
    app = app[:begin] + "\n" + app[end:]
    app = replace_once(app, "        let prune_dir = |dir: &std::path::Path| {", """        for program in &self.app_state.programs {
            if let Some(path) = &program.cover_art_path {
                keep.insert(std::path::PathBuf::from(path));
            }
        }

        let prune_dir = |dir: &std::path::Path| {""")
    app = replace_once(app, "        let path = abs_path.to_string_lossy().into_owned();", """        let Some(abs_path) = restore_cover_path(cache, entry.hash, abs_path) else { continue };
        let path = abs_path.to_string_lossy().into_owned();""")
    app = replace_once(app, "                if let Some(entry) = self.art_history.remove(&hash) {\n                    let _ = std::fs::remove_file(&entry.path);", """                if let Some(entry) = self.art_history.remove(&hash) {
                    for program in &mut self.app_state.programs {
                        if program.cover_art_path.as_deref() == Some(entry.path.as_str()) {
                            program.cover_art_path = None;
                        }
                    }
                    let _ = std::fs::remove_file(&entry.path);""")
    return app + "\n" + (adapter / "artwork.rs").read_text(encoding="utf-8")


def patch(root, adapter=None):
    root = Path(root)
    adapter = Path(adapter or Path(__file__).resolve().parents[1] / "backend")
    patch_iq(root, adapter)
    spectrum_path = root / "src/dsp/spectrum.rs"
    spectrum = spectrum_path.read_text(encoding="utf-8")
    spectrum = replace_once(spectrum, "            g.center_freq_hz = hz;", """            g.center_freq_hz = hz;
            g.last_fft_at = None;
            g.samples_have = 0;
            g.spectrum_db.fill(DB_FLOOR);
            g.waterfall.fill(0);
            g.waterfall_head = 0;""")
    # USB short reads can span an FFT window. Keep partial I/Q across callbacks.
    begin = spectrum.index("        if bytes.len() < 2 * FFT_SIZE")
    end = spectrum.index("        let now = Instant::now();", begin)
    spectrum = spectrum[:begin] + spectrum[end:]
    begin = spectrum.index("        g.last_fft_at = Some(now);")
    end = spectrum.index("        // Compute FFT in place.", begin)
    spectrum = spectrum[:begin] + """        let pairs = bytes.len() / 2;
        let start = pairs.saturating_sub(FFT_SIZE);
        if pairs >= FFT_SIZE { g.samples_have = 0; }
        for pair in bytes[2 * start..].chunks_exact(2) {
            let n = g.samples_have;
            let scale = g.window[n] / 127.5;
            g.samples[n] = Complex::new((pair[0] as f32 - 127.5) * scale,
                                        (pair[1] as f32 - 127.5) * scale);
            g.samples_have += 1;
            if g.samples_have == FFT_SIZE { break; }
        }
        if g.samples_have < FFT_SIZE { return; }
        g.last_fft_at = Some(now);

""" + spectrum[end:]
    spectrum = replace_once(spectrum, "        out.spectrum_db.copy_from_slice(&g.spectrum_db);", """        if g.last_fft_at.is_some_and(|at| at.elapsed() < std::time::Duration::from_secs(2)) {
            out.spectrum_db.copy_from_slice(&g.spectrum_db);
        } else {
            out.spectrum_db.clear();
        }""")
    spectrum += "\n" + (adapter / "spectrum_tests.rs").read_text(encoding="utf-8")
    spectrum_path.write_text(spectrum, encoding="utf-8")
    app = (root / "src/app.rs").read_text(encoding="utf-8")
    app = patch_artwork(app, adapter)
    app = replace_once(app, "pub struct Nrsc5App {", "pub struct Nrsc5App {\n    dmr_band: bool,\n    dmr_hz: u32,\n    dmr_slot: i32,\n    gmrs_band: bool,\n    gmrs_channel: usize,\n    wx_band: bool,\n    wx_speech: bool,\n    am_band: bool,\n    am_frequency: f64,\n    fm_frequency: f32,\n    am_converter: bool,\n    am_direct_sampling: i32,\n    wx_frequency: f64,\n    wx_session: Option<crate::weather::WeatherReceiver>,")
    app = replace_once(app, "        let mut app = Self {", "        let mut app = Self {\n            am_band: false, am_frequency: 1.0, fm_frequency: 101.1, am_converter: true, am_direct_sampling: 0, dmr_band: false, dmr_hz: 446_000_000, dmr_slot: 1, gmrs_band: false, gmrs_channel: 1, wx_band: false, wx_speech: true, wx_frequency: 162.400, wx_session: None,")
    app = replace_once(app, "pub fn new(cc: &eframe::CreationContext<'_>) -> Self {",
                       "pub fn new(ctx: &egui::Context) -> Self {")
    app = replace_once(app, '''                        self.app_state.nrsc5_status = format!(
                            "retuned to {:.1} MHz (HD{})",
                            self.app_state.frequency_mhz,
                            self.app_state.selected_program + 1
                        );''', '''                        let tuned_mhz = self.app_state.frequency_mhz;
                        self.app_state.nrsc5_status = if self.config.analog_fallback_mode == crate::config::AnalogFallbackMode::AnalogOnly {
                            self.start_requested_at = None;
                            format!("retuned to {tuned_mhz:.1} MHz (analog)")
                        } else {
                            format!("retuned to {tuned_mhz:.1} MHz (HD{})", self.app_state.selected_program + 1)
                        };''')
    app = replace_once(app, '''                self.app_state.nrsc5_status = format!(
                    "started {mhz:.1} MHz HD{}; waiting for sync...",
                    program + 1
                );''', '''                self.app_state.nrsc5_status = if self.config.analog_fallback_mode == crate::config::AnalogFallbackMode::AnalogOnly {
                    self.start_requested_at = None;
                    format!("started {mhz:.1} MHz (analog)")
                } else {
                    format!("started {mhz:.1} MHz HD{}; waiting for sync...", program + 1)
                };''')
    app = app.replace("&cc.egui_ctx", "ctx")
    # Docker enables eframe/glow, which changes the App shutdown signature.
    # The headless runner has no GL context; retain upstream cleanup unchanged.
    app = replace_once(app, "fn on_exit(&mut self) {",
                       "fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {")
    begin = app.index("        let dock_state = cc")
    end = app.index("\n\n        let (nrsc5,", begin)
    app = app[:begin] + "        let dock_state = default_dock_state();" + app[end:]
    begin = app.index("        self.update_runtime_metrics();", app.index("impl eframe::App"))
    end = app.index("        // --- Hidden debug keyboard shortcut", begin)
    tick = "        if self.wx_session.as_ref().is_some_and(|w| w.running()) { return; }\n" + app[begin:end].replace("ui.ctx()", "ctx")
    app += "\nimpl Nrsc5App {\n    pub fn web_tick(&mut self, ctx: &egui::Context) {\n" + tick + """
        self.poll_sdr_presence(ctx);
        self.maybe_prune_art_history();
        self.maybe_prune_aas_scratch();
        self.play_log.prune();
    }
}
"""
    # Discovery may describe hardware but must never replace a registry-bound
    # device with the first available radio when its assigned serial is absent.
    app = replace_once(app, "                if !same_selection {", "                if !same_selection && std::env::var_os(\"ROSE_SDR_BINDING\").is_none() {")
    app += (adapter / "api.rs").read_text(encoding="utf-8")
    app = replace_once(app, "                let mhz = snap_fm_tune_mhz(mhz);", "                let mhz = if self.am_band { mhz } else { snap_fm_tune_mhz(mhz) };")
    app = replace_once(app, "                let nrsc5 = self.nrsc5.as_mut().unwrap();", "                let direct_sampling = self.am_direct_sampling_mode();\n                let nrsc5 = self.nrsc5.as_mut().unwrap();")
    app = replace_once(app, "                let mhz = self.app_state.frequency_mhz;", """                nrsc5.am_mode = self.am_band;
                nrsc5.direct_sampling = direct_sampling;
                nrsc5.converter_hz = if self.am_band && self.am_converter { 125_000_000 } else { 0 };
                nrsc5.manual_gain_elements = self.config.sdr.gains.clone();
                let mhz = self.app_state.frequency_mhz;""")
    app = replace_once(app, "                    self.config.gain_mode,", "                    if self.am_band { crate::config::GainMode::Manual } else { self.config.gain_mode },")
    app = app.replace('(self.config.frequency_mhz * 10.0).round() as u32', '(self.config.frequency_mhz * if self.am_band { 1000.0 } else { 10.0 }).round() as u32 + if self.am_band { 10000 } else { 0 }')
    app = app.replace('(mhz * 10.0).round() as u32);', '(mhz * if self.am_band { 1000.0 } else { 10.0 }).round() as u32 + if self.am_band { 10000 } else { 0 });')
    app += (adapter / "am_api.rs").read_text(encoding="utf-8")
    app += (adapter / "weather_api.rs").read_text(encoding="utf-8")
    (root / "src/weather.rs").write_text((adapter / "weather.rs").read_text(encoding="utf-8"), encoding="utf-8")
    analog_path = root / "src/dsp/fm_analog.rs"
    analog = patch_fm_audio(analog_path.read_text(encoding="utf-8"), adapter)
    analog = replace_once(analog, "    rds: RdsChannel,", "    capture: Option<MpxCapture>,\n    rds: RdsChannel,")
    analog = replace_once(analog, "            rds: RdsChannel::new(stage1_rate),", "            capture: MpxCapture::armed(),\n            rds: RdsChannel::new(stage1_rate),")
    analog = replace_once(analog, "        let mpx = delta / self.peak_dev_rad;", "        let mpx = delta / self.peak_dev_rad;\n        MpxCapture::observe(&mut self.capture, mpx);")
    analog += "\n" + (adapter / "rds_capture.rs").read_text(encoding="utf-8")
    analog_path.write_text(analog + "\n" + (adapter / "nfm.rs").read_text(encoding="utf-8") + "\n" + (adapter / "dmr.rs").read_text(encoding="utf-8") + "\n" + (adapter / "am.rs").read_text(encoding="utf-8") + "\n" + (adapter / "audio_quality_tests.rs").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "src/app.rs").write_text(app, encoding="utf-8")
    (root / "src/runtime.rs").write_text((adapter / "runtime.rs").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "src/constellation.rs").write_text((adapter / "constellation.rs").read_text(encoding="utf-8"), encoding="utf-8")
    sys_path = root / "src/ffi/nrsc5_sys.rs"
    bindings = sys_path.read_text(encoding="utf-8")
    bindings = replace_once(bindings, "pub union nrsc5_event_payload {", "pub union nrsc5_event_payload {\n    pub rose_constellation: crate::constellation::Payload,")
    sys_path.write_text(bindings, encoding="utf-8")
    api_path = root / "src/ffi/api.rs"
    api = api_path.read_text(encoding="utf-8")
    api = replace_once(api, "        match evt.event {", '''        if evt.event == sys::NRSC5_EVENT_LOST_SYNC || evt.event == sys::NRSC5_EVENT_LOST_DEVICE {
            crate::constellation::clear();
        }
        match evt.event {
            crate::constellation::EVENT => {
                // Private C event: copy borrowed floats during this callback.
                unsafe { crate::constellation::capture(&evt.payload.rose_constellation); }
            }''')
    api = replace_once(api, "    pub fn open_pipe() -> Result<Self, Nrsc5ApiError> {", "    pub fn open_pipe() -> Result<Self, Nrsc5ApiError> {\n        crate::constellation::clear();")
    api = replace_once(api, "            // xhdr is embedded; libnrsc5 sets `lot < 0` when absent.\n            if id3.xhdr.lot >= 0 {", """            // An explicit no-LOT primary-image tag clears the previous cover.
            if id3.xhdr.lot >= 0
                || (id3.xhdr.param == 1 && id3.xhdr.mime == sys::NRSC5_MIME_PRIMARY_IMAGE)
            {""")
    api = replace_once(api, "                    lot: id3.xhdr.lot.to_string(),", "                    lot: if id3.xhdr.lot >= 0 { id3.xhdr.lot.to_string() } else { String::new() },")
    api_path.write_text(api, encoding="utf-8")
    paths_path = root / "src/paths.rs"
    paths = paths_path.read_text(encoding="utf-8")
    paths = replace_once(paths, "            let exe = std::env::current_exe().ok()?;", "            if let Ok(path) = std::env::var(\"ROSE_DATA_DIR\") { return Some(PathBuf::from(path)); }\n            let exe = std::env::current_exe().ok()?;")
    paths_path.write_text(paths, encoding="utf-8")
    audio_path = root / "src/audio/mod.rs"
    audio = audio_path.read_text(encoding="utf-8")
    audio = replace_once(audio, "use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};", "")
    audio = replace_once(audio, "_stream: Option<cpal::Stream>", "_stream: Option<()>")
    audio = replace_once(audio, """        // Bound latency: trim oldest if we'd overflow.
        let total = q.len() + frames.len();
        if total > MAX_QUEUE_LEN {
            let q_len = q.len();
            let drop_n = (total - MAX_QUEUE_LEN).min(q_len);""", """        // Bound latency: trim oldest if we'd overflow.
        let queue_limit = playback_queue_limit();
        let total = q.len() + frames.len();
        let frames = &frames[frames.len().saturating_sub(queue_limit)..];
        if total > queue_limit {
            PCM_QUEUE_TRIMS.fetch_add(1, Ordering::Relaxed);
            let q_len = q.len();
            let drop_n = (total - queue_limit).min(q_len);""")
    begin = audio.index("fn open_stream(")
    end = audio.index("// ---------------------------------------------------------------------------", begin)
    audio = audio[:begin] + (adapter / "pcm.rs").read_text() + "\n\n" + audio[end:]
    audio_path.write_text(audio, encoding="utf-8")
    (audio_path.parent / "weather_speech.rs").write_bytes((adapter / "weather_speech.rs").read_bytes())
    dock_path = root / "src/gui/dock.rs"
    dock = dock_path.read_text(encoding="utf-8")
    dock = replace_once(dock, "#[derive(Debug, Clone)]\npub enum UiCommand {",
                        '#[derive(Debug, Clone, serde::Deserialize)]\n#[serde(tag = "type", content = "value")]\npub enum UiCommand {')
    dock_path.write_text(dock, encoding="utf-8")
    info_path = root / "src/station_info.rs"
    info = info_path.read_text(encoding="utf-8")
    info = re.sub(r"#\[derive\(([^\n]+)\)\]", r"#[derive(\1, serde::Serialize)]", info)
    info = re.sub(r"(    pub \w+: (?:Option<)?Instant>?[,]?)", r"    #[serde(skip)]\n\1", info)
    info_path.write_text(info, encoding="utf-8")
    play_log_path = root / "src/play_log.rs"
    play_log = replace_once(play_log_path.read_text(encoding="utf-8"),
                            "fn csv_field(s: &str) -> String {\n", r"""#[cfg(test)]
#[test]
fn csv_export_keeps_broadcast_metadata_as_text() {
    assert_eq!(csv_field("Regular title"), "Regular title");
    assert_eq!(csv_field("Title, with \"quotes\""), "\"Title, with \"\"quotes\"\"\"");
    for prefix in ['=', '+', '-', '@', '＝', '＋', '－', '＠', '\t'] {
        let value = format!("{prefix}Text");
        assert_eq!(csv_field(&value), format!("'{value}"));
    }
    assert_eq!(csv_field("  +Title"), "'  +Title");
    assert_eq!(csv_field("\nTitle"), "\"'\nTitle\"");
}

fn csv_field(s: &str) -> String {
    // Keep broadcast metadata from being interpreted as a spreadsheet formula.
    let escaped;
    let first = s.trim_start_matches(|c: char| c.is_whitespace() || c == '\u{feff}');
    let s = if first.starts_with(['=', '+', '-', '@', '＝', '＋', '－', '＠'])
        || s.starts_with(['\t', '\r', '\n'])
    {
        escaped = format!("'{s}");
        escaped.as_str()
    } else {
        s
    };
""")
    play_log_path.write_text(play_log, encoding="utf-8")
    (root / "src/main.rs").write_text((adapter / "main.rs").read_text(), encoding="utf-8")
    soapy_path = root / "src/sdr/soapy.rs"
    soapy = soapy_path.read_text(encoding="utf-8")
    begin = soapy.index("        // Sample rate first")
    end = soapy.index("        self.device\n            .set_sample_rate", begin)
    soapy = soapy[:begin] + '''        // Capture at a hardware-safe rate, then resample before DSP.
        let (device_rate, resample) = capture_rate_plan(
            &self.driver, cfg.sample_rate_sps as f64, self.remote_capture_rate,
        );
        eprintln!("[sdr] driver={} capture={} sps decoder={} sps resample={}",
            self.driver, device_rate, cfg.sample_rate_sps, resample.is_some());
''' + soapy[end:]
    soapy = replace_once(soapy, "    resample_rates: Mutex<Option<(f64, f64)>>,",
                        "    resample_rates: Mutex<Option<(f64, f64)>>,\n    reported_capture_rate: Mutex<Option<f64>>,")
    soapy = replace_once(soapy, "            resample_rates: Mutex::new(None),",
                        "            resample_rates: Mutex::new(None),\n            reported_capture_rate: Mutex::new(None),")
    soapy = replace_once(soapy, "        let actual_rate = self.device.sample_rate(RX, CH).unwrap_or(-1.0);", """        let actual_rate = self.device.sample_rate(RX, CH).unwrap_or(-1.0);
        if let Ok(mut rate) = self.reported_capture_rate.lock() {
            *rate = (actual_rate.is_finite() && actual_rate > 0.0).then_some(actual_rate);
        }""")
    anchor = "        // Stash the resample plan so `run_stream` can pick it up."
    soapy = replace_once(soapy, anchor, '''        if self.driver == "hackrf" {
            self.device.set_bandwidth(RX, CH, 1_750_000.0)
                .map_err(|e| SdrError::SoapyCall {
                    func: "set_bandwidth", detail: format!("HackRF 1.75 MHz: {e}"),
                })?;
        }
''' + anchor)
    soapy += "\n" + (adapter / "soapy_rates.rs").read_text(encoding="utf-8")
    soapy += "\n" + (adapter / "soapy_stream.rs").read_text(encoding="utf-8")
    soapy = replace_once(soapy, "        let device = Device::new(args).map_err(", """        let (device_args, stream_protocol, lower_remote_rate) = split_remote_options(args)?;
        let device = Device::new(device_args).map_err(""")
    soapy = replace_once(soapy, "    stop_flag: AtomicBool,", "    stream_protocol: Option<&'static str>,\n    remote_capture_rate: Option<f64>,\n    stop_flag: AtomicBool,")
    soapy = replace_once(soapy, "            stop_flag: AtomicBool::new(false),",
                        "            stream_protocol,\n            remote_capture_rate: lower_remote_rate.then_some(960_000.0),\n            stop_flag: AtomicBool::new(false),")
    anchor = "    /// Soapy driver key for this device"
    soapy = replace_once(soapy, anchor, '''    pub fn use_remote_analog_fm_rate(&mut self) {
        if self.driver == "rtlsdr" {
            self.remote_capture_rate = Some(REMOTE_ANALOG_FM_RATE);
        }
    }

''' + anchor)
    soapy = replace_once(soapy, "        let resample_plan = self.resample_rates", """        let stream_args = || {
            let mut args = Args::new();
            if let Some(protocol) = self.stream_protocol {
                args.set("remote:prot", protocol);
            }
            if self.remote_capture_rate == Some(REMOTE_ANALOG_FM_RATE) {
                // The default 256 KiB block would wait 437 ms for samples at 300 kS/s.
                args.set("bufflen", "32768");
            }
            args
        };
        if let Some(protocol) = self.stream_protocol {
            eprintln!("[sdr] SoapyRemote I/Q protocol: {protocol}");
        }
        let resample_plan = self.resample_rates""")
    for sample_type, count in [('i8', 1), ('i16', 2)]:
        anchor = f".rx_stream::<Complex<{sample_type}>>(&[CH])"
        if soapy.count(anchor) != count:
            raise RuntimeError(f"Upstream Soapy {sample_type} stream setup changed")
        soapy = soapy.replace(anchor, f".rx_stream_args::<Complex<{sample_type}>, _>(&[CH], stream_args())")
    # HackRF has no hardware AGC switch; manual gain itself is supported.
    begin = soapy.index("            self.device\n                .set_gain_mode(RX, CH, false)")
    end = soapy.index("\n\n", begin)
    soapy = soapy[:begin] + '            if self.driver != "hackrf" {\n' + soapy[begin:end] + '\n            }' + soapy[end:]
    # Direct sampling must be selected before tuning below the tuner's range.
    # Restore tuner mode after AM, but avoid reinitializing a tuner already
    # in normal mode. librtlsdr's "off" setter also reprograms the tuner.
    begin = soapy.index("        // Direct sampling mode is RTL-SDR-specific.")
    end = soapy.index("        // SDRplay (RSP1A", begin)
    soapy = soapy[:begin] + soapy[end:]
    anchor = "        self.write_configure_marker(cfg);"
    soapy = replace_once(soapy, anchor, anchor + '''
        if self.driver == "rtlsdr" {
            let mode = cfg.direct_sampling.to_string();
            if self.device.read_setting("direct_samp").ok().as_deref() != Some(mode.as_str()) {
                self.device.write_setting("direct_samp", &mode)
                    .map_err(|e| SdrError::SoapyCall {
                        func: "write_setting(direct_samp)", detail: e.to_string(),
                    })?;
            }
        } else if cfg.direct_sampling != 0 {
            return Err(SdrError::SoapyCall {
                func: "direct_sampling", detail: "Direct sampling requires RTL-SDR".into(),
            });
        }
''')
    # librtlsdr can log a PLL warning during initialization as well as the
    # requested tune. Mark the RF call so the receiver log distinguishes them.
    anchor = "        self.device\n            .set_frequency(RX, CH, cfg.center_freq_hz as f64, \"\")"
    soapy = replace_once(soapy, anchor, '''        if self.driver == "rtlsdr" {
            eprintln!("[sdr] begin RTL RF tune to {} Hz (direct sampling {})",
                cfg.center_freq_hz, cfg.direct_sampling);
        }
''' + anchor)
    anchor = "        // PPM correction"
    soapy = replace_once(soapy, anchor, '''        if self.driver == "rtlsdr" {
            eprintln!("[sdr] RTL RF tune call returned for {} Hz", cfg.center_freq_hz);
        }
''' + anchor)
    anchor = "        self.write_configure_diagnostics(cfg);"
    soapy = replace_once(soapy, anchor, anchor + """
        if self.driver == "rtlsdr" {
            let requested = f64::from(cfg.center_freq_hz);
            if let Ok(actual) = self.device.frequency(RX, CH) {
                // Allow rounding within one displayed FFT bin.
                if actual > 0.0 && (actual - requested).abs() > f64::from(cfg.sample_rate_sps) / 1024.0 {
                    return Err(SdrError::SoapyCall {
                        func: "set_frequency",
                        detail: format!("requested {requested:.0} Hz, RTL-SDR reports {actual:.0} Hz"),
                    });
                }
            }
        }
""")
    soapy = replace_once(soapy, "{AtomicBool, Ordering}", "{AtomicBool, AtomicUsize, Ordering}")
    soapy = replace_once(soapy, "    stop_flag: AtomicBool,", "    manual_gain_steps: Vec<i32>,\n    stop_flag: AtomicBool,")
    soapy = replace_once(soapy, """        let serial = device
            .hardware_info()
            .ok()
            .and_then(|info| info.get("serial").map(String::from));""", """        if lower_remote_rate && driver != "rtlsdr" {
            return Err(SdrError::SoapyCall {
                func: "open",
                detail: "960 kS/s capture requires a remote RTL-SDR".into(),
            });
        }
        let hardware_info = device.hardware_info().ok();
        let serial = hardware_info.as_ref().and_then(|info| info.get("serial")).map(String::from);
        let mut manual_gain_steps: Vec<i32> = hardware_info.as_ref()
            .and_then(|info| info.get("rose_tuner_gains_tenths"))
            .unwrap_or_default().split(',').filter_map(|step| step.parse().ok()).collect();
        manual_gain_steps.sort_unstable();
        manual_gain_steps.dedup();""")
    soapy = replace_once(soapy, "            stop_flag: AtomicBool::new(false),",
                        "            manual_gain_steps,\n            stop_flag: AtomicBool::new(false),")
    soapy = replace_once(soapy, "    stop_flag: AtomicBool,", "    stop_flag: AtomicBool,\n    overflows: AtomicUsize,")
    soapy = replace_once(soapy, "            stop_flag: AtomicBool::new(false),",
                        "            stop_flag: AtomicBool::new(false),\n            overflows: AtomicUsize::new(0),")
    soapy = replace_once(soapy, "impl Sdr for SoapySdr {", """impl Sdr for SoapySdr {
    fn manual_gain_steps_tenths(&self) -> &[i32] {
        &self.manual_gain_steps
    }

    fn input_overflows(&self) -> Option<usize> {
        Some(self.overflows.load(Ordering::Relaxed))
    }

    fn reported_capture_rate(&self) -> Option<f64> {
        self.reported_capture_rate.lock().ok().and_then(|rate| *rate)
    }

    fn set_hardware_agc(&self, enabled: bool) -> Result<(), SdrError> {
        if self.driver != "rtlsdr" && !enabled {
            return Ok(()); // SDRplay is configured separately, HackRF has no AGC.
        }
        self.device.set_gain_mode(RX, CH, enabled).map_err(|e| SdrError::SoapyCall {
            func: "set_gain_mode", detail: e.to_string(),
        })
    }
""")
    for loop in ["run_cs8_loop", "run_cs16_loop", "run_resample_loop"]:
        soapy = replace_once(soapy, f"fn {loop}(\n", f"fn {loop}(\n    overflows: &AtomicUsize,\n")
        soapy = replace_once(soapy, f"{loop}(&mut rx,", f"{loop}(&self.overflows, &mut rx,")
    anchor = "                if is_overflow_error(&detail) {"
    if soapy.count(anchor) != 3:
        raise RuntimeError("Upstream Soapy overflow paths changed")
    soapy = soapy.replace(anchor, anchor + "\n                    overflows.fetch_add(1, Ordering::Relaxed);")
    begin = soapy.index("            // Query the aggregate gain range.")
    end = soapy.index("            return vec![super::GainElement", begin)
    soapy = soapy[:begin] + """            let Ok(range) = self.device.gain_range(RX, CH) else { return Vec::new(); };
            let current = self.device.gain(RX, CH).unwrap_or(f64::NAN);
""" + soapy[end:]
    soapy = replace_once(soapy, ".gain_element(RX, CH, name.as_str())\n                .unwrap_or(0.0)",
                        ".gain_element(RX, CH, name.as_str())\n                .unwrap_or(f64::NAN)")
    begin = soapy.index("                // 1 dB is fine-grained")
    end = soapy.index("                current_db: current,", begin)
    soapy = soapy[:begin] + "                step_db: range.step,\n" + soapy[end:]
    soapy_path.write_text(soapy, encoding="utf-8")
    rtl_path = root / "src/sdr/rtltcp.rs"
    rtl = rtl_path.read_text(encoding="utf-8")
    rtl = replace_once(rtl, "        self.send_cmd(op::SET_FREQ, cfg.center_freq_hz)?;", '''        // rtl_tcp opcode 0x09 selects I/Q direct sampling; zero restores tuner mode.
        self.send_cmd(0x09, cfg.direct_sampling as u32)?;
        self.send_cmd(op::SET_FREQ, cfg.center_freq_hz)?;''')
    rtl = replace_once(rtl, "impl Sdr for RtlTcpSdr {", """impl Sdr for RtlTcpSdr {
    fn manual_gain_steps_tenths(&self) -> &[i32] {
        self.gain_table_tenths()
    }

    fn set_hardware_agc(&self, enabled: bool) -> Result<(), SdrError> {
        self.send_cmd(op::SET_GAIN_MODE, u32::from(!enabled))
    }
""")
    begin = rtl.index("        // R820T(2) is the only tuner")
    end = rtl.index("\n    }", begin)
    rtl = rtl[:begin] + """        // rtl_tcp only returns tuner ID and gain count. Use the standard
        // librtlsdr table when both identify it unambiguously.
        let table: &[i32] = match self.dongle.tuner_type {
            1 => &[-10, 15, 40, 65, 90, 115, 140, 165, 190, 215, 240, 290, 340, 420],
            2 => &[-99, -40, 71, 179, 192],
            3 => &[-99, -73, -65, -63, -60, -58, -54, 58, 61, 63, 65, 67, 68, 70, 71,
                   179, 181, 182, 184, 186, 188, 191, 197],
            5 | 6 => R820T_GAIN_TABLE_TENTHS,
            _ => &[],
        };
        if table.len() == self.dongle.gain_count as usize { table } else { &[] }""" + rtl[end:]
    begin = rtl.index("        // Surface a single synthetic `TUNER`")
    end = rtl.index("        vec![GainElement", begin)
    rtl = rtl[:begin] + """        let table = self.gain_table_tenths();
        let (Some(min), Some(max)) = (table.first(), table.last()) else { return Vec::new(); };
        let min_db = f64::from(*min) / 10.0;
        let max_db = f64::from(*max) / 10.0;
""" + rtl[end:]
    rtl = replace_once(rtl, "current_db: (min_db + max_db) / 2.0,",
                       "current_db: f64::NAN, // rtl_tcp has no tuner gain readback.")
    rtl = replace_once(rtl, "        self.set_tuner_gain_tenths(tenths)\n    }", """        let snapped = self.gain_table_tenths().iter().copied()
            .min_by_key(|gain| gain.abs_diff(tenths)).unwrap_or(tenths);
        self.set_tuner_gain_tenths(snapped)
    }""")
    rtl += "\n" + (adapter / "direct_sampling_tests.rs").read_text(encoding="utf-8")
    rtl_path.write_text(rtl, encoding="utf-8")

    recorder_path = root / "src/recorder/mod.rs"
    recorder = recorder_path.read_text(encoding="utf-8")
    recorder = replace_once(recorder, "    cmd_tx: Sender<RecorderCmd>,",
                           "    cmd_tx: Sender<RecorderCmd>,\n    input_stop: Sender<()>,\n    input_join: Option<JoinHandle<()>>,")
    recorder = replace_once(recorder, "        let pcm_tx = SenderProxy::new(cmd_tx.clone());\n", "")
    recorder = replace_once(recorder, '            .context("spawn opus-rec thread")?;',
                           '            .context("spawn opus-rec thread")?;\n        let (pcm_tx, input_stop, input_join) = spawn_pcm_forwarder(cmd_tx.clone());')
    recorder = replace_once(recorder, "                cmd_tx,\n                join: Some(join),",
                           "                cmd_tx,\n                input_stop,\n                input_join: Some(input_join),\n                join: Some(join),")
    recorder = replace_once(recorder, "            pcm_tx.into_pcm_sender(),", "            pcm_tx,")
    # Both explicit stop and Drop join the forwarder before the encoder.
    anchor = "        let _ = self.cmd_tx.send(RecorderCmd::Stop);"
    if recorder.count(anchor) != 2:
        raise RuntimeError("Upstream recorder shutdown changed")
    recorder = recorder.replace(anchor, "        self.finish_input();")
    recorder = replace_once(recorder, "impl RecordingSession {", '''impl RecordingSession {
    fn finish_input(&mut self) {
        if let Some(handle) = self.input_join.take() {
            let _ = self.input_stop.send(());
            let _ = handle.join();
        }
    }
''')
    begin = recorder.index("/// Tiny shim that wraps")
    end = recorder.index("/// Outcome of one inner", begin)
    recorder = recorder[:begin] + (adapter / "recorder_forwarder.rs").read_text(encoding="utf-8") + "\n\n" + recorder[end:]
    recorder_path.write_text(recorder, encoding="utf-8")
    agc_path = root / "src/dsp/agc.rs"
    agc = agc_path.read_text(encoding="utf-8")
    agc = replace_once(agc, "            let winner = self.amp_lo;", '''            let winner = self.amp_lo;
            // With no MER (analog or a weak HD signal), Fine must retain
            // the amplitude winner as its fallback, not the startup gain.
            self.best_gain_idx = winner;
            self.best_mer_seen = f32::NEG_INFINITY;''')
    agc = replace_once(agc, "    cfg: AgcConfig,\n\n    /// Index", "    cfg: AgcConfig,\n    tracking: HdTracking,\n    fm: FmTracking,\n\n    /// Index")
    agc = replace_once(agc, "            best_gain_idx: gain_idx,", "            tracking: HdTracking::default(),\n            fm: FmTracking::default(),\n            best_gain_idx: gain_idx,")
    agc = replace_once(agc, "        match ev {", """        if self.fm.analog_only { return; }
        if matches!(ev, NrscEvent::Mer { .. } | NrscEvent::Sync { .. } | NrscEvent::Ber { .. }) {
            self.fm.last_hd = Some(Instant::now());
        }
        if self.phase == SearchPhase::Done || self.tracking.trial.is_some() {
            self.observe_hd_quality(ev);
        }
        match ev {""")
    anchor = "    pub fn tick(&mut self) -> Option<AgcAction> {"
    agc = replace_once(agc, anchor, anchor + """
        if self.fm.analog_only && self.phase != SearchPhase::AmpProbe && self.phase != SearchPhase::Done {
            self.status = AgcStatus::Settled;
            self.phase = SearchPhase::Done;
            self.last_reason = "Monitoring analog FM noise".into();
        }
        if self.phase == SearchPhase::Done && (self.fm.analog_only || self.fm.has_feedback || self.fm.trial.is_some()) {
            if let Some(action) = self.track_fm_gain() { return Some(action); }
            if self.fm.analog_only || self.fm.trial.is_some() { return None; }
        }
        if self.tracking.trial.is_some() || self.phase == SearchPhase::Done {
            return self.track_hd_gain();
        }""")
    agc += "\n" + (adapter / "hd_gain.rs").read_text(encoding="utf-8")
    agc += "\n" + (adapter / "fm_gain.rs").read_text(encoding="utf-8")
    agc += "\n" + (adapter / "agc_tests.rs").read_text(encoding="utf-8")
    agc_path.write_text(agc, encoding="utf-8")
    ffi_path = root / "src/ffi/mod.rs"
    ffi = ffi_path.read_text(encoding="utf-8")
    ffi = replace_once(ffi, "pub struct Nrsc5Process {", "pub struct Nrsc5Process {\n    pub am_mode: bool,\n    pub converter_hz: u32,\n    pub direct_sampling: i32,")
    ffi = replace_once(ffi, "        Ok(Self {", "        Ok(Self {\n            am_mode: false, converter_hz: 0, direct_sampling: 0,")
    ffi = replace_once(ffi, "    iq_bus: Option<Arc<IqBus>>,", """    iq_bus: Option<Arc<IqBus>>,
    input_metrics: Arc<Mutex<Option<(crate::iq_input::InputLevel, crate::iq_input::IqTimingSnapshot)>>>,
    pub manual_gain_elements: std::collections::BTreeMap<String, f64>,""")
    ffi = replace_once(ffi, "            iq_bus: None,", """            iq_bus: None,
            input_metrics: Default::default(),
            manual_gain_elements: Default::default(),""")
    ffi = replace_once(ffi, "    /// Snapshot the live SDR's reported gain elements.", """    pub fn sdr_driver(&self) -> Option<&str> {
        self.sdr.as_ref().map(|sdr| sdr.driver())
    }

    pub fn manual_gain_steps_tenths(&self) -> &[i32] {
        self.sdr.as_ref().map_or(&[], |sdr| sdr.manual_gain_steps_tenths())
    }

    pub fn input_diagnostics(&self) -> Option<serde_json::Value> {
        let bus = self.iq_bus.as_ref()?;
        let sdr = self.sdr.as_ref()?;
        let metrics = self.input_metrics.lock().ok().and_then(|value| *value);
        let level = metrics.map(|(level, _)| level).filter(|level| level.fresh());
        let timing = metrics.map(|(_, timing)| timing);
        let age = metrics.map(|(level, _)| level.age_ms());
        Some(serde_json::json!({
            "rms_dbfs": level.map(|v| v.rms_dbfs),
            "rail_percent": level.map(|v| v.rail_percent),
            "decoder_dropped_blocks": self.session.as_ref().map(|_| bus.decoder_drops()),
            "decoder_queue_peak_blocks": self.session.as_ref().map(|_| bus.decoder_queue_peak()),
            "decoder_queue_capacity_blocks": self.session.as_ref().map(|_| crate::iq_input::HD_QUEUE_BLOCKS),
            "decoder_rate_hz": crate::iq_input::DECODER_SAMPLE_RATE,
            "reported_capture_rate_hz": sdr.reported_capture_rate(),
            "analog_dropped_blocks": bus.analog_drops(),
            "sdr_overruns": sdr.input_overflows(),
            "snapshot_age_ms": age,
            "received_iq_pairs": timing.map(|v| v.received_pairs),
            "delivered_iq_pairs_per_second": timing.and_then(|v| v.delivered_pairs_per_second),
            "callback_gaps_over_100ms": timing.map(|v| v.callback_gaps_over_100ms),
            "last_long_gap_ms": timing.and_then(|v| v.last_long_gap_ms),
            "last_long_gap_age_ms": timing.and_then(|v| v.last_long_gap_age_ms).zip(age)
                .map(|(gap_age, snapshot_age)| gap_age + snapshot_age),
        }))
    }

    /// Snapshot the live SDR's reported gain elements.""")
    begin = ffi.index("    /// Apply a manual per-element gain")
    end = ffi.index("    /// Apply a frequency-correction PPM", begin)
    ffi = ffi[:begin] + """    pub fn set_sdr_gain_element(&mut self, name: &str, db: f64) -> Result<f64, SdrError> {
        let db = if let Some(sdr) = &self.sdr {
            let gains = sdr.gain_elements();
            let gain = gains.iter().find(|g| g.name == name).ok_or_else(|| SdrError::SoapyCall {
                func: "set_gain", detail: format!("No gain element named {name}"),
            })?;
            let db = crate::sdr::bounded_gain(gain, db)?;
            sdr.set_gain_element(name, db)?;
            db
        } else {
            db
        };
        self.manual_gain_elements.insert(name.to_string(), db);
        Ok(db)
    }

    pub fn set_manual_gain_tenths(&mut self, tenths: i32) -> Result<i32, SdrError> {
        let tenths = match &self.sdr {
            Some(sdr) => apply_manual_gain(sdr.as_ref(), tenths)?,
            None => tenths,
        };
        self.last_manual_gain_tenths = Some(tenths);
        Ok(tenths)
    }

""" + ffi[end:]
    ffi = replace_once(ffi, "fn map_sdrplay_gain_to_ifgr(", """fn apply_manual_gain(sdr: &dyn Sdr, tenths: i32) -> Result<i32, SdrError> {
    let gains = sdr.gain_elements();
    let Some(element) = crate::sdr::primary_gain(sdr.driver(), &gains) else {
        // Some remote tuners expose no gain range. Preserve absolute gain writes.
        sdr.set_tuner_gain_tenths(tenths)?;
        return Ok(tenths);
    };
    let db = crate::sdr::bounded_gain(element, f64::from(tenths) / 10.0)?;
    let db = sdr.manual_gain_steps_tenths().iter().copied()
        .min_by_key(|gain| gain.abs_diff((db * 10.0).round() as i32))
        .map_or(db, |gain| f64::from(gain) / 10.0);
    sdr.set_gain_element(&element.name, db)?;
    let applied = sdr.gain_elements().into_iter().find(|g| g.name == element.name)
        .map(|g| g.current_db).filter(|db| (element.min_db..=element.max_db).contains(db))
        .unwrap_or(db);
    Ok((applied * 10.0).round() as i32)
}

fn map_sdrplay_gain_to_ifgr(""")
    begin = ffi.index("        // Open + configure a fresh SDR for this stream.")
    end = ffi.index("        // Pick the backend based on transport:", begin)
    ffi = ffi[:begin] + ffi[end:]
    ffi = replace_once(ffi, "        // ----- AGC controller", """        let manual_gain_tenths = if self.direct_sampling == 0 {
            sdr.set_hardware_agc(gain_mode == GainMode::HardwareAgc)?;
            if gain_mode == GainMode::Manual {
                let gains = sdr.gain_elements();
                let primary = crate::sdr::primary_gain(sdr.driver(), &gains);
                for element in &gains {
                    if primary.is_some_and(|g| g.name == element.name) { continue; }
                    if let Some(&db) = self.manual_gain_elements.get(&element.name) {
                        sdr.set_gain_element(&element.name, crate::sdr::bounded_gain(element, db)?)?;
                    }
                }
                apply_manual_gain(sdr.as_ref(), manual_gain_tenths)?
            } else {
                manual_gain_tenths
            }
        } else {
            manual_gain_tenths
        };

        // ----- AGC controller""")
    begin = ffi.index("        // Subscribe to the shared bus before")
    end = ffi.index("        let (shutdown_tx, shutdown_rx)", begin)
    ffi = ffi[:begin] + "        let bus_rx = iq_bus.subscribe_decoder(crate::iq_input::HD_QUEUE_BLOCKS);\n" + ffi[end:]
    begin = ffi.index("        let iq_thread = std::thread::spawn(move || {")
    end = ffi.index("                StreamControl::Continue", begin)
    ffi = ffi[:begin] + """        self.input_metrics = Default::default();
        let input_metrics = self.input_metrics.clone();
        let iq_thread = std::thread::spawn(move || {
            let mut blocks = crate::iq_input::IqBlocks::default();
            let mut timing = crate::iq_input::IqTiming::default();
            let period = std::time::Duration::from_millis(100);
            let mut last_measurement = std::time::Instant::now() - period;
            let run_res = sdr_for_thread.run_stream(&mut |bytes| {
                let now = std::time::Instant::now();
                timing.observe(bytes.len(), now);
                blocks.push(bytes, |block| {
                    bus_for_sdr.publish(block);
                    if let Some(tap) = &spectrum_tap {
                        tap.feed(block);
                    }
                    if now.duration_since(last_measurement) >= period {
                        last_measurement = now;
                        if let Ok(mut metrics) = input_metrics.try_lock() {
                            *metrics = Some((crate::iq_input::InputLevel::measure(block, now), timing.snapshot(now)));
                        }
                    }
                });
""" + ffi[end:]
    ffi = replace_once(ffi, "session.set_mode(Mode::Fm)?;", "session.set_mode(if self.am_mode { Mode::Am } else { Mode::Fm })?;")
    ffi = replace_once(ffi, "        let analog_rx = if analog_runtime_enabled {\n            Some(bus.subscribe(64))", """        let decode_rds = !self.am_mode && analog_fallback_rds_enabled;
        let analog_rx = if analog_runtime_enabled || decode_rds {
            Some(bus.subscribe_analog(64))""")
    ffi = replace_once(ffi, "    pub fn is_streaming(&self) -> bool {\n        self.session.is_some()",
                       "    pub fn is_streaming(&self) -> bool {\n        self.sdr.is_some()")
    ffi = replace_once(ffi, '''    /// Whether the shared decode pipeline is up. `true` between
    /// `start_piped` and `stop`. Recording / speaker-switch / play-log
    /// gates that just care "is the system running" use this rather
    /// than `is_decoding`, which is per-subchannel.''', '''    /// Whether a receiver stream has been started, including analog-only streams.''')
    hd_guard = "        if !self.is_streaming() {"
    if ffi.count(hd_guard) != 2:
        raise RuntimeError("Upstream HD speaker/recorder guards changed")
    ffi = ffi.replace(hd_guard, "        if self.session.is_none() {")
    ffi = replace_once(ffi, "        let had_session = self.session.is_some();",
                       "        let was_streaming = self.is_streaming();")
    ffi = replace_once(ffi, "        if had_session {", "        if was_streaming {")
    anchor = "        // Pick the backend based on transport:"
    ffi = replace_once(ffi, anchor, '''        let analog_only = analog_fallback_mode == crate::config::AnalogFallbackMode::AnalogOnly;

''' + anchor)
    ffi = replace_once(ffi, "                let soapy = crate::sdr::SoapySdr::open(sdr_args)?;", """                let mut soapy = crate::sdr::SoapySdr::open(sdr_args)?;
                if analog_only && !self.am_mode && transport == SdrTransport::SoapyRemote {
                    soapy.use_remote_analog_fm_rate();
                }""")
    ffi = replace_once(ffi, "        let session = self.spawn_session(&bus, frequency_mhz)?;", """        let session = if analog_only {
            None
        } else {
            Some(self.spawn_session(&bus, frequency_mhz)?)
        };""")
    ffi = replace_once(ffi, "(self.speaker_router.as_ref(), session.rings.as_ref())",
                       "(self.speaker_router.as_ref(), session.as_ref().and_then(|s| s.rings.as_ref()))")
    ffi = ffi.replace('center_freq_hz: (frequency_mhz * 1_000_000.0) as u32,', 'center_freq_hz: (frequency_mhz as f64 * 1_000_000.0).round() as u32 + self.converter_hz,')
    if ffi.count("sample_rate_sps: 1_488_375,") != 2:
        raise RuntimeError("Upstream NRSC-5 input rates changed")
    ffi = ffi.replace("sample_rate_sps: 1_488_375,", "sample_rate_sps: crate::iq_input::DECODER_SAMPLE_RATE,")
    ffi = replace_once(ffi, "            let agc_ctrl = AgcController::new(profile.agc_tenths_table, agc_cfg);", """            let mut agc_ctrl = AgcController::new(profile.agc_tenths_table, agc_cfg);
            agc_ctrl.set_analog_only(!self.am_mode && analog_only);""")
    ffi = replace_once(ffi, "        let analog_enabled = analog_runtime_enabled;\n", "")
    begin = ffi.index("        let analog_thread = if analog_enabled {")
    end = ffi.index("        self.session = Some(session);", begin)
    ffi = ffi[:begin] + """        let analog_thread = analog_rx.map(|rx| {
            let handoff = self.analog_handoff.clone();
            let evt_tx = evt_tx.clone();
            let fm_agc = agc.clone();
            let am_mode = self.am_mode;
            std::thread::spawn(move || {
                let mut demod = crate::dsp::fm_analog::BroadcastDemod::new(am_mode);
                demod.set_audio_enabled(analog_sink.is_some());
                demod.set_stereo_enabled(analog_fallback_stereo);
                demod.set_rds_enabled(decode_rds);
                let mut batch = Vec::with_capacity(2048);
                let mut last_meter = std::time::Instant::now();
                let mut last_ps = None;
                let mut last_rt = None;
                while let Ok(payload) = rx.recv() {
                    // Keep the demodulator running across the HD audio handoff.
                    let sink = analog_sink.as_ref().filter(|_| {
                        analog_fallback_mode == crate::config::AnalogFallbackMode::AnalogOnly
                            || !handoff.suppress_analog(HD_HANDOFF_WINDOW_MS)
                    });
                    for pair in payload.chunks_exact(2) {
                        let i = (pair[0] as f32 - 127.5) / 127.5;
                        let q = (pair[1] as f32 - 127.5) / 127.5;
                        if let Some(samples) = demod.push_complex(i, q) {
                            if sink.is_some() { batch.extend_from_slice(&samples); }
                        }
                    }
                    if let Some(ps) = demod.take_rds_program_service().filter(|ps| Some(ps) != last_ps.as_ref()) {
                        last_ps = Some(ps.clone());
                        let _ = evt_tx.send(NrscEvent::RdsProgramService(ps));
                    }
                    if let Some(rt) = demod.take_rds_radiotext().filter(|rt| Some(rt) != last_rt.as_ref()) {
                        last_rt = Some(rt.clone());
                        let _ = evt_tx.send(NrscEvent::RdsRadioText(rt));
                    }
                    if let Some(sink) = sink {
                        if !batch.is_empty() {
                            sink.push(&batch);
                            batch.clear();
                        }
                        if last_meter.elapsed() >= std::time::Duration::from_millis(200) {
                            last_meter = std::time::Instant::now();
                            if let (Some(ctrl), Some(noise)) = (&fm_agc, demod.fm_noise_power()) {
                                let rails = payload.iter().filter(|&&x| x <= 1 || x >= 254).count();
                                let clipped = rails * 1000 > payload.len();
                                if let Ok(mut ctrl) = ctrl.lock() {
                                    ctrl.observe_fm_noise(noise, clipped);
                                }
                            }
                        }
                    }
                }
            })
        });

""" + ffi[end:]
    ffi = replace_once(ffi, "        self.session = Some(session);", "        self.session = session;")
    if ffi.count("direct_sampling: 0,") != 3:
        raise RuntimeError("Upstream direct sampling configuration changed")
    ffi = ffi.replace("                    direct_sampling: 0,", "                    direct_sampling: self.direct_sampling,")
    ffi = ffi.replace("                    initial_gain_tenths,", "                    initial_gain_tenths: None,")
    # A rejected probe must never be judged or cached as an applied gain.
    write = "let _ = apply_agc_action(&sdr_for_agc, &agc_profile, &action);"
    if ffi.count(write) != 2:
        raise RuntimeError("Upstream AGC driver writes changed")
    ffi = ffi.replace(write, """if apply_agc_action(&sdr_for_agc, &agc_profile, &action).is_none() {
                            if let Ok(mut ctrl) = agc_for_driver.lock() {
                                ctrl.gain_write_failed(&action);
                            }
                            handoff_for_agc.set_agc_ready(true);
                            break;
                        }""")
    ffi_path.write_text(ffi, encoding="utf-8")
    app_path = root / "src/app.rs"
    app = app_path.read_text(encoding="utf-8")
    begin = app.index("            UiCommand::SetManualGainTenths(tenths) => {")
    end = app.index("            UiCommand::SetAnalogFallbackMode", begin)
    app = app[:begin] + """            UiCommand::SetManualGainTenths(tenths) => {
                match self.apply_manual_gain_command(&UiCommand::SetManualGainTenths(tenths)) {
                    Ok(()) => save_config(&self.config),
                    Err(e) => self.app_state.nrsc5_status = format!("Gain change failed: {e}"),
                }
            }
""" + app[end:]
    begin = app.index("            UiCommand::SetSdrGainElement { element, value_db } => {")
    end = app.index("            UiCommand::SetSdrFreqCorrectionPpm", begin)
    app = app[:begin] + """            UiCommand::SetSdrGainElement { element, value_db } => {
                match self.apply_manual_gain_command(&UiCommand::SetSdrGainElement { element, value_db }) {
                    Ok(()) => save_config(&self.config),
                    Err(e) => self.app_state.nrsc5_status = format!("Gain change failed: {e}"),
                }
            }
""" + app[end:]
    app = replace_once(app, "pub struct Nrsc5App {", """pub struct Nrsc5App {
    hd_lock_events: std::collections::VecDeque<serde_json::Value>,
    mer_at: Option<Instant>,
    ber_at: Option<Instant>,""")
    app = replace_once(app, "        let mut app = Self {", """        let mut app = Self {
            hd_lock_events: Default::default(),
            mer_at: None,
            ber_at: None,""")
    app = replace_once(app, "                self.app_state.currently_synced = true;", """                self.mer_at = None;
                self.ber_at = None;
                self.app_state.currently_synced = true;""")
    app = replace_once(app, "                self.app_state.station_info.sync_psmi = Some(psmi);", """                self.app_state.station_info.sync_psmi = Some(psmi);
                self.record_hd_lock(true);""")
    app = replace_once(app, "            NrscEvent::LostSync => {", """            NrscEvent::LostSync => {
                if self.app_state.currently_synced {
                    self.record_hd_lock(false);
                }""")
    app = replace_once(app, "            NrscEvent::Mer { lower, upper } => {", """            NrscEvent::Mer { lower, upper } => {
                self.mer_at = Some(Instant::now());""")
    app = replace_once(app, "            NrscEvent::Ber { cber } => {", """            NrscEvent::Ber { cber } => {
                self.ber_at = Some(Instant::now());""")
    app_path.write_text(app, encoding="utf-8")


if __name__ == "__main__":
    patch(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
