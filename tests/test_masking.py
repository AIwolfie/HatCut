"""Tests for shape masking, mirror masking, custom polygon masking, and keyframing."""

from __future__ import annotations

import subprocess
from pathlib import Path
import pytest

from hatcut import ffmpeg
from hatcut.core.effects import EffectContext, build_all, get
from hatcut.core.media import probe
from hatcut.core.project import Project
from hatcut.render import pipeline

pytestmark = pytest.mark.usefixtures("media_dir")


def _sample_rgb(video_path: Path, x: int, y: int, at: float = 0.0) -> tuple[int, int, int]:
    """Extract a single RGB pixel triple from a rendered video at timestamp ``at``."""
    res = subprocess.run(
        [
            ffmpeg.ffmpeg_path(), "-v", "error", "-ss", f"{at:.3f}",
            "-i", str(video_path), "-frames:v", "1",
            "-vf", f"format=rgb24,crop=1:1:{x}:{y}",
            "-f", "rawvideo", "pipe:1",
        ],
        check=True,
        capture_output=True,
    )
    raw = res.stdout[:3]
    assert len(raw) == 3, f"expected 3 RGB bytes at ({x}, {y}) t={at}, got {len(raw)}"
    return raw[0], raw[1], raw[2]


def _make_solid_clip(path: Path, color: str, *, size: str = "320x240", duration: float = 2.0) -> Path:
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(), "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={duration}:r=30",
            "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


class TestMaskBuilders:
    def test_rectangle_mask_default(self):
        spec = get("rectangle_mask")
        ctx = EffectContext(duration=5.0, width=1920, height=1080)
        params = spec.normalise({})
        filt = spec.builder(params, ctx)
        assert "format=rgba" in filt
        assert "geq=" in filt
        assert "if(" in filt

    def test_rectangle_mask_rounded_and_feathered(self):
        spec = get("rectangle_mask")
        ctx = EffectContext(duration=5.0, width=1920, height=1080)
        params = spec.normalise({"round": 0.2, "feathering": 15.0, "inverted": True})
        filt = spec.builder(params, ctx)
        assert "gblur=sigma=15.00:planes=8" in filt
        assert "if(" in filt

    def test_ellipse_mask_with_rotation(self):
        spec = get("ellipse_mask")
        ctx = EffectContext(duration=5.0, width=1920, height=1080)
        params = spec.normalise({"cx": 0.5, "cy": 0.5, "rx": 0.4, "ry": 0.2, "rotation": 45.0, "feathering": 10.0})
        filt = spec.builder(params, ctx)
        assert "format=rgba" in filt
        assert "hypot(" in filt
        assert "gblur=sigma=10.00:planes=8" in filt

    def test_freeform_mask_and_triangulation(self):
        spec = get("freeform_mask")
        ctx = EffectContext(duration=5.0, width=1000, height=1000)
        points = [
            {"x": 0.2, "y": 0.2},
            {"x": 0.5, "y": 0.1},
            {"x": 0.8, "y": 0.3},
            {"x": 0.7, "y": 0.8},
            {"x": 0.3, "y": 0.7},
        ]
        params = spec.normalise({"points": points, "feathering": 8.0, "inverted": False})
        filt = spec.builder(params, ctx)
        assert "format=rgba" in filt
        assert "geq=" in filt
        assert "gblur=sigma=8.00:planes=8" in filt

    def test_freeform_mask_keyframed_points(self):
        ctx = EffectContext(duration=4.0, width=1000, height=1000)
        effects = [{
            "type": "freeform_mask",
            "params": {
                "points": [
                    {"x": 0.2, "y": 0.2}, {"x": 0.5, "y": 0.2},
                    {"x": 0.5, "y": 0.5}, {"x": 0.2, "y": 0.5},
                ],
            },
            "keyframes": [
                {"time": 0.0, "params": {"points": [
                    {"x": 0.1, "y": 0.1}, {"x": 0.4, "y": 0.1},
                    {"x": 0.4, "y": 0.4}, {"x": 0.1, "y": 0.4},
                ]}},
                {"time": 2.0, "params": {"points": [
                    {"x": 0.6, "y": 0.6}, {"x": 0.9, "y": 0.6},
                    {"x": 0.9, "y": 0.9}, {"x": 0.6, "y": 0.9},
                ]}},
            ],
        }]
        filters = build_all(effects, ctx)
        assert len(filters) == 1
        assert "st(0," in filters[0]
        assert "if(lt(T," in filters[0]

    def test_polygon_mask_clamping(self):
        spec = get("polygon_mask")
        params = spec.normalise({
            "points": [(-0.5, 0.2), (1.5, 0.8), {"x": 0.5, "y": 0.5}],
            "feathering": -10,
        })
        assert len(params["points"]) == 3
        assert params["points"][0]["x"] == 0.0
        assert params["points"][1]["x"] == 1.0
        assert params["feathering"] == 0.0

    def test_linear_mask_builder(self):
        spec = get("linear_mask")
        ctx = EffectContext(duration=5.0, width=1920, height=1080)
        params = spec.normalise({"x": 0.5, "y": 0.5, "angle": 45.0, "feathering": 10.0, "inverted": True})
        filt = spec.builder(params, ctx)
        assert "format=rgba" in filt
        assert "geq=" in filt
        assert "gte(" in filt
        assert "gblur=sigma=10.00:planes=8" in filt

    def test_mirror_mask_builder_and_keyframes(self):
        spec = get("mirror_mask")
        ctx = EffectContext(duration=4.0, width=1280, height=720)
        params = spec.normalise({"cx": 0.5, "cy": 0.5, "size": 0.3, "angle": 0.0, "feathering": 6.0})
        filt = spec.builder(params, ctx)
        assert "format=rgba" in filt
        assert "lte(abs(" in filt
        assert "gblur=sigma=6.00:planes=8" in filt

        filters = build_all([{
            "type": "mirror_mask",
            "params": {"cx": 0.5, "cy": 0.5, "size": 0.2, "angle": 0.0},
            "keyframes": [
                {"time": 0.0, "params": {"size": 0.2, "angle": 0.0}},
                {"time": 2.0, "params": {"size": 0.6, "angle": 45.0}},
            ],
        }], ctx)
        assert len(filters) == 1
        assert "if(lt(T," in filters[0]

    def test_keyframe_mask_builder(self):
        ctx = EffectContext(duration=5.0, width=1920, height=1080)
        effects = [{
            "type": "rectangle_mask",
            "params": {"x": 0.2, "y": 0.2, "w": 0.6, "h": 0.6},
            "keyframes": [
                {"time": 0.0, "params": {"x": 0.1, "y": 0.1}},
                {"time": 2.5, "params": {"x": 0.4, "y": 0.3}},
            ],
        }]
        filters = build_all(effects, ctx)
        assert len(filters) == 1
        assert "T" in filters[0]
        assert "if(lt(T," in filters[0]

    def test_masks_run_after_color_effects_preserving_alpha(self):
        ctx = EffectContext(duration=3.0, width=1280, height=720)
        effects = [
            {"type": "rectangle_mask", "params": {"x": 0.2, "y": 0.2, "w": 0.6, "h": 0.6}},
            {"type": "preset_look", "params": {"look": "vintage", "intensity": 1.0}},
        ]
        filters = build_all(effects, ctx)
        assert len(filters) == 2
        assert "colorbalance" in filters[0]
        assert "geq=" in filters[1]


