"""Parse the public company page (linkedin.com/company/{slug}): JSON-LD Organization + About block."""
import json
import re

from bs4 import BeautifulSoup

from jobs.parsers.search_parser import text

ABOUT_FIELDS = {
    "about-us__website": "website",
    "about-us__industry": "industry",
    "about-us__size": "company_size",
    "about-us__headquarters": "headquarters",
    "about-us__organizationType": "company_type",
    "about-us__foundedOn": "founded",
    "about-us__specialties": "specialties",
}
FOLLOWERS_RE = re.compile(r"([\d,]+)\s+followers")
COMPANY_ID_RE = re.compile(r"(?:f_C=|companyId=|\"companyId\"\s*:\s*\"?)(\d+)")


class CompanyParseError(Exception):
    pass


def _organization_ld(soup):
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        for item in data.get("@graph", [data]) if isinstance(data, dict) else data:
            if isinstance(item, dict) and item.get("@type") == "Organization":
                return item
    return {}


def _about_value(div):
    """About rows look like '<dt>Industry</dt><dd>Software Development</dd>'."""
    dd = div.select_one("dd")
    if dd:
        link = dd.select_one("a[href]")
        return link.get_text(strip=True) if link and div.get("data-test-id") == "about-us__website" else text(dd)
    return text(div)


def _int(value):
    try:
        return int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def parse_company(html):
    soup = BeautifulSoup(html, "lxml")
    ld = _organization_ld(soup)
    name = ld.get("name") or text(soup.select_one("h1"))
    if not name:
        raise CompanyParseError("company name not found, unexpected page layout")

    about = {}
    for div in soup.select('[data-test-id^="about-us__"]'):
        field = ABOUT_FIELDS.get(div.get("data-test-id"))
        if field:
            about[field] = _about_value(div)

    address = ld.get("address") or {}
    employees = ld.get("numberOfEmployees") or {}
    logo = ld.get("logo")
    followers = FOLLOWERS_RE.search(text(soup.select_one(".top-card-layout__first-subline")) or html)
    company_id = COMPANY_ID_RE.search(html)
    description = text(soup.select_one('[data-test-id="about-us__description"]')) or ld.get("description", "")

    return {
        "name": name,
        "linkedin_id": company_id.group(1) if company_id else "",
        "website": about.get("website") or ld.get("sameAs", ""),
        "industry": about.get("industry", ""),
        "company_size": about.get("company_size", ""),
        "employees_count": _int(employees.get("value")) if isinstance(employees, dict) else None,
        "headquarters": about.get("headquarters", ""),
        "street": address.get("streetAddress", ""),
        "city": address.get("addressLocality", ""),
        "region": address.get("addressRegion", ""),
        "postal_code": address.get("postalCode", ""),
        "country_code": address.get("addressCountry", ""),
        "company_type": about.get("company_type", ""),
        "founded": _int(about.get("founded")),
        "specialties": about.get("specialties", ""),
        "slogan": ld.get("slogan") or text(soup.select_one(".top-card-layout__second-subline")),
        "description": description,
        "followers": _int(followers.group(1)) if followers else None,
        "logo_url": (logo.get("contentUrl") if isinstance(logo, dict) else logo) or "",
        "ld": ld,
    }
