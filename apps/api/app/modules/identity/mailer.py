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
            smtp_cls = smtplib.SMTP_SSL if self.port == 465 else smtplib.SMTP
            with smtp_cls(self.host, self.port, timeout=self.timeout) as server:
                server.ehlo()
                if self.port != 465 and self.use_tls:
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
    code: str,
    expire_minutes: int,
) -> MailMessage:
    escaped_email = html.escape(to_email)
    escaped_code = html.escape(code)
    subject = "DataPilot · 账号激活验证码"
    text_body = (
        f"您好 {to_email}：\n\n"
        f"您的账号激活验证码为：{code}\n"
        f"请在 {expire_minutes} 分钟内于登录/注册页面输入该 6 位数字验证码完成激活。\n\n"
        "安全提示：该验证码仅限一次使用。如果并非您本人操作，请忽略此邮件。"
    )
    html_body = (
        f"<p>您好 <strong>{escaped_email}</strong>：</p>"
        f"<p>您正在激活 DataPilot 账号，您的 6 位数字验证码为（有效期 {expire_minutes} 分钟）：</p>"
        f"<div style=\"font-size:28px;font-weight:700;letter-spacing:6px;color:#2563EB;margin:16px 0;\">{escaped_code}</div>"
        f"<p style=\"color:#64748b;font-size:12px\">验证码仅可使用一次；若非本人操作请忽略此邮件。</p>"
    )
    return MailMessage(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def build_password_reset_email(
    to_email: str,
    code: str,
    expire_minutes: int,
) -> MailMessage:
    escaped_email = html.escape(to_email)
    escaped_code = html.escape(code)
    subject = "DataPilot · 密码重置验证码"
    text_body = (
        f"您好 {to_email}：\n\n"
        f"我们收到了您的密码重置请求，您的验证码为：{code}\n"
        f"请在 {expire_minutes} 分钟内输入该 6 位数字验证码并设置新密码。\n\n"
        "安全提示：重置密码成功后，您所有设备上原有的登录状态将自动注销。"
    )
    html_body = (
        f"<p>您好 <strong>{escaped_email}</strong>：</p>"
        f"<p>您正在重置 DataPilot 登录密码，您的 6 位数字验证码为（有效期 {expire_minutes} 分钟）：</p>"
        f"<div style=\"font-size:28px;font-weight:700;letter-spacing:6px;color:#2563EB;margin:16px 0;\">{escaped_code}</div>"
        f"<p style=\"color:#64748b;font-size:12px\">重置成功后，所有设备上已登录状态将立即失效。若非本人操作请忽略。</p>"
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
