# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    jenkins_url: str
    jenkins_username: str
    jenkins_api_token: str
