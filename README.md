# 4Thumb — Quadrant Thumbnail Previewer

A Windows desktop application built with Python and PySide6 that generates 2×2 contact-sheet thumbnails for `.mp4` and `.mkv` videos, lets you preview and fine-tune the sampled frames before writing anything to disk, and embeds the approved cover art directly into the video container.

## Features

* **1280×720 Quadrant Thumbnails:** Extracts four frames at configurable video duration percentages (defaulting to `20%`, `40%`, `60%`, and `80%`), scales and letterboxes each to `640×360`, and stitches them into a single `1280×720` JPEG using FFmpeg's `xstack` filter.
* **Original vs. Updated Switcher:** Toggle between the generated 2×2 preview and the file's existing thumbnail—automatically reading embedded cover tags or falling back to the Windows Explorer shell thumbnail (`IShellItemImageFactory`).
* **Per-Quadrant Timestamp Nudging:** Adjust any individual quadrant from `1%` to `99%` and regenerate the preview on the fly if a default timestamp lands on a black frame or transition.
* **Non-Destructive Metadata Embedding:**
  * **MP4:** Writes `covr` atoms directly via `mutagen` without re-encoding video or audio streams.
  * **MKV:** Attaches or replaces `cover.jpg` via `mkvpropedit`.
* **Selective Batch Processing:** Drag and drop individual files or entire folders recursively, mark specific files with queue checkboxes (or **Check All**), and batch-apply thumbnails with an optional overwrite toggle for files that already have covers.

## Requirements

* **Windows 10 / 11** (Windows Shell thumbnail fallback uses Win32 COM APIs; core previewing and embedding also work cross-platform)
* **Python 3.10+**
* **FFmpeg & FFprobe** available in your system `PATH`
* **MKVToolNix** (`mkvpropedit`) in `PATH` *(optional — required only for `.mkv` files)*

## Installation & Usage

1. **Clone the repository:**
   ```bash
   git clone [https://github.com/](https://github.com/)<your-username>/4thumb-gui.git
   cd 4thumb-gui
