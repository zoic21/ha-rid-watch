"""Run the in-place ESPHome header tests with the firmware's channel schedule."""

import subprocess
from pathlib import Path

import yaml


def test_receiver(tmp_path):
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / "test_receiver"
    subprocess.run(
        [
            "c++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(root / "tests/test_receiver.cpp"),
            "-o",
            str(binary),
        ],
        check=True,
    )
    config = yaml.load(
        (root / "esphome/rid-watch.yaml").read_text(), Loader=yaml.BaseLoader
    )
    radio = config["substitutions"]
    subprocess.run(
        [
            str(binary),
            radio["rid_wifi_dwell_ms"],
            *radio["rid_wifi_channels"].split(","),
        ],
        check=True,
    )
