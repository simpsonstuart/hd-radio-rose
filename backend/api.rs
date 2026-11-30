
// Appended inside app.rs: serialized mutations use upstream command handlers.
impl Nrsc5App {
    pub fn sync_listening_mode(&self) {
        let network_buffered = self.config.sdr.transport == crate::config::SdrTransport::SoapyRemote;
        crate::audio::set_listening_station(self.listening_station_key(), self.wx_band && self.wx_speech, network_buffered);
    }
    pub fn listening_station_key(&self) -> u32 {
        // Station frequencies occupy disjoint bands. Reserve four low bits for
        // the audible subchannel so changing HD programs also clears the filter.
        if self.is_narrowband() {
            if self.wx_session.as_ref().is_some_and(|w| w.running()) {
                return ((self.narrowband_frequency() * 1000.0).round() as u32) << 4;
            }
        } else if self.app_state.is_streaming && self.retune_task.is_none() {
            let khz = (self.app_state.frequency_mhz * 1000.0).round() as u32;
            return (khz << 4) | self.app_state.active_speaker.unwrap_or(self.app_state.selected_program) as u32;
        }
        0
    }

    pub fn web_init(&mut self) -> Result<(), String> {
        if let Ok(source) = std::env::var("ROSE_SDR_BINDING") {
            let binding: serde_json::Value = serde_json::from_str(&source).map_err(|e| e.to_string())?;
            let mut sdr = serde_json::to_value(&self.config.sdr).map_err(|e| e.to_string())?;
            for (key, value) in binding.as_object().ok_or("Invalid source binding")? { sdr[key] = value.clone(); }
            self.config.sdr = serde_json::from_value(sdr).map_err(|e| e.to_string())?;
        }
        self.fm_frequency = self.app_state.frequency_mhz;
        if let Ok(text) = std::fs::read_to_string(crate::runtime::data("web-band.json")) {
            if let Ok(saved) = serde_json::from_str::<serde_json::Value>(&text) {
                self.dmr_band = saved["band"] == "dmr";
                self.dmr_hz = crate::weather::dmr_hz(&saved["dmr_hz"]).unwrap_or(446_000_000);
                self.dmr_slot = saved["dmr_slot"].as_i64().filter(|v| (1..=2).contains(v)).unwrap_or(1) as i32;
                self.gmrs_band = saved["band"] == "gmrs";
                self.gmrs_channel = crate::weather::gmrs_channel(&saved["gmrs_channel"]).unwrap_or(1);
                self.wx_band = saved["band"] == "noaa";
                self.wx_speech = saved["weather_speech"].as_bool().unwrap_or(self.wx_speech);
                self.am_band = saved["band"] == "am";
                self.am_converter = saved["am_converter"].as_bool().unwrap_or(true);
                self.am_direct_sampling = saved["am_direct_sampling"].as_i64().filter(|v| (0..=2).contains(v)).unwrap_or(0) as i32;
                if let Some(f) = saved["am_frequency"].as_f64().filter(|v| v.is_finite() && (0.53..=1.7).contains(v) && (v*100.0 - (v*100.0).round()).abs() < 0.0001) { self.am_frequency = f; }
                if let Some(f) = saved["fm_frequency"].as_f64().filter(|v| (87.9..=107.9).contains(v)) { self.fm_frequency = snap_fm_tune_mhz(f as f32); }
                if self.am_band { self.app_state.frequency_mhz = self.am_frequency as f32; self.config.frequency_mhz = self.app_state.frequency_mhz; }
                else { self.app_state.frequency_mhz = self.fm_frequency; self.config.frequency_mhz = self.fm_frequency; }
                if let Some(hz) = saved["frequency"].as_f64().and_then(crate::weather::channel_hz) { self.wx_frequency = hz as f64 / 1e6; }
            }
        }
        if let Some(error) = &self.audio_player.init_error { return Err(error.clone()); }
        if !self.config.recording_dir.as_deref().is_some_and(|p| {
            let path = std::path::Path::new(p);
            path.starts_with(crate::runtime::data("recordings")) && !path.components().any(|c| c == std::path::Component::ParentDir)
        }) { self.config.recording_dir = Some(crate::runtime::data("recordings").to_string_lossy().into_owned()); }
        self.refresh_sdr_devices();
        Ok(())
    }

