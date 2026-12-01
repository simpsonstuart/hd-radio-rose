// Hardware capture rates differ from the decoder's exact 1,488,375 sps.
// HackRF: https://hackrf.readthedocs.io/en/stable/sampling_rate.html
const REMOTE_ANALOG_FM_RATE: f64 = 300_000.0;

fn capture_rate_plan(driver: &str, target: f64, remote_rate_limit: Option<f64>) -> (f64, Option<(f64, f64)>) {
    let capture = match driver {
        "hackrf" => target.max(8_000_000.0),
        "sdrplay" => target.max(2_000_000.0),
        "rtlsdr" => remote_rate_limit.map_or(target, |limit| target.min(limit)),
        _ => target,
    };
    (capture, (capture != target).then_some((capture, target)))
}

#[cfg(test)]
mod rose_capture_tests {
    use super::*;

    #[test]
    fn device_rates_preserve_decoder_clock() {
        assert_eq!(capture_rate_plan("hackrf", 1_488_375.0, None),
                   (8_000_000.0, Some((8_000_000.0, 1_488_375.0))));
        assert_eq!(capture_rate_plan("rtlsdr", 1_488_375.0, None), (1_488_375.0, None));
        assert_eq!(capture_rate_plan("rtlsdr", 1_488_375.0, Some(960_000.0)),
                   (960_000.0, Some((960_000.0, 1_488_375.0))));
        assert_eq!(capture_rate_plan("rtlsdr", 1_488_375.0, Some(REMOTE_ANALOG_FM_RATE)),
                   (300_000.0, Some((300_000.0, 1_488_375.0))));
        assert_eq!(capture_rate_plan("sdrplay", 1_488_375.0, None),
                   (2_000_000.0, Some((2_000_000.0, 1_488_375.0))));
    }

    #[test]
    fn hackrf_resampling_preserves_rate_and_dc_across_partial_reads() {
        let mut resampler = IqResampler::new(8_000_000.0, 1_488_375.0).unwrap();
        let input = vec![Complex::new(0.25_f32, -0.25_f32); 800_000];
        let mut output = Vec::new();
        for chunk in input.chunks(12345) { resampler.feed(chunk, &mut output); }
        // 0.1 s of input yields about 148,838 output pairs; allow one
        // buffered input chunk and filter startup delay.
        let frames = output.len() / 2;
        assert!((146_000..150_000).contains(&frames), "{frames} frames");
        for pair in output[4096..].chunks_exact(2) {
            assert!((pair[0] as i16 - 159).abs() <= 2);
            assert!((pair[1] as i16 - 96).abs() <= 2);
        }
    }

    #[test]
    fn lower_capture_rate_preserves_both_fm_hd_sidebands() {
        let decoder_rate = 1_488_375.0;
        let (_, plan) = capture_rate_plan("rtlsdr", decoder_rate, Some(960_000.0));
        let (capture_rate, output_rate) = plan.unwrap();
        let mut resampler = IqResampler::new(capture_rate, output_rate).unwrap();
        let phase_step = std::f64::consts::TAU * 200_000.0;
        let input: Vec<_> = (0..49_152).map(|n| {
            let phase = (phase_step * n as f64 / capture_rate) as f32;
            Complex::from_polar(0.25, phase) + Complex::from_polar(0.18, -phase)
        }).collect();
        let mut output = Vec::new();
        for chunk in input.chunks(1377) {
            resampler.feed(chunk, &mut output);
        }
        let frames = output.len() / 2;
        let expected = input.len() as f64 * output_rate / capture_rate;
        assert!((frames as f64 - expected).abs() < 256.0, "{frames} frames");

        let settled = &output[4096..];
        for (sign, amplitude) in [(-1.0, 0.18), (1.0, 0.25)] {
            let tone = settled.chunks_exact(2).enumerate().map(|(n, iq)| {
                let sample = Complex::new(f64::from(iq[0]), f64::from(iq[1])) / 127.5
                    - Complex::new(1.0, 1.0);
                sample * Complex::from_polar(1.0, -sign * phase_step * n as f64 / output_rate)
            }).sum::<Complex<f64>>() / (settled.len() / 2) as f64;
            assert!((tone.norm() - amplitude).abs() < 0.02, "sideband {sign}: {tone}");
        }
    }
}
