// Appended to app.rs to reuse the upstream artwork cache and play log.
fn broadcast_image_extension(data: &[u8]) -> Option<&'static str> {
    match image::guess_format(data).ok()? {
        image::ImageFormat::Jpeg => Some("jpg"),
        image::ImageFormat::Png => Some("png"),
        image::ImageFormat::Gif => Some("gif"),
        _ => None,
    }
}

fn restore_cover_path(
    cache: &crate::art_cache::ArtCache,
    hash: u64,
    path: std::path::PathBuf,
) -> Option<std::path::PathBuf> {
    if path.extension().and_then(|ext| ext.to_str()).is_some_and(|ext| {
        ["jpg", "jpeg", "png", "gif"].iter().any(|supported| ext.eq_ignore_ascii_case(supported))
    }) {
        return Some(path);
    }
    // Older cache entries kept the broadcaster's filename suffix, including .bin.
    if path.parent()? != cache.dir() { return None; }
    let bytes = std::fs::read(&path).ok()?;
    let ext = broadcast_image_extension(&bytes)?;
    cache.store_image(hash, &bytes, &path.with_extension(ext))
}

impl Nrsc5App {
    fn apply_cover_lot(&mut self, program: usize, lot: &str) {
        let Some(filename) = self.lot_files.get(lot) else { return };
        let path = self.aas_dir.join(filename);
        let Ok(bytes) = std::fs::read(&path) else { return };
        self.app_state.now_playing_image_mode = NowPlayingImageMode::CoverArt;
        self.app_state.push_payload_log(format!("XHDR cover art -> HD{} (LOT {lot})", program + 1));
        self.record_album_art(program as u32, &path, &bytes);
    }

    fn set_cover_lot(&mut self, program: usize, lot: String) {
        let Some(reference) = self.cover_lots.get_mut(program) else { return };
        let next = (!lot.is_empty()).then_some(lot.as_str());
        if reference.as_deref() == next { return; }
        *reference = next.map(str::to_owned);
        self.app_state.programs[program].cover_art_path = None;
        if let Some(lot) = next {
            self.apply_cover_lot(program, lot);
        }
    }

    fn receive_cover_lot(&mut self, lot: String, filename: String) {
        self.lot_files.insert(lot.clone(), filename);
        for program in 0..self.cover_lots.len() {
            if self.cover_lots[program].as_deref() == Some(lot.as_str()) {
                self.apply_cover_lot(program, &lot);
            }
        }
    }
}

#[cfg(test)]
mod artwork_tests {
    use super::*;
    use crate::ffi::nrsc5_sys::{NRSC5_MIME_JPEG, NRSC5_MIME_PRIMARY_IMAGE};

    #[test]
    fn cover_references_resolve_in_either_order_on_the_referenced_program() {
        let mut app = Nrsc5App::new(&egui::Context::default());
        let scratch = std::env::temp_dir().join(format!("rose-test-covers-{}", std::process::id()));
        std::fs::create_dir_all(&scratch).unwrap();
        app.aas_dir = scratch.clone();
        app.art_cache = None;
        app.art_history.clear();
        app.art_blocklist.clear();

        let mut jpeg = std::io::Cursor::new(Vec::new());
        image::DynamicImage::new_rgb8(1, 1).write_to(&mut jpeg, image::ImageFormat::Jpeg).unwrap();
        let reference = |program, lot: &str| NrscEvent::Xhdr {
            program, mime: NRSC5_MIME_PRIMARY_IMAGE, param: u32::from(lot.is_empty()), lot: lot.into(),
        };
        let payload = |lot: &str| NrscEvent::LotFile {
            program: 0, lot: lot.into(), name: "cover.bin".into(), data: jpeg.get_ref().clone(),
            mime: NRSC5_MIME_JPEG, lot_component_mime: None,
        };
        app.handle_nrsc5_event(reference(2, "17"));
        app.handle_nrsc5_event(reference(2, "18"));
        app.handle_nrsc5_event(payload("17"));
        assert!(app.app_state.programs[2].cover_art_path.is_none());

        app.handle_nrsc5_event(payload("18"));
        let cover = app.app_state.programs[2].cover_art_path.clone().unwrap();
        assert!(cover.ends_with("18_cover.jpg"));
        assert_eq!(std::fs::read(&cover).unwrap(), *jpeg.get_ref());
        assert!(app.app_state.programs[0].cover_art_path.is_none());

        app.handle_nrsc5_event(reference(1, "18"));
        assert_eq!(app.app_state.programs[1].cover_art_path.as_deref(), Some(cover.as_str()));
        app.handle_nrsc5_event(reference(2, ""));
        assert!(app.app_state.programs[2].cover_art_path.is_none());
        assert!(app.app_state.programs[1].cover_art_path.is_some());

        std::fs::remove_file(scratch.join("17_cover.jpg")).unwrap();
        std::fs::remove_file(scratch.join("18_cover.jpg")).unwrap();
        std::fs::remove_dir(scratch).unwrap();
    }
}