    pub fn web_save(&mut self) {
        if !self.am_band && !self.is_narrowband() { self.fm_frequency = self.app_state.frequency_mhz; }
        let saved = serde_json::json!({"dmr_slot":self.dmr_slot,"dmr_hz":self.dmr_hz,"gmrs_channel":self.gmrs_channel,"band":if self.dmr_band {"dmr"} else if self.gmrs_band {"gmrs"} else if self.wx_band {"noaa"} else if self.am_band {"am"} else {"fm"},"frequency":self.wx_frequency,"weather_speech":self.wx_speech,"am_frequency":self.am_frequency,"am_converter":self.am_converter,"am_direct_sampling":self.am_direct_sampling,"fm_frequency":self.fm_frequency});
        if std::fs::write(crate::runtime::data("web-band.json.tmp"), saved.to_string()).is_ok() {
            let _ = std::fs::rename(crate::runtime::data("web-band.json.tmp"), crate::runtime::data("web-band.json"));
        }
        self.sync_runtime_to_config();
        save_config(&self.config);
        self.play_log.save();
    }

    fn apply_manual_gain_command(&mut self, command: &UiCommand) -> Result<(), String> {
        match command {
            UiCommand::SetManualGainTenths(tenths) => {
                let tenths = match self.nrsc5.as_mut() {
                    Some(nrsc5) => nrsc5.set_manual_gain_tenths(*tenths).map_err(|e| e.to_string())?,
                    None => *tenths,
                };
                self.config.manual_gain_tenths = tenths;
                self.app_state.manual_gain_tenths = tenths;
            }
            UiCommand::SetSdrGainElement { element, value_db } => {
                if !value_db.is_finite() { return Err("Invalid gain".into()); }
                let value_db = match self.nrsc5.as_mut() {
                    Some(nrsc5) => nrsc5.set_sdr_gain_element(element, *value_db).map_err(|e| e.to_string())?,
                    None => *value_db,
                };
                self.config.sdr.gains.insert(element.clone(), value_db);
            }
            _ => unreachable!("expected a manual gain command"),
        }
        Ok(())
    }

