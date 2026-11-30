#[cfg(test)]
mod audio_quality_tests {
    use super::*;
    const TAU: f64 = std::f64::consts::TAU;

    #[test]
    fn analog_channel_preserves_deviation_and_rejects_adjacent_energy() {
        let rate = SDR_SAMPLE_RATE_HZ as f64;
        let taps = lowpass_kernel(CHANNEL_TAPS, CHANNEL_CUTOFF_HZ / rate as f32);
        let response = |hz: f64| {
            let (mut i, mut q) = (0.0, 0.0);
            for (n, &tap) in taps.iter().enumerate() {
                let phase = TAU * hz * n as f64 / rate;
                i += f64::from(tap) * phase.cos();
                q += f64::from(tap) * phase.sin();
            }
            20.0 * i.hypot(q).log10()
        };
        for hz in (0..=75_000).step_by(500) {
            assert!(response(hz as f64).abs() < 0.25, "passband at {hz} Hz");
        }
        for hz in (125_000..=275_000).step_by(500) {
            assert!(response(hz as f64) < -44.0, "adjacent channel at {hz} Hz");
        }
    }

    fn rms(samples: &[f64]) -> f64 {
        (samples.iter().map(|v| v * v).sum::<f64>() / samples.len() as f64).sqrt()
    }
    fn tone_amplitude(samples: &[f64], hz: f64) -> f64 {
        let (mut i, mut q) = (0.0, 0.0);
        for (n, sample) in samples.iter().enumerate() {
            let phase = TAU * hz * n as f64 / 44_100.0;
            i += sample * phase.cos(); q += sample * phase.sin();
        }
        2.0 * i.hypot(q) / samples.len() as f64
    }

    #[test]
    fn fractional_resampling_preserves_timing_and_rejects_aliases() {
        for rate in [62_015.625, 49_612.5] {
            let mut resampler = AudioResampler::new(rate, 44_100);
            let mut count = 0;
            for _ in 0..(rate * 8.0) as usize {
                if let Some(pair) = resampler.push([0.25, -0.25]) {
                    count += 1;
                    if count > 100 { assert!((pair[0] - 0.25).abs() < 1e-5); }
                    assert!((pair[0] + pair[1]).abs() < 1e-6);
                }
            }
            assert!((count as i64 - 352_800).abs() <= 1, "rate={rate}, count={count}");
        }
        for hz in [1000.0, 15_000.0, 27_000.0] {
            let rate = 62_015.625;
            let mut resampler = AudioResampler::new(rate, 44_100);
            let mut output = Vec::new();
            for n in 0..(rate * 0.6) as usize {
                let value = (TAU * hz * n as f64 / rate).sin() as f32;
                if let Some(pair) = resampler.push([value, value]) { output.push(pair[0] as f64); }
            }
            let tail = &output[4410..];
            if hz < 20_000.0 {
                let amplitude = tone_amplitude(tail, hz);
                let residual = (rms(tail).powi(2) - amplitude.powi(2) / 2.0).max(0.0).sqrt();
                assert!((amplitude - 1.0).abs() < 0.015, "{hz} Hz amplitude={amplitude}");
                assert!(residual < 0.015, "{hz} Hz residual={residual}");
            } else { assert!(rms(tail) < 0.002, "alias RMS={}", rms(tail)); }
        }
    }

    #[test]
    fn limiter_is_linear_for_normal_audio_and_smooth_at_overload() {
        for n in -850..=850 {
            let x = n as f32 / 1000.0;
            assert_eq!(audio_soft_limit(x), x);
        }
        let mut previous = 0.0;
        for n in 0..10_000 {
            let x = n as f32 / 1000.0;
            let y = audio_soft_limit(x);
            assert!(y >= previous && y < 1.0);
            assert!((audio_soft_limit(-x) + y).abs() < 1e-6);
            assert!(y - previous <= 0.00101);
            previous = y;
        }
    }

