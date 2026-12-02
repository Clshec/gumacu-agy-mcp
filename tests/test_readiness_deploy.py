from pathlib import Path

from alf_control.config import devices


def test_v2_readiness_targets_deployed_sidecar(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    dropin = (root / "deploy" / "alf-control-readiness-v2.conf").read_text()
    socket = next(line.split("=", 2)[2] for line in dropin.splitlines()
                  if line.startswith("Environment=ALF_CONTROL_SSH_SOCKET="))
    assert socket == "/run/alf-control-ssh-mcp-v2/control.sock"
    assert "After=network-online.target alf-control-ssh-mcp-v2.service" in dropin
    assert "Wants=network-online.target alf-control-ssh-mcp-v2.service" in dropin
    assert "ExecStart=/opt/alf-control/current/venv/bin/alf-control-doctor" in dropin
    monkeypatch.delenv("ALF_CONTROL_DEVICES_FILE", raising=False)
    monkeypatch.setenv("ALF_CONTROL_SSH_SOCKET", socket)
    assert devices()[0].socket == socket
