"""The image leaves out what nothing on POM OS uses.

A package removed in a later layer is still downloaded by every machine, so
the exclusions have to be on the install itself.
"""
import re
from pathlib import Path

CONTAINERFILE = (Path(__file__).resolve().parents[3] / "os-image/Containerfile").read_text()


def test_the_unused_packages_are_never_installed():
    install = re.search(r"RUN dnf -y install [^@]*@workstation-product-environment",
                        CONTAINERFILE).group()
    for package in ("toolbox", "'libvirt*'", "'abrt*'", "gdb-headless",
                    "python3-boto3", "python3-botocore", "ibus-typing-booster",
                    "gnome-boxes", "gnome-software", "gnome-tour"):
        assert f"--exclude={package}" in install


def test_pip_keeps_no_cache_in_the_image():
    before_first_install = CONTAINERFILE.split("RUN python3 -m pip install")[0]
    assert "\nENV PIP_NO_CACHE_DIR=1\n" in before_first_install
