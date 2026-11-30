use std::time::{Duration, Instant};

// Normalize the decoder's queue depth across USB MTUs and TCP read sizes.
// Multiples of four preserve both complex samples and libnrsc5 decimator groups.
pub const IQ_BLOCK_BYTES: usize = 8192;
pub const DECODER_SAMPLE_RATE: u32 = 1_488_375;
pub const HD_QUEUE_BLOCKS: usize = 128; // About 350 ms at the decoder rate.

#[derive(Default)]
pub struct IqBlocks {
    partial: Vec<u8>,
}

impl IqBlocks {
    pub fn push(&mut self, mut input: &[u8], mut publish: impl FnMut(&[u8])) {
        if !self.partial.is_empty() {
            let take = (IQ_BLOCK_BYTES - self.partial.len()).min(input.len());
            self.partial.extend_from_slice(&input[..take]);
            if self.partial.len() < IQ_BLOCK_BYTES {
                return;
            }
            publish(&self.partial);
            self.partial.clear();
            input = &input[take..];
        }
        let mut blocks = input.chunks_exact(IQ_BLOCK_BYTES);
        for block in &mut blocks {
            publish(block);
        }
        self.partial.extend_from_slice(blocks.remainder());
    }
}

#[derive(Clone, Copy)]
pub struct InputLevel {
    measured_at: Instant,
    pub rms_dbfs: f64,
    pub rail_percent: f64,
}

impl InputLevel {
    pub fn measure(block: &[u8], measured_at: Instant) -> Self {
        let mut squared = 0;
        let mut rails = 0;
        for &byte in block {
            let centered = i32::from(byte) * 2 - 255;
            squared += centered * centered;
            rails += i32::from(byte == 0 || byte == 255);
        }
        let power = f64::from(squared) / (block.len() as f64 * 255.0 * 255.0);
        Self {
            measured_at,
            rms_dbfs: 10.0 * power.log10(),
            rail_percent: f64::from(rails) * 100.0 / block.len() as f64,
        }
    }

    pub fn fresh(self) -> bool {
        self.measured_at.elapsed() < Duration::from_secs(2)
    }

    pub fn age_ms(self) -> u64 {
        self.measured_at.elapsed().as_millis() as u64
    }
}

#[derive(Clone, Copy)]
pub struct IqTimingSnapshot {
    pub received_pairs: u64,
    pub delivered_pairs_per_second: Option<f64>,
    pub callback_gaps_over_100ms: u64,
    pub last_long_gap_ms: Option<u64>,
    pub last_long_gap_age_ms: Option<u64>,
}

#[derive(Default)]
pub struct IqTiming {
    previous_callback: Option<Instant>,
    received_bytes: u64,
    rate_window: Option<(Instant, u64)>,
    delivered_pairs_per_second: Option<f64>,
    callback_gaps_over_100ms: u64,
    last_long_gap: Option<(Instant, Duration)>,
}

impl IqTiming {
    pub fn observe(&mut self, len: usize, now: Instant) {
        if len == 0 {
            return;
        }
        if let Some(previous) = self.previous_callback.replace(now) {
            let gap = now.saturating_duration_since(previous);
            if gap > Duration::from_millis(100) {
                self.callback_gaps_over_100ms += 1;
                self.last_long_gap = Some((now, gap));
            }
        }
        self.received_bytes += len as u64;
        let (started, initial_bytes) = *self.rate_window.get_or_insert((now, self.received_bytes));
        let elapsed = now.saturating_duration_since(started);
        if elapsed >= Duration::from_secs(1) {
            self.delivered_pairs_per_second =
                Some((self.received_bytes - initial_bytes) as f64 / 2.0 / elapsed.as_secs_f64());
            self.rate_window = Some((now, self.received_bytes));
        }
    }

    pub fn snapshot(&self, now: Instant) -> IqTimingSnapshot {
        IqTimingSnapshot {
            received_pairs: self.received_bytes / 2,
            delivered_pairs_per_second: self.delivered_pairs_per_second,
            callback_gaps_over_100ms: self.callback_gaps_over_100ms,
            last_long_gap_ms: self.last_long_gap.map(|(_, gap)| gap.as_millis() as u64),
            last_long_gap_age_ms: self.last_long_gap
                .map(|(at, _)| now.saturating_duration_since(at).as_millis() as u64),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_odd_reads_reassemble_identically() {
        let input: Vec<_> = (0..IQ_BLOCK_BYTES * 4).map(|n| (n % 251) as u8).collect();
        let mut output = Vec::new();
        let mut blocks = IqBlocks::default();
        for chunk in input.chunks(2511) {
            blocks.push(chunk, |block| {
                assert_eq!(block.len(), IQ_BLOCK_BYTES);
                output.extend_from_slice(block);
            });
        }
        assert_eq!(output, input);
    }

    #[test]
    fn measures_cu8_full_scale_and_quiet_input() {
        let full = InputLevel::measure(&[0, 255], Instant::now());
        assert_eq!(full.rms_dbfs, 0.0);
        assert_eq!(full.rail_percent, 100.0);
        let quiet = InputLevel::measure(&[127, 128], Instant::now());
        assert!(quiet.rms_dbfs < -48.0);
        assert_eq!(quiet.rail_percent, 0.0);
    }

    #[test]
    fn measures_delivery_without_counting_the_first_callback_as_a_gap() {
        let start = Instant::now();
        let mut timing = IqTiming::default();
        for i in 0..=10 {
            timing.observe(2_000, start + Duration::from_millis(i * 100));
        }
        let steady = timing.snapshot(start + Duration::from_secs(1));
        assert_eq!(steady.received_pairs, 11_000);
        assert_eq!(steady.delivered_pairs_per_second, Some(10_000.0));
        assert_eq!(steady.callback_gaps_over_100ms, 0);
        timing.observe(0, start + Duration::from_millis(1_100));
        timing.observe(2_000, start + Duration::from_millis(1_125));
        let next = timing.snapshot(start + Duration::from_millis(1_140));
        assert_eq!(next.callback_gaps_over_100ms, 1);
        assert_eq!(next.last_long_gap_ms, Some(125));
        assert_eq!(next.last_long_gap_age_ms, Some(15));
    }
}
