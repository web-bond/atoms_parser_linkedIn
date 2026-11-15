"""Parse job cards from the guest search API (seeMoreJobPostings). Pure HTML -> dicts, no network."""
import re
from datetime import date
from urllib.parse import unquote

from bs4 import BeautifulSoup

JOB_ID_RE = re.compile(r"jobPosting:(\d+)")
JOB_ID_FROM_URL_RE = re.compile(r"/jobs/view/(?:[^/?]*-)?(\d+)")
COMPANY_SLUG_RE = re.compile(r"linkedin\.com/company/([^/?#]+)")


def text(el):
    return el.get_text(" ", strip=True) if el else ""


def job_url(job_id):
    return f"https://www.linkedin.com/jobs/view/{job_id}/"


def company_slug(url):
    """LinkedIn company slugs are case-insensitive: normalize to lower case to avoid duplicates."""
    m = COMPANY_SLUG_RE.search(url or "")
    return unquote(m.group(1)).strip().lower() if m else ""


def parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _job_id(card):
    m = JOB_ID_RE.search(card.get("data-entity-urn", ""))
    if m:
        return int(m.group(1))
    link = card.select_one("a.base-card__full-link") or (card if card.name == "a" else None)
    m = JOB_ID_FROM_URL_RE.search(link.get("href", "")) if link else None
    return int(m.group(1)) if m else None


def parse_search_page(html):
    soup = BeautifulSoup(html, "lxml")
    # Cards are usually <div data-entity-urn>, sometimes the whole card is an <a class="base-card">
    cards = soup.select("[data-entity-urn*=jobPosting]") or soup.select(".base-search-card, a.base-card")
    jobs, seen = [], set()
    for card in cards:
        job_id = _job_id(card)
        if job_id is None or job_id in seen:
            continue
        seen.add(job_id)

        company_link = card.select_one(".base-search-card__subtitle a")
        company_url = company_link.get("href", "").split("?")[0] if company_link else ""
        logo = card.select_one("img[data-delayed-url]")
        posted = card.select_one("time")

        jobs.append({
            "linkedin_job_id": job_id,
            "url": job_url(job_id),
            "title": text(card.select_one(".base-search-card__title")),
            "company_name": text(card.select_one(".base-search-card__subtitle")),
            "company_slug": company_slug(company_url),
            "company_url": company_url,
            "company_logo": logo.get("data-delayed-url", "") if logo else "",
            "location": text(card.select_one(".job-search-card__location")),
            "posted_date": parse_date(posted.get("datetime")) if posted else None,
            "posted_ago": text(posted),
            "salary": text(card.select_one(".job-search-card__salary-info")),
            "insight": text(card.select_one(".job-posting-benefits__text")),
        })
    return jobs
