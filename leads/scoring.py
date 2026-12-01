"""Rank leads. Every point has a printed reason, so any score can be explained from the report alone.

The weights in config/scoring.json are starting guesses (a business with a broken website is a better lead than
one with none, and so on), not measured results. Tune them from real outcomes once leads have been contacted.
"""
import json
import pathlib
import re

from .normalize import haversine_m, is_social

MOBILE = re.compile(r"\+91[6-9]\d{9}")


def load_config(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def category_points(lead, cfg):
    cat = cfg["category_points"]
    words = set(re.split(r"[^a-z]+", f"{lead.get('category') or ''} {lead.get('basic_category') or ''}".lower()))
    best = cat["default"]
    label = "other business type"
    for g in cat["groups"]:
        hit = words & set(g["words"])
        if hit and g["points"] > best:
            best, label = g["points"], sorted(hit)[0]
    return best, label


def score_lead(lead, cfg, center=None):
    """Return (score, reasons). `center` = (lat, lon, radius_m) of the locality, for the distance bonus."""
    w = cfg["weights"]
    pts = []                                      # (points, reason)

    status = lead.get("web_status")
    if status == "known_broken":
        pts.append((w["broken_website"], "listed website not working"))
    elif status == "found_possible":
        pts.append((w["possible_website"], "possible website found (needs a look)"))
    else:
        pts.append((w["no_website"], "no website found (unverified)" if status else "no website known (not checked yet)"))

    if any(is_social(x) for x in lead["socials"]):
        pts.append((w["social_only"], "has a social page but no working website"))

    phone = lead["phones"][0] if lead["phones"] else ""
    if MOBILE.fullmatch(phone):
        pts.append((w["mobile_number"], "mobile number (WhatsApp-able)"))
    elif phone:
        pts.append((w["landline_number"], "landline number"))

    if len(lead["sources"]) > 1:
        pts.append((w["in_both_sources"], "listed in both OpenStreetMap and Overture"))

    cat_pts, cat_label = category_points(lead, cfg)
    pts.append((cat_pts, f"business type: {cat_label}"))

    conf = lead["confidence"] if lead["confidence"] is not None else w["osm_only_confidence"]
    pts.append((round(conf * w["confidence_max"], 1), f"data confidence {conf:.2f}"))

    if lead.get("emails"):
        pts.append((w["has_email"], "email address listed"))
    if lead.get("address"):
        pts.append((w["has_address"], "address listed"))

    if center and lead.get("lat") is not None:
        lat, lon, radius = center
        d = haversine_m(lat, lon, lead["lat"], lead["lon"])
        bonus = round(w["distance_max"] * max(0.0, 1 - d / radius), 1)
        if bonus > 0:
            pts.append((bonus, f"{d / 1000:.1f} km from the centre"))

    total = round(min(sum(p for p, _ in pts), w["max_score"]), 1)
    return total, [f"{r} +{p:g}" for p, r in pts if p]


def rank(leads, cfg, center=None):
    """Add 'score' and 'why' to each lead and return them best first."""
    for l in leads:
        l["score"], reasons = score_lead(l, cfg, center)
        l["why"] = "; ".join(reasons)
    return sorted(leads, key=lambda l: (-l["score"], l["name"]))
