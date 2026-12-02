# Netcup v2 readiness override

On the existing v2 deployment, install alf-control-readiness-v2.conf as
/etc/systemd/system/gumacu-agy-mcp-readiness.service.d/10-v2.conf, then run
systemctl daemon-reload and restart only gumacu-agy-mcp-readiness.service.
Verify its status and the journal reports healthy=true. The legacy unit remains
unchanged for other deployments. No socket permissions, SSH authorization,
profiles, tunnel or firewall settings are changed.

Rollback: remove only that drop-in, daemon-reload and restart the readiness unit.

Windows: watchdog runs now take a per-alias named mutex, compare the
running command against the reviewed profile and allow 90 seconds for
startup. Keep the scheduler action attached until the watchdog exits and
allow a three-minute execution limit. Existing detached VBS launchers
must use WshShell.Run cmd, 0, True. This does not modify the remote tunnel
identity or keys. Do not kill unrelated tunnel clients or SSH sessions.

A current runtime reporting HTTP 401 / expired_secret_key is not remotely
healthy even if readyz succeeds. The watchdog pauses that managed runtime,
records AUTH_PAUSED (no key contents), and waits for the dedicated DPAPI
key file to change. Use save-tunnel-key-console.ps1 -RuntimeDirectory
<existing runtime> to enter a replacement Tunnels Read + Use key securely.
It validates encrypted storage before replacing the file. A changed key
triggers reconciliation. Verify discovery from ChatGPT after renewal.
