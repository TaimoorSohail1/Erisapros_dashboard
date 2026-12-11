from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re

from app.models import FormType
from app.services.ftwilliams_tags import FORM_5500_UPDATE_TAGS_BY_RULE, SCHEDULE_A_TAGS_BY_RULE
from app.services.schedule_a_broker_validation import broker_address_semantic_issue


FTW_CONTRACT_VERSION = "2026-08"


@dataclass(frozen=True)
class FTWFieldValidationIssue:
    tag: str
    value: str
    reason: str


class FTWPayloadValidationError(ValueError):
    def __init__(self, issues: list[FTWFieldValidationIssue]):
        self.issues = issues
        details = "; ".join(
            f"{issue.tag}:{issue.value} ({issue.reason})"
            for issue in issues
        )
        super().__init__(f"FT Williams pre-send validation failed: {details}")


FORM_5500_ALLOWED_UPDATE_TAGS = set(FORM_5500_UPDATE_TAGS_BY_RULE.values()) | {
    # Verified count-only writes/read-back on the disposable 2025 FTW plan.
    "NumSchAAttachedCnt",
    # Structured components emitted by the dashboard's combined sponsor-address rule.
    "SDAddressLine2",
    "SDCity",
    "SDState",
    "SDZipCode",
    # ADMINName is ignored while FTW still treats the administrator as the sponsor.
    # Emit this companion indicator when changing the administrator name.
    "AdminNameSameAsPlanSponsInd",
    "FundingInsuranceInd",
    "FundingCdSection412Ind",
    "FundingTrustInd",
    "FundingGeneralAssetInd",
    "BenefitInsuranceInd",
    "BenefitCdSection412Ind",
    "BenefitTrustInd",
    "BenefitGeneralAssetInd",
}

SCHEDULE_A_ALLOWED_UPDATE_TAGS = set(SCHEDULE_A_TAGS_BY_RULE.values()) | {
    "ScheduleDesc",
    # Editable x.PlanSponsorName, maxlength=70 on the 2025 disposable FTW form.
    # Used only to inherit a missing new-schedule header from its parent 5500.
    "PlanSponsorName",
    # Verified against the 2025 FT Williams Schedule A test form. This is the
    # HTML/ftwLink field behind the "No commissions or fees paid" checkbox.
    "OverrideCommissionsAndFees",
    # Type-2 broker replacement must send these header totals explicitly.
    # Disposable vendor read-back proved omission clears them, rather than
    # recalculating them from the replacement Broker subparts.
    "InsBrokerCommTotAmt",
    "InsBrokerFeesTotAmt",
}

SCHEDULE_A_REPEATABLE_BROKER_TAG_BASES = {
    "ProvinceOrState",
    "AddressLine1",
    "AddressLine2",
    "FeesPdText",
    "CommPdAmt",
    "FeesPdAmt",
    "ForeignAddy",
    "PostalCode",
    "ZipCode",
    "Country",
    "State",
    "City",
    "Code",
    "Name",
}

DATE_TAGS = {
    "PlanEffDate",
    "InsPolicyFromDate",
    "InsPolicyToDate",
    "PlanYearBeginDate",
    "PlanYearEndDate",
}

INTEGER_TAGS = {
    "NumSchAAttachedCnt",
    "TotPartcpBoyCnt",
    "SubtlActRtdSepCnt",
    "TotActPartcpBoyCnt",
    "TotActivePartcpCnt",
    "RtdSepPartcpRcvgCnt",
    "RtdSepPartcpFutCnt",
    "InsPrsnCoveredEoyCnt",
}

EIN_TAGS = {"InsCarrierEIN", "EIN", "SDEIN"}
NAIC_TAGS = {"InsCarrierNAICCode"}
PLAN_NUMBER_TAGS = {"SponsDfePlanNum", "PlanNum"}
BUSINESS_CODE_TAGS = {"BusinessCode"}
ZERO_ONE_INDICATOR_TAGS = {
    "AdminNameSameAsPlanSponsInd",
    "FundingInsuranceInd",
    "FundingCdSection412Ind",
    "FundingTrustInd",
    "FundingGeneralAssetInd",
    "BenefitInsuranceInd",
    "BenefitCdSection412Ind",
    "BenefitTrustInd",
    "BenefitGeneralAssetInd",
    "SchAAttachedInd",
    "OverrideCommissionsAndFees",
}
ONE_TWO_INDICATOR_TAGS = {"InsFailProvideInfoInd"}

