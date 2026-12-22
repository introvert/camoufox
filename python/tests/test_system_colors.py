"""Highlight, HighlightText and AccentColor are stock Firefox's for the claimed OS.

Content draws its widgets with Gecko's own colors on every OS, so these are the
CSS system colors a page can read that come from the host's toolkit. Measured
on this build on a Linux host against fpgen's Firefox records of each OS, in a
light and a `color-scheme: dark` element.
"""

import pytest

from camoufox import utils

from test_launch_environment import isolated_launch_dependencies  # noqa: F401
from test_mobile_mode import ANDROID_UA
from test_windows_identity import LIN_UA, MAC_UA, WIN_UA, launch  # noqa: F401


@pytest.mark.parametrize(
    "ua, highlight, dark",
    [
        (WIN_UA, "rgb(0, 120, 215)", "rgba(0, 221, 255, 0.306)"),
        (MAC_UA, "rgba(103, 176, 255, 0.498)", "rgb(63, 99, 139)"),
    ],
)
def test_identity_on_another_host_gets_its_os_selection_colors(launch, ua, highlight, dark):
    _, prefs = launch(ua)
    assert prefs["ui.highlight"] == highlight
    assert prefs["ui.highlight.dark"] == dark


def test_windows_keeps_geckos_accent_color(launch):
    _, prefs = launch(WIN_UA)
    assert prefs["widget.non-native-theme.use-theme-accent"] is False


def test_linux_identity_on_a_mac_host_gets_gtks_colors(launch, monkeypatch):
    monkeypatch.setattr(utils, "_host_os_key", lambda: "mac")
    _, prefs = launch(LIN_UA)
    assert prefs["ui.highlight"] == "rgb(53, 132, 228)"


@pytest.mark.parametrize("host, ua", [("lin", LIN_UA), ("win", WIN_UA), ("mac", MAC_UA)])
def test_identity_on_its_own_host_keeps_the_hosts_colors(launch, monkeypatch, host, ua):
    monkeypatch.setattr(utils, "_host_os_key", lambda: host)
    _, prefs = launch(ua)
    assert not any(pref.startswith("ui.highlight") for pref in prefs)


def test_android_keeps_firefox_for_androids_colors(launch, monkeypatch):
    monkeypatch.setattr(utils, "_host_os_key", lambda: "mac")
    _, prefs = launch(ANDROID_UA)
    assert prefs["ui.highlight"] == utils.LAUNCHER_CONSTANTS["mobilePrefs"]["ui.highlight"]
    # Firefox for Android's own set has no dark highlight: GTK's is not it.
    assert "ui.highlight.dark" not in prefs


def test_caller_colors_win(launch):
    _, prefs = launch(WIN_UA, firefox_user_prefs={"ui.highlight": "rgb(1, 2, 3)"})
    assert prefs["ui.highlight"] == "rgb(1, 2, 3)"
