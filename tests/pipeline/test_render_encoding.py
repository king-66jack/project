"""T-011: libx264 CRF20/medium and AAC 48kHz/192kbps command contract."""
from loader import load_production

r = load_production("stage4_render")


def test_command_is_mux_plus_subtitles_only():
    cfg = r.load_render_config()
    cmd = r.build_ffmpeg_cmd("silent.mp4", "final.wav", "burnin.srt", "out.mp4", cfg)
    joined = " ".join(cmd)
    for forbidden in ("apad", "-shortest", "atempo", "setpts", "mov_text"):
        assert forbidden not in joined
    for token in ("-s", "-r", "-t", "-af"):
        assert token not in cmd
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-crf") + 1] == "20"
    assert cmd[cmd.index("-preset") + 1] == "medium"
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert cmd[cmd.index("-ar") + 1] == "48000"
    assert cmd[cmd.index("-b:a") + 1] == "192k"
    assert "subtitles=burnin.srt" in cmd[cmd.index("-filter_complex") + 1]
    assert "-map" in cmd and "[v]" in cmd and "1:a:0" in cmd
