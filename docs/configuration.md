# Directory and Volume Setup

This guide explains how to configure directories and Docker volumes for Shelfmark. It focuses on the difference between the destination folder and your download client paths, and how to make those paths line up inside containers.

## Conceptual Overview

```
DIRECT DOWNLOADS

Shelfmark downloads directly -> destination

TORRENT / USENET

Prowlarr -> Download client saves to <client path>
         -> Shelfmark reads from <client path>
         -> Shelfmark processes to destination
```

Key point: For torrent and usenet downloads, Shelfmark must see the same file path that your download client reports. The container path must match in both containers.

## Direct Download Volume Setup

If you plan to use Direct Download, it does not use an external download client. A simple two-folder setup is enough.

Required volumes:

| Container path | Purpose | Notes |
| --- | --- | --- |
| `/config` | Settings, database, cover cache | Configurable via `CONFIG_DIR` |
| `/books` | Destination folder for completed files | Configurable via `INGEST_DIR` and Settings -> Downloads -> Destination |

Example `docker-compose`:

```yaml
services:
  shelfmark:
    image: ghcr.io/calibrain/shelfmark:latest
    volumes:
      - /path/to/config:/config
      - /path/to/books:/books
```

Notes:
- Point `/books` to your library ingest folder (Calibre-Web, Grimmory, Audiobookshelf, etc) for automatic import.
- If you set Output Mode to Grimmory (API), books are uploaded via API instead of written to `/books`. Audiobooks still use a destination folder.
- Ensure `PUID`/`PGID` (or legacy `UID`/`GID`) match the owner of the host directories.
- For non-root mode, start the container as `1000:1000`.
- On Kubernetes, set `runAsUser: 1000`, `runAsGroup: 1000`, and `runAsNonRoot: true` together.
- `PUID`/`PGID` keep the default root startup flow.
- In non-root mode, mounted paths must already be writable by `1000:1000`.
- `USING_TOR=true` requires root startup.

## Torrent / Usenet Setup

For torrents and usenet, your download client reports a path (for example `/data/torrents/books/MyBook.epub`). Shelfmark must be able to read that exact path inside its own container.

Required volumes:

| Container path | Purpose | Notes |
| --- | --- | --- |
| `/config` | Settings, database, cover cache | Configurable via `CONFIG_DIR` |
| `/books` | Destination folder for processed files | Configurable via `INGEST_DIR` |
| `<client path>` | Download client path | Must match the download client container path exactly |

Side-by-side example with qBittorrent:

```yaml
services:
  shelfmark:
    volumes:
      - /path/to/config:/config
      - /path/to/books:/books
      - /path/to/downloads:/data/torrents  # Must match client

  qbittorrent:
    volumes:
      - /path/to/downloads:/data/torrents  # Same container path
```

Host paths can be anything. The container path (for example `/data/torrents`) must be identical in both containers.

### Remote Path Mappings

If paths cannot match (different machines or a fixed setup), use Remote Path Mappings.

Where to configure:
- Settings -> Advanced -> Remote Path Mappings

Example:
- Client reports `/data/torrents/books/...`
- Shelfmark can see the same files at `/downloads/books/...`
- Add a mapping from Remote Path `/data/torrents` to Local Path `/downloads`

If the files are copied or synced into Shelfmark on a delay, increase **Completed Path Wait (seconds)**
in Settings -> Advanced. The default is 60 seconds; seedbox or remote-sync setups may need a value
longer than the sync interval.

With qBittorrent, Shelfmark also reads the torrent's own file list and imports only once every file
the torrent downloads is there at its full size, so a sync that copies files in batches and pauses
between them does not cause a partial import. The same wait applies, and files the torrent skips
are not counted.

## File Processing Options

### Hardlink Torrents (Torrent / Usenet Only)

Imported files are copied by default, which works everywhere. Turn on **Hardlink Book Torrents** (and **Hardlink Audiobook Torrents** for audiobooks) to hardlink instead, which preserves seeding without duplicating files.

