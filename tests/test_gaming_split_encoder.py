import subprocess
import pytest
from unittest.mock import patch, MagicMock
from scripts import gaming_split

def test_get_best_encoder_nvenc_success():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=" V....D h264_nvenc NVIDIA NVENC H.264 encoder\n")
        mock_probe = MagicMock(returncode=0)
        mock_run.side_effect = [mock_encoders, mock_probe]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "h264_nvenc"
        assert preset == "p4"
        assert extra_args == ["-rc", "vbr", "-cq", "23", "-b:v", "0"]
        assert "5M" not in extra_args
        probe_cmd = mock_run.call_args_list[1].args[0]
        probe_kwargs = mock_run.call_args_list[1].kwargs
        assert "s=256x256" in " ".join(probe_cmd)
        assert "64x64" not in " ".join(probe_cmd)
        assert "-frames:v" in probe_cmd and probe_cmd[probe_cmd.index("-frames:v") + 1] == "1"
        assert "-hide_banner" in probe_cmd
        assert "-loglevel" in probe_cmd and probe_cmd[probe_cmd.index("-loglevel") + 1] == "error"
        assert probe_kwargs.get("timeout") == 10

def test_get_best_encoder_fallback_on_probe_failure():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=" V....D h264_nvenc NVIDIA NVENC H.264 encoder\n")
        mock_run.side_effect = [mock_encoders, subprocess.CalledProcessError(255, ["ffmpeg"])]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "libx264"
        assert preset == "ultrafast"


def test_get_best_encoder_nvenc_fails_checks_amf_and_qsv():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=" V....D h264_nvenc NVIDIA NVENC H.264 encoder\n V....D h264_amf AMD AMF H.264 encoder\n")
        mock_nvenc_fail = subprocess.CalledProcessError(255, ["ffmpeg"], stderr=b"nvenc unavailable")
        mock_amf_ok = MagicMock(returncode=0)
        mock_run.side_effect = [mock_encoders, mock_nvenc_fail, mock_amf_ok]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "h264_amf"
        assert preset == "speed"
        assert mock_run.call_count == 3
        amf_cmd = mock_run.call_args_list[2].args[0]
        assert amf_cmd[amf_cmd.index("-c:v") + 1] == "h264_amf"
        assert "s=256x256" in " ".join(amf_cmd)
        assert mock_run.call_args_list[2].kwargs.get("timeout") == 10

def test_get_best_encoder_nvenc_fails_checks_qsv_when_no_amf():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=" V....D h264_nvenc NVIDIA NVENC H.264 encoder\n V....D h264_qsv Intel QuickSync H.264 encoder\n")
        mock_nvenc_fail = subprocess.CalledProcessError(255, ["ffmpeg"], stderr=b"nvenc unavailable")
        mock_qsv_ok = MagicMock(returncode=0)
        mock_run.side_effect = [mock_encoders, mock_nvenc_fail, mock_qsv_ok]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "h264_qsv"
        assert preset == "veryfast"
        assert mock_run.call_count == 3
        qsv_cmd = mock_run.call_args_list[2].args[0]
        assert qsv_cmd[qsv_cmd.index("-c:v") + 1] == "h264_qsv"
        assert "s=256x256" in " ".join(qsv_cmd)
        assert mock_run.call_args_list[2].kwargs.get("timeout") == 10
def test_build_manual_crop_filter_defaults_to_bicubic():
    filt = gaming_split.build_manual_crop_filter(
        crop_box=gaming_split.DEFAULT_MANUAL_CROP_BOX,
        src_w=1920,
        src_h=1080
    )
    assert "flags=bicubic" in filt
    assert "flags=lanczos" not in filt

def test_render_manual_crop_clip_recovers_from_hardware_encoder_failure(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "-c:v" in cmd:
            idx = cmd.index("-c:v")
            if cmd[idx + 1] == "h264_nvenc":
                raise subprocess.CalledProcessError(255, cmd, stderr="NVENC failed")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_manual_crop_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert gaming_split._CACHED_ENCODER[0] == "libx264"
        # Confirm retry with libx264 occurred
        assert any("-c:v" in c and c[c.index("-c:v") + 1] == "libx264" for c in commands_executed)

def test_get_best_encoder_caches_result():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=" V....D h264_nvenc NVIDIA NVENC H.264 encoder\n")
        mock_probe = MagicMock(returncode=0)
        mock_run.side_effect = [mock_encoders, mock_probe]

        enc1 = gaming_split.get_best_encoder()
        enc2 = gaming_split.get_best_encoder()

        assert enc1 == enc2
        # Should only run subprocess twice (encoders + probe), not 4 times
        assert mock_run.call_count == 2

def test_get_best_encoder_amf_detection():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=" V....D h264_amf AMD AMF H.264 encoder\n")
        mock_run.side_effect = [mock_encoders, MagicMock(returncode=0)]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "h264_amf"
        assert preset == "speed"
        assert mock_run.call_count == 2
        probe_cmd = mock_run.call_args_list[1].args[0]
        assert "s=256x256" in " ".join(probe_cmd)
        assert "64x64" not in " ".join(probe_cmd)

def test_get_best_encoder_qsv_detection():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=" V....D h264_qsv Intel QuickSync H.264 encoder\n")
        mock_run.side_effect = [mock_encoders, MagicMock(returncode=0)]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "h264_qsv"
        assert preset == "veryfast"
        assert mock_run.call_count == 2
        probe_cmd = mock_run.call_args_list[1].args[0]
        assert "s=256x256" in " ".join(probe_cmd)
        assert "64x64" not in " ".join(probe_cmd)


