# Videos: making them smaller

## Status

Agreed with the owner on 2026-12-22. All steps are built, and the check with the test account passed the same day (`tests/live/test_live_videos.py`): four emails cleaned and compared, two undone. Not done yet: the owner's look at the two left in Gmail, looking at the quality numbers not measured yet, and HDR10 samples.

Checked without Google on public samples from Canon, Sony, Nokia and iPhone, and one iPhone 17 Pro Max clip:

- Apple's software reads the same date, place, camera and upright size from the new files. ExifTool found nothing missing but technical entries.
- Average colors, drawn by Apple's software, were the same within 1 of 255 on seven videos, two of them HDR.
- Old sound in AMR can't be copied into the new file, so it becomes AAC.

This is step 9 of the [stage 5 spec](spec.md). Everything there about downloading, saving, undoing, the note in the email and the 20% rule applies to videos too. This says only what is different.

## The settings

The Downsize dialog shows photo settings, video settings or both, depending on what the emails hold:

> **Videos**
> Size: Same size · **1080p** · 720p   Quality: Best quality · **Balanced** · Smaller file

- They are kept with each email beside the photo settings, and remembered in the same way.
- 1080p and 720p are the length of the short side, so an upright video works the same. Nothing is enlarged.
- What the app chooses by itself (format, encoder, quality numbers, sound) is in the [README](../../../README.md#making-photos-and-videos-smaller), agreed after looking at samples and measuring eight clips.

## Which videos

| Video | What happens |
|---|---|
| MP4, MOV, M4V and 3GP, over 1 MB: what phones and most cameras make | Made smaller. The name and the kind of file stay the same. |
| AVI, WMV, MPEG and others, mostly from old cameras | Left alone at first. The report counts them, as it does PNGs. |
| HDR as iPhones record it (HLG) | Stays HDR |
| Other HDR (HDR10, HDR10+) | Left alone until we have tested samples |
| More than one picture track, subtitles, copy protection, or damage | Left alone |

As with photos, a video is left as it is unless the new one is at least 20% smaller. That will happen: one well compressed 1080p sample came out larger at the same size and balanced quality.

**What is lost,** besides some detail: Dolby Vision's extra data (the video stays HDR), a second sound track such as an iPhone's spatial sound, and an iPhone's notes about each moment, such as where faces are.

## How a video is made smaller

1. ffmpeg makes the new video, reading and writing files in the account's private folder.
2. The original's information (date, place, camera) is copied byte for byte into it, because ffmpeg rewrites it in a way Apple's software doesn't read. This includes the lens details, which are kept with the picture track. If any of it can't be placed, the video is left alone.
3. The new file is checked: it plays through without errors, is as long as the original, has as many pictures, is the same way up, and has the same information. If not, the video is left alone.

**The finished video is kept on the disk until its email is done.** A photo is made again whenever its copy has to be compared, but a video takes too long for that.

**A video from an email is untrusted.** ffmpeg is told which format to expect, and may open only that one file, so a file made to look like a video can't have it read others or reach the network.

## Time

Measured with four processor threads on a fast Mac (M5 Pro), balanced quality:

| Video | Took |
|---|---|
| 23 seconds, 1080p, H.264, same size | 9 seconds |
| The same, to 720p | 5 seconds |
| 5 seconds, 4K HDR, H.265, to 1080p | 5 seconds |
| The same, same size | 19 seconds |

An old laptop may take several times as long, so a minute or two for a typical video. Not measured.

- ffmpeg uses half the processor's threads, at low priority, so the computer stays usable.
- The progress says "Making a video smaller", because one email can now take minutes. Stop ends ffmpeg at once and leaves the email in the queue.
- A video that takes more than 30 minutes is left alone.
- Google's allowances are usually the tighter limit: at 250 MB up a day, about 25 videos of 10 MB.

## Estimates

The list knows only a video's file size, not how well it is compressed, so the space freed is a rougher guess than for photos. It starts from the measured samples, and always says "about". What each video really became is recorded, and the report compares the two, so the guess can be corrected. The daily limits are planned as if videos didn't shrink, so a wrong guess never goes over them.

## ffmpeg

The `imageio-ffmpeg` package moves from a development tool to a part of the app. It downloads ffmpeg when the app is installed, 19 to 38 MB, and has versions for Macs (Intel and Apple) and Windows (Intel and ARM). ffmpeg is a separate program under the GPL that the app runs. We don't hand it out ourselves.

## Tests

- **Without Google:** each row of the table above, both ways up, a video smaller than the size chosen, varying frame rate, no sound, large uncompressed sound, sound that is copied, a file that only claims to be a video, stopping halfway, and the app closing at each step.
- **Information:** what Apple's software reads from the new file equals what it reads from the original.
- **With the test account,** asked for first: about four emails with public sample videos, cleaned, compared and undone.
- **By eye:** the quality numbers not measured yet, H.264 at 4K and H.265 below 720p.

## Order of work

1. The module that makes a video smaller, with its checks.
2. The settings, estimates and records.
3. The runner: the kept video, progress and Stop.
4. The dialog and the rest of the interface.
5. The check with the test account.