@pytest.mark.slow
class TestMaskRendering:
    def test_render_base_track_rectangle_mask_cuts_outside_to_black(self, tmp_path: Path):
        src = _make_solid_clip(tmp_path / "red.mp4", "red")
        project = Project.new("rect_v1", width=320, height=240, fps=30)
        video, _ = project.add_media(src, start=0.0)
        video.effects.append({
            "type": "rectangle_mask",
            "params": {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5, "round": 0.1, "feathering": 0.0},
        })

        output = tmp_path / "masked_rect.mp4"
        job = pipeline.build_job(project.timeline, "web-720p", width=320, height=240, output=output, prefer_hardware=False)
        pipeline.render(job)

        assert output.exists() and output.stat().st_size > 0
        assert probe(output).has_video
        r_out, _, _ = _sample_rgb(output, 10, 10)
        r_in, _, _ = _sample_rgb(output, 160, 120)
        assert r_out < 15
        assert r_in > 220

    def test_render_ellipse_mask(self, tmp_path: Path, project: Project, wide):
        project.path = tmp_path / "p.hatcut"
        video, _ = project.add_media(wide, start=0.0)
        video.effects.append({
            "type": "ellipse_mask",
            "params": {"cx": 0.5, "cy": 0.5, "rx": 0.3, "ry": 0.3, "rotation": 30.0, "feathering": 4.0},
        })

        output = tmp_path / "masked_ellipse.mp4"
        job = pipeline.build_job(project.timeline, "preview", output=output, prefer_hardware=False)
        pipeline.render(job)

        assert output.exists() and output.stat().st_size > 0
        assert probe(output).has_video

    def test_render_linear_mask_horizontal_zero_angle(self, tmp_path: Path):
        src = _make_solid_clip(tmp_path / "red.mp4", "red")
        project = Project.new("linear_v1", width=320, height=240, fps=30)
        video, _ = project.add_media(src, start=0.0)
        video.effects.append({
            "type": "linear_mask",
            "params": {"x": 0.5, "y": 0.5, "angle": 0.0, "feathering": 0.0, "inverted": False},
        })

        output = tmp_path / "masked_linear.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "web-720p", width=320, height=240, output=output, prefer_hardware=False))
        r_top, _, _ = _sample_rgb(output, 160, 40)
        r_bot, _, _ = _sample_rgb(output, 160, 200)
        assert r_top < 15
        assert r_bot > 220

    def test_render_mirror_mask_band(self, tmp_path: Path):
        src = _make_solid_clip(tmp_path / "red.mp4", "red")
        project = Project.new("mirror_v1", width=320, height=240, fps=30)
        video, _ = project.add_media(src, start=0.0)
        video.effects.append({
            "type": "mirror_mask",
            "params": {"cx": 0.5, "cy": 0.5, "size": 0.4, "angle": 0.0, "feathering": 0.0, "inverted": False},
        })

        output = tmp_path / "masked_mirror.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "web-720p", width=320, height=240, output=output, prefer_hardware=False))
        r_top, _, _ = _sample_rgb(output, 160, 15)
        r_mid, _, _ = _sample_rgb(output, 160, 120)
        r_bot, _, _ = _sample_rgb(output, 160, 225)
        assert r_top < 15
        assert r_mid > 220
        assert r_bot < 15

    def test_render_keyframe_animated_freeform_mask(self, tmp_path: Path):
        src = _make_solid_clip(tmp_path / "red.mp4", "red", duration=2.0)
        project = Project.new("anim_custom", width=320, height=240, fps=30)
        video, _ = project.add_media(src, start=0.0)
        video.effects.append({
            "type": "freeform_mask",
            "params": {
                "points": [
                    {"x": 0.05, "y": 0.1}, {"x": 0.35, "y": 0.1},
                    {"x": 0.35, "y": 0.9}, {"x": 0.05, "y": 0.9},
                ],
                "feathering": 0.0,
                "inverted": False,
            },
            "keyframes": [
                {"time": 0.0, "params": {"points": [
                    {"x": 0.05, "y": 0.1}, {"x": 0.35, "y": 0.1},
                    {"x": 0.35, "y": 0.9}, {"x": 0.05, "y": 0.9},
                ]}},
                {"time": 1.5, "params": {"points": [
                    {"x": 0.65, "y": 0.1}, {"x": 0.95, "y": 0.1},
                    {"x": 0.95, "y": 0.9}, {"x": 0.65, "y": 0.9},
                ]}},
            ],
        })

        output = tmp_path / "masked_custom_anim.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "web-720p", width=320, height=240, output=output, prefer_hardware=False))

        r_left_0, _, _ = _sample_rgb(output, 64, 120, at=0.05)
        r_right_0, _, _ = _sample_rgb(output, 256, 120, at=0.05)
        r_left_1, _, _ = _sample_rgb(output, 64, 120, at=1.65)
        r_right_1, _, _ = _sample_rgb(output, 256, 120, at=1.65)
        assert r_left_0 > 220 and r_right_0 < 15
        assert r_left_1 < 15 and r_right_1 > 220

    def test_render_overlay_track_custom_mask_reveals_base(self, tmp_path: Path):
        bg = _make_solid_clip(tmp_path / "blue.mp4", "blue", duration=1.5)
        fg = _make_solid_clip(tmp_path / "red.mp4", "red", duration=1.5)
        project = Project.new("overlay_mask", width=320, height=240, fps=30)
        project.add_media(bg, start=0.0)
        v2 = project.timeline.add_track("video", "V2")
        fg_clip, _ = project.add_media(fg, start=0.0, with_audio=False, track_id=v2.id)
        assert fg_clip is not None
        fg_clip.effects.append({
            "type": "freeform_mask",
            "params": {
                "points": [
                    {"x": 0.3, "y": 0.2}, {"x": 0.7, "y": 0.2},
                    {"x": 0.7, "y": 0.8}, {"x": 0.3, "y": 0.8},
                ],
                "feathering": 0.0,
                "inverted": False,
            },
        })

        output = tmp_path / "overlay_composite.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "web-720p", width=320, height=240, output=output, prefer_hardware=False))

        outside = _sample_rgb(output, 20, 20)
        inside = _sample_rgb(output, 160, 120)
        # Outside V2 mask shows blue V1 track; inside V2 mask shows red V2 track.
        assert outside[2] > 210 and outside[0] < 25
        assert inside[0] > 210 and inside[2] < 25

    def test_render_base_track_static_freeform_mask_inverted(self, tmp_path: Path):
        src = _make_solid_clip(tmp_path / "red.mp4", "red", duration=1.0)
        project = Project.new("static_freeform_inv", width=320, height=240, fps=30)
        video, _ = project.add_media(src, start=0.0)
        video.effects.append({
            "type": "freeform_mask",
            "params": {
                "points": [
                    {"x": 0.3, "y": 0.25}, {"x": 0.7, "y": 0.2},
                    {"x": 0.75, "y": 0.8}, {"x": 0.25, "y": 0.75},
                ],
                "feathering": 0.0,
                "inverted": True,
            },
        })

        output = tmp_path / "static_freeform_inv.mp4"
        pipeline.render(pipeline.build_job(project.timeline, "web-720p", width=320, height=240, output=output, prefer_hardware=False))
        corner = _sample_rgb(output, 15, 15)
        hole = _sample_rgb(output, 160, 120)
        assert corner[0] > 220
        assert hole[0] < 15