@pytest.mark.parametrize("hw_codec", ["h264_amf", "h264_qsv"])
@pytest.mark.parametrize(
    "probe_failure",
    [
        subprocess.CalledProcessError(171, ["ffmpeg"], stderr=b"exit 171 init failed"),
        MagicMock(returncode=171, stderr=b"nonzero exit 171"),
        subprocess.TimeoutExpired(["ffmpeg"], 10, stderr=b"probe timed out"),
    ],
)
def test_get_best_encoder_rejects_unprobed_amf_qsv_on_failure(hw_codec, probe_failure, capsys):
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(stdout=f" V....D {hw_codec} HW encoder\n")
        mock_run.side_effect = [mock_encoders, probe_failure]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "libx264"
        assert preset == "ultrafast"
        assert gaming_split._CACHED_ENCODER == ("libx264", "ultrafast", ["-crf", "18"])
        assert mock_run.call_count == 2
        probe_cmd = mock_run.call_args_list[1].args[0]
        assert probe_cmd[probe_cmd.index("-c:v") + 1] == hw_codec
        assert "s=256x256" in " ".join(probe_cmd)
        assert "64x64" not in " ".join(probe_cmd)
        out = capsys.readouterr().out
        assert "[WARN]" in out
        assert hw_codec in out


def test_get_best_encoder_all_hw_probes_fail_falls_back_to_libx264(capsys):
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run") as mock_run:
        mock_encoders = MagicMock(
            stdout=(
                " V....D h264_nvenc NVIDIA NVENC\n"
                " V....D h264_amf AMD AMF\n"
                " V....D h264_qsv Intel QSV\n"
            )
        )
        long_stderr = ("x" * 350).encode("utf-8")
        mock_run.side_effect = [
            mock_encoders,
            subprocess.CalledProcessError(1, ["ffmpeg"], stderr=long_stderr),
            subprocess.CalledProcessError(171, ["ffmpeg"], stderr=b"amf init err"),
            subprocess.TimeoutExpired(["ffmpeg"], 10, stderr=b"qsv timeout"),
        ]

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert (codec, preset, extra_args) == ("libx264", "ultrafast", ["-crf", "18"])
        assert mock_run.call_count == 4
        out = capsys.readouterr().out
        assert "[WARN]" in out
        assert "h264_nvenc" in out
        assert "h264_amf" in out
        assert "h264_qsv" in out
        assert "..." in out
        assert "x" * 250 not in out

def test_get_best_encoder_ffmpeg_not_found():
    with patch("scripts.gaming_split._CACHED_ENCODER", None), \
         patch("subprocess.run", side_effect=FileNotFoundError("ffmpeg not found")):

        codec, preset, extra_args = gaming_split.get_best_encoder()
        assert codec == "libx264"
        assert preset == "ultrafast"

def test_build_gaming_split_filter_defaults_to_bicubic():
    filt = gaming_split.build_gaming_split_filter(
        facecam_box=gaming_split.DEFAULT_FACECAM_BOX,
        gameplay_box=gaming_split.DEFAULT_GAMEPLAY_BOX,
        src_w=1920,
        src_h=1080
    )
    assert "flags=bicubic" in filt
    assert "flags=lanczos" not in filt

def test_build_gaming_split_filter_custom_scale_flags():
    filt = gaming_split.build_gaming_split_filter(
        facecam_box=gaming_split.DEFAULT_FACECAM_BOX,
        gameplay_box=gaming_split.DEFAULT_GAMEPLAY_BOX,
        src_w=1920,
        src_h=1080,
        scale_flags="bilinear"
    )
    assert "flags=bilinear" in filt
    assert "flags=bicubic" not in filt