TEXT_LIMITS = {
    "SDName": 70,
    "SDAddressLine1": 35,
    "SDAddressLine2": 35,
    "SDCity": 30,
    "SDState": 2,
    "SDZipCode": 10,
    "ADMINName": 70,
    "TypeWelfareBnftCode1": 2,
    "InsCarrierName": 70,
    "InsContractNum": 40,
    "PlanName": 140,
    "PlanSponsorName": 70,
    "ScheduleDesc": 8,
}


def normalize_ftw_update_value(
    form_type: FormType,
    tag: str,
    value: object,
    *,
    uppercase_text: bool = False,
    truncate_text: bool = True,
) -> str:
    text = str(value or "").strip()
    if not text:
        return ""

    if not _tag_is_allowed(form_type, tag):
        _raise(tag, text, f"tag is not approved by FTW contract {FTW_CONTRACT_VERSION}")

    if tag in DATE_TAGS:
        normalized = _normalize_date(text)
        if normalized is None:
            _raise(tag, text, "expected a valid date in MM/DD/YYYY, MM-DD-YYYY, or YYYY-MM-DD format")
        return normalized

    if tag in INTEGER_TAGS:
        return _normalize_integer(tag, text)

    if tag in EIN_TAGS:
        digits = re.sub(r"\D", "", text)
        if len(digits) != 9 or re.search(r"[A-Za-z]", text):
            _raise(tag, text, "expected a 9-digit EIN")
        return f"{digits[:2]}-{digits[2:]}"

    if tag in NAIC_TAGS:
        from app.services.source_value_formats import printed_naic_company_code
        normalized=printed_naic_company_code(text)
        if normalized is None:
            _raise(tag, text, "expected exactly 5 digits")
        return normalized

    if tag in PLAN_NUMBER_TAGS:
        if not re.fullmatch(r"\d{1,3}", text):
            _raise(tag, text, "expected a numeric plan number with at most 3 digits")
        return text.zfill(3)

    if tag in BUSINESS_CODE_TAGS:
        if not re.fullmatch(r"\d{6}", text):
            _raise(tag, text, "expected exactly 6 digits")
        return text

    if tag == 'SDPhoneNum':
        if not re.fullmatch(r'[+()\d .-]+',text):
            _raise(tag,text,'expected a 10-digit US phone number without an extension')
        digits=re.sub(r'\D','',text)
        if len(digits)==11 and digits.startswith('1'):
            digits=digits[1:]
        if len(digits)!=10:
            _raise(tag,text,'expected a 10-digit US phone number')
        return digits

    if tag == "SDState":
        if not re.fullmatch(r"[A-Za-z]{2}", text):
            _raise(tag, text, "expected a two-letter US state code")
        return text.upper()

    if tag == "SDZipCode":
        digits = re.sub(r"\D", "", text)
        if len(digits) not in {5, 9} or re.search(r"[A-Za-z]", text):
            _raise(tag, text, "expected a 5- or 9-digit US ZIP code")
        return digits if len(digits) == 5 else f"{digits[:5]}-{digits[5:]}"

    if re.fullmatch(r"State(?:\d+|XX)", tag):
        if not re.fullmatch(r"[A-Za-z]{2}", text):
            _raise(tag, text, "expected a two-letter US state code")
        return text.upper()

    broker_address_match = re.fullmatch(r"(AddressLine1|AddressLine2|City)(?:\d+|XX)", tag)
    if broker_address_match:
        if broker_address_match.group(1) in {"AddressLine1", "AddressLine2"}:
            # FTW rejects the colon in printed ATTN: address labels (error 62).
            # Keep every address/attention word; only the label punctuation
            # changes at the outbound boundary, never the retained source row.
            text = re.sub(r"\b(ATTN|ATTENTION)\s*:\s*", r"\1 ", text, flags=re.IGNORECASE).strip()
        field_name = {
            "AddressLine1": "address_line_1",
            "AddressLine2": "address_line_2",
            "City": "city",
        }[broker_address_match.group(1)]
        semantic_issue = broker_address_semantic_issue(field_name, text)
        if semantic_issue:
            _raise(tag, text, semantic_issue)

    if re.fullmatch(r"ZipCode(?:\d+|XX)", tag):
        digits = re.sub(r"\D", "", text)
        if len(digits) not in {5, 9} or re.search(r"[A-Za-z]", text):
            _raise(tag, text, "expected a 5- or 9-digit US ZIP code")
        return digits if len(digits) == 5 else f"{digits[:5]}-{digits[5:]}"

    if re.fullmatch(r"Code(?:\d+|XX)", tag):
        if not re.fullmatch(r"\d+", text):
            _raise(tag, text, "expected a numeric organization code")
        normalized_code = str(int(text))
        if normalized_code not in {str(code) for code in range(10)}:
            _raise(tag, text, "expected an organization code from 0 to 9")
        return normalized_code

    if tag in ZERO_ONE_INDICATOR_TAGS:
        choices = {"1": "1", "y": "1", "yes": "1", "true": "1", "insurance": "1", "0": "0", "n": "0", "no": "0", "false": "0"}
        if tag == "SchAAttachedInd":
            choices.update({"a": "1", "attached": "1", "schedule a": "1"})
        mapped = _normalized_choice(text, choices)
        if mapped is None:
            _raise(tag, text, "expected a yes/no indicator")
        return mapped

    if tag in ONE_TWO_INDICATOR_TAGS:
        mapped = _normalized_choice(text, {"1": "1", "y": "1", "yes": "1", "true": "1", "2": "2", "0": "2", "n": "2", "no": "2", "false": "2"})
        if mapped is None:
            _raise(tag, text, "expected a yes/no indicator")
        return mapped

    if _is_money_tag(tag):
        return _normalize_money(tag, text)

    if tag == "ScheduleDesc":
        normalized = re.sub(r"[^A-Za-z0-9]", "", text).upper()
        if not normalized or len(normalized) > TEXT_LIMITS[tag]:
            _raise(tag, text, "expected 1 to 8 letters or numbers")
        return normalized

    if tag == "InsCarrierName" and re.search(
        r"\b(?:and\s+)?affiliates?\b|\b(?:d/?b/?a|a/?k/?a|formerly)\b|[\"“”]",
        text,
        flags=re.IGNORECASE,
    ):
        _raise(tag, text, "use the exact legal carrier name without affiliate or alias text")

    max_length = _text_limit(tag)
    if any(ord(character) < 32 for character in text):
        _raise(tag, text, "control characters are not allowed")
    normalized_text = re.sub(r"\s+", " ", text)
    normalized_text = normalized_text.upper() if uppercase_text else normalized_text
    if len(normalized_text) > max_length:
        # Authorized free-text shortening belongs at the outbound boundary.
        # Parse/validate structured values first. Only descriptive text may
        # follow the client's first-N-characters rule; never crop identifiers.
        if truncate_text and (tag in {"SDName", "PlanName", "InsCarrierName", "PlanSponsorName",
                "ADMINName", "SDCity", "SDAddressLine1", "SDAddressLine2"}
                or re.fullmatch(r"(?:Name|AddressLine[12]|City|FeesPdText)(?:\d+|XX)", tag)):
            return normalized_text[:max_length].rstrip()
        _raise(tag, text, f"maximum length is {max_length} characters")
    return normalized_text


