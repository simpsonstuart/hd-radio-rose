// Direct PCM transport: one local encoder, bounded queue, 20 ms audio clock.
mod weather_speech;
static LISTENING_MODE: AtomicU32 = AtomicU32::new(0);
static PCM_UNDERRUNS: AtomicU64 = AtomicU64::new(0);
static PCM_QUEUE_TRIMS: AtomicU64 = AtomicU64::new(0);
const SPEECH_BIT: u32 = 1 << 31;
const NETWORK_BIT: u32 = 1 << 30;
const STATION_MASK: u32 = !(SPEECH_BIT | NETWORK_BIT);

pub fn set_listening_station(key: u32, weather_speech: bool, network_buffered: bool) {
    let speech = if key != 0 && weather_speech { SPEECH_BIT } else { 0 };
    let network = if network_buffered { NETWORK_BIT } else { 0 };
    LISTENING_MODE.store(key | speech | network, Ordering::Relaxed);
}

pub fn playback_counters() -> (u64, u64) {
    (PCM_UNDERRUNS.load(Ordering::Relaxed), PCM_QUEUE_TRIMS.load(Ordering::Relaxed))
}

fn playback_queue_limit() -> usize {
    if LISTENING_MODE.load(Ordering::Relaxed) & NETWORK_BIT != 0 {
        CHUNK_SAMPLES * 20 // 400 ms
    } else {
        MAX_QUEUE_LEN
    }
}

struct ListeningFilters {
    station: u32,
    speech: Option<weather_speech::WeatherSpeech>,
}

impl ListeningFilters {
    fn process(&mut self, mode: u32, bytes: &mut [u8]) {
        let station = mode & STATION_MASK;
        if station != self.station {
            self.speech = None;
            self.station = station;
        }
        if mode & SPEECH_BIT != 0 {
            self.speech.get_or_insert_with(weather_speech::WeatherSpeech::new).process(bytes);
        } else {
            self.speech = None;
        }
    }
}

const CHUNK_SAMPLES: usize = 882 * 2;
const RESERVE_CHUNKS: usize = 4;
const NETWORK_RESERVE_CHUNKS: usize = 8;

#[derive(Default)]
struct PlaybackBuffer {
    playing: bool,
    waiting_ticks: usize,
}

impl PlaybackBuffer {
    fn render(&mut self, queue: &mut VecDeque<i16>, reserve_chunks: usize) -> [u8; CHUNK_SAMPLES * 2] {
        let mut bytes = [0; CHUNK_SAMPLES * 2];
        if queue.is_empty() {
            *self = Self::default();
            return bytes;
        }
        if !self.playing && queue.len() < CHUNK_SAMPLES * reserve_chunks
            && self.waiting_ticks < reserve_chunks
        {
            // Limit the wait even when the final burst is shorter than the reserve.
            self.waiting_ticks += 1;
            return bytes;
        }
        let count = queue.len().min(CHUNK_SAMPLES);
        for (sample, dest) in queue.drain(..count).zip(bytes.chunks_exact_mut(2)) {
            dest.copy_from_slice(&sample.to_le_bytes());
        }
        // A full final chunk is still continuous if the producer refills
        // the queue before the next tick.
        self.playing = count == CHUNK_SAMPLES;
        self.waiting_ticks = 0;
        bytes
    }
}

#[cfg(test)]
mod playback_buffer_tests {
    use super::*;

