# Load libraries
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from Utilities.config import SmtpConfig, EmailConfig

logger = logging.getLogger("archive_scanner.email_sender")


# Sends an HTML email via SMTP
def send_email(
    smtp_config: SmtpConfig, email_config: EmailConfig, subject: str, html_body: str
) -> bool:
    msg = MIMEMultipart("alternative")
    msg["From"] = email_config.from_address
    msg["To"] = email_config.to_address
    msg["Subject"] = subject

    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        if smtp_config.port == 465:
            server = smtplib.SMTP_SSL(smtp_config.host, smtp_config.port, timeout=30)

        else:
            server = smtplib.SMTP(smtp_config.host, smtp_config.port, timeout=30)

            if smtp_config.use_tls:
                server.starttls()

        server.login(smtp_config.username, smtp_config.password)
        server.sendmail(email_config.from_address, email_config.to_address, msg.as_string())
        server.quit()

        logger.info("Digest email sent to %s", email_config.to_address)
        return True

    except smtplib.SMTPAuthenticationError as e:
        logger.error("SMTP authentication failed: %s", e)
        return False

    except smtplib.SMTPException as e:
        logger.error("SMTP error sending email: %s", e)
        return False

    except OSError as e:
        logger.error("Network error connecting to SMTP server: %s", e)
        return False
