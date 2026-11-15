"""Split a search into slices to bypass the 1000 results cap of the guest search API.

Only geoId and f_TPR are honoured by the guest API, so a saturated slice is split:
country -> regions (states), then by narrower "posted within" windows (30d -> 7d -> 1d).
Slices may overlap, duplicates are dropped on upsert.
"""
DAY = 86400
TIME_WINDOWS = [30 * DAY, 7 * DAY, DAY]


def make_slice(geo_id, location, level, tpr=None):
    return {"geo_id": str(geo_id), "location": location, "level": level, "tpr": tpr}


def slice_key(s):
    return f"{s['geo_id']}:{s['tpr'] or 'any'}"


def slice_label(s):
    window = f"{s['tpr'] // 3600}h" if s["tpr"] else "any time"
    return f"{s['location']} [{window}]"


def slice_params(s, keywords):
    params = {"keywords": keywords, "location": s["location"], "geoId": s["geo_id"]}
    if s["tpr"]:
        params["f_TPR"] = f"r{s['tpr']}"
    return params


def root_slice(query):
    tpr = query.max_age_days * DAY if query.max_age_days else None
    return make_slice(query.country.geo_id, query.country.name, "country", tpr)


def split_slice(s, regions=()):
    """Children of a saturated slice. regions: iterable of (geo_id, name, country_name)."""
    if s["level"] == "country" and regions:
        return [make_slice(geo, f"{name}, {country}", "region", s["tpr"]) for geo, name, country in regions]
    narrower = [w for w in TIME_WINDOWS if s["tpr"] is None or w < s["tpr"]]
    if not narrower:
        return []
    return [make_slice(s["geo_id"], s["location"], s["level"], narrower[0])]