    #[test]
    fn fm_preserves_quiet_audio_without_zero_crossing_gating() {
        let mut demod = FmDemod::new();
        demod.set_stereo_enabled(false); demod.set_rds_enabled(false);
        let (mut phase, mut output) = (0.0_f64, Vec::new());
        for n in 0..744_188 {
            phase += TAU * 300.0 * (TAU * 1000.0 * n as f64 / 1_488_375.0).sin() / 1_488_375.0;
            if let Some(pair) = demod.push_complex(phase.cos() as f32, phase.sin() as f32) {
                assert_eq!(pair[0], pair[1]); output.push(pair[0] as f64);
            }
        }
        let tail = &output[4410..];
        let fundamental = tone_amplitude(tail, 1000.0);
        assert!(fundamental > 60.0, "quiet tone amplitude={fundamental}");
        assert!(tone_amplitude(tail, 3000.0) / fundamental < 0.02);
    }

    #[test]
    fn fm_decodes_rds_without_emitting_analog_audio() {
        let mut chips = Vec::new();
        let mut sign = 1.0;
        for group in 0..16 {
            let segment = group % 4;
            let pair = &b"ROSE LAB"[2 * segment..2 * segment + 2];
            let words = [0x524f, segment as u16, 0, u16::from_be_bytes([pair[0], pair[1]])];
            for (word, offset) in words.into_iter().zip([RDS_OFFSET_A, RDS_OFFSET_B, RDS_OFFSET_C, RDS_OFFSET_D]) {
                let payload = u32::from(word) << 10;
                let block = payload | u32::from(rds_syndrome(payload) ^ offset);
                for shift in (0..26).rev() {
                    if block & (1 << shift) != 0 { sign = -sign; }
                    chips.extend([sign, -sign]);
                }
            }
        }

        let mut demod = BroadcastDemod::new(false);
        demod.set_audio_enabled(false);
        let rate = f64::from(SDR_SAMPLE_RATE_HZ);
        let samples_per_chip = rate / (2.0 * f64::from(RDS_BAUD_RATE_BPS));
        let mut phase = 0.0;
        let mut station = None;
        for n in 0..(chips.len() as f64 * samples_per_chip) as usize {
            let pilot = TAU * 19_000.0 * n as f64 / rate;
            let chip = chips[(n as f64 / samples_per_chip) as usize];
            let mpx = 0.09 * pilot.sin() + 0.045 * chip * (3.0 * pilot + 0.4).cos();
            phase += TAU * 75_000.0 * mpx / rate;
            assert!(demod.push_complex(phase.cos() as f32, phase.sin() as f32).is_none());
            if let Some(name) = demod.take_rds_program_service() { station = Some(name); }
        }
        assert_eq!(station.as_deref(), Some("ROSE LAB"));
    }

