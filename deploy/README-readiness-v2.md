# Netcup v2 readiness override

On the existing v2 deployment, install alf-control-readiness-v2.conf as
/etc/systemd/system/gumacu-agy-mcp-readiness.service.d/10-v2.conf, then run
systemctl daemon-reload and restart only gumacu-agy-mcp-readiness.service.
Verify its status and the journal reports healthy=true. The legacy unit remains
unchanged for other deployments. No socket permissions, SSH authorization,
profiles, tunnel or firewall settings are changed.

Rollback: remove only that drop-in, daemon-reload and restart the readiness unit.
