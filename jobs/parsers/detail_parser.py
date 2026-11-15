"""Parse the guest job posting page (jobs-guest/jobs/api/jobPosting/{id}). Pure HTML -> dict."""
import re

from bs4 import BeautifulSoup

from jobs.parsers.search_parser import company_slug, text

CRITERIA_FIELDS = {
    "seniority level": "seniority_level",
    "employment type": "employment_type",
    "job function": "job_function",
    "industries": "industries",
}
APPLICANTS_RE = re.compile(r"(\d[\d,]*)")
CLOSED_MARKERS = ("No longer accepting applications", "closed-job")


class DetailParseError(Exception):
    pass


def parse_applicants(caption):
    """'Over 200 applicants' -> 200, '71 applicants' -> 71, 'Be among the first 25 applicants' -> None."""
    if not caption or "among the first" in caption.lower():
        return None
    m = APPLICANTS_RE.search(caption)
    return int(m.group(1).replace(",", "")) if m else None


def description_text(el):
    if not el:
        return ""
    for br in el.find_all("br"):
        br.replace_with("\n")
    lines = (line.strip() for line in el.get_text("\n").splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def apply_type(soup, html):
    if soup.select_one("[data-tracking-control-name=public_jobs_apply-link-onsite]"):
        return "easy_apply"
    if "apply-button__offsite" in html or soup.select_one("[data-tracking-control-name*=apply-link-offsite]"):
        return "offsite"
    return ""


def parse_job_detail(html):
    soup = BeautifulSoup(html, "lxml")
    title = text(soup.select_one("h2.top-card-layout__title, h1.top-card-layout__title, .topcard__title"))
    if not title:
        raise DetailParseError("job title not found, unexpected page layout")

    company_link = soup.select_one("a.topcard__org-name-link")
    company_url = company_link.get("href", "").split("?")[0] if company_link else ""
    logo = soup.select_one("img.artdeco-entity-image[data-delayed-url]")

    criteria = {}
    for item in soup.select("li.description__job-criteria-item"):
        key = text(item.select_one("h3, .description__job-criteria-subheader"))
        value = text(item.select_one("span, .description__job-criteria-text"))
        if key:
            criteria[key] = value

    desc = soup.select_one("div.show-more-less-html__markup, div.description__text")
    salary_el = soup.select_one(".compensation__salary, .salary")
    applicants = text(soup.select_one(".num-applicants__caption"))

    data = {
        "title": title,
        "company_name": text(company_link) or text(soup.select_one(".topcard__flavor:not(.topcard__flavor--bullet)")),
        "company_slug": company_slug(company_url),
        "company_url": company_url,
        "company_logo": logo.get("data-delayed-url", "") if logo else "",
        "location": text(soup.select_one(".topcard__flavor--bullet")),
        "posted_ago": text(soup.select_one(".posted-time-ago__text")),
        "applicants": applicants,
        "applicants_count": parse_applicants(applicants),
        "salary": text(salary_el),
        "salary_note": text(soup.select_one(".compensation__description")),
        "description_html": desc.decode_contents().strip() if desc else "",
        "description_text": description_text(desc),
        "apply_type": apply_type(soup, html),
        "is_closed": any(m in html for m in CLOSED_MARKERS),
        "criteria": criteria,
    }
    for label, field in CRITERIA_FIELDS.items():
        data[field] = next((v for k, v in criteria.items() if k.lower() == label), "")
    return data
