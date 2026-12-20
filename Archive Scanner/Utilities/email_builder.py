# Load libraries
import html
import logging
from datetime import datetime
from string import Template

from Adapters.base import WorkResult

logger = logging.getLogger("archive_scanner.email_builder")

SUMMARY_MAX_LENGTH = 200

EMAIL_TEMPLATE = Template("""\
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin:0; padding:0; background-color:#f4f4f4; font-family:Segoe UI, Helvetica, Arial, sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f4; padding:20px 0;">
<tr><td align="center">
<table width="600" cellpadding="0" cellspacing="0" style="background-color:#ffffff; border-radius:8px; overflow:hidden;">

<tr><td style="background-color:#2d2d2d; padding:24px 30px;">
<h1 style="margin:0; font-size:22px; color:#ffffff; font-weight:600; letter-spacing:1px;">ARCHIVE SCANNER</h1>
<p style="margin:6px 0 0 0; font-size:14px; color:#cccccc;">$total_count new work(s) found &middot; $timestamp</p>
</td></tr>

<tr><td style="padding:10px 30px 30px 30px;">
$sections
</td></tr>

</table>
</td></tr>
</table>
</body>
</html>""")

SECTION_TEMPLATE = Template("""\
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:20px;">
<tr><td style="padding:10px 0; border-bottom:2px solid #2d2d2d;">
<span style="font-size:15px; font-weight:600; color:#2d2d2d;">$tag_display ($count new)</span>
</td></tr>
$works
</table>""")

WORK_TEMPLATE = Template("""\
<tr><td style="padding:16px 0; border-bottom:1px solid #eeeeee;">
<a href="$url" style="font-size:16px; font-weight:600; color:#1a5276; text-decoration:none;">&#128214; $title</a>
<p style="margin:4px 0 0 0; font-size:13px; color:#555555;">by $authors &middot; $word_count words &middot; $chapters chapters</p>
<p style="margin:4px 0 0 0; font-size:13px; color:#555555;">Rating: $rating &middot; Published: $date_published</p>
$badges
$summary_block
<p style="margin:6px 0 0 0; font-size:12px;"><a href="$url" style="color:#1a5276; text-decoration:none;">&rarr; $url</a></p>
</td></tr>""")


# Builds the HTML digest email from new works grouped by tag
def build_digest_email(
    new_works_by_tag: dict[str, list[WorkResult]],
    subject_prefix: str,
    display_names: dict[str, str] | None = None,
) -> tuple[str, str]:
    total_count = sum(len(works) for works in new_works_by_tag.values())
    timestamp = datetime.now().strftime("%d %b %Y, %H:%M")

    sections_html = ""

    for state_key, works in new_works_by_tag.items():
        display_name = (display_names or {}).get(state_key)
        sections_html += _build_section(state_key, works, display_name)

    body = EMAIL_TEMPLATE.substitute(
        total_count=total_count,
        timestamp=timestamp,
        sections=sections_html,
    )

    subject = f"{subject_prefix} {total_count} new work(s) found"
    logger.debug("Built digest email: %d works across %d tags", total_count, len(new_works_by_tag))

    return subject, body


# Formats a state key (e.g. "ao3:Character A/Character B") for display
def _format_tag_display(state_key: str) -> str:
    if ":" in state_key:
        site, tag = state_key.split(":", 1)
        return f"{tag} ({site.upper()})"

    return state_key


# Builds a single tag section
def _build_section(state_key: str, works: list[WorkResult], display_name: str | None = None) -> str:
    works_html = ""

    for work in works:
        works_html += _build_work_card(work)

    if display_name:
        site = state_key.split(":", 1)[0].upper() if ":" in state_key else ""
        tag_display = f"{display_name} ({site})" if site else display_name

    else:
        tag_display = _format_tag_display(state_key)

    return SECTION_TEMPLATE.substitute(
        tag_display=html.escape(tag_display),
        count=len(works),
        works=works_html,
    )


# Builds a single work card
def _build_work_card(work: WorkResult) -> str:
    badges = _build_badges(work)
    summary = _truncate_summary(work.summary)

    summary_block = ""

    if summary:
        summary_block = (
            f'<p style="margin:6px 0 0 0; font-size:13px; color:#666666; '
            f'line-height:1.4;">{html.escape(summary)}</p>'
        )

    authors = html.escape(", ".join(work.authors)) if work.authors else "Anonymous"

    return WORK_TEMPLATE.substitute(
        url=html.escape(work.url),
        title=html.escape(work.title),
        authors=authors,
        word_count=f"{work.word_count:,}",
        chapters=html.escape(work.chapters),
        rating=html.escape(work.rating),
        date_published=work.date_published.strftime("%d %b %Y"),
        badges=badges,
        summary_block=summary_block,
    )


# Builds the badge line for restricted and complete indicators
def _build_badges(work: WorkResult) -> str:
    parts = []

    if work.is_restricted:
        parts.append(
            '<span style="font-size:12px; color:#c0392b; font-weight:600;">'
            "&#128274; Restricted</span>"
        )

    if work.is_complete:
        parts.append(
            '<span style="font-size:12px; color:#27ae60; font-weight:600;">'
            "Complete &#10003;</span>"
        )

    if not parts:
        return ""

    joined = " &nbsp;&middot;&nbsp; ".join(parts)
    return f'<p style="margin:4px 0 0 0;">{joined}</p>'


# Truncates a summary to the configured max length
def _truncate_summary(summary: str) -> str:
    text = summary.strip()

    if not text:
        return ""

    if len(text) <= SUMMARY_MAX_LENGTH:
        return text

    truncated = text[:SUMMARY_MAX_LENGTH].rsplit(" ", 1)[0]
    return truncated + "..."
