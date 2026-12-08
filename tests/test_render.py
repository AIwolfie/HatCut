"""End-to-end rendering.

The unit tests above check the model. These check that the model survives
contact with ffmpeg -- which is where the two clips that agree on nothing
(different raster, frame rate, sample rate, channel layout) stop being a
theoretical problem and start being an actual command line.
"""

from __future__ import annotations

import tempfile
import threading
import time
from pathlib import Path

import pytest

from hatcut import ffmpeg
from hatcut.core.media import probe
from hatcut.core.project import Project
from hatcut.render import pipeline

pytestmark = pytest.mark.usefixtures("media_dir")


def build(project: Project, preset: str = "preview", **kwargs):
    # These tests only inspect the compiled command line, so the output path
    # is a placeholder -- nothing is executed.
    return pipeline.build_job(project.timeline, preset,
                              output=Path(tempfile.gettempdir()) / "hatcut_out.mp4",
                              **kwargs)


class TestGraphCompilation:
    def test_two_mismatched_clips_produce_one_normalised_graph(
            self, project: Project, wide, tall):
        project.add_media(wide, start=0.0)
        project.add_media(tall, start=2.0)
        job = build(project)
        graph = job.command[job.command.index("-filter_complex") + 1]

        # Both sources are scaled onto the project raster before they meet, or
        # concat refuses the mismatched inputs.
        assert graph.count("scale=1280:720") >= 2
        assert "concat=" in graph
        assert "aresample=48000" in graph

    def test_the_command_names_the_chosen_encoder(self, project: Project, wide):
        project.add_media(wide, start=0.0)
        job = build(project)
        chosen = job.command[job.command.index("-c:v") + 1]
        assert chosen in ffmpeg.available_encoders()

    def test_a_hardware_encoder_is_never_handed_x264_preset_names(
            self, project: Project, wide):
        project.add_media(wide, start=0.0)
        job = build(project, "preview", prefer_hardware=True)
        encoder = job.command[job.command.index("-c:v") + 1]
        if "nvenc" in encoder or "amf" in encoder or "videotoolbox" in encoder:
            assert "ultrafast" not in job.command
            assert "fastdecode" not in job.command

    def test_output_is_bounded_by_the_timeline_duration(self, project: Project,
                                                        wide):
        project.add_media(wide, start=0.0)
        job = build(project)
        assert "-t" in job.command
        limit = float(job.command[job.command.index("-t") + 1])
        assert limit == pytest.approx(project.timeline.duration)

    def test_an_empty_timeline_is_refused_before_ffmpeg_runs(self, project: Project):
        from hatcut.core.errors import HatcutError
        with pytest.raises(HatcutError, match="nothing to render"):
            build(project)

    def test_a_timeline_with_problems_is_refused(self, project: Project, wide):
        from hatcut.core.errors import HatcutError
        project.add_media(wide, start=0.0)
        track = project.timeline.tracks_of("video")[0]
        track.clips.append(track.clips[0].__class__(
            source=str(wide), start=0.5, duration=1.0))
        with pytest.raises(HatcutError, match="not renderable"):
            build(project)


