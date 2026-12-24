# Photo and video settings

Size and quality are chosen each time you click **Downsize**. The app never enlarges a file, and leaves it unchanged unless the new one is at least 20% smaller. It also leaves a photo or video unchanged if it notices damage in it, or if it can't carry over everything that it should keep. A 3D or 360° video is never changed if the file says that it is one.

| | Photos | Videos |
|---|---|---|
| Files | JPEG and HEIC | MP4, MOV, M4V, and 3GP, over 1 MB |
| Size | 1, **2**, or 4 megapixels | Same size, **1080p**, or 720p |
| Quality | 60, 70, **80**, or 90% | Best quality, **balanced**, or smaller file |
| Result | JPEG | The same name and kind of file |
| Kept | Date, place, camera, and other metadata | Date, place, camera, and everything else that was recorded with the picture and sound, such as where a drone or a GoPro went, or an iPhone's notes about each moment |
| Not kept | HDR, anything that a phone hides after the picture, such as the video of a motion photo or a sound recording, and the depth information in a portrait photo, which lets you change the blur later | See the details below |

**Bold** is the default. Other files, such as PNG pictures and AVI videos, are not changed.

For example, a 5-second 4K HDR video from an iPhone 17 Pro Max went from 23.5 MB to 6.3 MB at the same size and balanced quality, and to 3.2 MB at 1080p.

## Video encoding details

| Setting | What the app uses |
|---|---|
| Video format | H.265 stays H.265, with its HDR. Everything else is H.264. |
| Encoder | x265 or x264, at the medium preset |
| Frame rate and colors | Same as the original |
| Sound | AAC, 128 kbps in stereo or 80 kbps in mono. Copied if it's AAC at about that rate or lower already. If a video has several sound tracks, each one in a common format is converted on its own. |
| Other tracks | Copied exactly: an iPhone's spatial sound and its notes about each moment, a camera's record of its place and movement, timecode, subtitles, and any track or kind of sound that the app doesn't recognize |
| Not kept | Dolby Vision's extra data (the video stays HDR), and data that isn't listed anywhere in the file, such as what an iPhone saves while recording in case it is interrupted |

The quality number (CRF) depends on the size of the new video, because each pixel of a larger one matters less. Lower means better quality and a larger file.

| New video | Best quality | Balanced | Smaller file |
|---|---|---|---|
| H.265, 4K | 26 | 29 | 32 |
| H.265, 1080p | 24 | 27 | 30 |
| H.265, 720p | 23 | 26 | 29 |
| H.265, below 720p | 22 | 25 | 28 |
| H.264, 4K | 25 | 28 | 31 |
| H.264, 1080p | 22 | 25 | 28 |
| H.264, 720p | 21 | 24 | 27 |
| H.264, below 720p | 20 | 23 | 26 |
