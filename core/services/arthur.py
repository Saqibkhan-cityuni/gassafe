"""
Arthur Online integration.

Arthur API v2 facts (from developer.arthuronline.co.uk):
  * OAuth 2.0 Authorization Code
      authorize: https://auth.arthuronline.co.uk/oauth/authorize
      token:     https://auth.arthuronline.co.uk/oauth/token
  * Every call needs  Authorization: Bearer <token>  AND  X-EntityID: <entity id>
  * Access token lasts 14 days, refresh token 21 days
  * 5,000 requests/hour across the platform
  * Writes are NOT idempotent – we only READ from Arthur.

The exact JSON field names for certificates should be confirmed against the
live API once Arthur gives you credentials. All field mapping lives in
`_map_property()` and `_map_certificate()` below, so that's the only place to
change. Each mapper tries several likely names.

Until you have credentials, ARTHUR_MOCK=1 makes the sync return realistic
fake data so you can build and demo everything end to end.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..models import Agency, Certificate, Landlord, Property
from ..utils import normalise_postcode

log = logging.getLogger("core.arthur")


class ArthurError(Exception):
    pass


# ---------------------------------------------------------------- OAuth

def authorize_url(state: str, redirect_uri: str) -> str:
    params = {
        "response_type": "code",
        "client_id": settings.ARTHUR_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "state": state,
    }
    return f"{settings.ARTHUR_AUTH_URL}?{urlencode(params)}"


def exchange_code(agency: Agency, code: str, redirect_uri: str) -> None:
    _token_request(
        agency,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        },
    )


def _refresh(agency: Agency) -> None:
    if not agency.arthur_refresh_token:
        raise ArthurError("Arthur connection expired – the agency needs to reconnect.")
    _token_request(
        agency, {"grant_type": "refresh_token", "refresh_token": agency.arthur_refresh_token}
    )


def _token_request(agency: Agency, data: dict) -> None:
    data = {
        **data,
        "client_id": settings.ARTHUR_CLIENT_ID,
        "client_secret": settings.ARTHUR_CLIENT_SECRET,
    }
    resp = requests.post(settings.ARTHUR_TOKEN_URL, data=data, timeout=30)
    if resp.status_code != 200:
        raise ArthurError(f"Arthur token request failed ({resp.status_code}): {resp.text[:300]}")
    tok = resp.json()
    agency.arthur_access_token = tok["access_token"]
    agency.arthur_refresh_token = tok.get("refresh_token", agency.arthur_refresh_token)
    agency.arthur_token_expires = timezone.now() + timedelta(
        seconds=int(tok.get("expires_in", 14 * 24 * 3600))
    )
    agency.save()


# ---------------------------------------------------------------- API client

class ArthurClient:
    def __init__(self, agency: Agency):
        self.agency = agency
        if not agency.arthur_entity_id:
            raise ArthurError("No Arthur Entity ID saved for this agency.")

    def _headers(self):
        if self.agency.arthur_token_expires and self.agency.arthur_token_expires < timezone.now() + timedelta(hours=1):
            _refresh(self.agency)
        return {
            "Authorization": f"Bearer {self.agency.arthur_access_token}",
            "X-EntityID": str(self.agency.arthur_entity_id),
            "Accept": "application/json",
        }

    def get(self, path: str, params: dict | None = None) -> dict:
        url = settings.ARTHUR_API_BASE.rstrip("/") + "/" + path.lstrip("/")
        resp = requests.get(url, headers=self._headers(), params=params or {}, timeout=30)
        if resp.status_code == 401:
            _refresh(self.agency)
            resp = requests.get(url, headers=self._headers(), params=params or {}, timeout=30)
        if resp.status_code != 200:
            raise ArthurError(f"GET {path} failed ({resp.status_code}): {resp.text[:300]}")
        return resp.json()

    def paged(self, path: str, per_page: int = 100):
        """Arthur wraps results as {status, data, pagination}. Walk every page."""
        page = 1
        while True:
            body = self.get(path, {"page": page, "limit": per_page})
            items = body.get("data") or []
            if isinstance(items, dict):
                items = [items]
            yield from items
            pag = body.get("pagination") or body.get("meta") or {}
            last = pag.get("pageCount") or pag.get("last_page") or pag.get("total_pages")
            if not items or (last and page >= int(last)) or (not last and len(items) < per_page):
                break
            page += 1

    def properties(self):
        return self.paged("/properties")

    def certificates_for(self, property_id):
        return self.paged(f"/properties/{property_id}/certificates")


# ---------------------------------------------------------------- mapping

def _first(d: dict, *keys, default=None):
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                break
        if cur not in (None, ""):
            return cur
    return default


def _parse_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    s = str(value)[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _cert_type(raw: str) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("name") or raw.get("title") or ""
    t = str(raw or "").lower()
    if "gas" in t or "cp12" in t or "lgsr" in t:
        return "gas"
    if "eicr" in t or "electric" in t:
        return "eicr"
    if "epc" in t or "energy" in t:
        return "epc"
    return None


def _map_property(p: dict) -> dict:
    return {
        "external_id": str(_first(p, "id", "property_id")),
        "address_line1": _first(p, "address_line_1", "address1", "address.line1", "name", default="Unknown"),
        "address_line2": _first(p, "address_line_2", "address2", "address.line2", default=""),
        "town": _first(p, "city", "town", "address.city", default=""),
        "postcode": normalise_postcode(_first(p, "postcode", "post_code", "address.postcode", default="")),
        "landlord_id": _first(p, "owner_id", "owner.id", "landlord_id"),
        "landlord_name": _first(p, "owner_name", "owner.name", "owner.full_name", default=""),
        "landlord_email": _first(p, "owner_email", "owner.email", default=""),
        "landlord_phone": _first(p, "owner_mobile", "owner.mobile", "owner.phone", default=""),
    }


def _map_certificate(c: dict) -> dict | None:
    ctype = _cert_type(_first(c, "certificate_type.name", "certificate_type", "type.name", "type", "name", default=""))
    expiry = _parse_date(_first(c, "expiry_date", "expires_at", "expiry", "valid_until"))
    if not ctype or not expiry:
        return None
    return {
        "external_id": str(_first(c, "id", default="")),
        "cert_type": ctype,
        "expiry_date": expiry,
        "issue_date": _parse_date(_first(c, "issue_date", "start_date", "issued_at")),
        "engineer_name": _first(c, "contractor_name", "issued_by", default=""),
    }


# ---------------------------------------------------------------- mock data

_STREETS = ["Wilmslow Rd", "Ladybarn Ln", "Burton Rd", "Barlow Moor Rd", "Mauldeth Rd",
            "Palatine Rd", "Clyde Rd", "Beech Rd", "Kingsway", "Moseley Rd"]
_POSTCODES = ["M14 5AB", "M14 6LT", "M20 2RN", "M20 6RF", "M21 9HN", "M19 2QP",
              "M21 0AZ", "M14 7DX", "M20 3FQ", "M19 1WY"]
_OWNERS = [("Amir Khan", "amir@example.com", "07700900101"),
           ("Sarah Hughes", "sarah@example.com", "07700900102"),
           ("Northgate Lets Ltd", "accounts@example.com", "07700900103"),
           ("Priya Patel", "priya@example.com", "07700900104")]


def _mock_dataset(seed: int):
    rnd = random.Random(seed)
    today = timezone.localdate()
    props = []
    for i in range(24):
        owner = _OWNERS[i % len(_OWNERS)]
        pid = f"MOCK-{seed}-{i + 1}"
        props.append({
            "id": pid,
            "address_line_1": f"{rnd.randint(1, 220)} {rnd.choice(_STREETS)}",
            "city": "Manchester",
            "postcode": _POSTCODES[i % len(_POSTCODES)],
            "owner": {"id": f"OWN-{_OWNERS.index(owner)}", "name": owner[0],
                      "email": owner[1], "mobile": owner[2]},
            "_certs": [
                {"id": f"{pid}-GAS", "certificate_type": "Gas Safety Certificate",
                 "expiry_date": (today + timedelta(days=rnd.randint(-10, 330))).isoformat()},
                {"id": f"{pid}-EICR", "certificate_type": "EICR",
                 "expiry_date": (today + timedelta(days=rnd.randint(30, 1500))).isoformat()},
            ],
        })
    return props


# ---------------------------------------------------------------- sync

@dataclass
class SyncResult:
    properties_created: int = 0
    properties_updated: int = 0
    certificates_created: int = 0
    certificates_updated: int = 0
    skipped: int = 0

    def __str__(self):
        return (f"{self.properties_created} new / {self.properties_updated} updated properties, "
                f"{self.certificates_created} new / {self.certificates_updated} updated certificates"
                + (f", {self.skipped} skipped" if self.skipped else ""))


@transaction.atomic
def sync_agency(agency: Agency) -> SyncResult:
    """Pull properties + certificates from Arthur into our database (read-only on Arthur's side)."""
    result = SyncResult()

    if settings.ARTHUR_MOCK:
        raw_props = _mock_dataset(agency.pk)
        get_certs = lambda raw: raw["_certs"]  # noqa: E731
    else:
        client = ArthurClient(agency)
        raw_props = client.properties()
        get_certs = lambda raw: client.certificates_for(_first(raw, "id"))  # noqa: E731

    for raw in raw_props:
        mp = _map_property(raw)
        if not mp["external_id"] or not mp["postcode"]:
            result.skipped += 1
            continue

        landlord = None
        if mp["landlord_id"] or mp["landlord_name"]:
            landlord, _ = Landlord.objects.update_or_create(
                agency=agency,
                external_id=str(mp["landlord_id"] or mp["landlord_name"]),
                defaults={"name": mp["landlord_name"] or "Landlord",
                          "email": mp["landlord_email"], "phone": mp["landlord_phone"]},
            )

        prop, created = Property.objects.update_or_create(
            agency=agency, external_id=mp["external_id"],
            defaults={"address_line1": mp["address_line1"], "address_line2": mp["address_line2"],
                      "town": mp["town"], "postcode": mp["postcode"], "landlord": landlord,
                      "source": "arthur"},
        )
        if created:
            result.properties_created += 1
        else:
            result.properties_updated += 1

        for raw_cert in get_certs(raw):
            mc = _map_certificate(raw_cert)
            if not mc:
                result.skipped += 1
                continue
            ext = mc.pop("external_id")
            _, c_created = Certificate.objects.update_or_create(
                property=prop, external_id=ext, defaults={**mc, "source": "arthur"},
            )
            if c_created:
                result.certificates_created += 1
            else:
                result.certificates_updated += 1

    agency.arthur_last_sync = timezone.now()
    agency.save(update_fields=["arthur_last_sync"])
    log.info("Arthur sync for %s: %s", agency, result)
    return result