    #[test]
    fn bursty_input_plays_in_order_and_rearms_after_starvation() {
        let mut buffer = PlaybackBuffer::default();
        let mut queue = VecDeque::new();
        for _ in 0..2 {
            let input: Vec<i16> = (1..=(CHUNK_SAMPLES * RESERVE_CHUNKS) as i16).collect();
            queue.extend(&input[..CHUNK_SAMPLES]);
            assert!(buffer.render(&mut queue, RESERVE_CHUNKS).iter().all(|&v| v == 0));
            queue.extend(&input[CHUNK_SAMPLES..]);
            for expected in input.chunks(CHUNK_SAMPLES) {
                let bytes = buffer.render(&mut queue, RESERVE_CHUNKS);
                let decoded = bytes.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]]));
                assert!(decoded.eq(expected.iter().copied()));
            }
            assert!(buffer.render(&mut queue, RESERVE_CHUNKS).iter().all(|&v| v == 0));
        }
    }

    #[test]
    fn short_tail_plays_once_then_pads_with_silence() {
        let mut buffer = PlaybackBuffer::default();
        let mut queue = VecDeque::from([100, -100]);
        for _ in 0..RESERVE_CHUNKS {
            assert!(buffer.render(&mut queue, RESERVE_CHUNKS).iter().all(|&v| v == 0));
        }
        let bytes = buffer.render(&mut queue, RESERVE_CHUNKS);
        assert_eq!(bytes[..4], [100, 0, 156, 255]);
        assert!(bytes[4..].iter().all(|&v| v == 0));
        assert!(queue.is_empty());
    }

    #[test]
    fn remote_reserve_covers_a_burst_and_continues_after_an_exact_drain() {
        let mut buffer = PlaybackBuffer::default();
        let mut queue = VecDeque::new();
        for _ in 1..NETWORK_RESERVE_CHUNKS {
            queue.extend(std::iter::repeat_n(42, CHUNK_SAMPLES));
            assert_eq!(buffer.render(&mut queue, NETWORK_RESERVE_CHUNKS), [0; CHUNK_SAMPLES * 2]);
        }
        queue.extend(std::iter::repeat_n(42, CHUNK_SAMPLES));
        for _ in 0..NETWORK_RESERVE_CHUNKS {
            let bytes = buffer.render(&mut queue, NETWORK_RESERVE_CHUNKS);
            assert!(bytes.chunks_exact(2).all(|pair| pair == [42, 0]));
        }
        assert!(queue.is_empty());
        queue.extend(std::iter::repeat_n(43, CHUNK_SAMPLES));
        let bytes = buffer.render(&mut queue, NETWORK_RESERVE_CHUNKS);
        assert!(bytes.chunks_exact(2).all(|pair| pair == [43, 0]));
    }

    #[test]
    fn steady_tone_passes_through_and_weather_speech_resets_on_retune() {
        let mut filters = ListeningFilters { station: 0, speech: None };
        let mut tone = Vec::new();
        for i in 0..44100*4 {
            let x = (8000.0 * (i as f32 * std::f32::consts::TAU * 1712.0 / 44100.0).sin()) as i16;
            tone.extend_from_slice(&x.to_le_bytes().repeat(2));
        }
        let original = tone.clone();
        for block in tone.chunks_exact_mut(3528) { filters.process(1, block); }
        assert_eq!(tone, original);
        assert!(filters.speech.is_none());
        filters.process(1 | SPEECH_BIT, &mut tone[..3528]);
        assert!(filters.speech.is_some());
        let mut silence = [0; 3528];
        filters.process(2 | SPEECH_BIT, &mut silence);
        assert_eq!(silence, [0; 3528], "new station must not replay the previous frame");
        let mut bypass = [42; 3528];
        filters.process(2, &mut bypass);
        assert!(filters.speech.is_none());
        assert_eq!(bypass, [42; 3528]);
    }
}

fn open_stream(
    queue: Arc<Mutex<VecDeque<i16>>>,
    volume: Arc<AtomicU32>,
    muted: Arc<AtomicBool>,
) -> (Option<()>, Option<String>) {
    use std::io::Write;
    use std::net::TcpListener;
    use std::time::{Duration, Instant};
    let listener = match TcpListener::bind(crate::runtime::address("ROSE_PCM_PORT", 8092)) {
        Ok(listener) => listener,
        Err(error) => return (None, Some(format!("PCM socket: {error}"))),
    };
    std::thread::spawn(move || {
        for client in listener.incoming() {
            let Ok(mut client) = client else { continue };
            let _ = client.set_write_timeout(Some(Duration::from_secs(2)));
            let _ = client.set_nodelay(true);
            if let Ok(mut q) = queue.lock() { q.clear(); }
            let mut deadline = Instant::now();
            let mut playback = PlaybackBuffer::default();
            let mut listening_mode = 0;
            let mut filters = ListeningFilters {
                station: 0, speech: None,
            };
            loop {
                let scale = if muted.load(Ordering::Relaxed) { 0.0 }
                    else { f32::from_bits(volume.load(Ordering::Relaxed)) };
                let mode = LISTENING_MODE.load(Ordering::Relaxed);
                if mode & !SPEECH_BIT != listening_mode {
                    listening_mode = mode & !SPEECH_BIT;
                    playback = PlaybackBuffer::default();
                }
                let reserve = if mode & NETWORK_BIT != 0 { NETWORK_RESERVE_CHUNKS } else { RESERVE_CHUNKS };
                let mut bytes = match queue.lock() {
                    Ok(mut q) => {
                        if mode & STATION_MASK != 0 && playback.playing && q.len() < CHUNK_SAMPLES {
                            PCM_UNDERRUNS.fetch_add(1, Ordering::Relaxed);
                        }
                        playback.render(&mut q, reserve)
                    }
                    Err(_) => [0; CHUNK_SAMPLES * 2],
                };
                filters.process(mode, &mut bytes);
                // Receiver gain/mute apply after speech cleanup, including delayed speech.
                if scale != 1.0 {
                    for pair in bytes.chunks_exact_mut(2) {
                        let value = i16::from_le_bytes([pair[0], pair[1]]);
                        pair.copy_from_slice(&((value as f32 * scale) as i16).to_le_bytes());
                    }
                }
                if client.write_all(&bytes).is_err() { break; }
                deadline += Duration::from_millis(20);
                let now = Instant::now();
                if deadline > now { std::thread::sleep(deadline - now); }
                else if now.duration_since(deadline) > Duration::from_millis(100) { deadline = now; }
            }
        }
    });
    (Some(()), None)
}
