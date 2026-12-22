"""A Linux host with no sound server is warned about.

Without one Firefox finds no output device, and AudioContext reports
destination.maxChannelCount 0 and a sample rate no device chose (this build on
a server: 0 and 44100). With a PulseAudio null sink at 48 kHz it reports 2 and
48000, as a device does.
"""

import warnings

import pytest

from camoufox import utils

from test_launch_environment import isolated_launch_dependencies  # noqa: F401


def _warnings(monkeypatch, host, has_server, **kwargs):
    monkeypatch.setattr(utils, "_host_os_key", lambda: host)
    monkeypatch.setattr(utils, "_host_has_sound_server", lambda: has_server)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        utils.launch_options(**kwargs)
    return [str(w.message) for w in seen if "sound server" in str(w.message)]


def test_linux_host_without_a_sound_server_warns(monkeypatch, isolated_launch_dependencies):  # noqa: F811
    assert _warnings(monkeypatch, "lin", False)


def test_linux_host_with_a_sound_server_is_quiet(monkeypatch, isolated_launch_dependencies):  # noqa: F811
    assert not _warnings(monkeypatch, "lin", True)


@pytest.mark.parametrize("host", ["win", "mac"])
def test_other_hosts_always_have_an_audio_service(monkeypatch, isolated_launch_dependencies, host):  # noqa: F811
    assert not _warnings(monkeypatch, host, False)


def test_i_know_what_im_doing_silences_it(monkeypatch, isolated_launch_dependencies):  # noqa: F811
    assert not _warnings(monkeypatch, "lin", False, i_know_what_im_doing=True)


@pytest.fixture
def real_probe(monkeypatch, tmp_path):
    """The real probe, over an empty runtime dir and no PULSE_SERVER."""
    monkeypatch.undo()
    monkeypatch.delenv("PULSE_SERVER", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(utils.os.path, "exists", lambda p, real=utils.os.path.exists: real(p) and str(p).startswith(str(tmp_path)))
    return tmp_path


def test_probe_finds_the_users_socket(real_probe):
    assert not utils._host_has_sound_server()
    (real_probe / "pulse").mkdir()
    (real_probe / "pulse" / "native").touch()
    assert utils._host_has_sound_server()


def test_probe_follows_pulse_server(real_probe, monkeypatch):
    monkeypatch.setenv("PULSE_SERVER", "tcp:127.0.0.1")
    assert utils._host_has_sound_server()
