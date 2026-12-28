# Opt-in j604 fan profile

This package is for the 14-inch M4 MacBook Pro (j604) running an Aurora
kernel whose device tree enables guarded SMC fan control. Installing the
package leaves the service disabled. Start it when you want the profile:

```sh
sudo systemctl start j604-fan-profile.service
```

Use `sudo systemctl enable --now j604-fan-profile.service` to run it at boot,
or `sudo systemctl disable --now j604-fan-profile.service` to return to
the firmware's fan policy. If you installed the earlier local trial,
disable its unit and remove its override at
`/etc/systemd/system/j604-fan-profile.service` before enabling the
packaged unit. Do not run a second fan or CPU frequency controller
alongside it.

The profile follows the SMC SoC die temperature. It starts at the fan's
reported minimum at 63°C, requests 4,500 RPM at 80°C and 5,500 RPM at
88°C, and limits each speed update to 250 RPM. As the die cools, it holds
the last speed for 30 seconds, then ramps down and returns the fan to
firmware at or below 60°C. The existing kernel guard can still request
full fan speed. A short kernel lease returns control if the service
stops renewing its request.

For sustained heavy loads, the profile requests a 3.096 GHz
performance-cluster ceiling and a 2.496 GHz efficiency-cluster ceiling
when the SoC reaches 95°C. It restores the normal limits after 30
continuous seconds below 90°C or when the service stops. This is a
reactive cap and does not guarantee a maximum temperature. It can trade
peak CPU throughput for lower temperatures.