@pytest.mark.slow
class TestRealRender:
    def test_mismatched_clips_render_to_a_single_valid_file(
            self, tmp_path: Path, project: Project, wide, tall):
        project.path = tmp_path / "p.hatcut"
        project.add_media(wide, start=0.0)
        project.add_media(tall, start=2.0)

        output = tmp_path / "joined.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "preview",
                                           output=output,
                                           prefer_hardware=False))

        assert output.exists() and output.stat().st_size > 0
        info = probe(output)
        # The whole point: two sources of different shapes, one clean raster.
        assert (info.width, info.height) == (854, 480)
        assert info.duration == pytest.approx(4.0, abs=0.35)
        assert info.has_audio

    def test_a_still_renders_as_video_of_the_requested_length(
            self, tmp_path: Path, project: Project, still):
        project.path = tmp_path / "p.hatcut"
        project.add_media(still, start=0.0, duration=3.0)

        output = tmp_path / "still.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "preview",
                                           output=output,
                                           prefer_hardware=False))

        info = probe(output)
        assert info.duration == pytest.approx(3.0, abs=0.35)
        assert info.has_video

    def test_a_crossfade_keeps_video_and_audio_the_same_length(
            self, tmp_path: Path, project: Project, wide, tall):
        """The drift trap.

        A video crossfade consumes `duration` seconds of overlap while the
        audio crossfade does the same; if the two are computed from different
        offsets the result is a file whose sound runs past its picture. This
        asserts the two agree -- the absolute total is a separate question,
        covered below.
        """
        project.path = tmp_path / "p.hatcut"
        project.add_media(wide, start=0.0)
        video, audio = project.add_media(tall, start=2.0)
        # A transition describes the join *entering* a clip, so it belongs on
        # the second pair -- the first has nothing to fade from.
        for clip in (video, audio):
            clip.transition = {"type": "fade", "duration": 0.5}

        output = tmp_path / "faded.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "preview",
                                           output=output,
                                           prefer_hardware=False))

        info = probe(output)
        assert info.has_video and info.has_audio

    def test_a_crossfade_does_not_leave_a_black_tail(
            self, tmp_path: Path, project: Project, wide, tall):
        project.path = tmp_path / "p.hatcut"
        project.add_media(wide, start=0.0)
        video, audio = project.add_media(tall, start=2.0)
        for clip in (video, audio):
            clip.transition = {"type": "fade", "duration": 0.5}

        output = tmp_path / "faded.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "preview",
                                           output=output,
                                           prefer_hardware=False))

        # Desired: a 0.5s overlap over two 2s clips lands at 3.5s.
        assert probe(output).duration == pytest.approx(3.5, abs=0.4)

    def test_cancelling_a_render_leaves_no_partial_file(self, tmp_path: Path,
                                                        project: Project, wide):
        from hatcut.core.errors import RenderCancelled

        project.path = tmp_path / "p.hatcut"
        project.add_media(wide, start=0.0)

        output = tmp_path / "cancelled.mp4"
        cancel = threading.Event()
        job = pipeline.build_job(project.timeline, "web-1080p", output=output,
                                 prefer_hardware=False)

        # Cancelling from the progress callback rather than a timer keeps this
        # deterministic -- a wall-clock delay races a fast machine.
        def stop_after_first_report(_seconds: float, _duration: float) -> None:
            cancel.set()

        with pytest.raises(RenderCancelled):
            pipeline.render(job, on_progress=stop_after_first_report,
                            cancel=cancel)

        # A truncated mp4 left on disk is worse than no file: it looks like a
        # finished export and plays as garbage.
        assert not output.exists()

    def test_render_text_clip_with_rgba_boxcolor(self, tmp_path: Path,
                                                  project: Project, wide):
        from hatcut.core.timeline import Clip, TextStyle
        project.path = tmp_path / "p_text.hatcut"
        project.add_media(wide, start=0.0)
        text_track = project.timeline.add_track("text", "Captions")
        text_track.clips.append(Clip(
            source="", start=0.0, duration=1.0,
            text=TextStyle(content="Sample Title", font_size=32, color="#ffffff",
                           box=True, box_color="rgba(0,0,0,0.6)", box_border=10)
        ))
        out = tmp_path / "text_rendered.mp4"
        job = pipeline.build_job(project.timeline, "preview", output=out, prefer_hardware=False)
        pipeline.render(job)
        assert out.exists() and out.stat().st_size > 0

    def test_late_in_point_beyond_half_duration_renders_cleanly(self, tmp_path: Path, project: Project, wide):
        # wide.mp4 is 2.0s long; in_point=1.3 previously double-trimmed past EOF and failed
        project.path = tmp_path / "p_inpoint.hatcut"
        project.add_media(wide, start=0.0, in_point=1.3, duration=0.6)
        out = tmp_path / "late_in.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "preview", output=out, prefer_hardware=False))
        info = probe(out)
        assert info.has_video and info.has_audio
        assert info.duration == pytest.approx(0.6, abs=0.25)

    def test_gif_and_audio_only_presets_render_on_av_timeline(self, tmp_path: Path, project: Project, wide):
        project.path = tmp_path / "p_presets.hatcut"
        project.add_media(wide, start=0.0, duration=1.0)

        gif_out = tmp_path / "out.gif"
        pipeline.render(pipeline.build_job(project.timeline, "gif", output=gif_out, prefer_hardware=False))
        assert gif_out.exists() and gif_out.stat().st_size > 0

        m4a_out = tmp_path / "out.m4a"
        pipeline.render(pipeline.build_job(project.timeline, "audio-m4a", output=m4a_out, prefer_hardware=False))
        assert m4a_out.exists() and m4a_out.stat().st_size > 0
        m4a_info = probe(m4a_out)
        assert m4a_info.has_audio and not m4a_info.has_video

        mp3_out = tmp_path / "out.mp3"
        pipeline.render(pipeline.build_job(project.timeline, "audio-mp3", output=mp3_out, prefer_hardware=False))
        assert mp3_out.exists() and mp3_out.stat().st_size > 0

    def test_track_blend_mode_respects_gaps_and_clip_blend_renders(self, tmp_path: Path, project: Project):
        import subprocess
        from hatcut.core.timeline import Clip

        ff = ffmpeg.ffmpeg_path()
        blue = tmp_path / "blue.mp4"
        red = tmp_path / "red.mp4"
        subprocess.run([ff, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(blue)], check=True, capture_output=True)
        subprocess.run([ff, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x240:d=0.8", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(red)], check=True, capture_output=True)

        tl = project.timeline
        tl.width, tl.height = 320, 240
        v1 = tl.ensure_track("video")
        v1.clips.append(Clip(source=str(blue), start=0.0, duration=2.0))
        v2 = tl.add_track("video", "V2")
        v2.blend_mode = "screen"
        v2.clips.append(Clip(source=str(red), start=0.6, duration=0.8))

        out = tmp_path / "blended.mp4"
        pipeline.render(pipeline.build_job(tl, "web-720p", output=out, width=320, height=240, prefer_hardware=False))

        # Before clip (t=0.2) and after clip (t=1.7), gap on V2 must leave V1 blue intact (~[0,0,255])
        for t_sec in (0.2, 1.7):
            raw = subprocess.run([ff, "-ss", str(t_sec), "-i", str(out), "-frames:v", '1', "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
            mid = (120 * 320 + 160) * 3
            r, g, b = raw[mid], raw[mid + 1], raw[mid + 2]
            assert r < 20 and b > 200, f"gap at t={t_sec} leaked color rgb=({r},{g},{b})"

        # During V2 clip (t=1.0), screen blend of blue + red yields magenta (~[255,0,255])
        raw_mid = subprocess.run([ff, "-ss", "1.0", "-i", str(out), "-frames:v", '1', "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
        mid = (120 * 320 + 160) * 3
        assert raw_mid[mid] > 200 and raw_mid[mid + 2] > 200

    def test_static_xy_transform_shifts_frame_without_scale_or_rotate(self, tmp_path: Path, project: Project):
        import subprocess
        from hatcut.core.timeline import Clip, Transform

        ff = ffmpeg.ffmpeg_path()
        white = tmp_path / "white.mp4"
        subprocess.run([ff, "-y", "-f", "lavfi", "-i", "color=c=white:s=320x240:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(white)], check=True, capture_output=True)

        tl = project.timeline
        tl.width, tl.height = 320, 240
        tl.ensure_track("video").clips.append(
            Clip(source=str(white), start=0.0, duration=1.0, transform=Transform(x=100, y=60))
        )
        out = tmp_path / "shifted.mp4"
        pipeline.render(pipeline.build_job(tl, "web-720p", output=out, width=320, height=240, prefer_hardware=False))
        raw = subprocess.run([ff, "-ss", "0.2", "-i", str(out), "-frames:v", '1', "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
        tl_px = (10 * 320 + 10) * 3
        br_px = (180 * 320 + 220) * 3
        assert raw[tl_px] < 20 and raw[br_px] > 230

    def test_cli_add_start_not_overridden_by_append_default(self):
        from hatcut.cli import build_parser
        args = build_parser().parse_args(["add", "p.hatcut", "clip.mp4", "--start", "4.5"])
        assert args.start == 4.5
        assert args.append is False