    pub fn web_request(&mut self, request: serde_json::Value) -> serde_json::Value {
        use serde_json::json;
        if request["op"] == "command" && std::env::var_os("ROSE_SDR_BINDING").is_some()
            && matches!(request["command"]["type"].as_str().unwrap_or(""), "SelectSdrDevice" | "SelectSdrTransport" | "SetSdrRemoteHost" | "SetSdrRemotePort" | "SetSdrRemoteExtraArgs" | "ResetSdrConfig") {
            return json!({"error":"Source assignment is managed in Sources; stop the receiver session before editing it"});
        }
        if let Some(response) = self.am_command(&request) { return response; }
        if let Some(response) = self.weather_command(&request) { return response; }
        match request["op"].as_str().unwrap_or("") {
            "self_test" if std::env::var("NRSC5_SELF_TEST").as_deref() == Ok("1") => {
                self.handle_nrsc5_event(NrscEvent::StationName("CI TEST FM".into()));
                self.handle_nrsc5_event(NrscEvent::Slogan("Injected test metadata".into()));
                self.handle_nrsc5_event(NrscEvent::Metadata { program: 0, title: "CI test tone".into(),
                    artist: "Test generator".into(), album: "Smoke test".into(), genre: "Test".into() });
                let sink = self.audio_player.sink();
                std::thread::spawn(move || {
                    for block in 0..500 {
                        let samples: Vec<i16> = (0..882).flat_map(|i| {
                            let t = (block * 882 + i) as f32 / 44100.0;
                            let v = (8000.0 * (t * 440.0 * std::f32::consts::TAU).sin()) as i16;
                            [v, v]
                        }).collect();
                        sink.push(&samples);
                        std::thread::sleep(Duration::from_millis(20));
                    }
                });
                json!({"ok": true})
            },
            "state" => self.web_state(),
            "log" => json!({"entries": self.play_log.entries()}),
            "hd-diagnostics" => json!({
                "version": env!("CARGO_PKG_VERSION"),
                "captured_at_unix_ms": chrono::Utc::now().timestamp_millis(),
                "lock_events": self.hd_lock_events,
            }),
            "constellation" => crate::constellation::snapshot(
                self.app_state.is_streaming && self.app_state.currently_synced
                && !self.is_narrowband() && self.retune_task.is_none()),
            "spectrum" => {
                if let Some(tap) = &self.app_state.spectrum_tap {
                    tap.snapshot_into(&mut self.app_state.spectrum_snapshot);
                }
                let s = &self.app_state.spectrum_snapshot;
                json!({"bins": s.spectrum_db, "generation": s.generation,
                    "sample_rate": s.sample_rate_sps, "center_hz": s.center_freq_hz})
            },
            "export" => match self.play_log.export_csv(&crate::runtime::data("play-log.csv")) {
                Ok(()) => json!({"ok": true}), Err(error) => json!({"error": error.to_string()})
            },
            "shutdown" => {
                self.wx_session.take();
                self.stop_recording(false);
                eframe::App::on_exit(self, None);
                json!({"ok": true})
            },
            "command" => {
                let command = match serde_json::from_value::<UiCommand>(request["command"].clone()) {
                    Ok(command) => command,
                    Err(error) => return json!({"error": error.to_string()}),
                };
                match &command {
                    UiCommand::SelectProgram(p) if *p > 7 => return json!({"error": "Invalid HD program"}),
                    UiCommand::SavePreset(i) | UiCommand::RecallPreset(i) | UiCommand::ClearPreset(i)
                        if *i >= 48 => return json!({"error": "Invalid preset index"}),
                    UiCommand::SetPreset(i, p) if *i >= 48 || p.program > 7 => return json!({"error": "Invalid preset"}),
                    UiCommand::SetRecordingDir(path) if !path.as_deref().is_some_and(|p| {
                        let p = std::path::Path::new(p);
                        p.starts_with(crate::runtime::data("recordings")) && !p.components().any(|c| c == std::path::Component::ParentDir)
                    }) => return json!({"error": "Recording folder must stay inside this receiver’s recordings directory"}),
                    UiCommand::ExportLogCsv |
                    UiCommand::ShowSdrSettings | UiCommand::HideSdrSettings |
                    UiCommand::ShowAbout | UiCommand::HideAbout => return json!({"error": "Desktop-only command"}),
                    _ => {},
                }
                if self.retune_task.is_some() { return json!({"error": "Retune in progress; retry shortly"}); }
                if !self.app_state.is_streaming && matches!(&command, UiCommand::TuneMhz(_) | UiCommand::RecallPreset(_)) {
                    return json!({"error": "Start the receiver before tuning"});
                }
                let restart_gain = self.app_state.is_streaming && match &command {
                    UiCommand::SetGainMode(mode) => *mode != self.config.gain_mode,
                    UiCommand::SetAgcAmpTargetDbfs(_) => true,
                    _ => false,
                };
                if matches!(&command, UiCommand::SetManualGainTenths(_) | UiCommand::SetSdrGainElement { .. }) {
                    if self.config.gain_mode != crate::config::GainMode::Manual {
                        return json!({"error": "Select Manual gain before changing gain values"});
                    }
                    if let Err(error) = self.apply_manual_gain_command(&command) {
                        return json!({"error": error});
                    }
                } else {
                    if restart_gain { self.handle_command(UiCommand::Stop); }
                    self.handle_command(command);
                    if restart_gain { self.handle_command(UiCommand::Start); }
                }
                self.web_save();
                self.web_state()
            },
            _ => json!({"error": "Unknown operation"}),
        }
    }