    #[test]
    fn fm_gain_meter_detects_a_fade_in_raw_iq() {
        let mut demod = BroadcastDemod::new(false);
        demod.set_stereo_enabled(false);
        demod.set_rds_enabled(false);
        let mut seed = 123u32;
        let mut noise = || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            (seed as f64 / u32::MAX as f64 - 0.5) * 0.4
        };
        let mut phase = 0.0f64;
        for (carrier, fading) in [(0.6, false), (0.015, true), (0.6, false)] {
            for n in 0..300_000 {
                phase += TAU * 40_000.0 / 1_488_375.0 * (TAU * 1_000.0 * n as f64 / 1_488_375.0).sin();
                demod.push_complex((carrier * phase.cos() + noise()) as f32,
                    (carrier * phase.sin() + noise()) as f32);
            }
            let measured = demod.fm_noise_power().unwrap();
            assert_eq!(measured >= 0.0025, fading, "FM noise power {measured}");
        }
    }

    #[test]
    fn analog_fade_reduces_treble_and_restores_full_audio() {
        let rate = 62_015.625;
        let mut blend = StereoNoiseBlend::new(rate * 4.0, rate);
        assert_eq!(blend.tame_fade_hiss([0.3, -0.2]), [0.3, -0.2]);
        for (noise_amp, fading) in [(0.4, true), (0.0, false)] {
            let mut energy = [0.0f64; 2];
            for n in 0..(rate as usize * 2) {
                for k in 0..4 {
                    let phase = TAU * 80_000.0 * (4*n+k) as f64 / (4.0 * f64::from(rate));
                    blend.observe(noise_amp * phase.sin() as f32);
                }
                let tones = [1_000.0, 12_000.0].map(|hz|
                    (TAU * hz * n as f64 / f64::from(rate)).sin() as f32);
                let output = blend.tame_fade_hiss(tones);
                if n >= rate as usize {
                    for i in 0..2 { energy[i] += f64::from(output[i]).powi(2); }
                }
            }
            let [voice, treble] = energy.map(|e| (2.0 * e / f64::from(rate)).sqrt());
            assert!(voice > 0.90);
            if fading { assert!(treble < 0.20); } else { assert!(treble > 0.99); }
        }
    }

    #[test]
    fn stereo_blend_rejects_noise_and_recovers_without_chattering() {
        let mut blend = StereoNoiseBlend::new(248_062.5, 62_015.625);
        let mut gain = 0.0;
        for n in 0..248_063 {
            let t = n as f64 / 248_062.5;
            let music = 0.45 * (TAU * 15_000.0 * t).sin();
            let mpx = music + music * (TAU * 38_000.0 * t).sin() + 0.1 * (TAU * 19_000.0 * t).sin();
            blend.observe(mpx as f32);
            if n % 4 == 0 { gain = blend.push(1.0); }
        }
        assert!(gain > 0.95, "clean pilot gain={gain}");
        for n in 0..124_032 {
            blend.observe((0.3 * (TAU * 80_000.0 * n as f64 / 248_062.5).sin()) as f32);
            if n % 4 == 0 {
                let next = blend.push(1.0);
                assert!((next - gain).abs() < 0.001);
                gain = next;
            }
        }
        assert!(gain < 0.01, "noisy stereo gain={gain}");
        for n in 0..248_063 { blend.observe(0.0); if n % 4 == 0 { gain = blend.push(1.0); } }
        assert!(gain > 0.95);
    }

    #[test]
    fn audio_filters_reject_pilot_and_out_of_band_hiss() {
        for (rate, taps, cutoff, stop) in [(248_062.5, AUDIO_TAPS, 15_000.0, 19_000.0), (49_612.5, 127, 3000.0, 5000.0)] {
            let kernel = lowpass_kernel(taps, cutoff / rate);
            let response = |hz: f64| {
                let (mut i, mut q) = (0.0, 0.0);
                for (n, tap) in kernel.iter().enumerate() {
                    let phase = TAU * hz * n as f64 / rate as f64;
                    i += *tap as f64 * phase.cos(); q += *tap as f64 * phase.sin();
                }
                i.hypot(q)
            };
            assert!(response(1000.0) > 0.99);
            assert!(response(stop) < 0.005, "{stop} Hz response={}", response(stop));
        }
    }

    #[test]
    fn noaa_removes_tuning_offset_from_listening_but_not_decoder_feed() {
        let mut demod = WeatherDemod::new();
        let (mut phase, mut output, mut decoder) = (0.0_f64, Vec::new(), Vec::new());
        for n in 0..744_188 {
            let deviation = 1000.0 + 2500.0 * (TAU * 1000.0 * n as f64 / 1_488_375.0).sin();
            phase += TAU * deviation / 1_488_375.0;
            if let Some(pair) = demod.push(phase.cos() as f32, phase.sin() as f32) {
                assert_eq!(pair[0], pair[1]); output.push(pair[0] as f64);
                decoder.push(demod.decoder_sample as f64);
            }
        }
        let tail = &output[8820..];
        let mean = tail.iter().sum::<f64>() / tail.len() as f64;
        assert!(mean.abs() < 30.0, "DC={mean}");
        assert!(tone_amplitude(tail, 1000.0) > 8000.0);
        assert!(decoder[8820..].iter().sum::<f64>() / decoder[8820..].len() as f64 > 15_000.0);
    }

    #[test]
    fn noaa_decoder_preserves_both_same_fsk_tones() {
        for hz in [1562.5, 6250.0 / 3.0] {
            let mut demod = WeatherDemod::new();
            let (mut phase, mut output) = (0.0_f64, Vec::new());
            for n in 0..446_513 {
                phase += TAU * 2500.0 * (TAU * hz * n as f64 / 1_488_375.0).sin() / 1_488_375.0;
                if demod.push(phase.cos() as f32, phase.sin() as f32).is_some() {
                    output.push(demod.decoder_sample as f64);
                }
            }
            let amplitude = tone_amplitude(&output[4410..], hz);
            assert!(amplitude > 4000.0, "SAME {hz} Hz amplitude={amplitude}");
        }
    }
}