def test_render_manual_crop_clip_audio_copy_fails_falls_back_to_aac(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        # audio copy fails
        if "-c:a" in cmd and cmd[cmd.index("-c:a") + 1] == "copy":
            raise subprocess.CalledProcessError(1, cmd, stderr="Cannot copy audio")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("libx264", "ultrafast", ["-crf", "18"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_manual_crop_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        # Confirm fallback to aac occurred
        assert any("-c:a" in c and c[c.index("-c:a") + 1] == "aac" for c in commands_executed)

def test_render_gaming_split_clip_uses_best_encoder(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 1
        cmd = commands_executed[0]
        assert "-c:v" in cmd
        assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
        assert "-preset" in cmd
        assert cmd[cmd.index("-preset") + 1] == "p4"
        assert "-rc" in cmd
        assert cmd[cmd.index("-rc") + 1] == "vbr"
        assert "-cq" in cmd
        assert cmd[cmd.index("-cq") + 1] == "23"
        assert "-b:v" in cmd
        assert cmd[cmd.index("-b:v") + 1] == "0"

def test_render_gaming_split_clip_recovers_from_hardware_encoder_failure(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "-c:v" in cmd:
            idx = cmd.index("-c:v")
            if cmd[idx + 1] == "h264_nvenc":
                raise subprocess.CalledProcessError(255, cmd, stderr="NVENC failed")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert gaming_split._CACHED_ENCODER[0] == "libx264"
        assert any("-c:v" in c and c[c.index("-c:v") + 1] == "libx264" for c in commands_executed)

def test_render_gaming_split_clip_audio_copy_fails_falls_back_to_aac(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "-c:a" in cmd and cmd[cmd.index("-c:a") + 1] == "copy":
            raise subprocess.CalledProcessError(1, cmd, stderr="Cannot copy audio")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("libx264", "ultrafast", ["-crf", "18"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert any("-c:a" in c and c[c.index("-c:a") + 1] == "aac" for c in commands_executed)

def test_render_gaming_split_clip_hardware_failure_and_audio_copy_failure(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        # Fail if using hardware encoder
        if "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] == "h264_nvenc":
            raise subprocess.CalledProcessError(255, cmd, stderr="NVENC failed")
        # Fail if copying audio under CPU
        if "-c:a" in cmd and cmd[cmd.index("-c:a") + 1] == "copy":
            raise subprocess.CalledProcessError(1, cmd, stderr="Cannot copy audio")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 3
        # Run 1: nvenc + copy
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[0][commands_executed[0].index("-c:a") + 1] == "copy"
        # Run 2: libx264 + copy
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "libx264"
        assert commands_executed[1][commands_executed[1].index("-c:a") + 1] == "copy"
        # Run 3: libx264 + aac
        assert commands_executed[2][commands_executed[2].index("-c:v") + 1] == "libx264"
        assert commands_executed[2][commands_executed[2].index("-c:a") + 1] == "aac"


def test_render_gaming_split_clip_single_pass_with_encoder(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"
    sub_file = tmp_path / "subs.ass"
    sub_file.write_text("subs")

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is True
        assert len(commands_executed) == 1
        cmd = commands_executed[0]
        assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
        assert "[v_out]" in cmd



def test_render_gaming_split_clip_single_pass_nvenc_failure_retries_libx264(tmp_path):
    import subprocess
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"
    sub_file = tmp_path / "subs.ass"
    sub_file.write_text("subs")

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "h264_nvenc" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr=b"NVENC init failed")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])),          patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)),          patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is True
        assert len(commands_executed) == 2
        # First attempt: h264_nvenc with subtitles [v_out]
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert "[v_out]" in commands_executed[0]
        # Second attempt: libx264 fallback with subtitles [v_out]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "libx264"
        assert "[v_out]" in commands_executed[1]


def test_get_best_hwaccel_cuda_success():
    with patch("scripts.gaming_split._CACHED_HWACCEL", None), \
         patch("subprocess.run") as mock_run:
        mock_hwaccels = MagicMock(stdout="Hardware acceleration methods:\ncuda\ndxva2\n")
        mock_probe = MagicMock(returncode=0)
        mock_run.side_effect = [mock_hwaccels, mock_probe]

        hw = gaming_split.get_best_hwaccel()
        assert hw == ["-hwaccel", "cuda"]
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")
        # Returns a fresh copy; mutating it must not mutate the cache
        hw.append("mutated")
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")
        assert gaming_split.get_best_hwaccel() == ["-hwaccel", "cuda"]
        # Runtime probe must use -init_hw_device cuda (not -hwaccel cuda on lavfi)
        probe_cmd = mock_run.call_args_list[1].args[0]
        assert "-init_hw_device" in probe_cmd
        assert probe_cmd[probe_cmd.index("-init_hw_device") + 1] == "cuda"
        assert "-hwaccel" not in probe_cmd
        assert "s=256x256" in " ".join(probe_cmd)
        assert "64x64" not in " ".join(probe_cmd)


def test_get_best_hwaccel_caches_result():
    with patch("scripts.gaming_split._CACHED_HWACCEL", None), \
         patch("subprocess.run") as mock_run:
        mock_hwaccels = MagicMock(stdout="Hardware acceleration methods:\ncuda\n")
        mock_probe = MagicMock(returncode=0)
        mock_run.side_effect = [mock_hwaccels, mock_probe]

        hw1 = gaming_split.get_best_hwaccel()
        hw2 = gaming_split.get_best_hwaccel()

        assert hw1 == hw2 == ["-hwaccel", "cuda"]
        assert mock_run.call_count == 2


@pytest.mark.parametrize(
    "side_effect,expected_calls",
    [
        ([MagicMock(stdout="Hardware acceleration methods:\ndxva2\nqsv\n")], 1),
        ([MagicMock(stdout="Hardware acceleration methods:\ncuda_fake\n")], 1),
        (
            [
                MagicMock(stdout="Hardware acceleration methods:\ncuda\n"),
                subprocess.CalledProcessError(1, ["ffmpeg"]),
            ],
            2,
        ),
        (FileNotFoundError("ffmpeg not found"), 1),
        (subprocess.TimeoutExpired(["ffmpeg"], 10), 1),
    ],
)
def test_get_best_hwaccel_absent_or_probe_failure(side_effect, expected_calls):
    with patch("scripts.gaming_split._CACHED_HWACCEL", None), \
         patch("subprocess.run", side_effect=side_effect) as mock_run:
        assert gaming_split.get_best_hwaccel() == []
        assert gaming_split._CACHED_HWACCEL == ()
        assert mock_run.call_count == expected_calls


def test_render_gaming_split_clip_uses_hwaccel_before_input(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 1
        cmd = commands_executed[0]
        assert cmd.index("-hwaccel") + 1 == cmd.index("cuda") < cmd.index("-i")
        assert "-hwaccel_output_format" not in cmd
        assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"


def test_render_manual_crop_clip_uses_hwaccel_before_input(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_manual_crop_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 1
        cmd = commands_executed[0]
        assert cmd.index("-hwaccel") + 1 == cmd.index("cuda") < cmd.index("-i")
        assert "-hwaccel_output_format" not in cmd
        assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"


def test_render_gaming_split_clip_hwaccel_failure_falls_back_cpu_decode_keeps_nvenc(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "-hwaccel" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr="NVDEC unsupported")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 2
        assert "-hwaccel" in commands_executed[0]
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert "-hwaccel" not in commands_executed[1]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "h264_nvenc"
        assert gaming_split._CACHED_ENCODER[0] == "h264_nvenc"
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")


def test_render_manual_crop_clip_hwaccel_failure_falls_back_cpu_decode_keeps_nvenc(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "-hwaccel" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr="NVDEC unsupported")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_manual_crop_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 2
        assert "-hwaccel" in commands_executed[0]
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert "-hwaccel" not in commands_executed[1]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "h264_nvenc"
        assert gaming_split._CACHED_ENCODER[0] == "h264_nvenc"
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")


def test_render_gaming_split_clip_hwaccel_and_nvenc_both_fail_falls_back_libx264(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "-hwaccel" in cmd or "h264_nvenc" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr="NVENC failed")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 3
        # Call 1: cuda + nvenc + copy
        assert "-hwaccel" in commands_executed[0]
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[0][commands_executed[0].index("-c:a") + 1] == "copy"
        # Call 2: CPU + nvenc + copy
        assert "-hwaccel" not in commands_executed[1]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[1][commands_executed[1].index("-c:a") + 1] == "copy"
        # Call 3: CPU + libx264 + copy
        assert "-hwaccel" not in commands_executed[2]
        assert commands_executed[2][commands_executed[2].index("-c:v") + 1] == "libx264"
        assert commands_executed[2][commands_executed[2].index("-c:a") + 1] == "copy"
        assert gaming_split._CACHED_ENCODER[0] == "libx264"
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")


def test_render_manual_crop_clip_all_fallbacks_fail_raises(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        raise subprocess.CalledProcessError(1, cmd, stderr="FFmpeg failed")

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        with pytest.raises(subprocess.CalledProcessError):
            gaming_split.render_manual_crop_clip(str(in_video), str(out_video))

        assert len(commands_executed) == 4
        # Call 1: cuda + nvenc + copy
        assert "-hwaccel" in commands_executed[0]
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[0][commands_executed[0].index("-c:a") + 1] == "copy"
        # Call 2: CPU + nvenc + copy
        assert "-hwaccel" not in commands_executed[1]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[1][commands_executed[1].index("-c:a") + 1] == "copy"
        # Call 3: CPU + libx264 + copy
        assert "-hwaccel" not in commands_executed[2]
        assert commands_executed[2][commands_executed[2].index("-c:v") + 1] == "libx264"
        assert commands_executed[2][commands_executed[2].index("-c:a") + 1] == "copy"
        # Call 4: CPU + libx264 + aac
        assert "-hwaccel" not in commands_executed[3]
        assert commands_executed[3][commands_executed[3].index("-c:v") + 1] == "libx264"
        assert commands_executed[3][commands_executed[3].index("-c:a") + 1] == "aac"


def test_render_gaming_split_clip_single_pass_subs_with_hwaccel(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"
    sub_file = tmp_path / "subs.ass"
    sub_file.write_text("subs")

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is True
        assert len(commands_executed) == 1
        cmd = commands_executed[0]
        assert cmd.index("-hwaccel") + 1 == cmd.index("cuda") < cmd.index("-i")
        assert "-hwaccel_output_format" not in cmd
        assert "[v_out]" in cmd

    # Fallback path: hwaccel fails on single-pass subs -> retries CPU decode keeping NVENC & subtitles_burned=True
    commands_fallback = []
    def fake_hwaccel_fail(cmd, *args, **kwargs):
        commands_fallback.append(list(cmd))
        if "-hwaccel" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr="NVDEC failed")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_hwaccel_fail):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is True
        assert len(commands_fallback) == 2
        assert "-hwaccel" in commands_fallback[0]
        assert "-hwaccel" not in commands_fallback[1]
        assert commands_fallback[1][commands_fallback[1].index("-c:v") + 1] == "h264_nvenc"
        assert "[v_out]" in commands_fallback[1]

    # Subtitle filter failure path: non-NVENC error does NOT downgrade cached encoder; filt_no_sub still uses hwaccel & h264_nvenc
    commands_sub_fail = []
    def fake_sub_fail(cmd, *args, **kwargs):
        commands_sub_fail.append(list(cmd))
        if "[v_out]" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr="subtitle filter error")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_sub_fail):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is False
        last_cmd = commands_sub_fail[-1]
        assert last_cmd.index("-hwaccel") + 1 == last_cmd.index("cuda") < last_cmd.index("-i")
        assert last_cmd[last_cmd.index("-c:v") + 1] == "h264_nvenc"
        assert gaming_split._CACHED_ENCODER[0] == "h264_nvenc"
        assert "[stacked_v]" in last_cmd


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, ""),
        ("", ""),
        ("NVENC failed", "NVENC failed"),
        (b"OpenEncodeSessionEx failed", "OpenEncodeSessionEx failed"),
        (b"bad byte \xff here", "bad byte \ufffd here"),
    ],
)
def test_decode_stderr(raw, expected):
    assert gaming_split._decode_stderr(raw) == expected


@pytest.mark.parametrize(
    "stderr,expected",
    [
        (None, False),
        ("", False),
        ("subtitle filter error", False),
        ("FFmpeg failed", False),
        ("Cannot copy audio stream", False),
        ("No space left on device", False),
        ("NVENC failed: No space left on device", True),
        ("NVENC init failed", True),
        (b"OpenEncodeSessionEx failed", True),
        ("Cannot load libcuda.so.1", True),
        ("maximum number of simultaneous nvenc sessions", True),
        ("device out of memory", True),
        ("Error while opening encoder for output stream", True),
        ("Failed to initialize encoder", True),
        ("h264_amf error", True),
        ("h264_qsv init failed", True),
    ],
)
def test_is_nvenc_error(stderr, expected):
    assert gaming_split._is_nvenc_error(stderr) is expected


@pytest.mark.parametrize(
    "stderr,expected",
    [
        (None, False),
        ("", False),
        ("NVENC init failed", False),
        ("subtitle filter error", False),
        ("Unable to open /tmp/audio_clip/sub.ass", False),
        ("Stream #0:1: Audio: aac", False),
        ("Cannot copy audio", True),
        (b"Codec not currently supported in container", True),
        ("Could not write header for output file", True),
        ("tag mp4a incompatible", True),
        ("tag not found", True),
        ("Could not find tag for codec pcm_alaw", True),
        ("Unknown audio codec", True),
    ],
)
def test_is_audio_error(stderr, expected):
    assert gaming_split._is_audio_error(stderr) is expected


def test_render_gaming_split_clip_audio_copy_error_retries_aac_keeps_nvenc(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if cmd[cmd.index("-c:a") + 1] == "copy":
            raise subprocess.CalledProcessError(1, cmd, stderr="Could not write header: audio tag not found")
        return MagicMock(returncode=0)

    cached = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert len(commands_executed) == 2
        assert "-hwaccel" in commands_executed[0]
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[0][commands_executed[0].index("-c:a") + 1] == "copy"
        assert "-hwaccel" in commands_executed[1]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[1][commands_executed[1].index("-c:a") + 1] == "aac"
        assert gaming_split._CACHED_ENCODER == cached


def test_render_manual_crop_clip_non_nvenc_error_preserves_cached_encoder(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    cached = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=lambda cmd, *a, **kw: (_ for _ in ()).throw(subprocess.CalledProcessError(1, cmd, stderr="corrupt input moov atom"))):

        with pytest.raises(subprocess.CalledProcessError):
            gaming_split.render_manual_crop_clip(str(in_video), str(out_video))

        assert gaming_split._CACHED_ENCODER == cached


def test_render_gaming_split_clip_bytes_stderr_nvenc_demotes(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if cmd[cmd.index("-c:v") + 1] == "h264_nvenc":
            raise subprocess.CalledProcessError(1, cmd, stderr=b"OpenEncodeSessionEx failed")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ()), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert gaming_split._CACHED_ENCODER == ("libx264", "ultrafast", ["-crf", "18"])
        assert commands_executed[-1][commands_executed[-1].index("-c:v") + 1] == "libx264"


def test_render_gaming_split_clip_audio_error_then_nvenc_error_demotes(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        codec = cmd[cmd.index("-c:v") + 1]
        a_codec = cmd[cmd.index("-c:a") + 1]
        if codec == "h264_nvenc" and a_codec == "copy":
            raise subprocess.CalledProcessError(1, cmd, stderr="Cannot copy audio")
        if codec == "h264_nvenc" and a_codec == "aac":
            raise subprocess.CalledProcessError(1, cmd, stderr="NVENC init failed")
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert gaming_split._CACHED_ENCODER[0] == "libx264"
        assert len(commands_executed) == 4
        # Call 1: cuda + nvenc + copy (audio error)
        assert "-hwaccel" in commands_executed[0]
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[0][commands_executed[0].index("-c:a") + 1] == "copy"
        # Call 2: cuda + nvenc + aac (NVENC error)
        assert "-hwaccel" in commands_executed[1]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[1][commands_executed[1].index("-c:a") + 1] == "aac"
        # Call 3: cpu + nvenc + aac (no duplicate copy!)
        assert "-hwaccel" not in commands_executed[2]
        assert commands_executed[2][commands_executed[2].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[2][commands_executed[2].index("-c:a") + 1] == "aac"
        # Call 4: cpu + libx264 + aac (no duplicate copy!)
        assert "-hwaccel" not in commands_executed[3]
        assert commands_executed[3][commands_executed[3].index("-c:v") + 1] == "libx264"
        assert commands_executed[3][commands_executed[3].index("-c:a") + 1] == "aac"


def test_render_gaming_split_clip_suppresses_ffmpeg_banner_and_info(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        gaming_split.render_gaming_split_clip(str(in_video), str(out_video))

    assert len(commands_executed) == 1
    cmd = commands_executed[0]
    assert cmd[:5] == ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    assert cmd.index("-loglevel") < cmd.index("-i")


def test_render_manual_crop_clip_suppresses_ffmpeg_banner_and_info(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        gaming_split.render_manual_crop_clip(str(in_video), str(out_video))

    assert len(commands_executed) == 1
    cmd = commands_executed[0]
    assert cmd[:5] == ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    assert cmd.index("-loglevel") < cmd.index("-i")


def test_run_ffmpeg_with_fallbacks_libx264_hwaccel_audio_error_no_duplicate_aac(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []
    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        raise subprocess.CalledProcessError(1, cmd, stderr="Cannot copy stream")

    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("libx264", "ultrafast", ["-crf", "18"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        with pytest.raises(subprocess.CalledProcessError):
            gaming_split.render_manual_crop_clip(str(in_video), str(out_video))

    assert len(commands_executed) == 3
    assert "-hwaccel" in commands_executed[0]
    assert commands_executed[0][commands_executed[0].index("-c:a") + 1] == "copy"
    assert "-hwaccel" in commands_executed[1]
    assert commands_executed[1][commands_executed[1].index("-c:a") + 1] == "aac"
    assert "-hwaccel" not in commands_executed[2]
    assert commands_executed[2][commands_executed[2].index("-c:a") + 1] == "aac"


@pytest.mark.parametrize(
    "err_stderr",
    [
        "out of memory",
        b"out of memory",
        "incompatible client key",
        b"incompatible client key",
        "OpenEncodeSessionEx failed",
        b"OpenEncodeSessionEx failed",
        "Maximum number of simultaneous nvenc sessions reached",
        b"Maximum number of simultaneous nvenc sessions reached",
    ],
)
def test_nvenc_session_limit_retries_sequentially_and_keeps_nvenc(tmp_path, monkeypatch, err_stderr):
    monkeypatch.setattr(gaming_split, "_NVENC_FORCE_SERIAL", False)
    monkeypatch.setattr(gaming_split, "_NVENC_ACTIVE", 0)

    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"
    sub_file = tmp_path / "subs.ass"
    sub_file.write_text("subs")

    commands_executed = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if len(commands_executed) == 1:
            raise subprocess.CalledProcessError(1, cmd, stderr=err_stderr)
        return MagicMock(returncode=0)

    cached = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is True
        assert gaming_split._CACHED_ENCODER == cached
        assert gaming_split._NVENC_FORCE_SERIAL is True
        assert gaming_split._NVENC_ACTIVE == 0
        assert len(commands_executed) == 2
        assert commands_executed[0] == commands_executed[1]
        assert "-hwaccel" in commands_executed[1]
        assert "[v_out]" in commands_executed[1]
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "h264_nvenc"


def test_nvenc_session_limit_persistent_failure_retries_once_then_demotes_libx264(tmp_path, monkeypatch):
    monkeypatch.setattr(gaming_split, "_NVENC_FORCE_SERIAL", False)
    monkeypatch.setattr(gaming_split, "_NVENC_ACTIVE", 0)

    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if cmd[cmd.index("-c:v") + 1] == "h264_nvenc":
            raise subprocess.CalledProcessError(1, cmd, stderr="OpenEncodeSessionEx failed")
        return MagicMock(returncode=0)

    cached = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert gaming_split._CACHED_ENCODER == ("libx264", "ultrafast", ["-crf", "18"])
        assert gaming_split._NVENC_FORCE_SERIAL is True
        assert gaming_split._NVENC_ACTIVE == 0
        # Call 1: cuda+nvenc+copy; Call 2: retry cuda+nvenc+copy; Call 3: cpu+nvenc+copy (no 2nd session retry); Call 4: cpu+libx264+copy
        assert len(commands_executed) == 4
        assert commands_executed[0] == commands_executed[1]
        assert "-hwaccel" in commands_executed[0]
        assert "-hwaccel" not in commands_executed[2]
        assert commands_executed[2][commands_executed[2].index("-c:v") + 1] == "h264_nvenc"
        assert "-hwaccel" not in commands_executed[3]
        assert commands_executed[3][commands_executed[3].index("-c:v") + 1] == "libx264"


def test_non_nvenc_out_of_memory_does_not_trigger_nvenc_serial(tmp_path, monkeypatch):
    monkeypatch.setattr(gaming_split, "_NVENC_FORCE_SERIAL", False)
    monkeypatch.setattr(gaming_split, "_NVENC_ACTIVE", 0)

    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        raise subprocess.CalledProcessError(1, cmd, stderr="out of memory")

    with patch("scripts.gaming_split._CACHED_HWACCEL", ()), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("libx264", "ultrafast", ["-crf", "18"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        with pytest.raises(subprocess.CalledProcessError):
            gaming_split.render_manual_crop_clip(str(in_video), str(out_video))

        assert gaming_split._NVENC_FORCE_SERIAL is False
        assert gaming_split._NVENC_ACTIVE == 0
        # Only normal copy -> aac fallback on libx264, no NVENC session retry
        assert len(commands_executed) == 2


def test_nvenc_session_limit_stderr_none(tmp_path, monkeypatch):
    monkeypatch.setattr(gaming_split, "_NVENC_FORCE_SERIAL", False)
    monkeypatch.setattr(gaming_split, "_NVENC_ACTIVE", 0)

    assert gaming_split._is_nvenc_session_limit_error(None) is False

    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if cmd[cmd.index("-c:v") + 1] == "h264_nvenc":
            raise subprocess.CalledProcessError(1, cmd, stderr=None)
        return MagicMock(returncode=0)

    cached = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ()), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_subprocess_run):

        res = gaming_split.render_manual_crop_clip(str(in_video), str(out_video))
        assert res == str(out_video)
        assert gaming_split._NVENC_FORCE_SERIAL is False
        assert gaming_split._NVENC_ACTIVE == 0
        assert gaming_split._CACHED_ENCODER == cached
        assert len(commands_executed) == 2
        assert commands_executed[0][commands_executed[0].index("-c:v") + 1] == "h264_nvenc"
        assert commands_executed[1][commands_executed[1].index("-c:v") + 1] == "libx264"


def test_nvenc_session_limit_waits_for_active_thread_no_deadlock(tmp_path, monkeypatch):
    import threading
    import time

    monkeypatch.setattr(gaming_split, "_NVENC_FORCE_SERIAL", False)
    monkeypatch.setattr(gaming_split, "_NVENC_ACTIVE", 0)

    in1 = tmp_path / "in1.mp4"
    in2 = tmp_path / "in2.mp4"
    in1.write_text("fake1")
    in2.write_text("fake2")
    out1 = tmp_path / "out1.mp4"
    out2 = tmp_path / "out2.mp4"

    # Phase 1: Healthy NVENC runs overlap concurrently
    overlap_barrier = threading.Barrier(2, timeout=5)
    errors = []

    def healthy_run(cmd, *args, **kwargs):
        overlap_barrier.wait()
        return MagicMock(returncode=0)

    cached = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ()), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=healthy_run):

        def _worker(src, dst):
            try:
                gaming_split.render_manual_crop_clip(str(src), str(dst))
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_worker, args=(in1, out1))
        t2 = threading.Thread(target=_worker, args=(in2, out2))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

    assert not errors
    assert not t1.is_alive() and not t2.is_alive()
    assert gaming_split._NVENC_ACTIVE == 0
    assert gaming_split._NVENC_FORCE_SERIAL is False

    # Phase 2: Session limit forces waiting for active thread to finish, serial retries succeed keeping NVENC, no deadlock
    both_entered = threading.Barrier(2, timeout=5)
    t2_release = threading.Event()
    t1_retry_started = threading.Event()
    t1_failed_once = threading.Event()
    state_lock = threading.Lock()
    call_counts = {}
    retry_active = 0
    max_retry_active = 0
    phase2_errors = []

    def session_limit_then_ok(cmd, *args, **kwargs):
        nonlocal retry_active, max_retry_active
        key = cmd[cmd.index("-i") + 1]
        with state_lock:
            count = call_counts.get(key, 0) + 1
            call_counts[key] = count

        if count == 1:
            both_entered.wait()
            if key == str(in2):
                assert t2_release.wait(timeout=5)
            else:
                t1_failed_once.set()
            raise subprocess.CalledProcessError(1, cmd, stderr="OpenEncodeSessionEx failed")

        # Serial retry
        if key == str(in1):
            t1_retry_started.set()
        with state_lock:
            retry_active += 1
            if retry_active > max_retry_active:
                max_retry_active = retry_active
        try:
            time.sleep(0.05)
            return MagicMock(returncode=0)
        finally:
            with state_lock:
                retry_active -= 1

    with patch("scripts.gaming_split._CACHED_HWACCEL", ()), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=session_limit_then_ok):

        def _worker2(src, dst):
            try:
                gaming_split.render_manual_crop_clip(str(src), str(dst))
            except Exception as exc:
                phase2_errors.append(exc)

        w1 = threading.Thread(target=_worker2, args=(in1, out1))
        w2 = threading.Thread(target=_worker2, args=(in2, out2))
        w1.start()
        w2.start()

        assert t1_failed_once.wait(timeout=5)
        # w1 must wait while w2 is still active in its first NVENC call
        assert not t1_retry_started.wait(timeout=0.1)
        t2_release.set()

        w1.join(timeout=5)
        w2.join(timeout=5)

        assert gaming_split._CACHED_ENCODER == cached

    assert not phase2_errors
    assert not w1.is_alive() and not w2.is_alive()
    assert t1_retry_started.is_set()
    assert max_retry_active == 1
    assert gaming_split._NVENC_FORCE_SERIAL is True
    assert gaming_split._NVENC_ACTIVE == 0


# ---------------------------------------------------------------------------
# CUDA filter probe & fallback tests (Issue #36)
# ---------------------------------------------------------------------------

_SAMPLE_CUDA_FILTERS_OUT = (
    "Filters:\n"
    "  T = Timeline support\n"
    "  ... hwdownload        V->V       Download a hardware frame to a normal frame\n"
    "  ... hwupload_cuda     V->V       Upload a system memory frame to a CUDA device.\n"
    "  ... overlay_cuda      VV->V      Overlay one video on top of another using CUDA\n"
    "  ... scale_cuda        V->V       GPU accelerated video resizer\n"
)


def test_get_cuda_filters_success():
    with patch("scripts.gaming_split._CACHED_CUDA_FILTERS", None), \
         patch("subprocess.run") as mock_run:
        mock_filters = MagicMock(stdout=_SAMPLE_CUDA_FILTERS_OUT)
        mock_probe = MagicMock(returncode=0)
        mock_run.side_effect = [mock_filters, mock_probe]

        filters = gaming_split.get_cuda_filters()
        assert filters == gaming_split._REQUIRED_CUDA_FILTERS
        assert gaming_split._CACHED_CUDA_FILTERS == gaming_split._REQUIRED_CUDA_FILTERS
        probe_cmd = mock_run.call_args_list[1].args[0]
        assert "-init_hw_device" in probe_cmd
        assert probe_cmd[probe_cmd.index("-init_hw_device") + 1] == "cuda"
        assert "-vf" in probe_cmd
        assert "scale_cuda=32:32:interp_algo=bilinear" in probe_cmd[probe_cmd.index("-vf") + 1]
        assert "s=256x256" in " ".join(probe_cmd)
        assert "64x64" not in " ".join(probe_cmd)


def test_probe_failures_warn_with_truncated_stderr_for_hwaccel_and_cuda_filters(capsys):
    long_stderr = b"err_" + (b"Z" * 300)
    with patch("scripts.gaming_split._CACHED_HWACCEL", None), \
         patch("subprocess.run", side_effect=[
             MagicMock(stdout="Hardware acceleration methods:\ncuda\n"),
             subprocess.CalledProcessError(1, ["ffmpeg"], stderr=long_stderr),
         ]):
        assert gaming_split.get_best_hwaccel() == []
    hw_out = capsys.readouterr().out
    assert "[WARN]" in hw_out
    assert "cuda hwaccel" in hw_out
    assert "err_Z" in hw_out
    assert "..." in hw_out
    assert "Z" * 250 not in hw_out

    with patch("scripts.gaming_split._CACHED_CUDA_FILTERS", None), \
         patch("subprocess.run", side_effect=[
             MagicMock(stdout=_SAMPLE_CUDA_FILTERS_OUT),
             subprocess.CalledProcessError(1, ["ffmpeg"], stderr=long_stderr),
         ]):
        assert gaming_split.get_cuda_filters() == ()
    cf_out = capsys.readouterr().out
    assert "[WARN]" in cf_out
    assert "cuda filters" in cf_out
    assert "err_Z" in cf_out
    assert "..." in cf_out
    assert "Z" * 250 not in cf_out


def test_get_cuda_filters_caches_result():
    with patch("scripts.gaming_split._CACHED_CUDA_FILTERS", None), \
         patch("subprocess.run") as mock_run:
        mock_filters = MagicMock(stdout=_SAMPLE_CUDA_FILTERS_OUT)
        mock_probe = MagicMock(returncode=0)
        mock_run.side_effect = [mock_filters, mock_probe]

        f1 = gaming_split.get_cuda_filters()
        f2 = gaming_split.get_cuda_filters()
        assert f1 == f2 == gaming_split._REQUIRED_CUDA_FILTERS
        assert mock_run.call_count == 2


@pytest.mark.parametrize(
    "side_effect,expected_calls",
    [
        (
            [MagicMock(stdout="Filters:\n ... scale_cuda V->V\n ... overlay_cuda VV->V\n ... hwupload_cuda V->V\n")],
            1,
        ),
        (
            [MagicMock(stdout=(
                "Filters:\n"
                " ... scale_cuda_fake V->V\n"
                " ... overlay_cuda VV->V\n"
                " ... hwupload_cuda V->V\n"
                " ... hwdownload V->V\n"
            ))],
            1,
        ),
        (
            [
                MagicMock(stdout=_SAMPLE_CUDA_FILTERS_OUT),
                subprocess.CalledProcessError(1, ["ffmpeg"]),
            ],
            2,
        ),
        (FileNotFoundError("ffmpeg not found"), 1),
        (subprocess.TimeoutExpired(["ffmpeg"], 10), 1),
    ],
)
def test_get_cuda_filters_absent_or_probe_failure(side_effect, expected_calls):
    with patch("scripts.gaming_split._CACHED_CUDA_FILTERS", None), \
         patch("subprocess.run", side_effect=side_effect) as mock_run:
        assert gaming_split.get_cuda_filters() == ()
        assert gaming_split._CACHED_CUDA_FILTERS == ()
        assert mock_run.call_count == expected_calls


@pytest.mark.parametrize("with_subs", [False, True])
def test_render_gaming_split_clip_uses_cuda_filters_when_available(tmp_path, with_subs):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"
    sub_path = None
    if with_subs:
        sub_file = tmp_path / "subs.ass"
        sub_file.write_text("subs")
        sub_path = str(sub_file)

    commands_executed = []

    def fake_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    cached_enc = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_CUDA_FILTERS", gaming_split._REQUIRED_CUDA_FILTERS), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached_enc), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            layout="blurred_bg",
            killfeed_box="0.70,0.05,0.26,0.13",
            subtitle_ass_path=sub_path,
        )

        assert res == str(out_video)
        assert res.subtitles_burned is with_subs
        assert len(commands_executed) == 1
        cmd = commands_executed[0]
        assert cmd[:5] == ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
        assert cmd.index("-hwaccel") + 1 == cmd.index("cuda") < cmd.index("-i")
        filt = cmd[cmd.index("-filter_complex") + 1]
        assert "hwupload_cuda" in filt
        assert "scale_cuda=" in filt
        assert "overlay_cuda=" in filt
        assert "hwdownload,format=nv12[stacked_v]" in filt
        if with_subs:
            assert ";[stacked_v]subtitles=filename=" in filt
            assert cmd[cmd.index("-map") + 1] == "[v_out]"
        else:
            assert "subtitles=" not in filt
            assert cmd[cmd.index("-map") + 1] == "[stacked_v]"
        assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
        assert cmd[cmd.index("-c:a") + 1] == "copy"


def test_render_gaming_split_clip_skips_cuda_filters_when_hwaccel_empty(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []

    def fake_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        return MagicMock(returncode=0)

    with patch("scripts.gaming_split._CACHED_HWACCEL", ()), \
         patch("scripts.gaming_split._CACHED_CUDA_FILTERS", gaming_split._REQUIRED_CUDA_FILTERS), \
         patch("scripts.gaming_split._CACHED_ENCODER", ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_run):

        res = gaming_split.render_gaming_split_clip(str(in_video), str(out_video), layout="floating_pip")
        assert res == str(out_video)
        assert len(commands_executed) == 1
        cmd = commands_executed[0]
        assert "-hwaccel" not in cmd
        filt = cmd[cmd.index("-filter_complex") + 1]
        assert "hwupload_cuda" not in filt
        assert "scale_cuda" not in filt


def test_render_gaming_split_clip_cuda_subs_fail_falls_back_cpu_subs_keeps_caches(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"
    sub_file = tmp_path / "subs.ass"
    sub_file.write_text("subs")

    commands_executed = []

    def fake_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        filt = cmd[cmd.index("-filter_complex") + 1]
        if "hwupload_cuda" in filt:
            raise subprocess.CalledProcessError(1, cmd, stderr="CUDA filter error")
        return MagicMock(returncode=0)

    cached_enc = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_CUDA_FILTERS", gaming_split._REQUIRED_CUDA_FILTERS), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached_enc), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            layout="floating_pip",
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is True
        assert len(commands_executed) == 2
        assert "hwupload_cuda" in commands_executed[0][commands_executed[0].index("-filter_complex") + 1]
        assert "subtitles=" in commands_executed[0][commands_executed[0].index("-filter_complex") + 1]
        assert "hwupload_cuda" not in commands_executed[1][commands_executed[1].index("-filter_complex") + 1]
        assert "subtitles=" in commands_executed[1][commands_executed[1].index("-filter_complex") + 1]
        assert commands_executed[1][:5] == ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")
        assert gaming_split._CACHED_CUDA_FILTERS == gaming_split._REQUIRED_CUDA_FILTERS
        assert gaming_split._CACHED_ENCODER == cached_enc


def test_render_gaming_split_clip_cuda_no_sub_fail_falls_back_cpu_keeps_caches(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"

    commands_executed = []

    def fake_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        filt = cmd[cmd.index("-filter_complex") + 1]
        if "hwupload_cuda" in filt:
            raise subprocess.CalledProcessError(1, cmd, stderr="CUDA filter error")
        return MagicMock(returncode=0)

    cached_enc = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_CUDA_FILTERS", gaming_split._REQUIRED_CUDA_FILTERS), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached_enc), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            layout="blurred_bg",
        )
        assert res == str(out_video)
        assert res.subtitles_burned is False
        assert len(commands_executed) == 2
        assert "hwupload_cuda" in commands_executed[0][commands_executed[0].index("-filter_complex") + 1]
        assert "hwupload_cuda" not in commands_executed[1][commands_executed[1].index("-filter_complex") + 1]
        assert "scale=270:480:flags=bilinear,boxblur=5:2,scale=1080:1920:flags=bilinear" in commands_executed[1][commands_executed[1].index("-filter_complex") + 1]
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")
        assert gaming_split._CACHED_CUDA_FILTERS == gaming_split._REQUIRED_CUDA_FILTERS
        assert gaming_split._CACHED_ENCODER == cached_enc


def test_render_gaming_split_clip_both_subs_fail_falls_back_cuda_no_sub(tmp_path):
    in_video = tmp_path / "in.mp4"
    in_video.write_text("fake video")
    out_video = tmp_path / "out.mp4"
    sub_file = tmp_path / "subs.ass"
    sub_file.write_text("subs")

    commands_executed = []

    def fake_run(cmd, *args, **kwargs):
        commands_executed.append(list(cmd))
        if "[v_out]" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr="subtitle filter error")
        return MagicMock(returncode=0)

    cached_enc = ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"])
    with patch("scripts.gaming_split._CACHED_HWACCEL", ("-hwaccel", "cuda")), \
         patch("scripts.gaming_split._CACHED_CUDA_FILTERS", gaming_split._REQUIRED_CUDA_FILTERS), \
         patch("scripts.gaming_split._CACHED_ENCODER", cached_enc), \
         patch("scripts.gaming_split.probe_video_dimensions", return_value=(1920, 1080)), \
         patch("subprocess.run", side_effect=fake_run):

        res = gaming_split.render_gaming_split_clip(
            str(in_video),
            str(out_video),
            layout="floating_pip",
            subtitle_ass_path=str(sub_file),
        )
        assert res == str(out_video)
        assert res.subtitles_burned is False
        # 1a: CUDA+subs fails, 1b: CPU+subs exhausts fallbacks (no NVENC error -> cache preserved), 2a: CUDA+no-sub succeeds
        assert "hwupload_cuda" in commands_executed[0][commands_executed[0].index("-filter_complex") + 1]
        assert "[v_out]" in commands_executed[0]
        assert "hwupload_cuda" not in commands_executed[-2][commands_executed[-2].index("-filter_complex") + 1]
        assert "[v_out]" in commands_executed[-2]
        assert "hwupload_cuda" in commands_executed[-1][commands_executed[-1].index("-filter_complex") + 1]
        assert "[stacked_v]" in commands_executed[-1]
        assert gaming_split._CACHED_HWACCEL == ("-hwaccel", "cuda")
        assert gaming_split._CACHED_CUDA_FILTERS == gaming_split._REQUIRED_CUDA_FILTERS
        assert gaming_split._CACHED_ENCODER == cached_enc