def ftw_expected_format(tag: str) -> str:
    if tag=='SDPhoneNum':
        return '10-digit US phone number (formatting and leading country code 1 are normalized)'
    """Return the reviewer-facing format from the same contract used at send time."""
    if tag in DATE_TAGS:
        return "Valid date in MM/DD/YYYY format"
    if tag in INTEGER_TAGS:
        return "Non-negative whole number"
    if tag in EIN_TAGS:
        return "9-digit EIN (NN-NNNNNNN)"
    if tag in NAIC_TAGS:
        return "Exactly 5 digits"
    if tag in PLAN_NUMBER_TAGS:
        return "Numeric plan number with at most 3 digits"
    if tag in BUSINESS_CODE_TAGS:
        return "Exactly 6 digits"
    if tag == "SDState" or re.fullmatch(r"State(?:\d+|XX)", tag):
        return "Two-letter US state code"
    if tag == "SDZipCode" or re.fullmatch(r"ZipCode(?:\d+|XX)", tag):
        return "5- or 9-digit US ZIP code"
    if re.fullmatch(r"City(?:\d+|XX)", tag):
        return "City name only (no street, state, or ZIP data)"
    if re.fullmatch(r"AddressLine[12](?:\d+|XX)", tag):
        return "Street/address line only (no city, state, or ZIP labels)"
    if re.fullmatch(r"Code(?:\d+|XX)", tag):
        return "Organization code from 0 to 9"
    if tag in ZERO_ONE_INDICATOR_TAGS:
        return "Yes/no value"
    if tag in ONE_TWO_INDICATOR_TAGS:
        return "Yes/no value"
    if _is_money_tag(tag):
        return "Numeric amount with at most 2 decimal places"
    if tag == "ScheduleDesc":
        return "1 to 8 letters or numbers"
    return f"Text up to {_text_limit(tag)} characters"


