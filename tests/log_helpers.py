# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Helpers shared by the log store's tests."""

from mcp_jenkins_client.log_text import build_key, cache_dir, log_chunks


def read(start=0):
    with log_chunks("my-job", 1, start) as reader:
        return b"".join(reader)


def copy_path(fake):
    return cache_dir() / f"{build_key('my-job', 1, fake.timestamp)}.log"


def take(reader, n):
    """Read ``reader`` until it has ``n`` bytes, then leave."""
    text = b""
    for chunk in reader:
        text += chunk
        if len(text) >= n:
            break
    return text
