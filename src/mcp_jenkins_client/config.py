# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    jenkins_url: str
    jenkins_username: str
    jenkins_api_token: str
    # Per-request HTTP timeout in seconds (connect, and each read while streaming).
    # python-jenkins otherwise never times out, so a stalled server hangs a call.
    jenkins_timeout: float = 60.0
    # Disk cap for local copies of build logs, in MB; 0 turns the cache off.
    jenkins_log_cache_mb: int = 1024
    # Retries for transient failures (502/503/504, refused connections); 0 disables.
    jenkins_retries: int = 3