Hardlink requirements and behavior:
- Source and destination must be on the same filesystem.
- If hardlinking is enabled but not possible, Shelfmark falls back to copying.
- Archive extraction is disabled while hardlinking is enabled.
- Do not use hardlinking if your destination is a library ingest folder.

### File Organization

Shelfmark supports three organization modes for the destination:
- None. Keep original filenames from the source.
- Rename Only. Rename files using a template.
- Rename and Organize. Create folders and rename using templates. Do not use with ingest folders.

Configure templates in Settings -> Downloads. Template syntax details are documented separately.

### Write the Requested Book's Ids into EPUB Files

Turn on **Write the requested book's ids into EPUB files** (`EMBED_REQUEST_IDENTIFIERS`, folder output only) so that a library importing the file knows exactly which book it is, instead of guessing from the title. Shelfmark adds the request's Hardcover id to the EPUB's metadata, which Calibre and Calibre-Web-Automated read as the identifier `hardcover-id`, and the request's ISBN when the EPUB has none.

- Only EPUB files downloaded for a request of a Hardcover book are touched. Other formats, and downloads without such a request, are delivered as before.
- It runs before the file reaches the destination, so an ingest folder's watcher only ever sees the finished file.
- The file is rewritten directly only when Shelfmark downloaded it itself (or extracted it from an archive into its own folder). A file from any download client is never altered: Shelfmark writes a modified copy, delivers that copy and then removes it, whether the delivery succeeded, failed or was cancelled.
- A download whose file was replaced by such a copy is copied to the destination, not hardlinked.
- When the file belongs to a download client, only a single-file download, or a multi-file download filed with Rename Only or None, gets the ids. A multi-file download filed with Rename and Organize, or a multi-book pack, is delivered unchanged, because a copy would change how it is named.
- An EPUB that cannot be read safely is delivered unchanged, with a warning in the log. The download never fails because of this step.

### Add the Requested Book's Hardcover Id to the File Name

Turn on **Add the requested book's Hardcover id to the file name** (`TAG_REQUEST_ID_IN_FILENAME`, folder output only) to end the delivered file's name with the request's Hardcover id, for every format, for example `Saga, Volume 1 - Brian K. Vaughan [hardcover-id 427798].cbz`. It is meant for a library that reads the id from the name and removes the tag on import (Calibre-Web-Automated with the matching patch). Any other library keeps the tag in the name, where it can end up in the book's title.

- It is independent of writing the ids into EPUB files; either can be on without the other. With both on, an EPUB gets the id in its metadata and in its name.
- Only books downloaded for a request of a Hardcover book are tagged. Audiobooks and the files of a multi-book pack are never tagged (one id would mislabel the other books). Several formats of one book are all tagged.
- The tag goes on the file, after the name from your template (or, with None, after the original name); folders are not changed. The download client's own file is never renamed.
- The tag is always the end of the name, before the extension: a name that is too long is shortened before the tag, and a name already taken in the destination gets its `_1` before the tag. A name that already carries the tag is not tagged twice; one carrying another id gets the request's id instead.
- If the tag cannot be added, the file is delivered under its usual name, with a warning in the log. The download never fails because of this.

## Common Mistakes

- "Download failed - file not found": Path mismatch between Shelfmark and the download client. Ensure container paths match or use Remote Path Mappings.
- "Permission denied": `PUID`/`PGID` do not match the host directories. Ensure Shelfmark can read the client path and write to the destination.
- "Permission denied" in non-root Docker/Kubernetes mode: ensure the mounted path is writable by UID/GID `1000:1000`, or switch back to root startup with `PUID`/`PGID`.
- "Hardlinks not working" or "Files being copied instead": Source and destination are on different filesystems. Move the destination or accept copy fallback.
- "Downloads work but library does not see them": Destination does not point to the library ingest folder. Check Settings -> Downloads -> Destination.
- CIFS/SMB shares: Use the `nobrl` mount option to avoid database lock errors. Example: `//server/share /mnt/share cifs nobrl,... 0 0`

## Related Documentation

- Environment Variables Reference: `docs/environment-variables.md`
- Custom Scripts: `docs/custom-scripts.md`
- Installation: `docs/installation.md`
- Troubleshooting: `docs/troubleshooting.md`
