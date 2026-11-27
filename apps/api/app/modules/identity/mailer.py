from __future__ import annotations

import html
import logging
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import List, Protocol

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class MailDeliveryError(Exception):
    """Raised when outbound email delivery fails."""


@dataclass(frozen=True)
class MailMessage:
    to_email: str
    subject: str
    text_body: str
    html_body: str


class MailSender(Protocol):
    def send(self, message: MailMessage) -> None: ...


class SmtpMailSender:
    """Outbound SMTP mail sender (P-01 / P1-04A)."""

    def __init__(
        self,
        host: str,
        port: int,
        mail_from: str,
        username: str = "",
        password: str = "",
        use_tls: bool = False,
        timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self.mail_from = mail_from
        self.username = username
        self.password = password
        self.use_tls = use_tls
        self.timeout = timeout

    def send(self, message: MailMessage) -> None:
        msg = EmailMessage()
        msg["Subject"] = message.subject
        msg["From"] = self.mail_from
        msg["To"] = message.to_email
        msg.set_content(message.text_body)
        msg.add_alternative(message.html_body, subtype="html")

        try:
            with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as server:
                server.ehlo()
                if self.use_tls:
                    server.starttls()
                    server.ehlo()
                if self.username:
                    server.login(self.username, self.password)
                server.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            logger.warning("SMTP delivery failed for recipient=%s: %s", message.to_email, type(exc).__name__)
            raise MailDeliveryError("邮件服务投递失败") from exc


class ConsoleMailSender:
    """Development fallback sender that logs email metadata without persisting secrets."""

    def send(self, message: MailMessage) -> None:
        logger.info(
            "ConsoleMailSender -> to=%s subject=%s\n%s",
            message.to_email,
            message.subject,
            message.text_body,
        )


@dataclass
class InMemoryMailSender:
    """Test helper capturing outbound messages in memory."""

    sent: List[MailMessage] = field(default_factory=list)
    fail_next: bool = False

    def send(self, message: MailMessage) -> None:
        if self.fail_next:
            self.fail_next = False
            raise MailDeliveryError("Simulated SMTP delivery failure")
        self.sent.append(message)


def build_verification_email(
    to_email: str,
    verify_url: str,
    expire_minutes: int,
) -> MailMessage:
    escaped_email = html.escape(to_email)
    escaped_url = html.escape(verify_url)
    subject = "DataPilot · 请激活您的工作台账号"
    text_body = (
        f"您好 {to_email}：\n\n"
        f"请点击以下一次性链接完成邮箱验证并激活您的 DataPilot 账号（{expire_minutes} 分钟内有效）：\n"
        f"{verify_url}\n\n"
        "安全提示：该链接仅可使用一次。如果并非您本人操作，请忽略此邮件。"
    )
    html_body = (
        f"<p>您好 <strong>{escaped_email}</strong>：</p>"
        f"<p>请点击下方按钮或链接完成邮箱验证并激活您的 DataPilot 账号（有效期 {expire_minutes} 分钟）：</p>"
        f"<p><a href=\"{escaped_url}\">立即激活 DataPilot 账号</a></p>"
        f"<p style=\"color:#64748b;font-size:12px\">链接仅可使用一次；若非本人操作请忽略。</p>"
    )
    return MailMessage(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def build_password_reset_email(
    to_email: str,
    reset_url: str,
    expire_minutes: int,
) -> MailMessage:
    escaped_email = html.escape(to_email)
    escaped_url = html.escape(reset_url)
    subject = "DataPilot · 账号密码重置通知"
    text_body = (
        f"您好 {to_email}：\n\n"
        f"我们收到了您的密码重置请求。请点击以下一次性链接设置新密码（{expire_minutes} 分钟内有效）：\n"
        f"{reset_url}\n\n"
        "安全提示：重置密码成功后，您所有设备上既有的登录会话将被自动撤销。"
    )
    html_body = (
        f"<p>您好 <strong>{escaped_email}</strong>：</p>"
        f"<p>请点击下方链接重置您的 DataPilot 登录密码（有效期 {expire_minutes} 分钟）：</p>"
        f"<p><a href=\"{escaped_url}\">重置密码</a></p>"
        f"<p style=\"color:#64748b;font-size:12px\">重置成功后，所有既有 Refresh 登录会话将立即撤销。若非本人操作请忽略。</p>"
    )
    return MailMessage(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def create_mail_sender(settings: Settings) -> MailSender:
    provider = settings.mail_provider.lower()
    if provider == "smtp":
        return SmtpMailSender(
            host=settings.smtp_host,
            port=settings.smtp_port,
            mail_from=settings.mail_from,
            username=settings.smtp_username,
            password=settings.smtp_password,
            use_tls=settings.smtp_use_tls,
        )
    return ConsoleMailSender()


def get_mail_sender() -> MailSender:
    return create_mail_sender(get_settings())
