use std::time::{Duration, Instant};

// Normalize the decoder's queue depth across USB MTUs and TCP read sizes.
// Multiples of four preserve both complex samples and libnrsc5 decimator groups.
pub const IQ_BLOCK_BYTES: usize = 8192;
pub const HD_QUEUE_BLOCKS: usize = 128; // About 350 ms at 1.488375 MS/s.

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
}