    fn record_hd_lock(&mut self, locked: bool) {
        const HISTORY_LIMIT: usize = 24;
        if self.am_band || self.is_narrowband() || !self.app_state.is_streaming || self.retune_task.is_some() {
            return;
        }
        let Some(receiver) = self.nrsc5.as_ref() else { return; };
        let state = &self.app_state;
        let recent = |at: Option<Instant>| at.filter(|at| at.elapsed() < Duration::from_secs(4));
        let mer_age_ms = recent(self.mer_at).map(|at| at.elapsed().as_millis() as u64);
        let ber_age_ms = recent(self.ber_at).map(|at| at.elapsed().as_millis() as u64);
        let gain_mode = receiver.active_gain_mode();
        let agc = state.agc_snapshot.as_ref().filter(|_| gain_mode == Some(crate::config::GainMode::Auto));
        let gain_db = match gain_mode {
            Some(crate::config::GainMode::Manual) => receiver.active_manual_gain_tenths().map(|gain| gain as f32 / 10.0),
            Some(crate::config::GainMode::Auto) => Some(state.agc_db),
            _ => None,
        };
        if self.hd_lock_events.len() >= HISTORY_LIMIT {
            self.hd_lock_events.pop_front();
        }
        self.hd_lock_events.push_back(serde_json::json!({
            "at_unix_ms": chrono::Utc::now().timestamp_millis(),
            "event": if locked { "locked" } else { "lost" },
            "frequency_mhz": state.frequency_mhz,
            "carrier_offset_hz": state.station_info.sync_freq_offset_hz,
            "service_mode": state.station_info.sync_psmi,
            "mer_lower_db": mer_age_ms.map(|_| state.mer_lower),
            "mer_upper_db": mer_age_ms.map(|_| state.mer_upper),
            "mer_age_ms": mer_age_ms,
            "ber": ber_age_ms.map(|_| state.ber),
            "ber_age_ms": ber_age_ms,
            "driver": receiver.sdr_driver(),
            "transport": self.config.sdr.transport,
            "gain_mode": gain_mode,
            "gain_db": gain_db,
            "last_auto_gain_change_age_ms": agc.map(|a| a.last_change_at.elapsed().as_millis() as u64),
            "input": receiver.input_diagnostics(),
        }));
    }

