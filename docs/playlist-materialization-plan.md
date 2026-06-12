# Playlist Materialization Plan

## Summary

Redesign the existing **Organize by playlist** behavior so playlist folders become a view over the normal music library instead of becoming the primary storage destination for playlist downloads.

The existing checkbox stays in place. When enabled, it should create symlinks under a playlist directory. It should not change how downloaded tracks are organized in the main library.

## Current Problem

The current playlist-folder flow uses `_playlist_folder_mode` to route imported files directly into the playlist folder. That creates two problems:

1. Tracks that already exist in the library are detected as found and skipped, so they never appear in the playlist folder.
2. Newly downloaded playlist tracks are stored directly in playlist folders instead of the normal artist/album library structure.

Current behavior is roughly:

```text
Transfer/
  Foo Playlist/
    Artist - Song.flac
```

Desired behavior is:

```text
Transfer/
  Artist/
    Artist - Album/
      Song.flac

  Playlists/
    Foo Playlist/
      Song.flac -> ../../Artist/Artist - Album/Song.flac
```

## Existing Checkbox Compatibility

Keep the current user-facing option:

```text
[ ] Organize by playlist
```

New meaning:

- unchecked: do not create playlist folders.
- checked: create playlist-folder symlinks to the normal library files.

Internal mapping:

```text
organize_by_playlist = false -> playlist materialization off
organize_by_playlist = true  -> playlist materialization mode = symlink
```

No new UI selector is required for the first implementation. Copy and hardlink support can be added later behind a mode field if needed.

## Target Flow

### 1. Playlist sync starts

A mirrored playlist is processed. The existing `organize_by_playlist` value determines whether playlist materialization is active.

```python
playlist_materialize_mode = "symlink" if organize_by_playlist else "off"
```

### 2. Track exists in library

Current flow:

```text
found in DB -> skip download -> done
```

New flow:

```text
found in DB -> resolve existing library file -> create playlist symlink
```

Example:

```text
Transfer/Artist/Album/Song.flac
Transfer/Playlists/Foo/Song.flac -> ../../Artist/Album/Song.flac
```

This fixes the observed bug where existing library tracks do not appear in playlist folders.

### 3. Track is missing from library

Current playlist-folder flow:

```text
download -> import directly into playlist folder
```

New flow:

```text
download -> import into normal library path -> create playlist symlink
```

The playlist folder is a post-import materialization step. It is not the final import destination.

### 4. Filename rule

The playlist entry must use the same filename as the library file:

```python
destination_name = os.path.basename(source_path)
```

Playlist materialization must not introduce a separate filename template. If the library file is named `01 - Song.flac`, the playlist symlink is also named `01 - Song.flac`.

## Target Structure

Default root:

```text
{transfer_dir}/Playlists/{playlist_name}/
```

Example:

```text
Transfer/
  Artist 1/
    Artist 1 - Album 1/
      Song A.flac
  Artist 2/
    Artist 2 - Album 2/
      Song B.flac
  Playlists/
    Foo/
      Song A.flac -> ../../Artist 1/Artist 1 - Album 1/Song A.flac
      Song B.flac -> ../../Artist 2/Artist 2 - Album 2/Song B.flac
```

## Relevant Current Files

- `core/playlists/organize_download.py`
- `core/downloads/master.py`
- `core/downloads/playlist_folder.py`
- `core/imports/paths.py`
- `core/imports/pipeline.py`
- `database/music_database.py`
- `tests/downloads/test_playlist_folder_exists.py`
- `tests/downloads/test_downloads_master.py`
- `tests/imports/test_import_pipeline.py`
- `tests/automation/test_playlist_pipeline_folder_mode.py`

## Implementation Plan

### Phase 1: Add playlist materializer

**Goal:** Create one focused module that creates playlist-folder entries from already-known library files.

- [ ] Add `core/playlists/materialize.py`.
- [ ] Implement `materialize_playlist_track(...)`.
- [ ] Use symlink mode as the default and initially wired mode.
- [ ] Preserve source basename for destination filename.
- [ ] Place entries under `{transfer_dir}/Playlists/{playlist_name}/`.
- [ ] Prefer relative symlinks so links survive host/container root differences better than absolute links.

Suggested API:

```python
def materialize_playlist_track(
    *,
    source_path: str,
    playlist_name: str,
    transfer_dir: str,
    mode: str = "symlink",
) -> dict:
    ...
```

Safety requirements:

- source must exist.
- source must be a file.
- playlist name must be sanitized.
- destination must remain inside the `Playlists` root.
- existing correct symlink should be treated as success.
- existing conflicting destination should not silently overwrite arbitrary user files.

Verification:

```bash
python -m pytest tests/playlists/test_materialize.py
```

### Phase 2: Stop playlist organization from changing import destination

**Goal:** Ensure playlist-organized downloads still import through the normal album/single path logic.

- [ ] Stop using `_playlist_folder_mode` for the new `organize_by_playlist` flow.
- [ ] Preserve normal `album_path` / `single_path` behavior in `core/imports/paths.py`.
- [ ] Keep old playlist-path helper only for compatibility until callers are migrated.
- [ ] Thread new metadata instead, for example:

```python
track_info["_playlist_materialize"] = True
track_info["_playlist_materialize_mode"] = "symlink"
track_info["_playlist_name"] = playlist_name
```

Verification:

- Missing playlist tracks compute normal library final paths.
- No new import path goes directly to `Transfer/Playlists/...` before materialization.

### Phase 3: Preserve matched library file paths during analysis

**Goal:** Existing library tracks need source file paths so they can be symlinked into playlist folders.

