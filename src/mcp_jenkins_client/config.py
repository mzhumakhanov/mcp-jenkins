# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

from pydantic_settings import BaseSettings, SettingsConfigDict


class ServerSettings(BaseSettings):
    """Everything but the user's credentials."""

    # A validation error prints its input otherwise, and that can be a token.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    jenkins_url: str
    # Per-request HTTP timeout in seconds (connect, and each read while streaming).
    # python-jenkins otherwise never times out, so a stalled server hangs a call.
    jenkins_timeout: float = 60.0
    # Disk cap for local copies of build logs, in MB; 0 turns the cache off.
    jenkins_log_cache_mb: int = 1024
    # Retries for transient failures (502/503/504, refused connections); 0 disables.
    jenkins_retries: int = 3
    # With MCP_TRANSPORT=http: one server for many users, see http_mode.py.
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8000
    mcp_allowed_hosts: str = ""  # Host headers to accept, comma-separated
    # Largest answer of Jenkins it loads, in MB; logs and artifacts have rules of their own.
    jenkins_max_answer_mb: int = 8


class Settings(ServerSettings):
    jenkins_username: str
    jenkins_api_token: str
