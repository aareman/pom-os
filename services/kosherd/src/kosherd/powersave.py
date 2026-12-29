"""Whether the desktop is in its battery-saver power profile.

GNOME's Quick Settings "Power Saver" switch sets the
net.hadess.PowerProfiles ActiveProfile to ``power-saver``; tuned-ppd on
POM OS exports that interface (and the newer org.freedesktop.UPower one
as well). Running the image detector for every picture on a battery that
is trying to last is expensive, so the proxy blocks all pictures instead
when this profile is active. Reading the property is best-effort: a
machine without a power-profile service simply is not in saver mode.
"""

from __future__ import annotations

SAVER_PROFILE = "power-saver"

# (bus name, object path, interface), newest first.
BUSES = (
    ("net.hadess.PowerProfiles", "/net/hadess/PowerProfiles",
     "net.hadess.PowerProfiles"),
    ("org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
     "org.freedesktop.UPower.PowerProfiles"),
)


def active_profile(connection=None) -> str | None:
    """The desktop's active power profile, or None when it cannot be read."""
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):
        return None
    try:
        if connection is None:
            connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except GLib.Error:
        return None
    for name, path, iface in BUSES:
        try:
            result = connection.call_sync(
                name, path, "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (iface, "ActiveProfile")),
                GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NO_AUTO_START, 500, None)
            profile = result.unpack()[0]
            if isinstance(profile, str) and profile:
                return profile
        except GLib.Error:
            continue
        except Exception:  # noqa: BLE001 - a stub connection in tests may raise anything
            continue
    return None


def saver_enabled(connection=None) -> bool:
    """True while the computer's power profile is battery saver."""
    return active_profile(connection) == SAVER_PROFILE
