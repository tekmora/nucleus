# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""Shared subprocess failure fixtures."""

import subprocess

import pytest


@pytest.fixture
def stalled_command(monkeypatch):
    """Simulate a stalled command and require its caller to supply a finite deadline."""

    def stall(argv, *, timeout, **kwargs):
        assert 0 < timeout <= 900
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(subprocess, "run", stall)