def _tag_is_allowed(form_type: FormType, tag: str) -> bool:
    if form_type == FormType.FORM_5500:
        return tag in FORM_5500_ALLOWED_UPDATE_TAGS
    if form_type == FormType.SCHEDULE_A:
        repeatable = "|".join(sorted(SCHEDULE_A_REPEATABLE_BROKER_TAG_BASES))
        return tag in SCHEDULE_A_ALLOWED_UPDATE_TAGS or bool(
            re.fullmatch(rf"(?:{repeatable})(?:\d+|XX)", tag)
        )
    return False


def _normalize_date(value: str) -> str | None:
    for pattern in ("%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, pattern).strftime("%m/%d/%Y")
        except ValueError:
            continue
    return None


def _normalize_integer(tag: str, value: str) -> str:
    if not re.fullmatch(r"\d+(?:,\d{3})*", value):
        _raise(tag, value, "expected a non-negative whole number")
    return value.replace(",", "")


def _normalize_money(tag: str, value: str) -> str:
    negative_parentheses = value.startswith("(") and value.endswith(")")
    inner = value[1:-1].strip() if negative_parentheses else value
    inner = inner.replace("$", "").strip()
    if negative_parentheses:
        if inner.startswith('-') and '$' not in value:
            _raise(tag, value, "ambiguous signs; expected one negative accounting amount")
        inner = inner.removeprefix('-')
    inner = re.sub(r"^([+-]?)\.(\d{1,2})$", r"\g<1>0.\2", inner)
    if not re.fullmatch(r"-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?", inner):
        _raise(tag, value, "expected a numeric amount with at most 2 decimal places")
    normalized = inner.replace(",", "")
    if negative_parentheses:
        normalized = f"-{normalized}"
    try:
        amount = Decimal(normalized)
    except InvalidOperation:
        _raise(tag, value, "expected a valid numeric amount")
    rendered = format(amount, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _is_money_tag(tag: str) -> bool:
    return tag.endswith("Amt") or bool(
        re.fullmatch(r"(?:CommPdAmt|FeesPdAmt)(?:\d+|XX)", tag)
    )


def _text_limit(tag: str) -> int:
    if re.fullmatch(r"Name(?:\d+|XX)", tag):
        return 35
    if re.fullmatch(r"AddressLine[12](?:\d+|XX)", tag):
        return 35
    if re.fullmatch(r"City(?:\d+|XX)", tag):
        return 30
    if re.fullmatch(r"State(?:\d+|XX)", tag):
        return 2
    if re.fullmatch(r"ZipCode(?:\d+|XX)", tag):
        return 10
    if re.fullmatch(r"FeesPdText(?:\d+|XX)", tag):
        return 70
    if re.fullmatch(r"Code(?:\d+|XX)", tag):
        return 3
    return TEXT_LIMITS.get(tag, 250)


def _normalized_choice(value: str, choices: dict[str, str]) -> str | None:
    return choices.get(value.strip().lower())


def _raise(tag: str, value: str, reason: str) -> None:
    raise FTWPayloadValidationError([FTWFieldValidationIssue(tag=tag, value=value, reason=reason)])
