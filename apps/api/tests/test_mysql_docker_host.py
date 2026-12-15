import socket
from unittest.mock import MagicMock

import pymysql
import pytest

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode
from app.modules.datasets.mysql_inspector import PyMySQLInspector, validate_mysql_target
from app.modules.query.execution.executor import PyMySQLQueryRunner


@pytest.fixture()
def docker_settings(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "mysql_docker_host_port", 3306)
    monkeypatch.setattr(settings, "mysql_allow_private_networks", False)
    monkeypatch.setattr(settings, "mysql_allowed_ports_raw", "3306,3307")
    return settings


def _dns(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 3306)) for ip in addresses]


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]", "host.docker.internal"])
def test_docker_host_pinned_for_inspection_and_query(host, docker_settings, monkeypatch):
    dns = MagicMock(return_value=_dns("192.168.65.254"))
    monkeypatch.setattr(socket, "getaddrinfo", dns)
    connect = MagicMock()
    monkeypatch.setattr(pymysql, "connect", connect)
    args = {"host": host, "port": 3306, "database": "sales", "username": "reader", "password": "test"}
    assert PyMySQLInspector().test_connection(**args)["connected"]
    runner = PyMySQLQueryRunner(docker_settings)
    runner.execute_query(**args, sql_text="SELECT 1", params={}, timeout_seconds=5)
    assert dns.call_count == connect.call_count == 3
    assert all(c.args[0] == "host.docker.internal" for c in dns.call_args_list)
    assert all(c.kwargs["host"] == "192.168.65.254" for c in connect.call_args_list)
    cursor = connect.return_value.cursor.return_value.__enter__.return_value
    assert cursor.execute.call_args_list[-2].args == ("SET SESSION TRANSACTION READ ONLY",)
    cursor.execute.reset_mock()
    cursor.execute.side_effect = pymysql.OperationalError(1234, "read only unavailable")
    with pytest.raises(AppError):
        runner.execute_query(**args, sql_text="SELECT 1", params={}, timeout_seconds=5)
    assert cursor.execute.call_count == 1


def test_docker_exception_is_scoped(docker_settings, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", MagicMock(return_value=_dns("192.168.65.254")))
    for host, port in [
        ("localhost", 3307), ("127.0.0.1", 22), ("host.docker.internal", 3307),
        ("192.168.65.254", 3306), ("other.example", 3306), ("10.0.0.5", 3306),
        ("169.254.169.254", 3306), ("100.100.100.200", 3306),
    ]:
        with pytest.raises(AppError) as caught:
            validate_mysql_target(host, port, docker_settings)
        assert caught.value.code == ErrorCode.SSRF_BLOCKED
    for env, port in [("development", 0), ("staging", 3306), ("production", 3306)]:
        settings = Settings(_env_file=None, app_env=env, mysql_docker_host_port=port)
        with pytest.raises(AppError):
            validate_mysql_target("host.docker.internal", 3306, settings)
    docker_settings.mysql_allowed_ports_raw = "3307"
    with pytest.raises(AppError):
        validate_mysql_target("localhost", 3306, docker_settings)


@pytest.mark.parametrize("ip", ["169.254.169.254", "127.0.0.1", "100.100.100.200", "8.8.8.8"])
def test_unexpected_docker_dns_answers_rejected(ip, docker_settings, monkeypatch):
    dns = MagicMock(return_value=_dns("192.168.65.254", ip))
    monkeypatch.setattr(socket, "getaddrinfo", dns)
    with pytest.raises(AppError) as caught:
        validate_mysql_target("localhost", 3306, docker_settings)
    assert caught.value.code == ErrorCode.SSRF_BLOCKED
