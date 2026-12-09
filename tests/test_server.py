"""Tests for server workspace methods, peaks extraction, and snapshot restoration."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from hatcut.core.project import Project
from hatcut.server.app import Workspace

pytestmark = pytest.mark.usefixtures("media_dir")


class TestServerWorkspace:
    def test_peaks_extraction_and_caching(self, tmp_path: Path, wide):
        project = Project.new("test_peaks")
        workspace = Workspace(project, cache_root=tmp_path / "cache")

        peaks = workspace.peaks(str(wide), samples_per_sec=20)
        assert isinstance(peaks, list)
        assert len(peaks) > 0
        assert all(0.0 <= p <= 1.0 for p in peaks)

        # Second call hits cache
        cached_peaks = workspace.peaks(str(wide), samples_per_sec=20)
        assert cached_peaks == peaks

    def test_peaks_on_still_image_returns_empty(self, tmp_path: Path, still):
        project = Project.new("test_still_peaks")
        workspace = Workspace(project, cache_root=tmp_path / "cache")

        peaks = workspace.peaks(str(still))
        assert peaks == []

    def test_thumbnail_on_still_png(self, tmp_path: Path, still):
        project = Project.new("test_still_thumb")
        workspace = Workspace(project, cache_root=tmp_path / "cache")

        thumb = workspace.thumbnail(str(still), at=0.5)
        assert thumb.is_file() and thumb.stat().st_size > 0

    def test_restore_snapshot(self, tmp_path: Path, wide):
        project = Project.new("orig")
        workspace = Workspace(project, cache_root=tmp_path / "cache")
        workspace.import_media(str(wide))

        snapshot_before = workspace.snapshot()
        assert len(snapshot_before["timeline"]["tracks"][0]["clips"]) == 1

        # Delete clip
        clip_id = snapshot_before["timeline"]["tracks"][0]["clips"][0]["id"]
        workspace.delete_clip(clip_id)
        assert len(workspace.snapshot()["timeline"]["tracks"][0]["clips"]) == 0

        # Restore from snapshot
        workspace.restore_snapshot(snapshot_before)
        snapshot_after = workspace.snapshot()
        assert len(snapshot_after["timeline"]["tracks"][0]["clips"]) == 1
        assert snapshot_after["timeline"]["tracks"][0]["clips"][0]["id"] == clip_id

    def test_snapshot_contains_catalogs_and_presets(self, tmp_path: Path):
        project = Project.new("catalogs_test")
        workspace = Workspace(project, cache_root=tmp_path / "cache")
        snap = workspace.snapshot()
        assert "presets" in snap and len(snap["presets"]) > 0
        assert any(p["name"] == "web-1080p" for p in snap["presets"])
        assert "transitions" in snap and len(snap["transitions"]) > 0
        assert "effects" in snap and len(snap["effects"]) > 0
        assert "encoders" in snap

    def test_render_job_serialization(self, tmp_path: Path):
        from hatcut.server.app import RenderJobState
        out_file = tmp_path / "test_out.mp4"
        out_file.write_bytes(b"\x00" * 1024)
        job = RenderJobState(id="job_123", preset="web-1080p", output=out_file, status="done", duration=5.0)
        d = job.to_dict()
        assert d["id"] == "job_123"
        assert d["download_url"] == "/api/render/job_123/download"
        assert d["output_absolute"] == str(out_file.resolve())
        assert d["size_bytes"] == 1024

    def test_move_clips_atomic_adjacent_shift_and_rollback(self, tmp_path: Path):
        from hatcut.core.errors import TimelineError
        from hatcut.core.timeline import Clip

        project = Project.new("batch_move")
        ws = Workspace(project, autosave=False, cache_root=tmp_path / "cache")
        t = project.timeline.ensure_track("video")
        c1 = Clip(start=0.0, duration=2.0, source="a.mp4")
        c2 = Clip(start=2.0, duration=2.0, source="b.mp4")
        c3 = Clip(start=6.0, duration=2.0, source="c.mp4")
        t.clips.extend([c1, c2, c3])

        # Adjacent forward shift would collide if moved one by one without batch validation
        ws.move_clips([
            {"id": c1.id, "start": 1.0},
            {"id": c2.id, "start": 3.0},
        ])
        assert c1.start == 1.0
        assert c2.start == 3.0

        # Invalid collision against stationary c3 rolls back cleanly (neither moves)
        with pytest.raises(TimelineError, match="overlap"):
            ws.move_clips([
                {"id": c1.id, "start": 2.0},
                {"id": c2.id, "start": 4.5},
            ])
        assert c1.start == 1.0
        assert c2.start == 3.0

    def test_marker_update_in_place_no_duplicate(self, tmp_path: Path):
        project = Project.new("markers")
        ws = Workspace(project, autosave=False, cache_root=tmp_path / "cache")
        created = ws.add_marker(2.5, name="Drop", color="#3b82f6")
        updated = ws.add_marker(2.5, name="Revised Drop", color="#ef4444", marker_id=created["id"])
        assert updated["id"] == created["id"]
        assert len(project.timeline.markers) == 1
        assert project.timeline.markers[0].name == "Revised Drop"

    def test_overlapping_long_srt_import_clamped_and_valid(self, tmp_path: Path):
        project = Project.new("subs")
        ws = Workspace(project, autosave=False, cache_root=tmp_path / "cache")
        blocks = []
        for idx in range(1, 15):
            # Intentionally overlapping end > next start and longer than MAX_PATH
            start_s = idx - 1
            end_s = start_s + 2
            blocks.append(
                f"{idx}\n00:00:{start_s:02d},000 --> 00:00:{end_s:02d},000\n"
                f"Subtitle cue line number {idx} with long content\n"
            )
        srt_text = "\n".join(blocks)
        assert len(srt_text) > 300
        track = ws.import_subtitles(srt_text, track_name="OverlapSubs")
        assert len(track["clips"]) == 14
        assert project.timeline.validate() == []

    def test_settings_updates_description(self, tmp_path: Path):
        project = Project.new("settings_desc")
        ws = Workspace(project, autosave=False, cache_root=tmp_path / "cache")
        ws.set_timeline_settings({"width": 1280, "height": 720, "description": "Revised cut"})
        assert project.description == "Revised cut"

    def test_audio_only_import_appends_and_respects_audio_track_id(self, tmp_path: Path):
        from hatcut import ffmpeg
        import subprocess

        audio_file = tmp_path / "tone.wav"
        subprocess.run(
            [ffmpeg.ffmpeg_path(), "-y", "-f", "lavfi", "-i", "sine=f=440:d=1.0", str(audio_file)],
            check=True, capture_output=True,
        )
        project = Project.new("audio_import")
        a1 = project.timeline.add_track("audio", "A1")
        a2 = project.timeline.add_track("audio", "A2")

        _, c1 = project.add_media(audio_file)
        _, c2 = project.add_media(audio_file)
        _, c3 = project.add_media(audio_file, track_id=a2.id)

        assert c1.start == pytest.approx(0.0)
        assert c2.start == pytest.approx(1.0)
        assert c3 in a2.clips and c3 not in a1.clips

    def test_aspect_ratio_presets_and_original_resolution(self, tmp_path: Path, tall):
        from hatcut.core.media import probe
        from hatcut.render import pipeline

        project = Project.new("aspect_test")
        ws = Workspace(project, autosave=False, cache_root=tmp_path / "cache")
        ws.import_media(str(tall))

        # Initial snapshot exposes original_resolution from primary video clip (640x640)
        snap = ws.snapshot()
        assert snap["original_resolution"] == {"width": 640, "height": 640}
        assert any(a["id"] == "9:16" and a["width"] == 1080 and a["height"] == 1920
                   for a in snap["aspect_presets"])
        assert any(a["id"] == "4:5" and a["width"] == 1080 and a["height"] == 1350
                   for a in snap["aspect_presets"])

        # Switch through 9:16, 4:5, 2:3, and back to Original
        ws.set_timeline_settings({"aspect_ratio": "9:16"})
        assert (project.timeline.width, project.timeline.height) == (1080, 1920)
        assert project.timeline.aspect_mode == "9:16"

        ws.set_timeline_settings({"aspect_ratio": "4:5"})
        assert (project.timeline.width, project.timeline.height) == (1080, 1350)

        out = tmp_path / "out_4x5.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "match-project", output=out, prefer_hardware=False))
        assert (probe(out).width, probe(out).height) == (1080, 1350)

        ws.set_timeline_settings({"aspect_ratio": "original"})
        assert (project.timeline.width, project.timeline.height) == (640, 640)
        assert project.timeline.aspect_mode == "original"

        # Portrait media (e.g. rotated phone clip) resolves portrait dims cleanly for Original
        rotated = tmp_path / "rot.mp4"
        from hatcut import ffmpeg
        import subprocess
        subprocess.run([
            ffmpeg.ffmpeg_path(), "-y", "-display_rotation", "90", "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=0.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(rotated),
        ], check=True, capture_output=True)
        rot_proj = Project.new("rotated_orig")
        rot_ws = Workspace(rot_proj, autosave=False, cache_root=tmp_path / "cache2")
        rot_ws.import_media(str(rotated))
        rot_ws.set_timeline_settings({"aspect_ratio": "original"})
        assert (rot_proj.timeline.width, rot_proj.timeline.height) == (240, 320)

        # Display-matrix rotation metadata in media_cache swaps landscape raw WxH to portrait
        rot2_proj = Project.new("rot_cache_only")
        rot2_ws = Workspace(rot2_proj, autosave=False, cache_root=tmp_path / "cache3")
        rot2_proj.media_cache["dummy_rot.mp4"] = {"width": 1920, "height": 1080, "rotation": 90}
        rot2_ws.set_timeline_settings({"aspect_ratio": "original"})
        assert (rot2_proj.timeline.width, rot2_proj.timeline.height) == (1080, 1920)
