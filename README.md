# PAARA.org Website

This repository contains the PAARA.org website which is hosted on Github Pages.

Club members are encouraged to help file Issues for the problems encountered on the website, but at the same time we are more than happy to receive Pull Requests with fixes or improvements.

This page acts mainly as a HowTo for other contributors.

## How to add a new meeting?

1. Modify the meeting skeleton to add: 
   * topic
   * presenter
   * details
   * Zoom meeting details
   * example at <https://github.com/PAARA-org/paara-org.github.io/blob/master/meetings/2025/202506.md?plain=1>

2. Upload an image (optional) and render it inline
3. Modify `_includes/meeting-short.md` to include the same details (this will be rendered on the first page)
   * example at <https://github.com/PAARA-org/paara-org.github.io/blob/41e09eb62eccab82d7b528a0111cd3cf2c46dceb/_includes/meeting-short.md?plain=1>

### How to add Zoom meeting details

Add zoom meeting link and phone dial number to the `_includes/meeting-short.md` as in the example below::

```markdown
## Next club meeting
* **Date**: `6 June 2025`
* **Topic**: `The Legacy of Trans-Pacific Radio`
* **Presenter**: `Richard Dillman (W6AWO)`
* **Zoom Meeting**:
   * <https://us02web.zoom.us/j/81572645379>
   * <+16699006833,,81572645379#> US (San Jose)
```

## What to do after a monthly meeting ends? Rollover to a new month!

Run the `./script/rollover-to-next-month.sh` script from the top repository location. It needs `bash` and `cal`: macOS includes both; on Ubuntu install `cal` with `sudo apt install ncal`. If `cal` is missing, the script stops before changing anything. **Run it only once per month**: it reads the current month from the `meetings.md` symlink and advances it each time it runs. It generates an output similar to this:

```
% ./script/rollover-to-next-month.sh
[ Step 1: Detecting next monthly meeting filename ]
  File meetings.md exists.
  Current meeting is for year(2026) month(11). Next meeting is year(2026) month(12).
[ Step 2: Deleting the current meetings.md symlink ]
  Running: 'rm meetings.md' ...DONE
[ Step 2.1: Deleting the current _includes/raffle.md file ]
  Running: 'rm _includes/raffle.md' ...DONE
[ Step 3: Creating the new meeting file if necessary ]
[ Step 4: Creating the new symlink ]
  Running: 'ln -s meetings/2026/202612.md meetings.md' ...DONE
[ Step 5: Updating the _includes/meeting-short.md file ]
  Successfully updated _includes/meeting-short.md.
[ Step 6: Create new raffle include file ]
[ Step 7: Create a copy of _includes/raffle/202612.md into _includes/raffle.md ]
  Running: 'cp _includes/raffle/202612.md _includes/raffle.md' ...DONE
[ Step 8: Updating past meeting history ]
  Running ./script/parse-past-meetings.py ...DONE
```

## What to do when we know the topic and presenter?

Update `meetings/2025/202506.md` and `_includes/meeting-short.md` with the topic and presenter details.

## How to add raffle prizes

The rollover script creates `_includes/raffle/YYYYMM.md` and placeholder images in `meetings/raffle/YYYY/`. For each prize:

1. Replace the placeholder image `meetings/raffle/YYYY/YYYYMM-N.png` (N=1 is the 1st prize), and update the `src` extension if the new image is not `.png`
2. Replace the `Nth Prize description` text
3. Update the image's `alt` text to match, for example `alt="1st prize: Bioenno Power 12V 12Ah LiFePO4 Battery"`; screen readers read it in place of the image
4. Copy the finished file over `_includes/raffle.md`, which is what the homepage shows

## How to add presentation materials to a meeting?

