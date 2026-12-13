use image::imageops::FilterType;
use std::path::{Path, PathBuf};

pub fn thumbnail_cache_dir() -> Option<PathBuf> {
    let dirs = directories::ProjectDirs::from("", "", "agyfiles")?;
    Some(dirs.cache_dir().join("thumbnails"))
}

pub fn generate_image_thumbnail(src: &Path, size: u32) -> Option<PathBuf> {
    let cache = thumbnail_cache_dir()?;
    let _ = std::fs::create_dir_all(&cache);
    let name = format!(
        "{:x}.png",
        src.to_string_lossy().bytes().fold(0xcbf29ce484222325u64, |h, b| {
            (h ^ b as u64).wrapping_mul(0x100000001b3)
        })
    );
    let dst = cache.join(name);
    if dst.exists() {
        return Some(dst);
    }
    let img = image::open(src).ok()?;
    let thumb = img.resize(size, size, FilterType::Triangle);
    thumb.save(&dst).ok()?;
    Some(dst)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_thumbnail_cache_dir_some() {
        assert!(thumbnail_cache_dir().is_some());
    }
}