    fn web_state(&self) -> serde_json::Value {
        use serde_json::json;
        let s = &self.app_state;
        let programs: Vec<_> = s.programs.iter().enumerate().map(|(i,p)| json!({
            "index": i, "title": p.title, "artist": p.artist, "album": p.album,
            "genre": p.genre, "cover": p.cover_art_path, "logo": s.station_logo_paths[i],
            "logo_source": s.station_logo_sources[i], "decoded": s.decoded[i],
            "fresh": crate::gui::state::AppState::is_psd_field_fresh(p.title_updated)
        })).collect();
        let devices: Vec<_> = s.sdr_devices.iter().map(|d| json!({"driver": d.driver,
            "label": d.label, "serial": d.serial, "args": d.args_after_driver()})).collect();
        let gain_elements = if let Some(w) = &self.wx_session {
            w.sdr.gain_elements()
        } else if s.is_streaming {
            self.nrsc5.as_ref().map(|n| n.sdr_gain_elements()).unwrap_or_default()
        } else {
            s.sdr_gain_elements.clone()
        };
        let driver = self.wx_session.as_ref().map(|w| w.sdr.driver())
            .or_else(|| self.nrsc5.as_ref().and_then(|n| n.sdr_driver()))
            .unwrap_or(self.config.sdr.driver.as_str());
        let primary = crate::sdr::primary_gain(driver, &gain_elements);
        let primary_gain_steps: &[i32] = if let Some(w) = &self.wx_session {
            w.sdr.manual_gain_steps_tenths()
        } else {
            self.nrsc5.as_ref().map_or(&[], |n| n.manual_gain_steps_tenths())
        };
        let active_gain_mode = self.nrsc5.as_ref().and_then(|n| n.active_gain_mode());
        let active_manual_gain = self.nrsc5.as_ref().and_then(|n| n.active_manual_gain_tenths());
        let hardware_agc = active_gain_mode == Some(crate::config::GainMode::HardwareAgc);
        let gains: Vec<_> = gain_elements.iter().map(|g| json!({"name": g.name,
            "min": g.min_db, "max": g.max_db, "step": g.step_db,
            "value": (!hardware_agc || self.wx_session.is_some()).then_some(g.current_db).filter(|db| db.is_finite())})).collect();
        let input = self.nrsc5.as_ref().and_then(|n| n.input_diagnostics());
        let fresh = |at: Option<Instant>| s.is_streaming && s.currently_synced && self.retune_task.is_none()
            && at.is_some_and(|t| t.elapsed() < Duration::from_secs(4));
        let mer = fresh(self.mer_at);
        let ber = fresh(self.ber_at);
        let art: Vec<_> = s.art_tiles.iter().map(|a| json!({"path": a.path,
            "hash": a.hash.to_string(), "count": a.count, "songs": a.songs, "album": a.album})).collect();
        let weather: Vec<_> = s.weather_frames.iter().map(|f| json!({"path": f.path,
            "time": f.captured_at.to_rfc3339()})).collect();
        let payload: Vec<_> = s.payload_log.iter().map(|p| json!({"time": p.hhmmss, "text": p.text})).collect();
        let mut state = json!({
            "ready": true, "version": env!("CARGO_PKG_VERSION"),
            "streaming": s.is_streaming, "synced": s.currently_synced,
            "retuning": self.retune_task.is_some(), "status": s.nrsc5_status,
            "frequency": s.frequency_mhz, "selected": s.selected_program,
            "speaker": s.active_speaker, "programs": programs,
            "station": s.station_info, "stale": s.sync_data_stale(),
            "mer_lower": mer.then_some(s.mer_lower), "mer_upper": mer.then_some(s.mer_upper),
            "ber": ber.then_some(s.ber), "input": input,
            "gain": s.agc_db, "startup_seconds": s.startup_wait_s, "silence_seconds": s.silence_s,
            "config": self.config, "devices": devices, "gains": gains,
            "primary_gain_element": primary.map(|g| g.name.as_str()),
            "primary_gain_min": primary.map(|g| g.min_db),
            "primary_gain_max": primary.map(|g| g.max_db),
            "primary_gain_step": primary.map(|g| g.step_db),
            "antennas": s.sdr_antennas, "active_antenna": s.active_antenna,
            "refreshing": s.sdr_devices_refresh_in_flight, "sdr_present": s.sdr_present,
            "active_gain_mode": active_gain_mode, "active_manual_gain": active_manual_gain
        });
        // Serialize the remaining fields separately to keep the macro expansion shallow.
        let (underruns, queue_trims) = crate::audio::playback_counters();
        state["playback"] = json!({"pcm_underruns": underruns, "pcm_queue_trims": queue_trims});
        state["primary_gain_steps_tenths"] = json!(primary_gain_steps);
        state["agc"] = json!(s.agc_snapshot.as_ref().map(|a| json!({
            "status": format!("{:?}", a.status), "phase": format!("{:?}", a.phase),
            "gain": a.current_tenths as f32 / 10.0, "best_mer": a.best_mer,
            "probes": a.probes_done, "cached": a.from_cache, "reason": a.last_reason,
            "seconds_since_change": a.last_change_at.elapsed().as_secs_f32()
        })));
        state["recording"] = json!(s.recording.as_ref().map(|r| json!({
            "program": r.program, "seconds": r.started_at.elapsed().as_secs(), "path": r.output_path
        })));
        state["art"] = json!(art);
        state["blocked_art"] = json!(s.art_blocklist_count);
        state["traffic"] = json!(s.traffic_map_path);
        state["traffic_updated"] = json!(s.traffic_map_last_updated_hhmmss);
        state["weather"] = json!(weather);
        state["weather_updated"] = json!(s.weather_map_last_updated_hhmmss);
        state["payload"] = json!(payload);
        state["last_event"] = json!(s.last_event);
        self.weather_state(&mut state);
        self.am_state(&mut state);
        state["source_managed"] = json!(std::env::var_os("ROSE_SDR_BINDING").is_some());
        state
    }
}

#[cfg(test)]
mod web_adapter_tests {
    use super::*;
    #[test]
    fn web_commands_deserialize_native_variants() {
        let c: UiCommand = serde_json::from_str(r#"{"type":"SelectProgram","value":7}"#).unwrap();
        assert!(matches!(c, UiCommand::SelectProgram(7)));
        let c: UiCommand = serde_json::from_str(r#"{"type":"SetPreset","value":[0,{"name":"FM","frequency_mhz":101.1,"program":1}]}"#).unwrap();
        assert!(matches!(c, UiCommand::SetPreset(0, _)));
    }
    #[test]
    fn station_snapshot_excludes_monotonic_clock_fields() {
        let mut s = crate::station_info::StationInfo::default();
        s.last_updated = Some(Instant::now());
        let json = serde_json::to_value(s).unwrap();
        assert!(json.get("last_updated").is_none());
        assert_eq!(json["programs"].as_array().unwrap().len(), 8);
    }
}