For some of the meetings, we get a PDF of PPT that we can link in the meeting page (for example <https://paara.org/meetings/2025/202504.html>).

The following steps must be followed:
1. Upload the PDF or PPT into the <https://github.com/PAARA-org/paara.org-attachments> repository
   * the files must be uploaded in meetings/`YYYY`, where `YYYY` is the meeting year (meetings/`2025` for example)
   * the file name must start with YYYY`MM`, where `MM` is the month (2025`04` for example)
   * a full filename example is `meetings/2025/202501_Instant_Tuning_For_A_Manual_Tuner.pdf` or `meetings/2025/202504_Stealth_HF_Antennas_McClary.ppt`
2. In the meeting page, under the `## Presentation materials` heading, add links to the PDF in both Download and Docs Viewer mode (example at <https://github.com/PAARA-org/paara-org.github.io/blob/77a3ad09ce3f91de06af4f51ec856ad1e66e5321/meetings/2025/202501.md?plain=1#L17>)

```md
* *PDF*: [[download](https://github.com/PAARA-org/paara.org-attachments/blob/main/events/2025/202501_Instant_Tuning_For_A_Manual_Tuner.pdf?raw=true)] [[Docs Viewer](https://docs.google.com/viewer?url=https://github.com/PAARA-org/paara.org-attachments/blob/main/events/2025/202501_Instant_Tuning_For_A_Manual_Tuner.pdf?raw=true)]
```

## How to add the YouTube to a meeting

1. Open the YouTube video in your browser
2. Click the `Share` -> `Embed` and copy the **iframe** code:

```html
<iframe width="560" height="315" src="https://www.youtube.com/embed/5QrTYcUS4hU?si=ImhnyzMrJMUEigxn" title="YouTube video player" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>
```

3. Change the `title` attribute from `YouTube video player` to describe the video (for example `title="October 2026 meeting video"`); screen readers announce it
4. Add this code into the particular monthly meeting file, just above the `## Presentation materials` line

5. Regenerate the past meetings index, which will add the video tag to this meeting as well:

```bash
./script/parse-past-meetings.py
```

## How to add a new newsletter (PAARAgraphs issue) via script

The archive data in `_data/newsletters.json` (rendered by `newsletter.md`) and the extracted search text corpus in `_data/paaragraphs/<year>.jsonl` (2011–present, indexed by `script/build-search-index.py`) are synced from the PDFs published in the [PAARAgraphs repository](https://github.com/PAARA-org/PAARAgraphs).

### Automatic updates

The **Update PAARAgraphs Newsletter** GitHub Action (`.github/workflows/update-newsletter.yml`) runs every 2 days at 11:00 UTC—1 hour after `PAARA-org/MemberRoster`'s archive sync (`0 10 */2 * *`)—and can be triggered any time from **Actions -> Update PAARAgraphs Newsletter -> Run workflow**. Whenever new PDFs appear in `PAARA-org/PAARAgraphs`, it updates `_data/newsletters.json` and `_data/paaragraphs/`, and opens a pull request for `@PAARA-org/webmasters` to review.

### Maintainer setup (GitHub App)

The workflow uses a GitHub App so its pull requests trigger CI checks automatically. On `PAARA-org/paara-org.github.io`, configure:

* **Repository secrets**: `NEWSLETTER_BOT_APP_ID` and `NEWSLETTER_BOT_PRIVATE_KEY`
* **Repository permissions**: `Contents: Read and write` and `Pull requests: Read and write`
* **Organization permissions**: `Members: Read-only` (needed to request review from `@PAARA-org/webmasters`)

### Manual usage

You can also run the sync scripts locally from the repository root:

```bash
go run ./script/sync-newsletter
./script/sync-paaragraphs-text.py
```

* Pass `-dry-run` / `--dry-run` to preview changes without modifying files: `go run ./script/sync-newsletter -dry-run` and `./script/sync-paaragraphs-text.py --dry-run`
* `./script/sync-paaragraphs-text.py` incrementally fetches and extracts only missing 2011–present issues (`pdftotext` / `poppler-utils` when installed, with automatic fallback to macOS `PDFKit`).
* Optionally pass a GitHub token for higher API rate limits: `GITHUB_TOKEN=<token> go run ./script/sync-newsletter`
* Commit the updated `_data/newsletters.json` and `_data/paaragraphs/` on a branch and open a pull request.

## How to add and synchronize photo albums (Google Drive)

Event photo albums are backed by public Google Drive folders, indexed in `_data/galleries.json`, and displayed with a responsive thumbnail grid and full-screen lightbox viewer with camera EXIF timestamps. On each page visit, thumbnail grids highlight a fresh, continuous sequential slice of photos from the event, while the underlying album always preserves true chronological order (oldest to newest) with a **"▶ Start from oldest"** button.

### 1. Add the album to `photos.md`

Add a new heading and the gallery include snippet in `photos.md`:

```markdown
## Field Day 2027

{% include gallery.html folder_id="YOUR_GOOGLE_DRIVE_FOLDER_ID" %}
```

*(You can also use this include snippet in any event post under `events/YYYYMMDD.md`)*.

### 2. Synchronize and index the photos

Run the photo sync script for the folder:

```bash
go run ./script/sync-photos.go -folder=YOUR_GOOGLE_DRIVE_FOLDER_ID
```

The script automatically:
* Auto-detects the album title from `photos.md` (or use `-title="Custom Title"`).
* Scrapes all photos and videos from the Google Drive folder without the 50-item limit.
* Concurrently extracts camera EXIF capture dates/times using fast HTTP Range requests.
* Sorts the entire album chronologically from earliest to latest (morning to evening).
* Saves the metadata to `_data/galleries.json`.

### 3. Optional parameters for the gallery include

You can customize the preview grid on any page:

```liquid
{% include gallery.html folder_id="YOUR_FOLDER_ID" limit=4 show_meta=true %}
```

* `folder_id` *(required)*: The Google Drive folder ID.
* `limit` *(optional, default: 8)*: Number of preview thumbnails to show on the page. On each page visit, a fresh random continuous slice of `<limit>` photos is displayed.
* `show_meta` *(optional, default: true)*: Displays the item counter, "▶ Start from oldest" button, "View all N" toggle, and Google Drive link.

### 4. Commit the changes

```bash
git add _data/galleries.json photos.md
git commit -m "Add and index photos for Field Day 2027"
git push
```

### Photo Sync Script Command Reference

| Command | Description |
| :--- | :--- |
| `go run ./script/sync-photos.go -folder=ID` | Sync, extract EXIF, and sort a single new folder (title auto-detected from `photos.md`). |
| `go run ./script/sync-photos.go -folder=ID -title="Title"` | Sync a single folder with an explicit custom title. |
| `go run ./script/sync-photos.go` | Scan `photos.md` and synchronize all Google Drive folders. |
| `go run ./script/sync-photos.go -enrich-only` | Re-extract EXIF timestamps and re-sort existing galleries without re-scraping Drive. |
| `go run ./script/sync-photos.go -key="AIza..."` | Optional: Use an official Google Drive API v3 key if available. |

