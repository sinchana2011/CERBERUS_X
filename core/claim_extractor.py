"""Rule-based claim extraction for CERBERUS-X (no LLM, fully local).

Turns the located segments produced by the extractor + sanitizer into ``Claim``
objects and resolves entity names through an ``EntityResolver``.

Recognised patterns (English only):
  * CSV rows with entity/attribute/value/unit/timestamp/source columns
  * "<X> ordered|dispatched|shipped|delivered N units ... on <Order/Shipment id>"
  * "<Order/Shipment id> delivered N units"  /  "N units of <id> were delivered"
  * "<Person> is the CEO of <Org>"            -> predicate ``role:ceo``
  * "<Person> succeeds <Person>"              -> predicate ``succeeds``
  * "Truck TR-55 departed|arrived <Place> on <date> at <time>"
  * "<Person> signed|attended|visited ... in/at <Place> on <date> at <time>"
  * "Date: YYYY-MM-DD" header lines give a default date to following text

Suspicious segments (hidden text, injection) are extracted too but the claims are
flagged ``suspicious=True`` so they stay visible for forensic review and can
never become verified facts. Text in a suspicious segment never sets the date
context.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from core.entity_resolver import EntityResolver, MatchResult
from core.sanitizer import SanitizationResult, SanitizedSegment
from core.schemas import Claim, SourceDocument, WorkflowStage, make_id

# --------------------------------------------------------------------------- #
# Dates
# --------------------------------------------------------------------------- #
_TS_RE = re.compile(
    r"(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})"
    r"(?:[ T]+(?:at\s+)?(?P<h>\d{1,2}):(?P<mi>\d{2}))?"
)
_HEADER_DATE_RE = re.compile(r"^\s*date\s*[:\-]\s*(?P<ts>.+?)\s*$", re.IGNORECASE)


def parse_timestamp(text: Optional[str]) -> Optional[datetime]:
    """Parse the first ``YYYY-MM-DD[ HH:MM]`` found in ``text`` (naive); else ``None``."""
    if not text:
        return None
    match = _TS_RE.search(text)
    if not match:
        return None
    try:
        return datetime(int(match["y"]), int(match["mo"]), int(match["d"]),
                        int(match["h"] or 0), int(match["mi"] or 0))
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Patterns
# --------------------------------------------------------------------------- #
_TS = r"\d{4}-\d{2}-\d{2}(?:\s+(?:at\s+)?\d{1,2}:\d{2})?"
_NAME = r"(?:[A-Z]\.|[A-Z][a-z]+)(?:\s+(?:[A-Z]\.|[A-Z][a-z]+)){1,3}"
_ORG = r"[A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*){0,4}"
_ROLE = (r"(?i:CEO|CFO|CTO|COO|Chairman|Chairperson|President|Managing Director|"
         r"General Manager|Director|Manager)")
_ITEM = r"(?:(?:Purchase Order|Order|Shipment|Consignment)\s+)?[A-Z]{2,4}-\d+"
_UNIT = r"(?i:units?|pieces|pcs|items|boxes|pallets)"
_VERB = r"(?i:ordered|dispatched|shipped|delivered|invoiced)"
_PLACE = r"[A-Z][A-Za-z]*(?:\s+[A-Z][A-Za-z]*)*"

_ROLE_RE = re.compile(
    "(?P<person>" + _NAME + r")\s+(?i:is|was|serves\s+as)\s+the\s+(?P<role>" + _ROLE
    + r")\s+of\s+(?P<org>" + _ORG + ")")
_SUCCESSION_RE = re.compile(
    "(?P<new>" + _NAME + r")\s+(?i:succeeds|replaces|replaced)\s+(?P<old>" + _NAME + ")")
_QTY_A = re.compile(
    "(?P<verb>" + _VERB + r")\s+(?P<qty>\d[\d,]*)\s+(?P<unit>" + _UNIT
    + r")\b(?:\s+of\s+[^.]*?)?\s+(?i:on|against|under|for)\s+(?P<ent>" + _ITEM + ")")
_QTY_B = re.compile(
    "(?P<ent>" + _ITEM + r")\s+(?P<verb>" + _VERB + r")\s+(?P<qty>\d[\d,]*)\s+(?P<unit>"
    + _UNIT + r")\b")
_QTY_C = re.compile(
    r"(?P<qty>\d[\d,]*)\s+(?P<unit>" + _UNIT + r")\s+of\s+(?P<ent>" + _ITEM
    + r")\s+(?:were|was)\s+(?P<verb>" + _VERB + ")")
_TRAVEL_RE = re.compile(
    r"(?P<ent>(?:Truck|Vehicle|Flight|Train|Vessel|Van)\s+[A-Z0-9]{1,5}(?:-[A-Z0-9]+)+)\s+"
    r"(?P<verb>(?i:departed|arrived|left|reached))\s+(?:(?i:from|in|at|to)\s+)?"
    r"(?P<loc>" + _PLACE + r")\s+on\s+(?P<ts>" + _TS + ")")
_PRESENCE_RE = re.compile(
    "(?P<person>" + _NAME + r")\s+(?P<verb>signed|attended|visited|inspected|audited|"
    r"reviewed|joined)\s+(?P<rest>.+?)\s+on\s+(?P<ts>" + _TS + ")")
_LOC_OFFICE = re.compile(
    r"\bthe\s+(" + _PLACE + r")\s+(?:office|warehouse|site|depot|plant|branch|hub|facility)\b")
_LOC_IN = re.compile(r"\b(?:in|at)\s+(" + _PLACE + ")")

_TITLES = {"inspector", "auditor", "manager", "officer", "engineer", "supervisor",
           "dr", "mr", "mrs", "ms", "prof"}
_STAGE_WORDS = {
    "ordered": WorkflowStage.ORDERED, "order": WorkflowStage.ORDERED,
    "dispatched": WorkflowStage.DISPATCHED, "dispatch": WorkflowStage.DISPATCHED,
    "shipped": WorkflowStage.DISPATCHED, "shipment": WorkflowStage.DISPATCHED,
    "delivered": WorkflowStage.DELIVERED, "delivery": WorkflowStage.DELIVERED,
    "invoiced": WorkflowStage.INVOICED, "invoice": WorkflowStage.INVOICED,
}
_TRAVEL_VERBS = {"departed": "departed", "left": "departed",
                 "arrived": "arrived", "reached": "arrived"}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def stage_from_word(word: Optional[str]) -> WorkflowStage:
    """Map a verb/noun such as ``dispatched`` to a workflow stage."""
    return _STAGE_WORDS.get((word or "").strip().lower(), WorkflowStage.UNKNOWN)


def infer_entity_type(name: str) -> Optional[str]:
    """Guess an entity type from a leading keyword (``Shipment ...`` -> shipment)."""
    low = name.strip().lower()
    if low.startswith(("purchase order", "order ")):
        return "order"
    if low.startswith(("shipment", "consignment")):
        return "shipment"
    if low.startswith(("truck", "vehicle", "van", "flight", "train", "vessel")):
        return "vehicle"
    return None


def _clean(name: str) -> str:
    return " ".join(name.split()).strip(" .,;:")


def _strip_titles(name: str) -> str:
    tokens = name.split()
    while len(tokens) > 1 and tokens[0].strip(".").lower() in _TITLES:
        tokens.pop(0)
    return " ".join(tokens)


def _to_number(text: str) -> Optional[float]:
    try:
        return float(text.replace(",", "").strip())
    except ValueError:
        return None


def _norm_unit(unit: Optional[str]) -> Optional[str]:
    if not unit or not unit.strip():
        return None
    low = unit.strip().lower()
    return "units" if low == "unit" else low


def _location_from(rest: str) -> Optional[str]:
    office = _LOC_OFFICE.search(rest)
    if office:
        return office.group(1)
    found = _LOC_IN.findall(rest)
    return found[-1] if found else None


# --------------------------------------------------------------------------- #
# Builder
# --------------------------------------------------------------------------- #
class _Builder:
    """Collects claims for one document and resolves entities."""

    def __init__(self, doc: SourceDocument, resolver: EntityResolver) -> None:
        self.doc = doc
        self.resolver = resolver
        self.claims: list[Claim] = []
        self.notes: list[str] = []
        self.item: Optional[SanitizedSegment] = None
        self._seen: set[tuple] = set()
        self._n = 0

    def _resolve(self, name: str, entity_type: Optional[str]) -> Optional[MatchResult]:
        try:
            result = self.resolver.resolve(name, entity_type)
        except ValueError:
            return None
        if result.needs_review and self.item is not None:
            self.notes.append(f"{self.doc.filename} ({self.item.segment.locator}): "
                              f"{result.explanation}")
        return result

    def add(self, *, entity_name: str, entity_type: Optional[str], predicate: str,
            value: str, stage: WorkflowStage = WorkflowStage.UNKNOWN,
            value_num: Optional[float] = None, unit: Optional[str] = None,
            event_time: Optional[datetime] = None, location: Optional[str] = None,
            source_label: Optional[str] = None,
            value_entity_type: Optional[str] = None) -> None:
        assert self.item is not None
        name = _clean(entity_name)
        result = self._resolve(name, entity_type)
        if result is None:
            return
        value = _clean(value)
        if value_entity_type:
            value_result = self._resolve(value, value_entity_type)
            if value_result is not None and value_result.canonical_name:
                value = value_result.canonical_name
        seg = self.item.segment
        key = (result.entity_id, predicate, stage, value, event_time, location,
               source_label, seg.locator)
        if key in self._seen:
            return
        self._seen.add(key)
        self._n += 1
        self.claims.append(Claim(
            id=make_id("clm", self.doc.id, seg.locator, self._n, predicate, value),
            source_id=self.doc.id, source_label=source_label, entity_name=name,
            entity_id=result.entity_id, predicate=predicate, value=value,
            value_num=value_num, unit=_norm_unit(unit), stage=stage,
            event_time=event_time, location=location, raw_text=seg.text.strip(),
            locator=seg.locator, suspicious=self.item.suspicious))


# --------------------------------------------------------------------------- #
# Segment handlers
# --------------------------------------------------------------------------- #
def _csv_claims(b: _Builder, fields: dict[str, str]) -> None:
    f = {k.strip().lower(): (v or "").strip() for k, v in fields.items()}

    # 1. Access badge log rows (CSV)
    if "badge_id" in f and ("employee_name" in f or "zone" in f):
        person = _strip_titles(f.get("employee_name") or f["badge_id"])
        zone = f.get("zone", "")
        ts = parse_timestamp(f.get("timestamp_ist") or f.get("timestamp"))
        door_status = f.get("door_status", "OK")
        val = f"{zone} ({door_status})" if door_status and door_status != "OK" else zone
        b.add(
            entity_name=person,
            entity_type="person",
            predicate="badge_access",
            value=val or f["badge_id"],
            location=zone or None,
            event_time=ts,
            source_label=f.get("event_id") or f.get("badge_id"),
        )
        if zone.lower() == "loading dock":
            b.add(
                entity_name="Loading Dock",
                entity_type="location",
                predicate="dock_exit",
                value=f"{person} ({f.get('direction', '')})".strip(),
                location="Loading Dock",
                event_time=ts,
                source_label=f.get("event_id") or f.get("badge_id"),
            )
        return

    # 2. Network auth audit rows (JSON)
    if "auth_type" in f and ("employee_name" in f or "user_id" in f):
        person = _strip_titles(f.get("employee_name") or f["user_id"])
        auth_type = f["auth_type"].upper()
        login_dt = parse_timestamp(f.get("login_time"))
        logout_dt = parse_timestamp(f.get("logout_time"))
        if auth_type == "VPN_REMOTE":
            geo = f.get("geo_location") or f.get("source_ip") or "REMOTE"
            window = logout_dt.isoformat() if logout_dt else None
            b.add(
                entity_name=person,
                entity_type="person",
                predicate="vpn_session",
                value=geo,
                unit=window,
                location=geo,
                event_time=login_dt,
                source_label=f.get("session_id") or f.get("user_id"),
            )
        else:
            zone = f.get("zone") or f.get("terminal_id") or "LOCAL"
            b.add(
                entity_name=person,
                entity_type="person",
                predicate="terminal_auth",
                value=f"{zone} ({f.get('terminal_id', '')})".strip(),
                location=zone,
                event_time=login_dt,
                source_label=f.get("session_id") or f.get("user_id"),
            )
        return

    # 3. Asset inventory manifest rows (XLSX)
    if "asset_tag" in f and "item_description" in f:
        status_next = f.get("status_at_0800_next_day", "").upper()
        if status_next == "MISSING":
            w_num = _to_number(f.get("weight_kg", ""))
            b.add(
                entity_name="Loading Dock",
                entity_type="location",
                predicate="missing_asset_weight_kg",
                value=f"{f['item_description']} ({f['asset_tag']})",
                value_num=w_num,
                unit="kg",
                location=f.get("expected_zone") or None,
                source_label=f["asset_tag"],
            )
        return

    entity = f.get("entity") or f.get("subject")
    attribute = (f.get("attribute") or f.get("predicate") or "").lower().replace(" ", "_")
    value = f.get("value", "")
    if not entity or not attribute or not value:
        return
    when = parse_timestamp(f.get("timestamp") or f.get("time") or f.get("date"))
    label = f.get("source") or f.get("source_label") or None
    match = re.match(r"^(?:quantity|qty)(?:_(?P<stage>[a-z]+))?$", attribute)
    if match:
        number = _to_number(value)
        if number is None:
            return
        stage = stage_from_word(match.group("stage") or f.get("stage"))
        b.add(entity_name=entity, entity_type=infer_entity_type(entity), predicate="quantity",
              value=f"{number:g}", value_num=number, unit=f.get("unit"), stage=stage,
              event_time=when, source_label=label)
    else:
        b.add(entity_name=entity, entity_type=infer_entity_type(entity), predicate=attribute,
              value=value, stage=stage_from_word(f.get("stage")), event_time=when,
              source_label=label)


_KV_LINE_RE = re.compile(r"^\s*(?P<key>[A-Za-z][A-Za-z0-9\s/\-]{1,45}?)\s*[:\-]\s*(?P<val>.+?)\s*$")
_PROSE_ATTR_RE = re.compile(
    r"(?P<person>" + _NAME + r")(?:'s|s')?\s+"
    r"(?P<attr>annual\s+(?:fixed\s+)?salary|salary|designation|notice\s+period|annual\s+leave)\s+"
    r"(?:is|was|has\s+been\s+revised\s+to|revised\s+to)\s+"
    r"(?P<val>[^.;\n]+)",
    re.IGNORECASE,
)

_SUBJECT_KEYS: dict[str, str] = {
    "employee": "person",
    "employee name": "person",
    "name": "person",
    "person": "person",
    "candidate": "person",
    "vendor": "organization",
    "supplier": "organization",
    "company": "organization",
    "organization": "organization",
    "org": "organization",
    "client": "organization",
    "project": "project",
    "project name": "project",
    "contract": "contract",
}

_ATTRIBUTE_MAP: dict[str, str] = {
    "employee id": "employee_id",
    "emp id": "employee_id",
    "annual fixed salary": "annual_salary",
    "annual salary": "annual_salary",
    "fixed salary": "annual_salary",
    "salary": "salary",
    "monthly salary inr": "salary",
    "monthly salary": "salary",
    "ctc": "annual_salary",
    "compensation": "annual_salary",
    "designation": "designation",
    "job title": "designation",
    "role": "designation",
    "position": "designation",
    "annual leave": "annual_leave",
    "leave entitlement": "annual_leave",
    "paid leave": "annual_leave",
    "notice period": "notice_period",
    "remote working policy": "remote_policy",
    "remote policy": "remote_policy",
    "wfh policy": "remote_policy",
    "work from home": "remote_policy",
    "project budget": "project_budget",
    "budget": "project_budget",
    "completion date": "completion_date",
    "project completion date": "completion_date",
    "deadline": "completion_date",
    "allocation": "allocation_percentage",
    "allocation percentage": "allocation_percentage",
    "employee allocation": "allocation_percentage",
    "contract amount": "contract_amount",
    "contract value": "contract_amount",
    "payment schedule": "payment_schedule",
    "payment terms": "payment_schedule",
    "payment condition": "payment_schedule",
    "support period": "support_period",
    "vendor support period": "support_period",
    "department": "department",
    "location": "location",
}

_NUM_UNIT_RE = re.compile(
    r"^(?:(?P<prefix>INR|USD|EUR|GBP|Rs\.?|\$|€|£)\s*)?"
    r"(?P<num>\d[\d,]*(?:\.\d+)?)"
    r"(?:\s*(?P<suffix>%|days?|months?|years?|weeks?|hrs?|hours?))?$",
    re.IGNORECASE,
)


def _parse_value_and_unit(raw_val: str) -> tuple[str, Optional[float], Optional[str]]:
    cleaned = raw_val.strip().rstrip(".")
    m = _NUM_UNIT_RE.match(cleaned)
    if m:
        num = _to_number(m["num"])
        unit = m["prefix"] or m["suffix"]
        if unit:
            unit = unit.strip().rstrip(".")
            if unit == "$":
                unit = "USD"
            elif unit.lower() in ("rs", "rs."):
                unit = "INR"
        return cleaned, num, unit
    return cleaned, None, None


_DEPARTURE_RE = re.compile(
    r"(?:(?P<hm1>\d{1,2}:\d{2})\s*-\s*Observed\s+)?(?P<person>" + _NAME + r")\s*(?:\([^)]+\))?\s+(?:left\s+the\s+building|leaving\s+through)\b.*?(?:at\s+(?P<hm2>\d{1,2}:\d{2}))?",
    re.IGNORECASE,
)
_REMOTE_BADGE_RE = re.compile(
    r"(?P<person>" + _NAME + r")\s*(?:\([^)]+\))?\s+.*?(?:badge\s+(?:was\s+)?lost|reported\s+(?:her|his|their)\s+badge\s+lost)\b.*?\bworking\s+(?:remotely\s+from|from\s+home\s+in)\s+(?P<loc>[A-Za-z][A-Za-z\s,]+?)(?:\s+all\s+evening|\.|$)",
    re.IGNORECASE,
)
_SEAL_INTACT_RE = re.compile(
    r"(?:At|Upon\s+checking\s+at)\s+(?P<hm>\d{1,2}:\d{2})\s*(?:IST)?,?\s+.*?(?:Loading\s+Dock\s+Gate\s+)?Seal\s+#?(?P<seal>[A-Z0-9\-]+)\s+appeared\s+(?P<status>intact|breached)",
    re.IGNORECASE,
)


def _time_with_date(default_time: Optional[datetime], hm: str) -> Optional[datetime]:
    if default_time is None:
        return None
    try:
        h, m = (int(x) for x in hm.split(":"))
        return default_time.replace(hour=h, minute=m, second=0, microsecond=0)
    except Exception:
        return default_time


def _text_claims(
    b: _Builder,
    text: str,
    default_time: Optional[datetime],
    subject_ctx: Optional[list[Optional[str]]] = None,
) -> None:
    sentence_time = parse_timestamp(text) or default_time

    # Forensic prose: departure, lost badge / remote work, and seal inspection
    m_dep = _DEPARTURE_RE.search(text)
    if m_dep:
        hm = m_dep["hm1"] or m_dep["hm2"] or "00:00"
        b.add(
            entity_name=_strip_titles(m_dep["person"]),
            entity_type="person",
            predicate="departure",
            value=f"Left building at {hm} IST",
            event_time=_time_with_date(default_time, hm),
        )
        return

    m_rem = _REMOTE_BADGE_RE.search(text)
    if m_rem:
        b.add(
            entity_name=_strip_titles(m_rem["person"]),
            entity_type="person",
            predicate="remote_work",
            value=m_rem["loc"].strip(),
            location=m_rem["loc"].strip(),
            event_time=sentence_time,
        )
        return

    m_seal = _SEAL_INTACT_RE.search(text)
    if m_seal:
        b.add(
            entity_name="Loading Dock",
            entity_type="location",
            predicate="seal_status",
            value=m_seal["status"].upper(),
            location="Loading Dock",
            event_time=_time_with_date(default_time, m_seal["hm"]),
            source_label=m_seal["seal"],
        )
        return

    # Weigh-sensor OCR key-value lines
    m_seal_ocr = re.search(r"GATE\s+SEAL\s+ID\s*:\s*SEAL\s*#?(?P<seal>[A-Z0-9\-]+)\s*\(STATUS:\s*(?P<status>BREACHED|INTACT)\)", text, re.IGNORECASE)
    if m_seal_ocr:
        b.add(
            entity_name="Loading Dock",
            entity_type="location",
            predicate="seal_status",
            value=m_seal_ocr["status"].upper(),
            location="Loading Dock",
            event_time=sentence_time,
            source_label=m_seal_ocr["seal"],
        )
        return

    m_ocr_kv = re.match(r"^\s*(SEAL STATUS|NET PAYLOAD)\s*:\s*(.+?)\s*$", text, re.IGNORECASE)
    if m_ocr_kv:
        k_up = m_ocr_kv.group(1).upper()
        v_raw = m_ocr_kv.group(2).strip()
        if k_up == "SEAL STATUS":
            b.add(
                entity_name="Loading Dock",
                entity_type="location",
                predicate="seal_status",
                value=v_raw.upper(),
                location="Loading Dock",
                event_time=sentence_time,
            )
            return
        if k_up == "NET PAYLOAD":
            w_num = _to_number(re.sub(r"[^\d.]", "", v_raw))
            b.add(
                entity_name="Loading Dock",
                entity_type="location",
                predicate="net_payload_kg",
                value=v_raw,
                value_num=w_num,
                unit="kg",
                location="Loading Dock",
                event_time=sentence_time,
            )
            return

    # Multi-field delimited lines: "Key: Val | Key: Val" or "Key=Val; Key=Val"
    if ("|" in text or ";" in text) and (":" in text or "=" in text):
        parts = re.split(r"\s*[|;]\s*", text.strip())
        if len(parts) >= 2:
            kv_pairs: list[tuple[str, str]] = []
            for part in parts:
                m_kv = re.match(r"^\s*([A-Za-z][A-Za-z0-9\s/\-]{1,45}?)\s*[:=]\s*(.+?)\s*$", part)
                if m_kv:
                    kv_pairs.append((re.sub(r"\s+", " ", m_kv.group(1).strip().lower()), m_kv.group(2).strip()))
            if kv_pairs:
                row_subj: Optional[str] = None
                row_subj_type = "person"
                row_time = sentence_time
                for k, v in kv_pairs:
                    if k in _SUBJECT_KEYS and v:
                        row_subj = _strip_titles(v)
                        row_subj_type = _SUBJECT_KEYS[k]
                    elif k in ("month", "pay period", "date", "dispatch date") and not row_time:
                        if re.match(r"^\d{4}-\d{2}$", v):
                            row_time = parse_timestamp(f"{v}-01")
                        else:
                            row_time = parse_timestamp(v)
                if not row_subj:
                    for k, v in kv_pairs:
                        if k in ("employee id", "emp id") and v:
                            row_subj = v
                            row_subj_type = "person"
                            break
                if row_subj:
                    for k, v in kv_pairs:
                        if k in _ATTRIBUTE_MAP:
                            pred = _ATTRIBUTE_MAP[k]
                            val_str, val_num, unit = _parse_value_and_unit(v)
                            b.add(
                                entity_name=row_subj,
                                entity_type=row_subj_type,
                                predicate=pred,
                                value=val_str,
                                value_num=val_num,
                                unit=unit,
                                event_time=row_time,
                            )
                    return

    # Key-Value structured lines (e.g. "Employee: Ananya Rao", "Annual Fixed Salary: INR 12,00,000")
    kv = _KV_LINE_RE.match(text)
    if kv:
        raw_key = re.sub(r"\s+", " ", kv["key"].strip().lower())
        raw_val = kv["val"].strip()
        if raw_key in _SUBJECT_KEYS and subject_ctx is not None:
            subject_ctx[0] = _strip_titles(raw_val)
            subject_ctx[1] = _SUBJECT_KEYS[raw_key]
            return
        if raw_key in ("effective date", "document date", "valid from"):
            parsed_dt = parse_timestamp(raw_val)
            if parsed_dt is not None and subject_ctx is not None:
                # Store ISO date string in subject_ctx[2] if available
                if len(subject_ctx) > 2:
                    subject_ctx[2] = parsed_dt.isoformat()
            return
        if raw_key in _ATTRIBUTE_MAP:
            pred = _ATTRIBUTE_MAP[raw_key]
            subj = (subject_ctx[0] if subject_ctx and subject_ctx[0] else b.doc.filename)
            subj_type = (subject_ctx[1] if subject_ctx and subject_ctx[1] else "document")
            val_str, val_num, unit = _parse_value_and_unit(raw_val)
            b.add(
                entity_name=subj,
                entity_type=subj_type,
                predicate=pred,
                value=val_str,
                value_num=val_num,
                unit=unit,
                event_time=sentence_time,
            )
            return

    # Natural language prose attribute statements
    for m in _PROSE_ATTR_RE.finditer(text):
        person = _strip_titles(m["person"])
        raw_attr = re.sub(r"\s+", " ", m["attr"].strip().lower())
        pred = _ATTRIBUTE_MAP.get(raw_attr, raw_attr.replace(" ", "_"))
        val_str, val_num, unit = _parse_value_and_unit(m["val"])
        b.add(
            entity_name=person,
            entity_type="person",
            predicate=pred,
            value=val_str,
            value_num=val_num,
            unit=unit,
            event_time=sentence_time,
        )

    for m in _ROLE_RE.finditer(text):
        role = m["role"].lower().replace(" ", "_")
        b.add(entity_name=m["org"], entity_type="organization", predicate=f"role:{role}",
              value=m["person"], event_time=sentence_time, value_entity_type="person")

    for m in _SUCCESSION_RE.finditer(text):
        b.add(entity_name=m["new"], entity_type="person", predicate="succeeds",
              value=m["old"], event_time=sentence_time, value_entity_type="person")

    for pattern in (_QTY_A, _QTY_B, _QTY_C):
        for m in pattern.finditer(text):
            number = _to_number(m["qty"])
            if number is None:
                continue
            ent = _clean(m["ent"])
            b.add(entity_name=ent, entity_type=infer_entity_type(ent), predicate="quantity",
                  value=f"{number:g}", value_num=number, unit=m["unit"],
                  stage=stage_from_word(m["verb"]), event_time=sentence_time)

    for m in _TRAVEL_RE.finditer(text):
        verb = _TRAVEL_VERBS[m["verb"].lower()]
        place = _clean(m["loc"])
        b.add(entity_name=m["ent"], entity_type=infer_entity_type(m["ent"]), predicate=verb,
              value=place, location=place, event_time=parse_timestamp(m["ts"]))

    for m in _PRESENCE_RE.finditer(text):
        place = _location_from(m["rest"])
        if not place:
            continue
        b.add(entity_name=_strip_titles(m["person"]), entity_type="person",
              predicate="location", value=place, location=place,
              event_time=parse_timestamp(m["ts"]))


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def extract_claims(sanitized: SanitizationResult,
                   resolver: EntityResolver) -> tuple[list[Claim], list[str]]:
    """Extract claims from every segment of a sanitized document.

    Returns ``(claims, notes)``; ``notes`` holds entity-resolution remarks that need
    human review. Claims from suspicious segments are included and flagged.
    """
    builder = _Builder(sanitized.document, resolver)
    current_date: Optional[datetime] = None
    subject_ctx: list[Optional[str]] = [None, None]
    for item in sanitized.segments:
        builder.item = item
        seg = item.segment
        try:
            if seg.fields is not None:
                _csv_claims(builder, seg.fields)
                continue
            header = _HEADER_DATE_RE.match(seg.text)
            if header and not item.suspicious:
                current_date = parse_timestamp(header["ts"])
                continue
            _text_claims(builder, seg.text, None if item.suspicious else current_date, subject_ctx)
        except Exception as exc:  # one odd line must not abort the document
            builder.notes.append(f"{sanitized.document.filename} ({seg.locator}): "
                                 f"claim extraction failed: {exc}")
    return builder.claims, builder.notes