- [ ] In `core/downloads/master.py`, when `db.check_track_exists(...)` returns a match, preserve the matched DB track object or its file path in `analysis_results`.
- [ ] Add a small resolver helper if DB track path fields vary.
- [ ] Ensure manual-library-match paths are handled if they can resolve to a library file.

Target analysis result shape:

```python
{
    "found": True,
    "confidence": 1.0,
    "matched_track": db_track,
    "matched_file_path": resolved_path,
}
```

Verification:

- Existing library matches include a usable file path.
- Tracks with no resolvable path log a warning and do not crash the batch.

### Phase 4: Materialize existing library tracks

**Goal:** Fix the observed bug: found tracks must still appear in playlist folders.

- [ ] When a track is found during analysis and materialization is enabled, call `materialize_playlist_track(...)`.
- [ ] Use the effective playlist name from the mirrored playlist.
- [ ] Use `mode="symlink"`.
- [ ] Record materialization outcome in logs and, if practical, sync history track results.

Flow:

```text
DB match -> resolve file path -> symlink into Playlists/<playlist>/basename(source)
```

Verification:

- A playlist with only already-owned tracks creates symlinks and completes with no downloads.

### Phase 5: Materialize newly imported tracks

**Goal:** Missing tracks should be symlinked only after import succeeds and final library path is known.

- [ ] Find the post-processing point where the final imported path is known in `core/imports/pipeline.py` or the download completion callback path.
- [ ] If `track_info["_playlist_materialize"]` is true, call `materialize_playlist_track(...)` with the final library file path.
- [ ] Never materialize from staging, temp, or raw download paths.

Flow:

```text
download -> import to library -> final_path known -> symlink into playlist folder
```

Verification:

- Missing playlist track lands under normal artist/album or single path.
- Matching symlink appears under `Playlists/<playlist>/`.

### Phase 6: Preserve existing database/UI contract

**Goal:** Keep the checkbox and existing API stable.

- [ ] Keep `mirrored_playlists.organize_by_playlist` as the source of truth for now.
- [ ] Add a resolver with the new semantics:

```python
def resolve_playlist_materialize_mode(organize_by_playlist: bool) -> str:
    return "symlink" if organize_by_playlist else "off"
```

- [ ] Avoid introducing UI changes unless needed for wording/help text.
- [ ] Optional: update labels/help text to say playlist folders contain symlinks to normal library files.

Verification:

- Existing checkbox still toggles playlist organization.
- Existing API payloads using `organize_by_playlist` still work.

### Phase 7: Tests

**Goal:** Lock the new flow down with focused tests.

Add:

- [ ] `tests/playlists/test_materialize.py`

Cover:

- symlink creation.
- destination folder is `Playlists/<playlist>/`.
- destination basename equals source basename.
- repeated materialization is idempotent.
- unsafe playlist names are sanitized.
- conflicting destination is handled safely.

Update or add coverage around:

- [ ] existing library track creates playlist symlink.
- [ ] missing playlist track imports normally, then symlinks.
- [ ] `organize_by_playlist=False` creates no symlink.
- [ ] `organize_by_playlist=True` maps to symlink materialization.

Likely affected tests:

- `tests/downloads/test_playlist_folder_exists.py`
- `tests/downloads/test_downloads_master.py`
- `tests/imports/test_import_pipeline.py`
- `tests/automation/test_playlist_pipeline_folder_mode.py`
- `tests/automation/test_handlers_playlist.py`

Focused verification commands:

```bash
python -m pytest tests/playlists/test_materialize.py
python -m pytest tests/downloads/test_playlist_folder_exists.py
python -m pytest tests/downloads/test_downloads_master.py
python -m pytest tests/imports/test_import_pipeline.py
python -m pytest tests/automation/test_playlist_pipeline_folder_mode.py
```

## Conflict Policy

Because playlist filenames must match the source basename, two different source files in one playlist can collide if they share the same basename.

Initial recommended behavior:

1. If destination is already the correct symlink, return success.
2. If destination does not exist, create it.
3. If destination exists and points elsewhere, return a conflict result and log a warning.

Do not silently rename in the first implementation, because that would violate the same-filename rule. If collisions become common, add a separately approved conflict policy later.

## Risks

### Symlink support

Symlinks may behave differently across Docker bind mounts, host paths, Windows filesystems, SMB/NFS, and media servers. Relative symlinks reduce path-root problems but do not solve all filesystem restrictions.

### Broken links after reorganize

If library files are moved later, playlist symlinks can break. Future work may need a playlist rematerialization command after library reorganize.

### Existing playlist folder contents

The initial implementation should add/update symlinks. It should not delete stale playlist entries unless a cleanup flow is explicitly designed.

### Path resolution quality

Existing DB matches must resolve to an actual file path. Some match types may not have enough file-path data yet and should be handled gracefully.

## Acceptance Criteria

- [ ] Existing **Organize by playlist** checkbox remains the user-facing control.
- [ ] Checked playlists create symlinks under `Transfer/Playlists/<playlist>/`.
- [ ] Unchecked playlists do not create playlist-folder entries.
- [ ] Existing library tracks are symlinked into playlist folders without re-downloading.
- [ ] Missing tracks download/import into normal library structure, then get symlinked.
- [ ] Playlist symlink filename equals the source library filename.
- [ ] No new playlist flow imports tracks directly into the playlist folder as the primary location.
- [ ] Focused backend tests pass.

## Estimated Complexity

**Complexity:** Medium-high

**Reason:** The change touches analysis, import path selection, post-import completion, DB/API semantics, and tests. The implementation should be done incrementally to avoid regressing normal downloads and mirrored playlist automation.
