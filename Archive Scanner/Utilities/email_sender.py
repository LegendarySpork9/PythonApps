# Load libraries
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import httpx2
import msal

from Utilities.config import SmtpConfig, EmailConfig, GraphApiConfig

logger = logging.getLogger("archive_scanner.email_sender")

GRAPH_SEND_URL = "https://graph.microsoft.com/v1.0/users/{sender}/sendMail"
GRAPH_SCOPES = ["https://graph.microsoft.com/.default"]


# Sends an HTML email, preferring Graph API over SMTP when configured
def send_email(
    smtp_config: SmtpConfig,
    email_config: EmailConfig,
    subject: str,
    html_body: str,
    graph_config: GraphApiConfig | None = None,
) -> bool:
    if graph_config and graph_config.tenant_id and graph_config.client_id and graph_config.client_secret:
        return _send_via_graph(graph_config, email_config, subject, html_body)

    return _send_via_smtp(smtp_config, email_config, subject, html_body)


# Sends an email via Microsoft Graph API using OAuth2 client credentials
def _send_via_graph(
    graph_config: GraphApiConfig,
    email_config: EmailConfig,
    subject: str,
    html_body: str,
) -> bool:
    token = _acquire_graph_token(graph_config)

    if token is None:
        return False

    from_name, from_addr = _parse_from_address(email_config.from_address)
    sender = graph_config.sender_address or from_addr

    url = GRAPH_SEND_URL.format(sender=sender)
    logger.debug("Graph API URL: %s", url)
    logger.debug("Graph API from: %s, to: %s", email_config.from_address, email_config.to_address)

    payload = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "HTML",
                "content": html_body,
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": email_config.to_address,
                    }
                }
            ],
        },
        "saveToSentItems": False,
    }

    try:
        with httpx2.Client(timeout=30) as client:
            resp = client.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )

        logger.debug("Graph API response: HTTP %d", resp.status_code)

        if resp.status_code == 202:
            logger.info("Digest email sent to %s via Graph API", email_config.to_address)
            return True

        logger.error(
            "Graph API send failed with HTTP %d: %s",
            resp.status_code, resp.text[:500],
        )
        return False

    except httpx2.HTTPError as e:
        logger.error("Graph API request failed: %s", e)
        return False


# Acquires an OAuth2 access token using MSAL client credentials flow
def _acquire_graph_token(graph_config: GraphApiConfig) -> str | None:
    authority = f"https://login.microsoftonline.com/{graph_config.tenant_id}"

    app = msal.ConfidentialClientApplication(
        graph_config.client_id,
        authority=authority,
        client_credential=graph_config.client_secret,
    )

    result = app.acquire_token_for_client(scopes=GRAPH_SCOPES)

    if "access_token" in result:
        logger.debug("Graph API token acquired")
        return result["access_token"]

    logger.error(
        "Graph API token acquisition failed: %s - %s",
        result.get("error", "unknown"),
        result.get("error_description", "no description"),
    )
    return None


# Parses a from address like "Display Name <email>" into (name, address)
def _parse_from_address(from_address: str) -> tuple[str, str]:
    if "<" in from_address and ">" in from_address:
        name = from_address.split("<")[0].strip()
        address = from_address.split("<")[1].rstrip(">").strip()
        return name, address

    return "", from_address.strip()


# Sends an email via SMTP with basic authentication
def _send_via_smtp(
    smtp_config: SmtpConfig,
    email_config: EmailConfig,
    subject: str,
    html_body: str,
) -> bool:
    msg = MIMEMultipart("alternative")
    msg["From"] = email_config.from_address
    msg["To"] = email_config.to_address
    msg["Subject"] = subject

    msg.attach(MIMEText(html_body, "html", "utf-8"))

    server = None

    try:
        if smtp_config.port == 465:
            server = smtplib.SMTP_SSL(smtp_config.host, smtp_config.port, timeout=30)

        else:
            server = smtplib.SMTP(smtp_config.host, smtp_config.port, timeout=30)

            if smtp_config.use_tls:
                server.starttls()

        server.login(smtp_config.username, smtp_config.password)
        server.sendmail(email_config.from_address, email_config.to_address, msg.as_string())

        logger.info("Digest email sent to %s via SMTP", email_config.to_address)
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

    finally:
        if server is not None:
            try:
                server.quit()

            except Exception:
                pass
